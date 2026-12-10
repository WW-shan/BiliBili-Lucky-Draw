import json
import os
import re
import time
import unicodedata
from datetime import datetime, timedelta
from datetime import timezone
from pathlib import Path
from urllib.parse import urlparse, urlunparse

import requests

from selenium.common.exceptions import TimeoutException
from selenium.webdriver.common.by import By
from selenium.webdriver.support.wait import WebDriverWait

from dao.draw_dynamic_dao import DrawDynamicDao
from dao.init_db import init_db
from dao.scan_cache_dao import ScanCacheDao
from dao.statistics_dao import StatisticsDao
from service.bilibili_errors import (
    BilibiliVerificationRequired,
    document_response_status,
    ensure_page_access,
    is_verification_block,
)
from service.log_service.log_printer_service import MyLogger
from service.login_service.login_service import LoginService
from service.notify_service.notify_service import NotifyService
from utils.ip_util import remove_query_string
from utils.webdriver_util import force_delete_selenium_session, init_webdriver
from utils import globals


mylogger = MyLogger('SearchDynamicByUps.py').getLogger()


class SearchDynamicByUps(object):
    DYNAMIC_CARD_SELECTORS = (
        '.bili-dyn-list__item > .bili-dyn-item',
        '.bili-dyn-item',
    )
    DYNAMIC_LINK_SELECTORS = (
        'a.opus-text-rich-hl[href]',
        'a[href*="t.bilibili.com/"]',
        'a[href*="/opus/"]',
        '[data-url*="t.bilibili.com/"]',
        '[data-url*="/opus/"]',
    )
    MAX_DETAIL_PAGES_PER_SOURCE = 2
    # Retry article/detail failures within an hour. A page-level timeout can
    # be transient; keeping it cached for a whole day hides newly linked
    # giveaways. The article API fallback handles the common redirect case.
    FAILED_DETAIL_RETRY_HOURS = 1
    DYNAMIC_SOURCES = {
        '你的工具人老公': 'https://space.bilibili.com/100680137/dynamic',
        '_大锦鲤_': 'https://space.bilibili.com/226257459/dynamic',
        'J君名': 'https://space.bilibili.com/126038161/dynamic',
        '哔哩抽奖小助理': 'https://space.bilibili.com/885439/video',
        '番茄薯条喵': 'https://space.bilibili.com/3546836235193146/dynamic',
        '互动抽奖娘': 'https://space.bilibili.com/3546776042736296/dynamic',
        '抽奖工具人转发池': 'https://space.bilibili.com/280604312/dynamic',
    }
    FORWARD_POOL_SOURCES = frozenset({'抽奖工具人转发池'})
    SOURCE_SPECS = {
        '你的工具人老公': {
            'mid': '100680137',
            'mode': 'readlists',
            'readlist_families': ('抽奖合集', '官方抽奖合集'),
            'article_limit': 1,
        },
        '_大锦鲤_': {
            'mid': '226257459',
            'mode': 'readlists',
            'readlist_names': ('抽奖专栏',),
            'article_limit': 1,
        },
        'J君名': {
            'mid': '126038161',
            'mode': 'readlists',
            'readlist_names': ('抽奖',),
            'article_limit': 1,
        },
        '哔哩抽奖小助理': {
            'mid': '885439',
            'mode': 'latest_video',
            'video_limit': 1,
        },
        '番茄薯条喵': {
            'mid': '3546836235193146',
            'mode': 'latest_articles',
            'article_limit': 2,
        },
        '互动抽奖娘': {
            'mid': '3546776042736296',
            'mode': 'latest_articles',
            'article_limit': 2,
        },
        '抽奖工具人转发池': {
            'mid': '280604312',
            'mode': 'forward_feed',
        },
    }
    READLIST_API = 'https://api.bilibili.com/x/article/up/lists?mid=%s&sort=0'
    ARTICLE_LIST_API = 'https://api.bilibili.com/x/article/list/web/articles?id=%s'
    SPACE_ARTICLE_API = (
        'https://api.bilibili.com/x/space/article'
        '?mid=%s&pn=1&ps=2&sort=publish_time'
    )
    ARTICLE_VIEW_API = 'https://api.bilibili.com/x/article/view?id=%s'
    GIVEAWAY_MARKERS = ('抽奖', '福利', '奖品', '抽取', '有奖', '中奖')
    FEED_ITEM_MAX_AGE_DAYS = 7
    MIN_CURRENT_DYNAMIC_ID = 1_250_000_000_000_000_000
    # Dynamic IDs embed a Unix timestamp in the high bits.  The low 32 bits
    # are sequence/worker data; the high bits use Bilibili's 2017 epoch.
    DYNAMIC_ID_TIME_EPOCH = 1_498_838_400
    DYNAMIC_ID_TIME_SHIFT = 32
    RISK_CONTROL_CODES = frozenset((-352, -412, 412, -429, 429, -509))
    FEED_API_TEMPLATE = (
        'https://api.bilibili.com/x/polymer/web-dynamic/v1/feed/space'
        '?host_mid=%s&offset=&timezone_offset=-480&platform=web'
        '&features=itemOpusStyle,listOnlyfans,opusBigCover,onlyfansVote'
        '&web_location=333.1387'
    )
    FEED_API_RETRY_ATTEMPTS = 3
    FEED_API_RETRY_BASE_SECONDS = 4
    TOPIC_API_TEMPLATE = (
        'https://api.bilibili.com/x/polymer/web-dynamic/v1/feed/topic'
        '?topic_id=%s&sort_by=3&offset=%s&page_size=%s'
        '&features=itemOpusStyle,listOnlyfans,opusBigCover,onlyfansVote,decorationCard'
        '&web_location=333.1035'
    )
    TOPIC_NAMES = {'12031': '互动抽奖话题'}
    TOPIC_PAGE_LIMIT = 2
    TOPIC_TEXT_SKIP_KEYS = frozenset({
        'avatar', 'decorate', 'badge', 'like_icon', 'jump_url', 'resource',
    })
    SPACE_VIDEO_API = (
        'https://api.bilibili.com/x/space/arc/search'
        '?mid=%s&pn=1&ps=2&order=pubdate'
    )
    VIDEO_DETAIL_API = 'https://api.bilibili.com/x/web-interface/view?bvid=%s'
    TOBILI_CATALOG_API = 'https://tobili.4wdo.cn/public/v1/catalog'
    TOBILI_CATALOG_SOURCE = 'https://tobili.4wdo.cn/public/'
    TOBILI_CATALOG_NOTE = 'toBili公开目录'
    TOBILI_CATALOG_STATE_PATH = '/app/Log/tobili_catalog_cursor.json'
    TOBILI_CATALOG_MAX_PAGES = 100
    FEED_API_SCRIPT = r'''
        const endpoint = arguments[0];
        const done = arguments[1];
        const timer = setTimeout(() => done({timeout: true}), 20000);
        function collect(value, out, depth) {
          if (depth > 6 || value === null || value === undefined) return;
          if (typeof value === 'string') {
            if (value.trim()) out.push(value.trim());
            return;
          }
          if (Array.isArray(value)) {
            for (const item of value.slice(0, 30)) collect(item, out, depth + 1);
            return;
          }
          if (typeof value === 'object') {
            for (const [key, child] of Object.entries(value)) {
              if (['avatar', 'decorate', 'badge', 'like_icon', 'jump_url', 'resource'].includes(key)) continue;
              collect(child, out, depth + 1);
            }
          }
        }
        fetch(endpoint, {credentials: 'include'})
          .then(response => response.json())
          .then(payload => {
            clearTimeout(timer);
            const items = ((payload.data || {}).items || []).map(item => {
              const modules = item.modules || {};
              const author = modules.module_author || {};
              const major = (modules.module_dynamic || {}).major || {};
              const original = item.orig || {};
              const originalModules = original.modules || {};
              const originalAuthor = originalModules.module_author || {};
              const originalMajor = (originalModules.module_dynamic || {}).major || {};
              const texts = [];
              collect(modules.module_dynamic || {}, texts, 0);
              if (item.orig && item.orig.modules) {
                collect(item.orig.modules.module_dynamic || {}, texts, 0);
              }
              return {
                id: String(item.id_str || item.id || ''),
                type: item.type || '',
                author: author.name || '',
                pub_ts: author.pub_ts || null,
                text: Array.from(new Set(texts)).join(' ').slice(0, 1600),
                major_type: major.type || '',
                has_draw: Boolean(major.draw),
                orig_id: String(original.id_str || original.id || ''),
                orig_type: original.type || '',
                orig_pub_ts: originalAuthor.pub_ts || null,
                orig_major_type: originalMajor.type || '',
                orig_has_draw: Boolean(originalMajor.draw),
              };
            });
            done({code: payload.code, message: payload.message, items: items});
          })
          .catch(error => {
            clearTimeout(timer);
            done({error: String(error)});
          });
    '''
    JSON_FETCH_SCRIPT = r'''
        const endpoint = arguments[0];
        const done = arguments[1];
        const timer = setTimeout(() => done({timeout: true}), 20000);
        fetch(endpoint, {credentials: 'include'})
          .then(response => response.json())
          .then(payload => {
            clearTimeout(timer);
            done(payload);
          })
          .catch(error => {
            clearTimeout(timer);
            done({error: String(error)});
          });
    '''
    DETAIL_LINKS_SNAPSHOT_SCRIPT = '''
        return Array.from(document.querySelectorAll('a[href], [data-url]')).map(link => ({
            href: link.getAttribute('href') || '',
            dataUrl: link.getAttribute('data-url') || '',
        }));
    '''
    DETAIL_CONTENT_READY_SCRIPT = '''
        const dynamicLinks = Array.from(document.querySelectorAll('a[href], [data-url]')).filter(link => {
            const value = link.getAttribute('href') || link.getAttribute('data-url') || '';
            return /(?:bilibili\\.com\\/opus\\/|t\\.bilibili\\.com\\/)\\d+/.test(value);
        });
        return {
            readyState: document.readyState,
            bodyLength: (document.body && document.body.innerText || '').length,
            dynamicLinkCount: dynamicLinks.length,
        };
    '''
    CARD_SNAPSHOT_SCRIPT = '''
        const cards = Array.from(document.querySelectorAll(
            '.bili-dyn-list__item > .bili-dyn-item'
        ));
        return cards.map((card) => ({
            text: (card.innerText || '').replace(/\\s+/g, ' ').trim(),
            links: Array.from(card.querySelectorAll('a[href], [data-url]')).map((link) => ({
                href: link.getAttribute('href') || '',
                dataUrl: link.getAttribute('data-url') || '',
            })),
        }));
    '''

    def __init__(self, user_id):
        self.count = 0
        self.user_id = user_id
        self.search_note = ''
        db = init_db()
        self.draw_dynamic_dao = DrawDynamicDao(db)
        self.scan_cache_dao = ScanCacheDao(db)
        self.statistics_dao = StatisticsDao(db)
        self.scan_cache_skip_count = 0
        self.scan_cache_retry_skip_count = 0

    @staticmethod
    def _catalog_datetime(value):
        if not value:
            return None
        text = str(value).strip()
        if text.endswith('Z'):
            text = text[:-1] + '+00:00'
        try:
            parsed = datetime.fromisoformat(text)
        except ValueError:
            return None
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.astimezone(timezone.utc)

    @classmethod
    def select_tobili_catalog_links(cls, rows, now=None, days=7):
        """Filter the public catalog down to current, reviewable Bili posts."""
        now = now or datetime.now(timezone.utc)
        if now.tzinfo is None:
            now = now.replace(tzinfo=timezone.utc)
        cutoff = now - timedelta(days=max(1, int(days)))
        links = []
        seen = set()
        for row in rows or []:
            if not isinstance(row, dict):
                continue
            dynamic_id = str(row.get('dyn_id') or '').strip()
            if not dynamic_id.isdigit() or dynamic_id in seen:
                continue
            if str(row.get('kind') or '').strip().lower() == 'check_in':
                continue
            if not str(row.get('reward') or '').strip():
                continue
            published = cls._catalog_datetime(row.get('published_at'))
            if published is None or published < cutoff or published > now + timedelta(days=1):
                continue
            deadline = cls._catalog_datetime(row.get('deadline_at'))
            if deadline is None and row.get('deadline_date'):
                deadline = cls._catalog_datetime(
                    str(row.get('deadline_date')) + 'T23:59:59+08:00'
                )
            if deadline is not None and deadline <= now:
                continue
            seen.add(dynamic_id)
            links.append('https://www.bilibili.com/opus/' + dynamic_id)
        return links

    @staticmethod
    def fetch_tobili_catalog_page(after, limit):
        response = requests.get(
            SearchDynamicByUps.TOBILI_CATALOG_API,
            params={'after': int(after), 'limit': int(limit)},
            headers={'Accept': 'application/json'},
            timeout=25,
        )
        response.raise_for_status()
        payload = response.json()
        if not isinstance(payload, dict):
            raise RuntimeError('公开目录返回格式异常')
        return payload

    @staticmethod
    def _load_tobili_catalog_cursor(state_path):
        try:
            payload = json.loads(Path(state_path).read_text(encoding='utf-8'))
            cursor = int(payload.get('cursor') or 0)
            return max(0, cursor)
        except (OSError, TypeError, ValueError, json.JSONDecodeError):
            return 0

    @staticmethod
    def _save_tobili_catalog_cursor(state_path, cursor):
        path = Path(state_path)
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            'cursor': max(0, int(cursor)),
            'last_success': int(time.time()),
        }
        tmp_path = path.with_suffix(path.suffix + '.tmp')
        tmp_path.write_text(
            json.dumps(payload, ensure_ascii=False), encoding='utf-8'
        )
        os.replace(tmp_path, path)

    def search_tobili_catalog(
        self,
        page_fetcher=None,
        state_path=None,
        now=None,
    ):
        """Fetch catalog revisions incrementally and enqueue new activities."""
        page_fetcher = page_fetcher or self.fetch_tobili_catalog_page
        state_path = state_path or self.TOBILI_CATALOG_STATE_PATH
        cursor = self._load_tobili_catalog_cursor(state_path)
        rows = []
        final_cursor = cursor
        for _ in range(self.TOBILI_CATALOG_MAX_PAGES):
            payload = page_fetcher(cursor, 100)
            if not isinstance(payload, dict):
                raise RuntimeError('公开目录返回格式异常')
            rows.extend(payload.get('items') or [])
            next_cursor = payload.get('next')
            try:
                next_cursor = int(next_cursor)
            except (TypeError, ValueError):
                next_cursor = cursor
            if next_cursor < cursor:
                raise RuntimeError('公开目录游标回退')
            final_cursor = next_cursor
            if not payload.get('more') or next_cursor == cursor:
                break
            cursor = next_cursor
        links = self.select_tobili_catalog_links(rows, now=now)
        if links:
            self.dynLinks_to_db(
                links,
                self.TOBILI_CATALOG_SOURCE,
                self.TOBILI_CATALOG_NOTE,
            )
        self._save_tobili_catalog_cursor(state_path, final_cursor)
        return links

    def refresh_tobili_catalog_safely(self):
        if not getattr(globals, 'tobili_catalog_enabled', True):
            return []
        try:
            return self.search_tobili_catalog()
        except Exception:
            mylogger.warning('toBili 公开目录更新失败，继续扫描 B 站来源', exc_info=True)
            return []

    def should_scan_detail_page(self, detail_url):
        if self.scan_cache_dao.has_success('detail', detail_url):
            self.scan_cache_skip_count += 1
            mylogger.info('详情页已扫描，跳过：%s', detail_url)
            return False
        if self.scan_cache_dao.has_recent_failure(
            'detail', detail_url, self.FAILED_DETAIL_RETRY_HOURS
        ):
            self.scan_cache_retry_skip_count += 1
            mylogger.info('详情页近期扫描失败，暂不重试：%s', detail_url)
            return False
        return True

    def select_detail_entries_to_scan(self, entries):
        selected = []
        for entry in entries:
            if not self.should_scan_detail_page(entry['url']):
                continue
            selected.append(entry)
            if len(selected) >= self.MAX_DETAIL_PAGES_PER_SOURCE:
                break
        return selected

    def select_latest_detail_entry(self, entries):
        """只检查最新合集；已扫描则等待下一篇，不回头扫历史积压。"""
        if not entries:
            return []
        latest = entries[0]
        if not self.should_scan_detail_page(latest['url']):
            return []
        return [latest]

    @staticmethod
    def is_verification_block(status_code=None, page_title='', page_text=''):
        return is_verification_block(status_code, page_title, page_text)

    @classmethod
    def document_response_status(cls, browser, target_url):
        return document_response_status(browser, target_url)

    @classmethod
    def ensure_page_access(cls, browser, target_url):
        ensure_page_access(browser, target_url)

    @staticmethod
    def find_dynamic_cards(browser):
        for selector in SearchDynamicByUps.DYNAMIC_CARD_SELECTORS:
            cards = browser.find_elements(By.CSS_SELECTOR, selector)
            if cards:
                return cards
        return []

    @classmethod
    def normalize_dynamic_url(cls, url):
        if not url:
            return None
        value = str(url).strip()
        if value.startswith('//'):
            value = 'https:' + value
        elif value.startswith('/opus/'):
            value = 'https://www.bilibili.com' + value
        elif value.startswith('t.bilibili.com/'):
            value = 'https://' + value

        parsed = urlparse(value)
        host = (parsed.hostname or '').lower()
        if host == 't.bilibili.com' and re.fullmatch(r'/\d+', parsed.path):
            pass
        elif host in ('www.bilibili.com', 'bilibili.com') and re.fullmatch(r'/opus/\d+', parsed.path):
            pass
        else:
            return None

        normalized_host = 'www.bilibili.com' if host == 'bilibili.com' else host
        normalized = urlunparse((
            'https',
            normalized_host,
            parsed.path.rstrip('/'),
            '',
            '',
            '',
        ))
        return normalized if parsed.path.strip('/') else None

    @classmethod
    def append_unique_link(cls, links, url):
        normalized = cls.normalize_dynamic_url(url)
        if normalized and normalized not in links:
            links.append(normalized)

    @classmethod
    def is_current_dynamic_link(cls, url, now=None):
        normalized = cls.normalize_dynamic_url(url)
        if not normalized:
            return False
        match = re.search(r'/(\d+)$', normalized)
        if not match:
            return False
        dynamic_id = int(match.group(1))
        if dynamic_id < cls.MIN_CURRENT_DYNAMIC_ID:
            return False
        published_ts = (
            (dynamic_id >> cls.DYNAMIC_ID_TIME_SHIFT)
            + cls.DYNAMIC_ID_TIME_EPOCH
        )
        current_ts = (
            now if isinstance(now, (int, float))
            else datetime.now(timezone.utc).timestamp()
        )
        cutoff = current_ts - cls.FEED_ITEM_MAX_AGE_DAYS * 86400
        return cutoff <= published_ts <= current_ts + 86400

    @classmethod
    def detail_url_is_lottery_via_http(cls, detail_url):
        """HTTP-only fallback for a detail page that Selenium cannot render."""
        match = re.search(r'/opus/(\d+)', str(detail_url or ''))
        if not match:
            return False
        try:
            from service.share_service.share_one_dynamic import DynamicShareBase
            checker = DynamicShareBase()
            item = checker._fetch_opus_page_item_http(match.group(1))
            if not isinstance(item, dict):
                return False
            classification = checker.classify_lottery_item(item)
        except Exception:
            return False
        return bool(
            classification.get('confirmed')
            or classification.get('kind') == 'suspected_giveaway'
        )

    @classmethod
    def extract_links_from_current_page(cls, browser):
        links = []
        for element in browser.execute_script(cls.DETAIL_LINKS_SNAPSHOT_SCRIPT) or []:
            if not isinstance(element, dict):
                continue
            for attribute in ('href', 'dataUrl'):
                cls.append_unique_link(links, element.get(attribute))
        return links

    @classmethod
    def is_risk_control_code(cls, code):
        try:
            return int(code) in cls.RISK_CONTROL_CODES
        except (TypeError, ValueError):
            return False

    @classmethod
    def raise_for_risk_control_code(cls, code, operation):
        if cls.is_risk_control_code(code):
            raise BilibiliVerificationRequired(
                'Bilibili API rate limited during %s (code=%s)'
                % (operation, code)
            )

    @staticmethod
    def is_html_response_error(message):
        text = str(message or '').casefold()
        return (
            "unexpected token '<'" in text
            or '<!doctype' in text
            or 'not valid json' in text
        )

    @classmethod
    def extract_feed_snapshot_from_api(cls, browser, up_id):
        try:
            browser.set_script_timeout(45)
        except Exception:
            pass
        result = browser.execute_async_script(
            cls.FEED_API_SCRIPT,
            cls.FEED_API_TEMPLATE % str(up_id),
        )
        if not isinstance(result, dict):
            raise RuntimeError('空间动态接口返回格式异常')
        if result.get('timeout'):
            raise TimeoutException('空间动态接口读取超时')
        if result.get('error'):
            message = str(result['error'])
            if cls.is_html_response_error(message):
                raise BilibiliVerificationRequired(
                    '空间动态接口返回HTML风控页'
                )
            raise RuntimeError('空间动态接口读取失败：%s' % message)
        if result.get('code') != 0:
            cls.raise_for_risk_control_code(
                result.get('code'), 'space dynamic feed'
            )
            raise RuntimeError(
                '空间动态接口返回异常：code=%s，message=%s'
                % (result.get('code'), result.get('message') or '未知')
            )
        return result

    @classmethod
    def fetch_json(cls, browser, endpoint):
        try:
            browser.set_script_timeout(45)
        except Exception:
            pass
        result = browser.execute_async_script(cls.JSON_FETCH_SCRIPT, endpoint)
        if not isinstance(result, dict):
            raise RuntimeError('B站接口返回格式异常')
        if result.get('timeout'):
            raise TimeoutException('B站接口读取超时')
        if result.get('error'):
            message = str(result['error'])
            if cls.is_html_response_error(message):
                raise BilibiliVerificationRequired(
                    'B站接口返回HTML风控页'
                )
            raise RuntimeError('B站接口读取失败：%s' % message)
        return result

    @staticmethod
    def normalize_readlist_title(value):
        return re.sub(r'\s+', '', unicodedata.normalize('NFKC', str(value or '')))

    @classmethod
    def parse_readlist_suffix(cls, value):
        suffix = cls.normalize_readlist_title(value)
        if suffix.startswith('系列'):
            suffix = suffix[2:]
        if not suffix:
            return 1
        if suffix.isdigit():
            return int(suffix)
        digits = {
            '零': 0, '〇': 0, '一': 1, '二': 2, '两': 2, '三': 3,
            '四': 4, '五': 5, '六': 6, '七': 7, '八': 8, '九': 9,
        }
        units = {'十': 10, '百': 100, '千': 1000}
        if any(char not in digits and char not in units for char in suffix):
            return 0
        total = 0
        current = 0
        for char in suffix:
            if char in digits:
                current = digits[char]
                continue
            unit = units[char]
            total += (current or 1) * unit
            current = 0
        return total + current

    @classmethod
    def select_readlists(cls, spec, rows):
        candidates = [row for row in rows if isinstance(row, dict)]
        selected = []
        mode = spec.get('mode')
        if mode == 'readlists':
            titles = spec.get('readlist_families') or spec.get('readlist_names') or ()
            for title in titles:
                normalized_title = cls.normalize_readlist_title(title)
                matches = [
                    row for row in candidates
                    if cls.normalize_readlist_title(row.get('name') or row.get('title'))
                    .startswith(normalized_title)
                ]
                if spec.get('readlist_names'):
                    matches = [
                        row for row in matches
                        if cls.normalize_readlist_title(row.get('name') or row.get('title'))
                        == normalized_title
                    ]
                if not matches:
                    continue

                def rank(row):
                    raw_title = cls.normalize_readlist_title(
                        row.get('name') or row.get('title')
                    )
                    suffix = raw_title[len(normalized_title):]
                    return (
                        cls.parse_readlist_suffix(suffix),
                        int(row.get('update_time') or 0),
                        int(row.get('id') or 0),
                    )

                selected.append(max(matches, key=rank))
        elif mode == 'year_readlist':
            years = [
                row for row in candidates
                if str(row.get('name') or row.get('title') or '').isdigit()
                and len(str(row.get('name') or row.get('title') or '')) == 4
                and 2000 <= int(row.get('name') or row.get('title')) <= 2100
            ]
            if years:
                selected.append(max(years, key=lambda row: int(row.get('name') or row.get('title'))))

        unique = []
        seen = set()
        for row in selected:
            row_id = str(row.get('id') or '')
            if row_id and row_id not in seen:
                seen.add(row_id)
                unique.append(row)
        return unique

    @staticmethod
    def select_latest_articles(rows, limit=1):
        if int(limit) < 1:
            return []

        def timestamp(row):
            try:
                return int(row.get('publish_time') or 0)
            except (TypeError, ValueError):
                return 0

        ordered = sorted(
            [row for row in rows if isinstance(row, dict)],
            key=lambda row: (timestamp(row), int(row.get('id') or 0)),
            reverse=True,
        )
        return ordered[:int(limit)]

    @staticmethod
    def select_recent_articles(rows, days=7, now=None):
        now = now or datetime.now()
        cutoff = now - timedelta(days=max(1, int(days)))
        selected = []
        for row in rows:
            if not isinstance(row, dict):
                continue
            try:
                published = datetime.fromtimestamp(int(row.get('publish_time') or 0))
            except (TypeError, ValueError, OSError, OverflowError):
                continue
            if published >= cutoff:
                selected.append(row)
        return SearchDynamicByUps.select_latest_articles(selected, len(selected))

    def should_scan_article(self, article_url):
        if self.scan_cache_dao.has_success('article', article_url):
            self.scan_cache_skip_count += 1
            mylogger.info('合集文章已扫描，跳过：%s', article_url)
            return False
        if self.scan_cache_dao.has_recent_failure(
            'article', article_url, self.FAILED_DETAIL_RETRY_HOURS
        ):
            self.scan_cache_retry_skip_count += 1
            mylogger.info('合集文章近期扫描失败，暂不重试：%s', article_url)
            return False
        return True

    def search_latest_video_source(self, browser, spec, note):
        """Scan the latest video description for linked lottery dynamics."""
        mid = str(spec['mid'])
        base_url = 'https://space.bilibili.com/%s/video' % mid
        payload = self.fetch_json(browser, self.SPACE_VIDEO_API % mid)
        if payload.get('code') != 0:
            self.raise_for_risk_control_code(
                payload.get('code'), 'space video list'
            )
            raise RuntimeError(
                '空间最新视频接口异常 %s：code=%s'
                % (note, payload.get('code'))
            )
        videos = (((payload.get('data') or {}).get('list') or {}).get('vlist') or [])
        videos = [item for item in videos if isinstance(item, dict) and item.get('bvid')]
        limit = max(1, int(spec.get('video_limit', 1)))
        links = []
        for video in videos[:limit]:
            bvid = str(video.get('bvid'))
            detail = self.fetch_json(browser, self.VIDEO_DETAIL_API % bvid)
            if detail.get('code') != 0:
                self.raise_for_risk_control_code(
                    detail.get('code'), 'video detail'
                )
                mylogger.warning(
                    '视频详情接口异常 %s/%s：code=%s',
                    note, bvid, detail.get('code')
                )
                continue
            desc = str((detail.get('data') or {}).get('desc') or '')
            for dynamic_id in re.findall(
                r'(?:https?://)?(?:t\.bilibili\.com|(?:www\.)?bilibili\.com/opus)/(\d{18,19})',
                desc,
            ):
                self.append_unique_link(
                    links, 'https://www.bilibili.com/opus/' + dynamic_id
                )
        self.dynLinks_to_db(links, base_url, note)

    def search_latest_articles_source(self, browser, spec, note):
        """Scan recent articles from a single article/opus source."""
        mid = str(spec['mid'])
        base_url = 'https://space.bilibili.com/%s/dynamic' % mid
        payload = self.fetch_json(browser, self.SPACE_ARTICLE_API % mid)
        if payload.get('code') != 0:
            self.raise_for_risk_control_code(
                payload.get('code'), 'space article list'
            )
            raise RuntimeError(
                '空间最新文章接口异常 %s：code=%s'
                % (note, payload.get('code'))
            )
        articles = (payload.get('data') or {}).get('articles') or []
        recent = self.select_recent_articles(articles, days=7)
        selected = self.select_latest_articles(
            recent, limit=max(1, int(spec.get('article_limit', 2)))
        )
        links = []
        scanned_articles = set()
        for article in selected:
            article_id = str(article.get('id') or '')
            if not article_id.isdigit() or article_id in scanned_articles:
                continue
            scanned_articles.add(article_id)
            article_url = 'https://www.bilibili.com/read/cv%s' % article_id
            if not self.should_scan_article(article_url):
                continue
            article_links = self.extract_links_from_detail_page(browser, article_url)
            if article_links is None:
                self.scan_cache_dao.save_failure(
                    'article', article_url, base_url, note, '文章加载失败'
                )
                continue
            self.scan_cache_dao.save_success(
                'article', article_url, base_url, note, len(article_links)
            )
            links.extend(article_links)
        unique_links = []
        for link in links:
            self.append_unique_link(unique_links, link)
        self.dynLinks_to_db(unique_links, base_url, note)

    def search_readlist_source(self, browser, spec, note):
        mid = str(spec['mid'])
        base_url = 'https://space.bilibili.com/%s/dynamic' % mid
        readlist_payload = self.fetch_json(browser, self.READLIST_API % mid)
        if readlist_payload.get('code') != 0:
            self.raise_for_risk_control_code(
                readlist_payload.get('code'), 'readlist list'
            )
            mylogger.warning(
                '合集列表接口异常 %s：code=%s，继续检查空间最新文章',
                note,
                readlist_payload.get('code'),
            )
            readlists = []
        else:
            readlists = (readlist_payload.get('data') or {}).get('lists') or []
        selected = self.select_readlists(spec, readlists)

        articles_to_scan = []
        space_payload = self.fetch_json(browser, self.SPACE_ARTICLE_API % mid)
        if space_payload.get('code') == 0:
            space_articles = (space_payload.get('data') or {}).get('articles') or []
            articles_to_scan.extend(
                self.select_recent_articles(space_articles, days=7)
            )
        else:
            self.raise_for_risk_control_code(
                space_payload.get('code'), 'space article list'
            )
            mylogger.warning(
                '空间最新文章接口异常 %s：code=%s', note, space_payload.get('code')
            )

        for readlist in selected:
            readlist_id = str(readlist.get('id') or '')
            if not readlist_id.isdigit():
                continue
            payload = self.fetch_json(browser, self.ARTICLE_LIST_API % readlist_id)
            if payload.get('code') != 0:
                self.raise_for_risk_control_code(
                    payload.get('code'), 'readlist article list'
                )
                mylogger.warning(
                    '合集文章列表异常 %s/%s：code=%s',
                    note,
                    readlist_id,
                    payload.get('code'),
                )
                continue
            articles = (payload.get('data') or {}).get('articles') or []
            articles_to_scan.extend(
                self.select_recent_articles(articles, days=7)
            )

        links = []
        scanned_articles = set()
        for article in articles_to_scan:
            article_id = str(article.get('id') or '')
            if not article_id.isdigit() or article_id in scanned_articles:
                continue
            scanned_articles.add(article_id)
            article_url = 'https://www.bilibili.com/read/cv%s' % article_id
            if not self.should_scan_article(article_url):
                continue
            article_links = self.extract_links_from_detail_page(browser, article_url)
            if article_links is None:
                self.scan_cache_dao.save_failure(
                    'article', article_url, base_url, note, '合集文章加载失败'
                )
                continue
            self.scan_cache_dao.save_success(
                'article', article_url, base_url, note, len(article_links)
            )
            links.extend(article_links)

        unique_links = []
        for link in links:
            self.append_unique_link(unique_links, link)
        self.dynLinks_to_db(unique_links, base_url, note)

    @classmethod
    def select_feed_giveaway_entries(
        cls,
        snapshot,
        now=None,
        allow_direct_draw=True,
        allow_forward=True,
    ):
        now = now or datetime.now()
        cutoff = now - timedelta(days=cls.FEED_ITEM_MAX_AGE_DAYS)
        entries = []
        seen = set()
        for item in snapshot.get('items') or []:
            if not isinstance(item, dict):
                continue
            item_id = str(item.get('id') or '').strip()
            try:
                publish_time = datetime.fromtimestamp(int(item.get('pub_ts')))
            except (TypeError, ValueError, OSError, OverflowError):
                continue
            if publish_time < cutoff or publish_time > now + timedelta(days=1):
                continue

            item_type = str(item.get('type') or '')
            major_type = str(item.get('major_type') or '')
            has_draw = bool(item.get('has_draw')) or item_type == 'DYNAMIC_TYPE_DRAW'
            source_is_forward = item_type == 'DYNAMIC_TYPE_FORWARD'
            if item_type == 'DYNAMIC_TYPE_FORWARD':
                if not allow_forward:
                    continue
                item_id = str(item.get('orig_id') or '').strip()
                item_type = str(item.get('orig_type') or '')
                major_type = str(item.get('orig_major_type') or '')
                has_draw = bool(item.get('orig_has_draw'))
            if not item_id.isdigit():
                continue

            if (
                not allow_direct_draw
                and not source_is_forward
                and item_type != 'DYNAMIC_TYPE_ARTICLE'
            ):
                continue

            text = str(item.get('text') or '').casefold()
            has_giveaway_marker = any(
                marker.casefold() in text for marker in cls.GIVEAWAY_MARKERS
            )
            if not has_giveaway_marker and not has_draw and major_type != 'MAJOR_TYPE_DRAW':
                continue
            if item_type == 'DYNAMIC_TYPE_ARTICLE':
                kind = 'detail'
            elif item_type in ('DYNAMIC_TYPE_AV', 'DYNAMIC_TYPE_FORWARD'):
                continue
            else:
                kind = 'direct'
            url = cls.normalize_dynamic_url(
                'https://www.bilibili.com/opus/' + item_id
            )
            if not url or url in seen:
                continue
            seen.add(url)
            entries.append({
                'url': url,
                'kind': kind,
                'publish_time': publish_time,
            })
        return entries

    @classmethod
    def extract_detail_entries_from_cards(cls, cards):
        entries = []
        seen = set()
        for card in cards:
            text = (card.text or '').casefold()
            if not any(marker.casefold() in text for marker in cls.GIVEAWAY_MARKERS):
                continue

            elements = [card]
            elements.extend(card.find_elements(By.CSS_SELECTOR, '[data-url], a[href]'))
            for element in elements:
                for attribute in ('data-url', 'href'):
                    url = cls.normalize_dynamic_url(element.get_attribute(attribute))
                    if url and url not in seen:
                        seen.add(url)
                        entries.append({'url': url, 'publish_time': None})
        return entries

    @classmethod
    def extract_giveaway_entries_from_page(cls, browser):
        snapshots = browser.execute_script(cls.CARD_SNAPSHOT_SCRIPT) or []
        entries = []
        seen = set()
        for card in snapshots:
            if not isinstance(card, dict):
                continue
            text = str(card.get('text') or '').casefold()
            if not any(marker.casefold() in text for marker in cls.GIVEAWAY_MARKERS):
                continue
            for link in card.get('links') or []:
                if not isinstance(link, dict):
                    continue
                for attribute in ('dataUrl', 'href'):
                    url = cls.normalize_dynamic_url(link.get(attribute))
                    if url and url not in seen:
                        seen.add(url)
                        entries.append({'url': url, 'publish_time': None})
        return entries

    @staticmethod
    def is_missing_dynamic_page(browser):
        title = (getattr(browser, 'title', '') or '').strip()
        if '404' in title or '出错啦' in title:
            return True
        try:
            body_text = browser.find_element(By.TAG_NAME, 'body').text or ''
        except Exception:
            return False
        markers = ('页面不存在', '动态不存在', '内容不存在', '已被删除')
        return any(marker in body_text for marker in markers)

    @staticmethod
    def _wait_for_body(browser):
        WebDriverWait(browser, 15).until(
            lambda driver: driver.execute_script('return document.readyState')
            in ('interactive', 'complete')
        )

    @classmethod
    def wait_detail_content(cls, browser, timeout=35):
        def content_ready(driver):
            result = driver.execute_script(cls.DETAIL_CONTENT_READY_SCRIPT) or {}
            return (
                int(result.get('dynamicLinkCount') or 0) > 0
                or int(result.get('bodyLength') or 0) > 500
            )
        WebDriverWait(browser, timeout).until(content_ready)

    @staticmethod
    def _stop_page_load(browser):
        try:
            browser.execute_script('window.stop();')
        except Exception:
            pass

    @classmethod
    def extract_links_from_article_api(cls, browser, article_url):
        """Read article links without waiting for the fragile article page."""
        match = re.search(r'/read/cv(\d+)', str(article_url or ''))
        if not match:
            return None
        try:
            payload = cls.fetch_json(
                browser, cls.ARTICLE_VIEW_API % match.group(1)
            )
        except BilibiliVerificationRequired:
            raise
        except Exception:
            return None
        if not isinstance(payload, dict) or payload.get('code') != 0:
            return None
        data = payload.get('data') or {}
        opus = data.get('opus') or {}
        content = opus.get('content') if isinstance(opus, dict) else None
        if not isinstance(content, (dict, list)):
            return None
        blob = json.dumps(content, ensure_ascii=False)
        links = []
        for dynamic_id in re.findall(
            r'(?:https?:)?//(?:www\.)?bilibili\.com/opus/(\d{18,19})',
            blob,
        ):
            cls.append_unique_link(
                links, 'https://www.bilibili.com/opus/' + dynamic_id
            )
        for dynamic_id in re.findall(
            r'(?:https?:)?//t\.bilibili\.com/(\d{18,19})', blob
        ):
            cls.append_unique_link(
                links, 'https://www.bilibili.com/opus/' + dynamic_id
            )
        return links

    @classmethod
    def extract_links_from_detail_page(cls, browser, detail_url):
        # Article pages redirect to the mobile opus renderer and often time
        # out under Selenium. The article API contains the same opus rich
        # content and exposes linked dynamic IDs directly, so use it first.
        if re.search(r'/read/cv\d+', str(detail_url or '')):
            api_links = cls.extract_links_from_article_api(browser, detail_url)
            if api_links is not None:
                return api_links
        try:
            browser.get(detail_url)
            cls.ensure_page_access(browser, detail_url)
            cls.wait_detail_content(browser)
        except TimeoutException:
            cls._stop_page_load(browser)
            try:
                cls.ensure_page_access(browser, detail_url)
            except BilibiliVerificationRequired:
                raise
            except Exception:
                pass
            mylogger.warning('详情页加载超时，跳过：%s', detail_url)
            return None
        except BilibiliVerificationRequired:
            raise
        except Exception as exc:
            mylogger.warning('详情页加载失败，跳过：%s，原因：%s', detail_url, exc)
            return None

        cls.ensure_page_access(browser, detail_url)
        if cls.is_missing_dynamic_page(browser):
            mylogger.warning('动态详情页不存在或已删除，跳过：%s', detail_url)
            return None

        detail_url = cls.normalize_dynamic_url(detail_url)
        return [
            link for link in cls.extract_links_from_current_page(browser)
            if link != detail_url
        ]

    @staticmethod
    def _open_page(browser, url):
        try:
            browser.get(url)
        except TimeoutException:
            SearchDynamicByUps._stop_page_load(browser)
            SearchDynamicByUps.ensure_page_access(browser, url)
            raise
        SearchDynamicByUps.ensure_page_access(browser, url)

    def _extract_feed_snapshot_with_retries(self, browser, up_id, on_timeout=None):
        """Retry transient feed failures within one bounded attempt budget."""
        attempts = max(1, int(self.FEED_API_RETRY_ATTEMPTS))
        for attempt in range(1, attempts + 1):
            try:
                return self.extract_feed_snapshot_from_api(browser, up_id)
            except TimeoutException:
                if attempt >= attempts or on_timeout is None:
                    raise
                mylogger.warning(
                    '空间动态接口超时，重载页面后重试：%s/%s',
                    attempt,
                    attempts,
                )
                on_timeout()
            except BilibiliVerificationRequired:
                if attempt >= attempts:
                    raise
                delay = self.FEED_API_RETRY_BASE_SECONDS * attempt
                mylogger.warning(
                    '空间动态接口临时风控，%s 秒后重试：%s/%s',
                    delay,
                    attempt,
                    attempts,
                )
                time.sleep(delay)
        raise RuntimeError('空间动态接口重试状态异常')

    def search_dynamic_links_by_up(
        self, browser, base_url, note, open_space_page=True
    ):
        page_url = base_url if open_space_page else 'https://www.bilibili.com/'
        self._open_page(browser, page_url)
        up_match = re.search(r'space\.bilibili\.com/(\d+)', base_url)
        if not up_match:
            raise RuntimeError('无法从订阅地址解析 UP UID：%s' % base_url)
        up_id = up_match.group(1)
        def reload_feed_page():
            browser.get('about:blank')
            self._open_page(browser, page_url)

        snapshot = self._extract_feed_snapshot_with_retries(
            browser, up_id, on_timeout=reload_feed_page
        )

        source_is_forward_pool = note in self.FORWARD_POOL_SOURCES
        giveaway_entries = self.select_feed_giveaway_entries(
            snapshot,
            allow_direct_draw=False,
            allow_forward=source_is_forward_pool,
        )
        detail_entries = [entry for entry in giveaway_entries if entry['kind'] == 'detail']
        direct_entries = [entry for entry in giveaway_entries if entry['kind'] == 'direct']
        # 最近 7 天内的文章型动态都要扫描；缓存负责跳过已经处理过的文章。
        selected_details = detail_entries
        links = []
        use_http_fallback = type(browser).__module__.startswith('selenium')
        for entry in selected_details:
            detail_links = self.extract_links_from_detail_page(browser, entry['url'])
            if detail_links is None:
                # Selenium article/opus rendering intermittently times out.
                # The page's own initial state is enough to tell whether this
                # detail entry is itself a lottery post; if so, queue it
                # directly instead of dropping it for a week.
                if use_http_fallback and self.detail_url_is_lottery_via_http(entry['url']):
                    links.append(entry['url'])
                    self.scan_cache_dao.save_success(
                        'detail', entry['url'], remove_query_string(base_url),
                        note, 1,
                    )
                else:
                    self.scan_cache_dao.save_failure(
                        'detail', entry['url'], remove_query_string(base_url),
                        note, '详情页加载超时',
                    )
                continue
            self.scan_cache_dao.save_success(
                'detail', entry['url'], remove_query_string(base_url), note,
                len(detail_links),
            )
            links.extend(detail_links)
            if (
                not detail_links
                and use_http_fallback
                and self.detail_url_is_lottery_via_http(entry['url'])
            ):
                links.append(entry['url'])
        links.extend(entry['url'] for entry in direct_entries)
        self.dynLinks_to_db(links, remove_query_string(base_url), note)

    @classmethod
    def _collect_topic_text(cls, value, out, depth=0):
        """Collect visible text from topic-card modules like the feed script."""
        if depth > 6:
            return
        if isinstance(value, str):
            text = value.strip()
            if text:
                out.append(text)
            return
        if isinstance(value, list):
            for item in value[:30]:
                cls._collect_topic_text(item, out, depth + 1)
            return
        if not isinstance(value, dict):
            return
        for key, child in value.items():
            if key in cls.TOPIC_TEXT_SKIP_KEYS:
                continue
            cls._collect_topic_text(child, out, depth + 1)

    @classmethod
    def topic_card_to_feed_item(cls, item):
        """Normalize a topic-card item into the space-feed snapshot shape."""
        if not isinstance(item, dict):
            return {}
        modules = item.get('modules') or {}
        author = modules.get('module_author') or {}
        dynamic = modules.get('module_dynamic') or {}
        major = dynamic.get('major') or {}
        original = item.get('orig') or {}
        original_modules = original.get('modules') or {}
        original_author = original_modules.get('module_author') or {}
        original_dynamic = original_modules.get('module_dynamic') or {}
        original_major = original_dynamic.get('major') or {}
        texts = []
        cls._collect_topic_text(dynamic, texts)
        if original:
            cls._collect_topic_text(original_dynamic, texts)
        item_type = str(item.get('type') or '')
        return {
            'id': str(item.get('id_str') or item.get('id') or ''),
            'type': item_type,
            'author': author.get('name') or '',
            'pub_ts': author.get('pub_ts'),
            'text': ' '.join(dict.fromkeys(texts))[:1600],
            'major_type': major.get('type') or '',
            # Topic cards frequently strip major.draw even for
            # DYNAMIC_TYPE_DRAW posts. The card type itself is authoritative.
            'has_draw': bool(major.get('draw')) or item_type == 'DYNAMIC_TYPE_DRAW',
            'orig_id': str(original.get('id_str') or original.get('id') or ''),
            'orig_type': original.get('type') or '',
            'orig_pub_ts': original_author.get('pub_ts'),
            'orig_major_type': original_major.get('type') or '',
            'orig_has_draw': bool(original_major.get('draw')),
        }

    def search_topic_feed(self, browser, topic_id):
        """Scan one Bilibili topic feed for single-post lottery cards."""
        topic_id = str(topic_id or '').strip()
        if not topic_id.isdigit():
            return
        note = self.TOPIC_NAMES.get(topic_id, '话题' + topic_id)
        source = 'https://www.bilibili.com/v/topic/detail/?topic_id=' + topic_id
        links = []
        offset = ''
        for page in range(max(1, int(self.TOPIC_PAGE_LIMIT))):
            endpoint = self.TOPIC_API_TEMPLATE % (topic_id, offset, 20)
            payload = self.fetch_json(browser, endpoint)
            if not isinstance(payload, dict) or payload.get('code') != 0:
                code = (payload or {}).get('code') if isinstance(payload, dict) else None
                self.raise_for_risk_control_code(code, 'topic feed')
                mylogger.warning(
                    '话题动态接口异常 %s 第%s页：code=%s',
                    note, page + 1, code,
                )
                break
            card_list = ((payload.get('data') or {}).get('topic_card_list') or {})
            cards = card_list.get('items') or []
            snapshot_items = []
            for card in cards:
                raw_item = card.get('dynamic_card_item') if isinstance(card, dict) else None
                snapshot_items.append(
                    self.topic_card_to_feed_item(raw_item or card)
                )
            entries = self.select_feed_giveaway_entries(
                {'items': snapshot_items},
                allow_direct_draw=True,
                allow_forward=False,
            )
            links.extend(
                entry['url'] for entry in entries if entry.get('kind') == 'direct'
            )
            next_offset = str(card_list.get('offset') or '')
            if (
                not card_list.get('has_more')
                or not next_offset
                or next_offset == offset
            ):
                break
            offset = next_offset
            time.sleep(1)
        unique_links = []
        for link in links:
            self.append_unique_link(unique_links, link)
        self.dynLinks_to_db(unique_links, source, note)

    def search_topic_feeds(self, browser):
        """Scan configured topic feeds; this is independent of UP sources."""
        for topic_id in getattr(globals, 'topic_ids', ('12031',)):
            self.search_topic_feed(browser, topic_id)

    def normalize_up_source(self, item):
        value = str(item or '').strip()
        if not value:
            return None, None
        if value in self.DYNAMIC_SOURCES:
            return self.DYNAMIC_SOURCES[value], value
        if value.isdigit():
            return 'https://space.bilibili.com/%s/dynamic' % value, value
        match = re.search(r'space\.bilibili\.com/(\d+)', value)
        if match:
            return 'https://space.bilibili.com/%s/dynamic' % match.group(1), value
        mylogger.warning('无法识别订阅 UP 配置，跳过：%s', value)
        return None, None

    def search_configured_up(self, browser, item):
        base_url, note = self.normalize_up_source(item)
        if not base_url:
            return
        try:
            spec = self.SOURCE_SPECS.get(note)
            if spec and spec.get('mode') in ('readlists', 'year_readlist'):
                self.search_readlist_source(browser, spec, note)
            elif spec and spec.get('mode') == 'latest_video':
                self.search_latest_video_source(browser, spec, note)
            elif spec and spec.get('mode') == 'latest_articles':
                self.search_latest_articles_source(browser, spec, note)
            elif spec and spec.get('mode') == 'forward_feed':
                self.search_dynamic_links_by_up(
                    browser, base_url, note, open_space_page=False
                )
            else:
                self.search_dynamic_links_by_up(browser, base_url, note)
        except BilibiliVerificationRequired:
            raise
        except Exception as exc:
            mylogger.error('从订阅 UP 查找抽奖动态出错 %s: %s', note, exc, exc_info=True)
            try:
                NotifyService().fangtang_msg_push_by_content(
                    title='订阅 UP 查找抽奖动态出错',
                    content='从“%s”查找抽奖动态出错' % note,
                )
            except Exception:
                mylogger.warning('推送扫描错误通知失败', exc_info=True)
            raise

    def dynLinks_to_db(self, dynLinks, source, note):
        cnt = 0
        ignore_links = globals.ignore_link.split('|') if globals.ignore_link else []
        for link in dynLinks:
            normalized = self.normalize_dynamic_url(link)
            if not normalized or not self.is_current_dynamic_link(normalized):
                continue
            if any(ignored in normalized for ignored in ignore_links):
                continue
            try:
                existing = self.draw_dynamic_dao.query_by_dyn_url(normalized)
                if not existing:
                    match = re.search(r'/(\d+)(?:\?|$)', normalized)
                    alternate = (
                        self.draw_dynamic_dao.query_by_dynamic_id(match.group(1))
                        if match else None
                    )
                    if isinstance(alternate, (dict, list)) and alternate:
                        existing = alternate
                if not existing:
                    self.draw_dynamic_dao.insert(normalized, source, note)
                    cnt += 1
            except Exception as exc:
                mylogger.error('[动态插入数据库出错 %s]', exc, exc_info=True)
        self.count += cnt
        self.search_note += note + ':' + str(cnt) + ';  '

    def init_search(self, proxy_url=None):
        browser = None
        try:
            self.refresh_tobili_catalog_safely()
            # Direct discovery is the default. The verification proxy is a
            # fallback because it can itself be risk-controlled; using it for
            # every hourly feed scan caused repeated HTML-412 challenges.
            browser, chains = init_webdriver(proxy_url=proxy_url)
            LoginService(browser, chains, self.user_id).login_by_cookie()
            configured_sources = globals.ups or []
            mylogger.info(
                '本轮使用登录会话扫描订阅 UP 数量：%s',
                len(configured_sources),
            )
            for item in configured_sources:
                try:
                    self.search_configured_up(browser, item)
                except BilibiliVerificationRequired:
                    raise
                except Exception as exc:
                    mylogger.error(
                        '订阅源扫描失败，继续处理其他来源：%s（%s）',
                        item,
                        exc,
                        exc_info=True,
                    )
            try:
                self.search_topic_feeds(browser)
            except BilibiliVerificationRequired:
                raise
            except Exception as exc:
                mylogger.error(
                    '话题抽奖源扫描失败，继续使用已完成的来源：%s',
                    exc,
                    exc_info=True,
                )
            self.search_note += (
                '详情页缓存跳过:' + str(self.scan_cache_skip_count)
                + '; 详情页失败冷却跳过:' + str(self.scan_cache_retry_skip_count)
                + '; '
            )
            self.statistics_dao.insert(
                '',
                '搜索到的抽奖动态条数为: ' + str(self.count),
                self.search_note,
            )
        except BilibiliVerificationRequired:
            mylogger.error('Bilibili 要求人工验证，停止本轮搜索及后续转发。')
            raise
        except Exception:
            mylogger.error('[搜索抽奖动态列表主流程出错]', exc_info=True)
            raise
        finally:
            if browser is not None:
                try:
                    browser.quit()
                except Exception:
                    mylogger.warning('关闭 Selenium 浏览器失败', exc_info=True)
                force_delete_selenium_session(browser)


if __name__ == '__main__':
    SearchDynamicByUps(globals.my_user_id).init_search()
