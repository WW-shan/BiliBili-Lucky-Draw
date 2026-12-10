import ast
import calendar
import hashlib
import json
import requests
import re
import time
from datetime import date
from datetime import datetime
from datetime import timezone
from datetime import timedelta
from datetime import time as datetime_time
from urllib.parse import parse_qs, quote, urlencode, urlparse
from zoneinfo import ZoneInfo

from selenium.common.exceptions import StaleElementReferenceException, TimeoutException
from selenium.webdriver.common.by import By
from selenium.webdriver.support import expected_conditions as EC
from selenium.webdriver.support.wait import WebDriverWait

from service.log_service.log_printer_service import MyLogger
from utils import globals
from utils.ip_util import get_host_ip
from utils.time_util import random_sleep

mylogger = MyLogger('share_one_dynamic.py').getLogger()
SHANGHAI_TZ = ZoneInfo('Asia/Shanghai')
# Bilibili timestamps are Unix timestamps. Normalize them to naive
# Asia/Shanghai wall time at the boundary so DB rows and comparisons are
# consistent regardless of the container's system timezone.
UTC_TZ = timezone.utc


class DynamicShareBase(object):
    PAGE_READY_CSS = '.bili-dyn-item, .bili-dyn-content, .side-toolbar'
    FOLLOW_CSS = '.space-head-follow, .follow-btn, .space-follow-btn'
    LIKE_CSS = '.side-toolbar__action.like, .bili-dyn-action.like, [class*="side-toolbar__action"][class*="like"]'
    FORWARD_CSS = '.side-toolbar__action.forward, .bili-dyn-action.forward, [class*="side-toolbar__action"][class*="forward"]'
    FAVORITE_CSS = '.side-toolbar__action.favorite, [class*="side-toolbar__action"][class*="favorite"]'
    SHARE_EDITOR_CSS = '.bili-dyn-share-publishing .bili-rich-textarea__inner[contenteditable="true"]'
    SHARE_PUBLISH_CSS = '.bili-dyn-share-publishing__action, .bili-dyn-share-publishing button'
    DYNAMIC_TEXT_CSS = (
        '.bili-dyn-item, .bili-dyn-card, .bili-dyn-content, '
        '.bili-dyn-content__orig, .bili-dyn-share-publishing__reference'
    )
    UP_TITLE_CSS = '.bili-dyn-title__text, .bili-dyn-title'
    UP_AT_CSS = '.bili-dyn-item [data-type="at"][data-oid], .bili-dyn-content [data-type="at"][data-oid]'
    LOTTERY_NOTICE_API_TEMPLATE = (
        'https://api.vc.bilibili.com/lottery_svr/v1/lottery_svr/lottery_notice'
        '?business_type=%s&business_id=%s'
    )
    LOTTERY_NOTICE_API = LOTTERY_NOTICE_API_TEMPLATE % (1, '%s')
    LOTTERY_NOTICE_SCRIPT = r'''
        const endpoint = arguments[0];
        const done = arguments[1];
        let finished = false;
        const finish = (payload) => {
          if (finished) return;
          finished = true;
          clearTimeout(timer);
          done(payload);
        };
        const timer = setTimeout(() => finish({timeout: true}), 10000);
        fetch(endpoint, {credentials: 'include'})
          .then(async response => {
            const raw = await response.text();
            let payload = {};
            try {
              payload = JSON.parse(raw);
            } catch (error) {
              finish({http_status: response.status, invalid_json: true, raw: raw.slice(0, 500)});
              return;
            }
            const data = payload.data || {};
            finish({
              code: payload.code,
              message: payload.message || '',
              lottery_id: data.lottery_id || '',
              lottery_time: data.lottery_time || null,
              status: data.status,
              followed: data.followed,
              reposted: data.reposted,
              participated: data.participated,
              need_post: data.need_post,
              lottery_feed_limit: data.lottery_feed_limit,
              first_prize_cmt: data.first_prize_cmt || '',
              second_prize_cmt: data.second_prize_cmt || '',
              third_prize_cmt: data.third_prize_cmt || '',
            });
          })
          .catch(error => {
            finish({error: String(error)});
          });
    '''

    OWN_FEED_API_TEMPLATE = (
        'https://api.bilibili.com/x/polymer/web-dynamic/v1/feed/space'
        '?host_mid=%s&offset=%s&timezone_offset=-480&platform=web'
        '&features=itemOpusStyle,listOnlyfans,opusBigCover,onlyfansVote'
        '&web_location=333.1387'
    )
    OWN_FEED_SCRIPT = r'''
        const endpoint = arguments[0];
        const done = arguments[1];
        const timer = setTimeout(() => done({timeout: true}), 15000);
        function textFromDynamic(moduleDynamic) {
          const parts = [];
          const desc = moduleDynamic && moduleDynamic.desc || {};
          for (const node of (desc.rich_text_nodes || [])) {
            if (node && node.text) parts.push(String(node.text));
          }
          for (const paragraph of (desc.paragraphs || [])) {
            const nodes = (((paragraph || {}).text || {}).nodes || []);
            for (const node of nodes) {
              const word = (node || {}).word || {};
              if (word.words || (node || {}).text) {
                parts.push(String(word.words || node.text));
              }
            }
          }
          if (desc.text) parts.push(String(desc.text));
          return parts.join(' ');
        }
        fetch(endpoint, {credentials: 'include'})
          .then(async response => {
            const raw = await response.text();
            let payload;
            try { payload = JSON.parse(raw); }
            catch (error) {
              clearTimeout(timer);
              done({invalid_json: true, status: response.status, raw: raw.slice(0, 300)});
              return;
            }
            clearTimeout(timer);
            const data = payload.data || {};
            const items = (data.items || []).map(item => {
              const original = item.orig || {};
              const modules = item.modules || {};
              const originalModules = original.modules || {};
              return {
                id: String(item.id_str || item.id || ''),
                type: item.type || '',
                orig_id: String(original.id_str || original.id || ''),
                orig_type: original.type || '',
                pub_ts: String((modules.module_author || {}).pub_ts || ''),
                text: textFromDynamic(modules.module_dynamic || {}),
                orig_text: textFromDynamic(originalModules.module_dynamic || {}),
              };
            });
            done({
              code: payload.code,
              message: payload.message || '',
              items: items,
              has_more: Boolean(data.has_more),
              offset: String(data.offset || ''),
            });
          })
          .catch(error => {
            clearTimeout(timer);
            done({error: String(error)});
          });
    '''

    FORWARD_LIST_API = (
        'https://api.bilibili.com/x/polymer/web-dynamic/v1/detail/forward'
    )
    FORWARD_LIST_SCRIPT = r'''
        const endpoint = arguments[0];
        const done = arguments[1];
        const timer = setTimeout(() => done({timeout: true}), 15000);
        fetch(endpoint, {credentials: 'include'})
          .then(async response => {
            const raw = await response.text();
            let payload;
            try { payload = JSON.parse(raw); }
            catch (error) {
              clearTimeout(timer);
              done({invalid_json: true, status: response.status, raw: raw.slice(0, 200)});
              return;
            }
            clearTimeout(timer);
            done(payload);
          })
          .catch(error => {
            clearTimeout(timer);
            done({error: String(error)});
          });
    '''

    def __init__(self):
        # 公有属性，可以在类外部访问
        self.upId = None
        self.upUrl = None
        self.upIds = []
        self.upUrls = []
        self.share_url = None
        self.status = 1
        self.machine_ip = None
        self.share_time = None
        self.share_status = 1
        self.user_id = None
        self.expire_date = None
        self.lottery_time = None
        self.lottery_source = None
        self.notice_lottery_time = None
        self.publish_time = None
        self.current_user_name = None
        self.comment_context = None
        self.comment_state_fallback_empty = False
        self.forward_reference_ids = []
        self.target_publish_ts = None
        self._readonly_http_session = None
        self.reserve_confirmed = False
        self.reserve_required = False
        self.reserve_id = ''
        self.reserve_total = 0
        self.forward_attempted = False
        self.last_error = None
        self.last_api_reason = None
        self.last_api_message = ''
        self.detail_request_min_seconds = globals.detail_request_min_seconds
        self.detail_request_max_seconds = globals.detail_request_max_seconds
        self.forward_confirm_timeout_seconds = 45

    def share_one(
        self,
        bro,
        chains,
        lucky_dynamic_url,
        share_content,
        comment_content,
        lottery_end_time=None,
        lottery_kind='official',
        lottery_rule=None,
        required_actions=None,
        original_texts=None,
    ):
        """
        提供需要转发的抽奖动态URL，然后“执行状态、up主的ID、up主的主页URL”等信息
        :param bro:
        :param chains:
        :param lucky_dynamic_url: 需要进行转发的抽奖动态的URL
        :return:
        """
        self.notice_lottery_time = None
        self.lottery_time = self._coerce_datetime(lottery_end_time)
        # A verified rule must state the actions it needs. Defaulting to all
        # social actions caused unrelated follows/likes/comments on legacy or
        # incomplete rows, so missing actions now fail closed.
        default_actions = []
        required_actions_error = None
        if required_actions is None:
            required_actions = default_actions
        elif isinstance(required_actions, str):
            raw_required_actions = required_actions.strip()
            parsed_actions = None
            try:
                parsed_actions = json.loads(raw_required_actions)
            except Exception:
                try:
                    parsed_actions = ast.literal_eval(raw_required_actions)
                except Exception:
                    parsed_actions = None
            if isinstance(parsed_actions, (list, tuple)):
                required_actions = list(parsed_actions)
            elif raw_required_actions in ('', 'None', 'null'):
                required_actions = default_actions
            else:
                required_actions = []
                required_actions_error = (
                    'required_actions 无法解析，拒绝执行以避免误操作：%s'
                    % raw_required_actions[:200]
                )
        elif isinstance(required_actions, (list, tuple)):
            required_actions = list(required_actions)
        else:
            required_actions = []
            required_actions_error = (
                'required_actions 类型无效，拒绝执行以避免误操作：%s'
                % type(required_actions).__name__
            )
        self.required_actions = list(required_actions or [])
        if required_actions_error:
            self.last_error = required_actions_error
            self.status = 3
            self.share_status = 3
            mylogger.error(required_actions_error)
            return
        self.original_texts = list(original_texts or [])
        try:
            # Drain the previous navigation's performance log before loading
            # this dynamic. If the fallback path must inspect network traffic,
            # the new page's comment request remains visible.
            self.reset_comment_log(bro)
            bro.get(lucky_dynamic_url)
            self.wait_page_ready(bro)
            self.comment_context = None
            self.comment_state_fallback_empty = False
            self.share_url = lucky_dynamic_url
            try:
                self.original_dynamic_text = self.get_dynamic_text(bro)
            except Exception:
                self.original_dynamic_text = ''
            saved_rule_text = str(lottery_rule or '').strip()
            has_saved_rule = saved_rule_text not in ('', '{}', 'None', 'null')
            saved_rule = self._coerce_rule_payload(lottery_rule)
            self.reserve_confirmed = bool(saved_rule.get('official_reserved'))
            self.reserve_required = (
                'reserve' in self.required_actions
                or str(saved_rule.get('official_business_type') or '') == '10'
                or bool(saved_rule.get('official_reserve_id'))
            )
            if str(saved_rule.get('official_business_type') or '') == '10':
                self.reserve_id = str(
                    saved_rule.get('official_reserve_id')
                    or saved_rule.get('official_business_id')
                    or ''
                )
                try:
                    self.reserve_total = int(
                        saved_rule.get('official_reserve_total') or 0
                    )
                except (TypeError, ValueError):
                    self.reserve_total = 0
            if self.reserve_confirmed and self.reserve_required:
                self.required_actions = [
                    action for action in self.required_actions
                    if action != 'reserve'
                ]
            if (
                self.reserve_required
                and not self.reserve_confirmed
                and self.is_reserved_on_page(bro)
            ):
                # The detail rule string may be incomplete or stale. The
                # rendered reserve component is an independent confirmation.
                self.reserve_confirmed = True
                self.required_actions = [
                    action for action in self.required_actions
                    if action != 'reserve'
                ]
            dynamic_match = re.search(r'/(\d+)(?:\?|$)', str(lucky_dynamic_url))
            official_business_type = int(
                saved_rule.get('official_business_type') or 1
            )
            official_business_id = str(
                saved_rule.get('official_business_id')
                or (dynamic_match.group(1) if dynamic_match else '')
            )
            if lottery_kind == 'plain_text' or has_saved_rule:
                # The verification stage already established the executable
                # rule. Re-querying here can transiently return missing_action
                # and incorrectly undo a valid ready decision.
                self.lottery_source = (
                    'plain_text' if lottery_kind == 'plain_text' else 'verified_rule'
                )
                self.notice_lottery_time = self._coerce_datetime(lottery_end_time)
            else:
                confirmed, reason = self.verify_official_lottery(bro, lucky_dynamic_url)
                if not confirmed:
                    if reason == 'not_lottery':
                        self.status = 4
                        self.share_status = 4
                        mylogger.info('官方接口明确返回该动态无抽奖，排除url : ' + lucky_dynamic_url)
                        return
                    self.status = 3
                    self.share_status = 3
                    self.last_error = '无法确认官方互动抽奖：' + reason
                    return
            if self.notice_lottery_time is not None:
                self.lottery_time = self.notice_lottery_time
            # A plain-text lottery already verified without a deadline must
            # not be re-interpreted from the page at action time. The page
            # often contains publication or campaign dates that are not the
            # participation deadline and can falsely mark a valid entry as
            # expired.
            if (
                self.lottery_time is None
                and not (lottery_kind == 'plain_text' and lottery_end_time is None)
            ):
                self.resolve_lottery_time(bro)
            if self.is_expired_dynamic(bro):
                self.status = 2
                self.share_status = 2
                mylogger.info("动态已过期，跳过转发url : " + lucky_dynamic_url)
                return
            self.ensure_publish_cookie(bro)
            if 'follow' in self.required_actions:
                if lottery_kind == 'official':
                    self.click_follow_author(bro, chains)
                else:
                    self.click_follow_all(bro, chains)
                random_sleep()
            if 'like' in self.required_actions:
                self.click_like(bro, chains)
                random_sleep()
            if 'favorite' in self.required_actions:
                self.click_favorite(bro, chains)
                random_sleep()
            if self.reserve_required:
                if not self.reserve_confirmed and self.reserve_id:
                    try:
                        self.reserve_confirmed = self.reserve_by_api(
                            bro,
                            self.reserve_id,
                            dynamic_match.group(1) if dynamic_match else '',
                            self.reserve_total,
                        )
                    except Exception:
                        mylogger.warning(
                            '预约接口提交失败，回退页面预约：%s',
                            lucky_dynamic_url,
                            exc_info=True,
                        )
                if not self.reserve_confirmed:
                    self.click_reserve(bro, chains)
                random_sleep()
                # The dynamic reservation component is authoritative even
                # when the separate result H5 is temporarily unreachable.
                try:
                    self.reserve_confirmed = (
                        self.reserve_confirmed or self.is_reserved_on_page(bro)
                    )
                except Exception:
                    mylogger.warning(
                        '预约后页面状态读取失败，继续用 H5 复核：%s',
                        lucky_dynamic_url,
                        exc_info=True,
                    )
            if 'comment' in self.required_actions:
                required_comment = self.required_comment_phrase(
                    lottery_rule=lottery_rule,
                    original_texts=self.original_texts or self.original_dynamic_text,
                )
                effective_comment = required_comment or str(comment_content or '')
                # Only compare exact text when the rule demands a specific
                # phrase. For generic comment rules, any existing comment by
                # this account completes the action and must not be followed
                # by another random comment on retry.
                existing_comment = self.has_current_user_comment(
                    bro, expected_content=required_comment or None
                )
                if existing_comment is None:
                    # Treat an unreadable comment list as unknown, never as
                    # proof that the account has not commented.
                    raise Exception("评论状态无法确认，稍后重试")
                if existing_comment:
                    mylogger.info("当前账号已评论，跳过评论")
                else:
                    self.commit_comment(bro, chains, effective_comment)
                random_sleep()
            if 'forward' in self.required_actions:
                self.forward_reference_ids = self.get_forward_reference_ids(bro)
                already_forwarded = self.is_already_forwarded(
                    bro, lucky_dynamic_url,
                    self.original_texts or getattr(self, 'original_dynamic_text', ''),
                )
                if already_forwarded:
                    mylogger.info("当前账号已转发，跳过转发")
                else:
                    if already_forwarded is None:
                        # The authoritative forward list can be rate-limited
                        # and the own feed can omit old reposts.  A missing
                        # pre-check is not proof of a previous forward: the
                        # share_info table is the durable first-run guard and
                        # forward_attempted below prevents a retry after any
                        # uncertain submit.  Proceeding once is safer for
                        # participation than blocking every valid campaign.
                        mylogger.warning(
                            '转发状态预检无法确认，按首次参与处理；'
                            '若提交后仍无法确认将排除以避免重复：%s',
                            lucky_dynamic_url,
                        )
                    # Record that a submit was attempted before clicking.
                    # If the post-submit confirmation is ambiguous, the
                    # outer worker must not click the same post again.
                    self.forward_attempted = True
                    try:
                        self.click_share(bro, chains, share_content)
                    except Exception as exc:
                        # Once 发布 was clicked, any failure to observe the
                        # success modal is ambiguous: the repost may already
                        # exist. Surface the uncertain-forward marker so the
                        # outer layer excludes this URL instead of retrying
                        # and creating a duplicate.
                        raise Exception(
                            "转发提交后状态未能确认，稍后重试"
                        ) from exc
                    confirmed = self.is_already_forwarded(
                        bro, lucky_dynamic_url,
                        self.original_texts or getattr(self, 'original_dynamic_text', ''),
                    )
                    if confirmed is False:
                        raise Exception("转发提交后未在个人动态确认")
                    if confirmed is None:
                        raise Exception("转发提交后状态未能确认，稍后重试")
                random_sleep()
            if lottery_kind == 'official':
                participation = self.verify_official_participation(
                    bro,
                    business_type=official_business_type,
                    business_id=official_business_id,
                )
                if participation.get('expired'):
                    self.status = 2
                    self.share_status = 2
                    mylogger.info(
                        '官方抽奖已结束，跳过url：%s', lucky_dynamic_url
                    )
                    return
                participation_message = str(
                    participation.get('message') or ''
                )
                if (
                    not participation.get('completed')
                    and self.reserve_confirmed
                    and any(marker in participation_message for marker in (
                        '官方抽奖页面加载失败',
                        '官方抽奖页面未加载完成',
                        '官方抽奖状态未确认',
                    ))
                ):
                    # The dynamic's official reserve component already says
                    # "已预约". The separate H5 result page is sometimes
                    # unavailable, but this component is authoritative for
                    # the reservation action.
                    mylogger.info(
                        '预约组件已确认完成，忽略不可用的 H5 结果页：%s',
                        lucky_dynamic_url,
                    )
                    participation = {
                        'completed': True,
                        'expired': False,
                        'message': '',
                    }
                if not participation.get('completed'):
                    raise Exception(
                        '官方抽奖未确认参与：%s'
                        % (participation.get('message') or 'H5状态未完成')
                    )
            # 回填状态
            self.share_status = 0
            self.status = 0
        except Exception as e:
            self.last_error = str(e)
            self.share_status = 3
            self.status = 3
            try:
                body_text = bro.find_element(By.TAG_NAME, "body").text or ""
                title = bro.title or ""
                evidence = self.get_risk_control_evidence(title + "\n" + body_text)
                if evidence:
                    self.last_error += " B站安全风控（错误号 412，特征：" + evidence + "）"
            except Exception:
                pass
            mylogger.error("share_one 转发单条动态主流程 出错url : " + lucky_dynamic_url)
            mylogger.error("[share_one 出错原因为：%s]" % e, exc_info=True)
        finally:
            self.share_time = str(datetime.now())
            self.machine_ip = get_host_ip()
            mylogger.info('单条动态转发--执行结束')

    @staticmethod
    def _coerce_datetime(value):
        if value is None:
            return None
        if isinstance(value, datetime):
            return value
        text = str(value).strip()
        if not text:
            return None
        try:
            timestamp = int(text)
        except ValueError:
            try:
                return datetime.fromisoformat(text)
            except ValueError:
                return None
        if timestamp > 10_000_000_000:
            timestamp //= 1000
        try:
            return datetime.fromtimestamp(timestamp, SHANGHAI_TZ).replace(tzinfo=None)
        except (OSError, OverflowError, ValueError):
            return None

    @staticmethod
    def _coerce_rule_payload(value):
        if isinstance(value, dict):
            return dict(value)
        if not value:
            return {}
        text = str(value).strip()
        if text in ('', '{}', 'None', 'null'):
            return {}
        try:
            parsed = json.loads(text)
        except Exception:
            try:
                parsed = ast.literal_eval(text)
            except Exception:
                # MySQL treats `\n` in a string literal as a real newline.
                # Legacy rows therefore contain unescaped line breaks inside
                # the Python dict representation. Normalize them before the
                # final parse so existing ready rules remain executable.
                try:
                    normalized = (
                        text.replace('\r', '\\r')
                        .replace('\n', '\\n')
                        .replace('\t', '\\t')
                    )
                    parsed = ast.literal_eval(normalized)
                except Exception:
                    return {}
        return dict(parsed) if isinstance(parsed, dict) else {}

    @staticmethod
    def is_manual_requirement(text):
        """Detect a lottery that must be completed on a video/other object."""
        normalized = re.sub(r'\s+', '', str(text or ''))
        if not normalized:
            return False
        video_comment = (
            any(marker in normalized for marker in (
                '视频评论区', '视频下方的评论区', '视频下方评论区',
            ))
            or re.search(r'视频[^。！!\n]{0,12}评论区', normalized)
        )
        external_action = any(marker in normalized for marker in (
            '截图', '不要发在动态', '不要转发动态', '不要转发', '不要在动态',
        ))
        return bool(video_comment and external_action)

    @classmethod
    def required_comment_phrase(cls, lottery_rule=None, original_texts=None):
        """Return a comment phrase explicitly required by the giveaway rule."""
        rule = cls._coerce_rule_payload(lottery_rule)
        texts = []
        if rule.get('text'):
            texts.append(str(rule['text']))
        if isinstance(original_texts, (list, tuple)):
            texts.extend(str(item) for item in original_texts if item)
        elif original_texts:
            texts.append(str(original_texts))
        combined = ' '.join(texts)
        patterns = (
            r'评论(?:区)?\s*[:：]?\s*(?:留言|写下|留下|回复|评论|写|说)?\s*[:：]?\s*[「“\"『\']([^」”\"』\']{1,50})[」”\"』\']',
            r'(?:留言|写下|留下|回复)\s*[:：]?\s*[「“\"『\']([^」”\"』\']{1,50})[」”\"』\']',
            # Many creators use Chinese lenticular brackets instead of
            # quotes: "评论区留言👇【指定短语】".
            r'(?:评论(?:区)?\s*(?:留言|写下|留下|回复)?\s*[：:]?\s*(?:👇\s*)?|留言\s*[：:]?\s*(?:👇\s*)?)【([^】]{1,50})】',
        )
        for pattern in patterns:
            match = re.search(pattern, combined)
            if not match:
                continue
            phrase = re.sub(r'\s+', ' ', match.group(1)).strip()
            if phrase:
                return phrase
        # "带话题 #西伯利亚T10#，为 LEV 加油" requires the comment to
        # carry the topic token.  Returning the token as the comment phrase
        # is safer than posting a generic comment that cannot satisfy the
        # creator's instruction.
        topic_match = re.search(
            r'带话题\s*[「“\"『\']?(#[^#\s]{1,30}#)',
            combined,
        )
        if topic_match:
            return topic_match.group(1)
        return ''

    @classmethod
    def comment_content_for_rule(cls, comment_content, lottery_rule=None, original_texts=None):
        """Prefer a quoted comment phrase required by the giveaway rule."""
        phrase = cls.required_comment_phrase(
            lottery_rule=lottery_rule,
            original_texts=original_texts,
        )
        return phrase or str(comment_content or '')

    @staticmethod
    def _official_lottery_url(business_type=1, business_id=''):
        return (
            'https://www.bilibili.com/h5/lottery/result'
            '?business_type=%s&business_id=%s&isWeb=1'
            % (quote(str(business_type), safe=''), quote(str(business_id), safe=''))
        )

    def verify_official_participation(self, bro, business_type=1, business_id=''):
        """Verify the official H5 participation state after social actions."""
        if not str(business_id or '').strip():
            return {
                'completed': False,
                'expired': False,
                'message': '缺少官方抽奖业务ID',
            }
        url = self._official_lottery_url(business_type, business_id)
        success_words = (
            '已成功参与', '参与成功', '已参与抽奖',
            '预约成功', '已预约并抽奖',
        )
        pending_words = (
            '一键预约抽奖', '预约抽奖', '立即预约',
            '参与抽奖', '立即参与', '确认参与', '参与活动',
            # The official H5 renders this button when the account still
            # needs to submit the lottery-specific repost.  The button's
            # Vue handler calls submitNewDynamic with web_repost_src, which
            # is what the lottery backend records; a normal dynamic share
            # does not satisfy it.
            '转发抽奖动态',
        )

        def read_state():
            body = ''
            try:
                body = str(bro.find_element(By.TAG_NAME, 'body').text or '')
            except Exception:
                pass
            join_buttons = []
            try:
                join_buttons = bro.find_elements(
                    By.CSS_SELECTOR, '.join-button, .reserve-btn'
                ) or []
            except Exception:
                pass
            if not isinstance(join_buttons, (list, tuple)):
                join_buttons = []
            button_text = ''
            button_class = ''
            for button in join_buttons:
                try:
                    text = str(button.text or '').strip()
                except StaleElementReferenceException:
                    continue
                except Exception:
                    text = ''
                if not text:
                    try:
                        text = str(button.get_attribute('innerText') or '').strip()
                    except StaleElementReferenceException:
                        continue
                    except Exception:
                        text = ''
                if text and not button_text:
                    button_text = text
                try:
                    button_class = str(button.get_attribute('class') or '')
                except StaleElementReferenceException:
                    continue
                except Exception:
                    button_class = ''
            return body, button_text, button_class

        def log_failure_state(body, button_text, button_class):
            compact_body = ' '.join(str(body or '').split())[-500:]
            compact_button = ' '.join(str(button_text or '').split())[:120]
            compact_class = ' '.join(str(button_class or '').split())[:120]
            mylogger.warning(
                '官方抽奖 H5 未确认参与：button=%r class=%r body_tail=%r',
                compact_button,
                compact_class,
                compact_body,
            )

        def has_network_error_state(text):
            return any(
                marker in str(text or '')
                for marker in (
                    '电波无法到达',
                    '请检查网络',
                    '网络异常',
                    '加载失败',
                    '请求失败',
                )
            )

        def has_ended_state(text):
            return any(
                word in str(text or '')
                for word in (
                    '活动已结束', '抽奖已结束', '已开奖', '已结束',
                    '活动已经下线', '活动已下线',
                )
            )

        max_attempts = 5
        attempt = 0
        shell_refreshes = 0
        while attempt < max_attempts:
            attempt += 1
            bro.get(url)
            # page_load_strategy=none returns before the H5 document commits.
            # Without this wait, the selector can match the previous page's
            # stale button and the click is lost.
            if type(bro).__module__.startswith('selenium'):
                try:
                    WebDriverWait(bro, 15).until(
                        lambda driver: 'lottery/result' in str(driver.current_url)
                    )
                    WebDriverWait(bro, 15).until(
                        lambda driver: driver.execute_script(
                            'return document.readyState'
                        ) in ('interactive', 'complete')
                    )
                    time.sleep(0.8)
                except Exception:
                    pass
            try:
                self.wait_css(
                    bro,
                    '.lottery-result, .join-button, .reserve-btn',
                    timeout=15,
                )
            except TimeoutException:
                shell_refreshes += 1
                if shell_refreshes < max_attempts:
                    time.sleep(0.5)
                    continue
                return {
                    'completed': False,
                    'expired': False,
                    'message': '官方抽奖页面未加载完成',
                }

            # The page shell can render before the reservation state and the
            # action button are settled. Only explicit success text is trusted.
            state_deadline = time.monotonic() + 8
            body, button_text, button_class = read_state()
            while (
                (
                    not button_text
                    or (
                        button_text
                        and not any(word in button_text for word in success_words)
                        and '抽奖已失效' not in button_text
                    )
                )
                and not has_network_error_state(body)
                and time.monotonic() < state_deadline
            ):
                time.sleep(0.25)
                body, button_text, button_class = read_state()

            if (
                any(word in body for word in success_words)
                or any(word in button_text for word in success_words)
            ):
                return {'completed': True, 'expired': False, 'message': ''}
            if has_ended_state(body):
                return {
                    'completed': False,
                    'expired': True,
                    'message': '官方抽奖已结束',
                }

            if has_network_error_state(body):
                if attempt < max_attempts:
                    mylogger.info(
                        '官方抽奖 H5 临时加载失败，刷新后重试：%s/%s',
                        attempt,
                        max_attempts,
                    )
                    time.sleep(min(8, 2 ** attempt))
                    continue
                log_failure_state(body, button_text, button_class)
                return {
                    'completed': False,
                    'expired': False,
                    'message': '官方抽奖页面加载失败',
                }

            if '抽奖已失效' in body or '抽奖已失效' in button_text:
                if attempt < max_attempts:
                    time.sleep(0.5)
                    continue
                log_failure_state(body, button_text, button_class)
                return {
                    'completed': False,
                    'expired': False,
                    'message': button_text or '抽奖已失效',
                }

            if button_text and any(word in button_text for word in pending_words):
                buttons = bro.find_elements(
                    By.CSS_SELECTOR, '.join-button, .reserve-btn'
                )
                if buttons:
                    self.click_by_js(bro, buttons[0])
                    # The H5 button can take several seconds to flip to
                    # “已成功参与”; one 2-second read was too early.
                    state_deadline = time.monotonic() + (
                        8 if type(bro).__module__.startswith('selenium') else 0
                    )
                    while True:
                        body, button_text, button_class = read_state()
                        if (
                            any(word in body for word in success_words)
                            or any(word in button_text for word in success_words)
                        ):
                            return {
                                'completed': True,
                                'expired': False,
                                'message': '',
                            }
                        if has_ended_state(body):
                            return {
                                'completed': False,
                                'expired': True,
                                'message': '官方抽奖已结束',
                            }
                        if has_network_error_state(body):
                            break
                        if time.monotonic() >= state_deadline:
                            break
                        time.sleep(0.4)
                    if attempt < max_attempts:
                        time.sleep(0.5)
                        continue

            log_failure_state(body, button_text, button_class)
            return {
                'completed': False,
                'expired': False,
                'message': button_text or '官方抽奖条件未完成',
            }

        # Defensive fallback: an unexpected control-flow path must never
        # return None to the caller and crash the action pipeline.
        return {
            'completed': False,
            'expired': False,
            'message': '官方抽奖状态未确认',
        }

    @staticmethod
    def _notice_datetime(value):
        if value is None:
            return None
        try:
            timestamp = int(value)
        except (TypeError, ValueError):
            return None
        if timestamp > 10_000_000_000:
            timestamp //= 1000
        try:
            return str(datetime.fromtimestamp(timestamp, SHANGHAI_TZ).replace(tzinfo=None))
        except (OSError, OverflowError, ValueError):
            return None

    RESERVE_RID_PATTERN = re.compile(r'["\']rid["\']\s*:\s*["\']?(\d+)')

    DETAIL_SCRIPT = r'''
const endpoint = arguments[0];
const dynamicId = arguments[1];
const features = arguments[2];
const done = arguments[3];
let finished = false;
let timer = null;
const finish = (payload) => {
  if (finished) return;
  finished = true;
  clearTimeout(timer);
  done(payload);
};
timer = setTimeout(() => finish({timeout: true}), 15000);
const controller = new AbortController();
const abortTimer = setTimeout(() => controller.abort(), 12000);
let target = endpoint;
if (features) {
  target += '?id=' + encodeURIComponent(dynamicId)
    + '&features=' + encodeURIComponent(features);
} else {
  target += '?id=' + encodeURIComponent(dynamicId);
}
fetch(target, {credentials: 'include', signal: controller.signal})
  .then(response => response.json())
  .then(payload => { clearTimeout(abortTimer); finish(payload); })
  .catch(error => { clearTimeout(abortTimer); finish({error: String(error)}); });
'''

    def _request_detail_endpoint(
        self,
        bro,
        dynamic_id,
        endpoint,
        features='',
        reason_prefix='detail',
    ):
        self.last_api_message = ''
        try:
            result = bro.execute_async_script(
                self.DETAIL_SCRIPT, endpoint, dynamic_id, features
            )
        except Exception:
            self.last_api_reason = '%s_request_error' % reason_prefix
            return None
        if not isinstance(result, dict):
            self.last_api_reason = '%s_invalid_response' % reason_prefix
            return None
        if result.get('timeout'):
            self.last_api_reason = '%s_timeout' % reason_prefix
            return None
        if result.get('error'):
            error_text = str(result.get('error') or '').lower()
            if '<' in error_text and ('doctype' in error_text or 'json' in error_text):
                self.last_api_reason = 'html_risk_control'
            else:
                self.last_api_reason = '%s_invalid_response' % reason_prefix
            return None
        self.last_api_message = str(result.get('message') or '').strip()
        code = result.get('code')
        if code not in (None, 0):
            self.last_api_reason = 'api_code:%s' % code
            return None
        item = ((result.get('data') or {}).get('item') or None)
        if item is None:
            self.last_api_reason = '%s_empty_detail' % reason_prefix
        return item

    def _ensure_buvid_cookies(self, session):
        """Install Bilibili's anonymous device fingerprint when missing.

        The public dynamic-detail endpoint returns ``-352`` for a fresh HTTP
        session without ``buvid3``/``buvid4``.  Those cookies are normally
        created by loading the website; a headless API request must obtain
        them explicitly before it can be used as a reliable fallback.
        """
        try:
            existing = session.cookies.get('buvid3', default='')
        except Exception:
            existing = ''
        if existing:
            return
        try:
            response = session.get(
                'https://api.bilibili.com/x/frontend/finger/spi',
                timeout=10,
            )
            if getattr(response, 'status_code', None) != 200:
                return
            result = response.json()
        except Exception:
            return
        if not isinstance(result, dict) or result.get('code') not in (None, 0):
            return
        data = result.get('data') or {}
        buvid3 = str(data.get('b_3') or '').strip()
        buvid4 = str(data.get('b_4') or '').strip()
        try:
            if buvid3:
                session.cookies.set('buvid3', buvid3, domain='.bilibili.com')
            if buvid4:
                session.cookies.set('buvid4', buvid4, domain='.bilibili.com')
        except Exception:
            pass

    def _fetch_dynamic_detail_item_http(self, bro, dynamic_id):
        """Fetch dynamic detail over plain HTTP as a Selenium-independent fallback.

        The in-page fetch used by Selenium occasionally returns an empty
        ``data.item`` even though the same public endpoint returns the full
        post.  This path is read-only and uses the configured verification
        proxy, so it does not consume a browser slot.
        """
        endpoint = 'https://api.bilibili.com/x/polymer/web-dynamic/v1/detail'
        try:
            session = self._get_readonly_http_session()
            self._ensure_buvid_cookies(session)
            # Carry the logged-in browser cookies when available.  Public
            # posts work without them, but follower-only posts need the same
            # identity as the Selenium session.
            try:
                browser_cookies = bro.get_cookies() or []
            except Exception:
                browser_cookies = []
            for cookie in browser_cookies:
                if not isinstance(cookie, dict):
                    continue
                name = str(cookie.get('name') or '').strip()
                value = cookie.get('value')
                if not name or value is None:
                    continue
                kwargs = {}
                if cookie.get('domain'):
                    kwargs['domain'] = str(cookie.get('domain'))
                if cookie.get('path'):
                    kwargs['path'] = str(cookie.get('path'))
                try:
                    session.cookies.set(name, str(value), **kwargs)
                except Exception:
                    continue
            result = None
            for attempt in range(3):
                response = session.get(
                    endpoint,
                    params={'id': str(dynamic_id)},
                    timeout=15,
                )
                if getattr(response, 'status_code', None) != 200:
                    result = None
                else:
                    result = response.json()
                    if isinstance(result, dict) and result.get('code') in (None, 0):
                        break
                if attempt < 2:
                    time.sleep(0.5 * (attempt + 1))
        except Exception:
            return None
        if not isinstance(result, dict):
            return None
        code = result.get('code')
        self.last_api_message = str(result.get('message') or '').strip()
        if code not in (None, 0):
            return None
        item = ((result.get('data') or {}).get('item') or None)
        return item if isinstance(item, dict) else None

    def _fetch_opus_page_item_http(self, dynamic_id):
        """Read the opus page's initial state as a text fallback.

        Some image/draw dynamics return ``module_dynamic.desc = None`` from
        both detail APIs, while the rendered opus page still embeds the full
        ``module_content`` paragraphs in ``window.__INITIAL_STATE__``.  Parsing
        that state is faster and safer than scraping the whole page body,
        which also contains comments and recommendations.
        """
        url = 'https://www.bilibili.com/opus/' + str(dynamic_id)
        try:
            session = self._get_readonly_http_session()
            self._ensure_buvid_cookies(session)
            response = session.get(url, timeout=20)
            if getattr(response, 'status_code', None) != 200:
                return None
            html = str(getattr(response, 'text', '') or '')
        except Exception:
            return None
        if not html:
            return None
        match = re.search(r'window\.__INITIAL_STATE__\s*=\s*', html)
        if not match:
            return None
        try:
            state, _ = json.JSONDecoder().raw_decode(html[match.end():])
        except (TypeError, ValueError, json.JSONDecodeError):
            return None
        detail = state.get('detail') if isinstance(state, dict) else None
        if not isinstance(detail, dict):
            return None
        modules = detail.get('modules')
        if not isinstance(modules, list) or not modules:
            return None
        return self._normalize_dynamic_item(detail)

    def _fetch_dynamic_detail_item(self, bro, lucky_dynamic_url):
        match = re.search(r'/(\d+)(?:\?|$)', str(lucky_dynamic_url))
        if not match:
            self.last_api_reason = 'invalid_dynamic_url'
            return None
        try:
            random_sleep(
                start=self.detail_request_min_seconds,
                end=self.detail_request_max_seconds,
            )
        except Exception:
            # 测试或本地调用中若没有可用的休眠实现，不能阻断校验。
            pass
        self.last_api_reason = 'detail_unavailable'
        dynamic_id = match.group(1)
        # B站对跨站 API 请求有来源风控：从 api.bilibili.com 页面直接
        # fetch polymer detail 会稳定返回 -352，而从 www 页面发起正常。
        try:
            current_host = urlparse(bro.current_url).hostname or ''
        except Exception:
            current_host = ''
        if not (current_host == 'www.bilibili.com'):
            bro.get('https://www.bilibili.com/')
        item = self._request_detail_endpoint(
            bro,
            dynamic_id,
            'https://api.bilibili.com/x/polymer/web-dynamic/v1/detail',
        )
        # Keep the primary item for official components even if its body is
        # empty; otherwise opus fallback is still needed to recover plain text.
        # A short t.bilibili.com shell (e.g. title-only card) is not a reliable
        # basis for classifying a giveaway, so try the opus endpoint when the
        # body is materially shorter than a normal post.
        primary_text = self._dynamic_item_text(item) if item is not None else ''
        if item is not None and self._has_official_lottery_component(item):
            return item
        if item is not None and len(primary_text.strip()) >= 80:
            return item

        # The in-page endpoint intermittently returns an empty item while a
        # direct read-only HTTP call succeeds.  Try the independent HTTP path
        # before paying the much slower page-level opus fallback.  Only real
        # Selenium sessions take this path; tests often pass lightweight
        # browser doubles that must not make network calls.
        http_item = None
        if type(bro).__module__.startswith('selenium'):
            http_item = self._fetch_dynamic_detail_item_http(bro, dynamic_id)
        if http_item is not None:
            normalized_http = self._normalize_dynamic_item(http_item)
            if (
                self._has_official_lottery_component(normalized_http)
                or len(self._dynamic_item_text(normalized_http).strip())
                > len(primary_text.strip())
            ):
                return normalized_http

        # Empty detail payloads sometimes hide the real opus paragraphs in
        # the page's initial state.  Recover those before paying for the slow
        # Selenium page fallback.
        page_item = None
        if type(bro).__module__.startswith('selenium'):
            page_item = self._fetch_opus_page_item_http(dynamic_id)
        if page_item is not None:
            if (
                self._has_official_lottery_component(page_item)
                or len(self._dynamic_item_text(page_item).strip())
                > len(primary_text.strip())
            ):
                return page_item

        # 新接口在限流/部分动态上可能返回 HTML 或 -9999；
        # 旧版 opus detail 是独立入口，可作为一次无风险回退。
        try:
            random_sleep(
                start=self.detail_request_min_seconds,
                end=self.detail_request_max_seconds,
            )
        except Exception:
            pass
        fallback = self._request_detail_endpoint(
            bro,
            dynamic_id,
            'https://api.bilibili.com/x/polymer/web-dynamic/v1/opus/detail',
            features='htmlNewStyle,ugcDelete,editable,opusPrivateVisible',
            reason_prefix='opus_detail',
        )
        if fallback is not None:
            normalized = self._normalize_dynamic_item(fallback)
            if (
                self._has_official_lottery_component(normalized)
                or len(self._dynamic_item_text(normalized).strip())
                > len(primary_text.strip())
            ):
                return normalized
        return item

    @staticmethod
    def _normalize_dynamic_item(item):
        """将 opus/detail 的 modules 列表统一为 dynamic/detail 的字典结构。"""
        if not isinstance(item, dict):
            return item
        modules = item.get('modules')
        if not isinstance(modules, list):
            return item
        normalized_modules = {}
        content_summary = {}
        for module in modules:
            if not isinstance(module, dict):
                continue
            for key in ('module_stat', 'module_author', 'module_dynamic', 'module_title'):
                if module.get(key):
                    normalized_modules[key] = module[key]
            content = module.get('module_content')
            if isinstance(content, dict):
                summary = content.get('summary') or {}
                paragraphs = content.get('paragraphs') or []
                content_summary = dict(summary) if isinstance(summary, dict) else {}
                if paragraphs:
                    content_summary['paragraphs'] = paragraphs
        if 'module_dynamic' not in normalized_modules and content_summary:
            normalized_modules['module_dynamic'] = {'desc': content_summary}
        title = normalized_modules.get('module_title') or {}
        if title.get('text'):
            normalized_modules.setdefault('module_dynamic', {})['title'] = str(title['text'])
        normalized = dict(item)
        normalized['modules'] = normalized_modules
        return normalized

    @classmethod
    def _dynamic_item_text(cls, item):
        if not isinstance(item, dict):
            return ''
        modules = item.get('modules') or {}
        if isinstance(modules, list):
            module_dynamic = {}
            for module in modules:
                if not isinstance(module, dict):
                    continue
                if module.get('module_dynamic'):
                    module_dynamic = module.get('module_dynamic') or {}
                    break
                content = module.get('module_content') or {}
                if content:
                    module_dynamic = {'desc': content.get('summary') or content}
                    break
        else:
            module_dynamic = modules.get('module_dynamic') or {}
        desc = module_dynamic.get('desc') or {}

        def node_text(node):
            if not isinstance(node, dict):
                return ''
            word = node.get('word') or {}
            value = word.get('words') or node.get('text')
            if not value:
                # Opus content represents topics, emoji, mentions and other
                # inline elements as rich nodes with a null ``word``. Their
                # visible text lives under ``rich``. Dropping it can remove
                # compact participation rules such as ``#关+转+评#``.
                rich = node.get('rich') or {}
                value = rich.get('orig_text') or rich.get('text')
            return str(value or '')

        nodes = desc.get('rich_text_nodes') or []
        text = ' '.join(node_text(node) for node in nodes)
        if text.strip():
            return text
        opus_parts = []
        for paragraph in desc.get('paragraphs') or []:
            paragraph_text = ((paragraph.get('text') or {}).get('nodes') or [])
            for node in paragraph_text:
                value = node_text(node)
                if value:
                    opus_parts.append(value)
        if opus_parts:
            return ' '.join(opus_parts)
        major = module_dynamic.get('major') or {}
        opus_summary = ((major.get('opus') or {}).get('summary') or {})
        opus_summary_text = ' '.join(
            str(node.get('text') or '')
            for node in opus_summary.get('rich_text_nodes') or []
            if isinstance(node, dict)
        )
        if not opus_summary_text.strip():
            summary_paragraphs = []
            for paragraph in opus_summary.get('paragraphs') or []:
                for node in ((paragraph.get('text') or {}).get('nodes') or []):
                    if not isinstance(node, dict):
                        continue
                    word = node.get('word') or {}
                    value = word.get('words') or node.get('text')
                    if value:
                        summary_paragraphs.append(str(value))
            opus_summary_text = ' '.join(summary_paragraphs)
        if not opus_summary_text.strip():
            opus_summary_text = str(opus_summary.get('text') or '')
        if opus_summary_text.strip():
            return opus_summary_text
        title = (modules.get('module_title') or {}).get('text') if isinstance(modules, dict) else ''
        return ' '.join(part for part in (title, desc.get('text') or '') if part)

    def _recover_opus_content_text(self, bro):
        selectors = (
            '.opus-module-content',
            '.bili-opus__content',
            '.bili-dyn-card',
            '.bili-dyn-content',
        )
        best = ''
        for selector in selectors:
            try:
                elements = bro.find_elements(By.CSS_SELECTOR, selector) or []
                for element in elements:
                    text = (
                        element.get_attribute('innerText') or element.text or ''
                    ).strip()
                    if len(text) > len(best):
                        best = text
            except Exception:
                continue
        return best

    def _restore_draw_text_from_page(self, bro, item, source_url=None):
        """Fill missing body text for image/draw cards from the opus page."""
        if not isinstance(item, dict):
            return False
        modules = item.get('modules') or {}
        if isinstance(modules, dict):
            module_dynamic = modules.get('module_dynamic') or {}
        elif isinstance(modules, list):
            module_dynamic = next(
                (module.get('module_dynamic') for module in modules
                 if isinstance(module, dict) and module.get('module_dynamic')),
                {},
            ) or {}
        else:
            module_dynamic = {}
        major = module_dynamic.get('major') or {}
        if source_url:
            try:
                current_source = re.search(r'/(\d+)(?:\?|$)', str(bro.current_url))
                requested_source = re.search(r'/(\d+)(?:\?|$)', str(source_url))
                if (
                    not getattr(self, '_detail_page_opened', False)
                    and (
                        not current_source
                        or not requested_source
                        or current_source.group(1) != requested_source.group(1)
                    )
                ):
                    bro.get(source_url)
                    self.wait_page_ready(bro)
                    self._detail_page_opened = True
            except Exception:
                return False
        body_text = self._recover_opus_content_text(bro)
        if not body_text:
            # DYNAMIC_TYPE_DRAW / image cards often expose no desc in the
            # detail API and their page markup may not match any of the
            # opus selectors. Fall back to the full rendered dynamic text for
            # every major type, then retry once on a fresh page load.
            try:
                body_text = self.get_dynamic_text(bro)
            except Exception:
                body_text = ''
        if not body_text and source_url:
            try:
                bro.get(source_url)
                self.wait_page_ready(bro)
                self._detail_page_opened = True
                body_text = self.get_dynamic_text(bro)
            except Exception:
                body_text = ''
        body_text = str(body_text or '').strip()
        if not body_text:
            return False
        desc = module_dynamic.get('desc')
        if not isinstance(desc, dict):
            desc = {}
        desc['text'] = body_text
        module_dynamic['desc'] = desc
        if isinstance(modules, dict):
            modules['module_dynamic'] = module_dynamic
        return True

    @staticmethod
    def _derive_required_actions(
        action_scope,
        favorite_scope,
        follower_requirement=False,
        direct_comment_prompt=False,
    ):
        """Return explicit engagement actions even for an incomplete rule."""
        action_text = action_scope.replace('&', '').replace('＋', '').replace('+', '')
        four_lian = any(
            phrase in action_scope for phrase in (
                '4连', '四连', '卷管赞平4连', '转关赞评',
                '关转赞评', '转赞评',
            )
        )
        compact_actions = (
            four_lian
            or '关转赞评' in action_scope
            or '转赞评' in action_scope
            or '关转评' in action_scope
            or '转关评' in action_scope
            or '关&转&赞&评' in action_scope
            or '关+赞+转+评' in action_scope.replace('＋', '+')
            or '关+赞' in action_scope.replace('＋', '+')
            or '转+评' in action_scope.replace('＋', '+')
        )
        has_forward = (
            compact_actions
            or '转发' in action_scope
            or '转' in action_text
            or '转赞评' in action_text
            or '转评' in action_text
            or '关转评' in action_text
            or '关转评' in action_scope
            or '关+转' in action_scope
            or '关+转' in action_text
            or '关+赞' in action_text
            or '转+评' in action_text
            or '关+赞+转+评' in action_scope.replace('＋', '+')
            or '关+赞' in action_scope.replace('＋', '+')
            or '转+评' in action_scope.replace('＋', '+')
            or '5️⃣连' in action_scope
            or '五连' in action_scope
        )
        has_comment = direct_comment_prompt or compact_actions or any(
            word in action_scope for word in (
                '评论', '留言', 'plq', '评论区留', '评论区抽', '评论抽',
                '关转评', '转+评', '转评', '带话题',
            )
        )
        if not has_comment and '评论区' in action_scope:
            has_comment = any(
                word in action_scope for word in ('聊聊', '说说', '分享', '祝福')
            )
        has_follow = (
            four_lian
            or follower_requirement
            or '关注' in action_scope
            or '关' in action_text
            or '关转评' in action_scope
            or '关+转' in action_scope
        )
        has_like = (
            four_lian
            or '点赞' in action_scope
            or '赞' in action_text
            or '5️⃣连' in action_scope
            or '五连' in action_scope
        )
        # Only an explicit "三连/一键三连" means the Bilibili triple
        # action (like + coin + favorite).  A post that separately mentions
        # like, comment and forward must not gain a favorite requirement.
        has_three_lian = (
            '三连' in action_scope or '3️⃣连' in action_scope
        )
        has_five_lian = '五连' in action_scope or '5️⃣连' in action_scope
        star_in_action_context = bool(re.search(
            r'(?:参与方式|参与条件|参与步骤)[^\n]{0,60}⭐\ufe0f?',
            favorite_scope,
        ))
        has_favorite = (
            has_five_lian
            or star_in_action_context
            or bool(re.search(
                r'(?:点赞[、,+＆&和与及]*)?收藏[、,+＆&和与及]*(?:转发|评论|点赞|转|评)',
                favorite_scope,
            ))
            or bool(re.search(
                r'收藏[^\n]{0,12}(?:本条|本动态|此动态|动态|参与)',
                favorite_scope,
            ))
            or bool(re.search(
                r'(?:怎么报名|报名方式|参与方式|参与条件|参与步骤)[^\n]{0,80}收藏',
                favorite_scope,
            ))
            # "藏" is a common one-character shorthand for 收藏 in
            # compact engagement rules such as "关+赞+转+藏".
            or bool(re.search(
                r'(?:关|转|赞|评)\s*[+＋&、,和与及]\s*藏',
                favorite_scope,
            ))
            # Emoji shorthand can encode four actions as
            # "❤️+⭐️+💬+🐷"; the star is a real favorite action when it is
            # directly joined to another engagement emoji.
            or bool(re.search(
                r'(?:❤️|💬|🐷|👍|🧱|🍎)\s*[+＋&、,和与及]\s*⭐️?|'
                r'⭐️?\s*[+＋&、,和与及]\s*(?:❤️|💬|🐷|👍|🧱|🍎)',
                favorite_scope,
            ))
        )
        if has_three_lian:
            # Bilibili's 一键三连 means like + coin + favorite, not
            # like/comment/forward.  Coin is a scarce user asset and is not
            # spent automatically, but the like and favorite actions are
            # still required by the creator's rule.
            has_like = True
            has_favorite = True
        if has_five_lian:
            has_follow = True
            has_like = True
            has_comment = True
            has_favorite = True
            has_forward = True
        # Generic “预约” also appears in game pre-registration copy
        # (“开放预约”, “Steam预约上岗”).  Only a live-reservation prompt is
        # an executable reserve action.
        has_reserve = bool(re.search(
            r'(?:直播预约|预约有奖|点击预约|预约按钮|预约直播|预约活动|预约抽奖|预约参与|一键预约)',
            action_scope,
        ))
        has_coin = '投币' in action_scope
        if has_reserve:
            action = 'reserve'
        elif has_forward:
            action = 'forward'
        elif has_comment:
            action = 'comment'
        elif has_follow:
            action = 'follow'
        else:
            action = 'forward'
        required_actions = []
        if has_follow:
            required_actions.append('follow')
        if has_comment:
            required_actions.append('comment')
        if has_like:
            required_actions.append('like')
        if has_favorite:
            required_actions.append('favorite')
        if has_forward:
            required_actions.append('forward')
        if has_reserve:
            required_actions.append('reserve')
        if has_coin:
            required_actions.append('coin')
        return {
            'action': action,
            'required_actions': required_actions,
            'has_follow': has_follow,
            'has_comment': has_comment,
            'has_like': has_like,
            'has_favorite': has_favorite,
            'has_forward': has_forward,
            'has_reserve': has_reserve,
            'has_coin': has_coin,
        }

    @classmethod
    def classify_lottery_item(cls, item):
        """Classify an item by explicit giveaway evidence, not keywords alone."""
        text = cls._dynamic_item_text(item)
        normalized = re.sub(r'\s+', '', text)
        result = {
            'confirmed': False,
            'kind': 'not_lottery',
            'action': None,
            'reason': '',
            'text': text,
            'has_prize': False,
            'has_action': False,
            'action_certainty': 'explicit',
        }
        if not normalized:
            return result

        # Some posts require actions on a different object, for example
        # posting a screenshot in a video's comment section while explicitly
        # forbidding a dynamic forward. The bot cannot safely complete that
        # workflow by acting on this dynamic.
        if cls.is_manual_requirement(normalized):
            result.update(
                kind='manual_requirement',
                reason='requires_video_comment',
            )
            return result

        # A live giveaway often says "开奖/名单/截止"; those are schedule
        # words unless the post actually reports that a draw is finished.
        # "获奖名单" alone can be a future promise ("将在评论区公布
        # 获奖名单"); only treat it as a finished result when paired with
        # result context below.
        result_words = (
            '恭喜获奖', '获奖公告',
            '已开奖', '中奖公布', '获奖名单如下', '中奖名单如下',
        )
        past_result_words = (
            '已抽奖', '已抽取', '已送出', '已经送出', '已赠送', '已发放',
            '获奖名单如下', '中奖名单如下', '名单已公布', '结果已公布',
        )
        report_context_words = (
            '恭喜以下', '恭喜这', '恭喜中奖', '名单如下', '结果如下',
            '开奖结果', '抽奖结果', '中奖结果', '获奖结果',
        )
        has_prize = any(
            word in normalized for word in (
                '奖品', '礼盒', '礼包', '周边', '礼品', '红包', '现金', '元', '卡', '券',
                '耳机', '键盘', '鼠标', '手机', '平板', '相机', '机械轴', '手办',
                '模型', '盲盒', '零食', '年卡', '月卡', '兑换券', '兑换卡',
                '资格', '门票', '同款', '套装', '礼盒', '抱枕', '挂件', '立牌',
                '帆布袋', '袋子', '水壶', '吨吨桶', '徽章', '钥匙扣', '毛巾',
                '手柄', '游戏机', '主机', '外设', '耳机', '键盘', '鼠标',
                '本书', '一本', '书籍', '图书', '读物', '画册', '小说',
                '袖珍书', '新书', '单行本', '绘本', '丛书', '漫画书',
                'pocket', '支架', '电源', '充电', '显示器', '屏幕', '音箱', '音响',
                '万年历', '面霜', '乳霜', 'C霜', '个性装扮', '装扮', '斗篷',
                '好礼', '大奖', '枕', '乌龙', '掌机', '暖手宝', '机械臂', '地毯',
            )
        ) or bool(re.search(r'(?:送|赠|揪|抽|赢取|获得)[^\n]{0,40}[\*＊xX×]\s*\d+', normalized))
        # A product name in brackets after an explicit draw/gift verb is
        # sufficient prize evidence even when it is a brand-new noun.
        if not has_prize:
            has_prize = bool(re.search(
                r'(?:抽|送|赠|揪|赢取|领取)[^。！!；;\n]{0,30}(?:【[^】]{1,30}】|台|个|件|份|套|箱|瓶|本|张|位)[^。！!；;\n]{0,10}(?:送给|赠|给|抽|$|[。！!；;])',
                normalized,
                re.I,
            ))
        if not has_prize and '随机选出' in normalized:
            # Prize lists sometimes use "（1名）" quotas and say the winners
            # are randomly selected, without a 抽/送 verb next to each item.
            has_prize = bool(re.search(r'[（(]\d+名[）)]', normalized))
        if not has_prize and '互动抽奖' in normalized:
            # Topic-tagged image giveaways often state the prize as
            # "某物一盒/一份" without a nearby 抽/送 verb.
            has_prize = bool(re.search(
                r'(?:\d+|[一二两三四五六七八九十])\s*'
                r'(?:盒|个|件|份|套|箱|瓶|本|张|位|台|支|只|双|枚|把|款)',
                normalized,
            ))
        if not has_prize:
            # Food/drink treat giveaways ("请/抽…吃面、喝奶茶") are real
            # prizes even when no physical product noun appears.
            has_prize = bool(re.search(
                r'(?:请|抽|揪|送|赠)[^。！!；;\n]{0,30}'
                r'(?:吃|喝)[^。！!；;\n]{0,20}'
                r'(?:面|饭|餐|奶茶|咖啡|茶|饮料)',
                normalized,
            ))
        # Book titles are commonly written with 《》 after the draw verb and
        # often follow a sentence break, which the generic unit rule cannot
        # bridge. Keep the giveaway verb in the same expression so a book
        # recommendation alone is not classified as a prize.
        if not has_prize:
            has_prize = bool(re.search(
                r'(?:'
                r'(?:揪|送出?|赠(?:送|予)?|赢取|领取|抽(?!空|到|了))[^\n]{0,45}《[^》]{1,50}》'
                r'|《[^》]{1,50}》[^\n]{0,80}(?:揪|送出?|赠(?:送|予)?|赢取|领取|抽(?!空|到|了))'
                r')',
                normalized,
            ))
        # A collection post often says "给up添加特别关注"; that inline
        # mention is not a call to perform a social action for this post.
        action_scope = re.sub(
            r'(?:给[^\n。！!；;]{0,20})?特别关注', '', normalized
        )
        # "#转发抽奖#" / "#互动抽奖#" are topic tags, not instructions to
        # perform an action. However compact rules such as "#关+转+评#" are
        # real action instructions and must be preserved before stripping
        # hashtags.
        compact_action_tags = []
        for tag in re.findall(r'#([^#\n]{1,40})#', action_scope):
            compact_tag = re.sub(r'\s+', '', tag)
            if (
                re.search(r'(?:关|转|评|赞|藏)[+＋&、,和与及]', compact_tag)
                or compact_tag in ('关转评', '转赞评', '关转赞评', '关赞转评')
            ):
                compact_action_tags.append(compact_tag)
        action_scope = re.sub(r'#[^#\n]{1,40}#', '', action_scope)
        if compact_action_tags:
            action_scope += ' ' + ' '.join(compact_action_tags)
        # Homophone shorthand used to avoid engagement-word filtering:
        # 卷+瓶 (juǎn+píng) means 转+评 (forward+comment).
        action_scope = re.sub(
            r'卷\s*[+＋]\s*[瓶评]', '转+评', action_scope
        )
        # Some official draws require only that the entrant is already a
        # follower ("只要是我的粉丝都可以参与"). That is an explicit follow
        # requirement even when the post never says the verb "关注".
        follower_requirement = bool(re.search(
            r'(?:只要|成为|是)[^。！!；;\n]{0,12}(?:我的|本喵的|up主?的)?粉丝'
            r'[^。！!；;\n]{0,12}(?:参与|参加|抽奖)'
            r'|粉丝[^。！!；;\n]{0,8}(?:才|即可|均可|都可以|都能)'
            r'[^。！!；;\n]{0,8}(?:参与|参加|抽奖)',
            action_scope,
            re.I,
        ))
        # Normalize spaced shorthand such as "关 + 赞 + 转 + 评".
        action_scope = re.sub(r'\s*[+＋]\s*', '+', action_scope)
        # Keep a copy before emoji expansion. A standalone ⭐ in product copy
        # is decorative unless it appears in an explicit participation block.
        favorite_scope = action_scope
        # Bilibili creators frequently use emoji shorthand for the four
        # engagement actions: 🐷 follow, ❤️ like, ⭐️ favorite/collect, 💬 comment.
        action_scope = (
            action_scope.replace('🐷', '关注')
            .replace('❤️', '点赞')
            .replace('⭐️', '收藏')
            .replace('⭐', '收藏')
            .replace('💬', '评论')
            # Homophone/decorative shorthand used by real giveaways:
            # 🧱=转, 🍎=评, 👍=赞.
            .replace('🧱', '转')
            .replace('🍎', '评')
            .replace('👍', '赞')
        )
        # "扣 1 / 扣 2" is a common instruction to leave that number in the
        # comments. Normalize it to an explicit comment action.
        action_scope = re.sub(
            r'扣\s*[0-9一二三四五六七八九十]', '评论', action_scope
        )
        # A direct question to readers is a comment prompt when the same post
        # contains a giveaway. Do not infer from comments alone, and keep
        # generic discussion such as "聊聊本期播客" out of this rule.
        direct_comment_prompt = bool(
            re.search(
                r'(?:说说|回答|分享|聊聊|说出)[^。！!？?]{1,60}(?:点|哪个|什么|看法|感受|答案|名字|型号|是哪)',
                action_scope,
            )
            or re.search(
                r'(?:说说|回答|分享|聊聊)[^。！!？?]{0,30}(?:你|大家)'
                r'[^。！!？?]{0,40}(?:喜欢|最|哪个|什么|看法|感受|答案)',
                action_scope,
            )
            or re.search(
                r'(?:你|大家)[^。！!？?]{1,60}[？?]',
                action_scope,
            )
        )
        has_action = follower_requirement or direct_comment_prompt or any(
            word in action_scope for word in (
                '关注', '转发', '评论', '留言', '点赞', '预约', '投币', '五连', '5️⃣连',
                '三连', '3️⃣连', '4连', '四连', '卷管赞平', 'plq', '关转', '关+转', '关&转', '转评',
                '转赞评', '关评', '顶评', '本条动态', '本动态',
                '关', '转', '带话题',
            )
        )
        result['has_prize'] = bool(has_prize)
        result['has_action'] = bool(has_action)
        action_details = cls._derive_required_actions(
            action_scope,
            favorite_scope,
            follower_requirement=follower_requirement,
            direct_comment_prompt=direct_comment_prompt,
        )
        result.update(action_details)
        # Explicit negative instructions override keyword-derived actions.
        # Do not forward when the post says the action belongs elsewhere or
        # must not be performed on this dynamic.
        if any(marker in normalized for marker in (
            '不要转发动态', '不要转发', '不需转发', '无需转发',
            '不用转发', '不需要转发', '不要发在动态', '不要在动态',
            '禁止转发', '勿转发', '别转发',
        )):
            result['required_actions'] = [
                action for action in result.get('required_actions', [])
                if action != 'forward'
            ]
            result['has_forward'] = False
            if result.get('action') == 'forward':
                result['action'] = next(
                    (
                        action for action in (
                            'reserve', 'comment', 'follow', 'like',
                            'favorite', 'coin',
                        )
                        if action in result['required_actions']
                    ),
                    None,
                )
            if not result['required_actions']:
                result['has_action'] = False
        # Creators often mention completed earlier rounds in the same post as
        # a live giveaway ("往期皆已开奖"). Those clauses describe history,
        # not the status of the current draw.
        result_scope = re.sub(
            r'(?:往期|往届|历期|历届|上期|前几期|此前|之前的)'
            r'[^。！!；;\n]{0,20}(?:已开奖|均已开奖|已抽奖|已送出|已发放|已寄出|已公布|名单已公布)',
            '',
            normalized,
        )
        # Conditional return/forfeit clauses describe a future edge case, not
        # a completed result for the current giveaway.
        result_scope = re.sub(
            r'(?:如|若|如果|一旦)[^。！!；;\n]{0,40}'
            r'(?:已开奖|已抽奖|已送出|已发放|已寄出|已公布|名单已公布)',
            '',
            result_scope,
        )
        is_result_notice = (
            any(word in result_scope for word in result_words + past_result_words)
            or (
                any(word in result_scope for word in report_context_words)
                and not has_action
            )
            or (
                '开奖' in result_scope
                and any(word in result_scope for word in ('名单', '结果'))
                and not has_action
                and any(word in result_scope for word in ('已公布', '已开奖', '结果如下', '名单如下'))
            )
        )
        if is_result_notice:
            result.update(kind='result_or_notice', reason='result_announcement')
            return result

        # Real collection/index posts list many unrelated prizes and UIDs,
        # usually without a single pair of engagement actions. A real
        # giveaway that happens to say "关注我" must not be filtered here.
        collection_words = (
            '抽奖合集', '合集更新', '上期传送门', '本期完', '往期',
            '抽奖汇总', '福利汇总', '合集目录', '抽奖目录',
            '本专栏', '专栏点赞', '特别关注', '置顶抽奖',
        )
        collection_markers = (
            '抽奖UP的名字和uid', '抽奖UP的名字和UID', '抽奖up的名字和uid',
            '链接在评论区', '详情看主页', '抽奖合集',
        )
        collection_score = sum(1 for word in collection_words if word in normalized)
        collection_score += sum(1 for word in collection_markers if word in normalized)
        strong_collection_marker = any(
            marker in normalized for marker in (
                '抽奖UP的名字和uid', '抽奖UP的名字和UID',
                '抽奖up的名字和uid',
            )
        )
        if collection_score >= 2 and (
            not has_action
            or strong_collection_marker
            or (
                '置顶抽奖' in normalized
                and ('抽奖合集' in normalized or '本专栏' in normalized)
            )
        ):
            result.update(kind='context_or_ad', reason='collection_or_ad')
            return result

        # Product launch copy can contain “送”/“福利价” without inviting
        # anyone to enter a draw (for example a free gift with purchase).
        # Without an engagement action these are advertisements, not lottery
        # entries. Keeping them out here also prevents the official-notice
        # endpoint from returning its misleading -9999 “service error”.
        product_sale_words = (
            '首发', '福利价', '到手价', '售价', '价格', '券后', '优惠',
            '折扣', '下单', '购买', '入手', '抢购', '预售价', '定金',
            '尾款', '开售', '现货', '直达链接', '购买链接',
        )
        if not has_action and any(word in normalized for word in product_sale_words):
            result.update(kind='context_or_ad', reason='product_promotion')
            return result

        # “福利” alone is marketing copy; require a real giveaway verb or
        # an explicit compact engagement rule plus a draw/date/product cue.
        giveaway_words = ('抽', '揪', '抓', '抢', '送', '赠', '奖品', '有奖', '开奖', '带走', 'roll', '赢取', '领取', '随机选出')
        # "抽到了/抽到" is colloquial result language, not an invitation to
        # enter. Require a real draw verb form or an explicit giveaway cue.
        reduced_verbs = re.sub(r'抽(?:到了|到|了)', '', normalized)
        if not any(word in reduced_verbs for word in giveaway_words):
            return result
        compact_giveaway = any(
            word in normalized for word in ('关转赞评', '转赞评', '关转评', '关+赞+转+评')
        ) and bool(re.search(r'(?:\d{1,2}[./月-]\d{1,2}|\d{1,2}月\d{1,2}|\d+位|\d+个|\d+件)', normalized))
        if not any(word in normalized for word in giveaway_words) and not compact_giveaway:
            return result
        if any(
            word in normalized for word in (
                '奖品稍后公布', '奖品待公布', '奖品后续公布',
                '具体奖品另行通知', '奖品另行通知', '参与此次抽奖的人可以获得',
                '抽奖的人可以获得',
            )
        ):
            result.update(kind='suspected_giveaway', reason='missing_prize')
            return result
        # Give a precise review reason: missing prize first when neither
        # prize nor action exists; otherwise explicit date/prize with no
        # engagement action is a missing-action case.
        if not has_prize and not has_action:
            result.update(kind='suspected_giveaway', reason='missing_prize')
            return result
        # "抽取/赠送" describes the draw mechanics, not permission to invent
        # a social action. Without an explicit interaction verb, keep the post
        # reviewable instead of defaulting to forward-only execution.
        if not has_action:
            result.update(kind='suspected_giveaway', reason='missing_action')
            return result
        # Prize nouns vary widely; explicit engagement action + prize/date
        # evidence is enough to execute. Pure action without prize/date is
        # still ambiguous and must be reviewed.
        if not has_prize and not re.search(
            r'(?:开奖|抽取|截止|日期|\d{1,2}\s*[月./-]\s*\d{1,2}|\d{1,2}\s*[日号])',
            normalized,
        ):
            result.update(kind='suspected_giveaway', reason='missing_prize')
            return result

        result.update(
            confirmed=True,
            kind='plain_text_lottery',
            action=result.get('action'),
            required_actions=result.get('required_actions') or [],
            reason='verified_text_rules',
            has_prize=bool(has_prize),
            has_action=bool(result.get('required_actions')),
            action_certainty='implicit' if ('抽取' in normalized or '赠送' in normalized or '赢取' in normalized) and not any(word in action_scope for word in ('关注', '点赞', '评论', '留言', '转发', '五连', '三连')) else 'explicit',
        )
        return result

    @staticmethod
    def _extract_official_lottery_id(item):
        """Return a lottery id embedded in the dynamic detail payload."""
        if not isinstance(item, dict):
            return ''

        def walk(value, depth=0):
            if depth > 8:
                return ''
            if isinstance(value, dict):
                lottery_id = value.get('lottery_id')
                if lottery_id is not None and str(lottery_id).strip():
                    return str(lottery_id).strip()
                for child in value.values():
                    found = walk(child, depth + 1)
                    if found:
                        return found
            elif isinstance(value, list):
                for child in value:
                    found = walk(child, depth + 1)
                    if found:
                        return found
            return ''

        return walk(item)

    @staticmethod
    def _has_official_lottery_component(item):
        if not isinstance(item, dict):
            return False
        # Walk the actual JSON structure instead of stringifying it.  The old
        # serialized check could match unrelated text and gave false positives.
        def walk(value, depth=0):
            if depth > 8:
                return False
            if isinstance(value, dict):
                # The live detail payload often uses
                # module_dynamic.additional.lottery rather than a TYPE_*
                # sentinel.  Treat a lottery object with an id as official.
                additional = value.get('additional')
                if isinstance(additional, dict):
                    lottery = additional.get('lottery')
                    if isinstance(lottery, dict) and lottery.get('lottery_id'):
                        return True
                for key, child in value.items():
                    if isinstance(key, str) and key.lower() in (
                        'rich_text_node_type_lottery',
                        'additional_type_lottery',
                        'additional_type_reserve',
                    ):
                        return True
                    if isinstance(child, str):
                        lowered = child.lower()
                        if (
                            'rich_text_node_type_lottery' in lowered
                            or 'additional_type_lottery' in lowered
                            or 'additional_type_reserve' in lowered
                            or 'lottery/result?' in lowered
                        ):
                            return True
                    if walk(child, depth + 1):
                        return True
            elif isinstance(value, list):
                for child in value:
                    if walk(child, depth + 1):
                        return True
            return False
        if walk(item):
            return True
        try:
            if DynamicShareBase._extract_reserve_rid(item):
                return True
        except Exception:
            pass
        return False

    @classmethod
    def _extract_reserve_rid(cls, item):
        if not isinstance(item, dict):
            return None
        modules = item.get('modules') or {}
        if isinstance(modules, list):
            module_dynamic = {}
            for module in modules:
                if isinstance(module, dict) and module.get('module_dynamic'):
                    module_dynamic = module.get('module_dynamic') or {}
                    break
        else:
            module_dynamic = modules.get('module_dynamic') or {}
        additional = module_dynamic.get('additional') or {}
        reserve = additional.get('reserve') or {}
        rid = reserve.get('rid')
        if rid:
            return str(rid)
        # Do not fall back to a regex over the whole JSON blob: detail pages
        # commonly contain unrelated `rid` fields (cards/attachments), which
        # previously forced ordinary text giveaways into the official
        # notice endpoint and produced spurious -9999 responses.
        return None

    @classmethod
    def _reserve_component(cls, item):
        """Return the reserve component from a dynamic detail item."""
        if not isinstance(item, dict):
            return {}
        modules = item.get('modules') or {}
        if isinstance(modules, list):
            module_dynamic = {}
            for module in modules:
                if isinstance(module, dict) and module.get('module_dynamic'):
                    module_dynamic = module.get('module_dynamic') or {}
                    break
        else:
            module_dynamic = modules.get('module_dynamic') or {}
        reserve = (module_dynamic.get('additional') or {}).get('reserve') or {}
        return reserve if isinstance(reserve, dict) else {}

    @classmethod
    def _reserve_component_done(cls, item):
        reserve = cls._reserve_component(item)
        button = reserve.get('button') or {}
        check = button.get('check') or {}
        text = str(check.get('text') or '').strip()
        return any(marker in text for marker in ('已预约', '预约成功'))

    @staticmethod
    def _notice_endpoint(business_id, business_type):
        return (
            DynamicShareBase.LOTTERY_NOTICE_API_TEMPLATE
            % (business_type, business_id)
        )

    @staticmethod
    def _parse_plain_text_deadline(text, now=None):
        """Parse an explicit giveaway deadline from plain text as Shanghai time."""
        if not text:
            return None
        normalized = str(text).replace('：', ':').replace('．', '.')
        current = now or datetime.now(SHANGHAI_TZ)
        if current.tzinfo is None:
            current = current.replace(tzinfo=SHANGHAI_TZ)
        weekday_map = {
            '一': 0, '二': 1, '三': 2, '四': 3,
            '五': 4, '六': 5, '日': 6, '天': 6,
        }
        relative_weekday = re.search(
            r'(下|本|这)?\s*周\s*([一二三四五六日天])', normalized
        )
        if relative_weekday:
            prefix = relative_weekday.group(1) or ''
            target = weekday_map[relative_weekday.group(2)]
            base_date = current.date()
            week_start = base_date - timedelta(days=base_date.weekday())
            if prefix == '下':
                week_start += timedelta(days=7)
            target_date = week_start + timedelta(days=target)
            if target_date < base_date:
                target_date += timedelta(days=7)
            deadline = datetime.combine(
                target_date, datetime_time(23, 59), tzinfo=SHANGHAI_TZ
            )
            return str(deadline.replace(tzinfo=None))
        relative_month = re.search(
            r'(?:一|1|两|2|二|三|四|五|六|七|八|九|十|十一|十二)\s*个?\s*月后',
            normalized,
        )
        if relative_month:
            chunk = relative_month.group(0)
            number_match = re.search(r'\d+', chunk)
            if number_match:
                months = int(number_match.group(0))
            else:
                cn_map = {
                    '一': 1, '两': 2, '二': 2, '三': 3, '四': 4, '五': 5,
                    '六': 6, '七': 7, '八': 8, '九': 9, '十': 10,
                    '十一': 11, '十二': 12,
                }
                months = 1
                for cn in sorted(cn_map, key=len, reverse=True):
                    if cn in chunk:
                        months = cn_map[cn]
                        break
            month_index = current.month - 1 + months
            year = current.year + month_index // 12
            month = month_index % 12 + 1
            day = min(current.day, calendar.monthrange(year, month)[1])
            deadline = current.replace(
                year=year, month=month, day=day,
                hour=23, minute=59, second=0, microsecond=0,
            )
            return str(deadline.replace(tzinfo=None))

        month_only = re.search(
            r'(\d{1,2})\s*月\s*(?:影驰日|活动|抽奖|福利日|粉丝日)',
            normalized,
        )
        if month_only:
            month = int(month_only.group(1))
            year = current.year
            if month < current.month:
                year += 1
            last_day = calendar.monthrange(year, month)[1]
            deadline = datetime(
                year, month, last_day, 23, 59, tzinfo=SHANGHAI_TZ
            )
            return str(deadline.replace(tzinfo=None))

        # Activity ranges must use the END date, not the first date. Without
        # this, "10月2日-11月16日" was read as 10/2 and falsely expired.
        range_match = re.search(
            r'(?:活动时间|活动日期|活动期间|参与时间)\s*[:：]?\s*'
            r'(?:20\d{2}年)?\d{1,2}\s*月\s*\d{1,2}\s*[日号]?'
            r'\s*(?:-|~|～|至|到)\s*'
            r'((?:20\d{2})年)?\s*(?P<month>\d{1,2})\s*月\s*'
            r'(?P<day>\d{1,2})\s*[日号]?'
            r'(?P<tail>[^\n]{0,20})',
            normalized,
        )
        if range_match:
            year = (
                int(range_match.group(1)[:-1])
                if range_match.group(1) else current.year
            )
            month = int(range_match.group('month'))
            day = int(range_match.group('day'))
            tail = range_match.group('tail') or ''
            time_match = re.search(
                r'(上午|下午|晚上|凌晨|中午)?\s*(\d{1,2})[:点](\d{2})?',
                tail,
            )
            hour = 23
            minute = 59
            if time_match:
                hour = int(time_match.group(2))
                minute = int(time_match.group(3) or 0)
                period = time_match.group(1) or ''
                if ('下午' in period or '晚上' in period) and hour < 12:
                    hour += 12
            try:
                deadline = datetime(
                    year, month, day, hour, minute, tzinfo=SHANGHAI_TZ
                )
                if deadline < current - timedelta(days=30):
                    deadline = deadline.replace(year=year + 1)
                return str(deadline.replace(tzinfo=None))
            except (TypeError, ValueError, OverflowError):
                pass
        # Prefer a date near the opening / draw wording, and require a time or
        # an explicit "开奖" marker so unrelated dates are not used.
        # A date immediately after explicit draw/deadline wording is the
        # strongest signal; match it before scanning unrelated dates.
        keyword_date = re.search(
            r'(?:开奖|抽奖|截止)(?:时间|日期)?\s*[:：]?\s*'
            r'(?:(?P<year>20\d{2})年)?\s*'
            r'(?P<month>\d{1,2})\s*月\s*(?P<day>\d{1,2})\s*[日号]?'
            r'(?:\s*(?P<period>上午|下午|晚上|凌晨|中午)?\s*'
            r'(?P<hour>\d{1,2})[:点](?P<minute>\d{2})?)?',
            normalized,
        )
        if keyword_date:
            groups = keyword_date.groupdict()
            month = int(groups['month'])
            day = int(groups['day'])
            hour = int(groups['hour']) if groups.get('hour') else 23
            minute = int(groups['minute'] or 0) if groups.get('minute') else 59
            period = groups.get('period') or ''
            if ('下午' in period or '晚上' in period) and hour < 12:
                hour += 12
            elif '凌晨' in period and hour == 12:
                hour = 0
            year = int(groups['year']) if groups.get('year') else current.year
            try:
                deadline = datetime(year, month, day, hour, minute, tzinfo=SHANGHAI_TZ)
                if deadline < current - timedelta(days=30):
                    deadline = deadline.replace(year=year + 1)
                return str(deadline.replace(tzinfo=None))
            except (TypeError, ValueError, OverflowError):
                pass
        patterns = (
            r'(?:(?P<year>20\d{2})年)?\s*(?P<month>\d{1,2})\s*月\s*(?P<day>\d{1,2})\s*[日号]?\s*(?P<period>上午|下午|晚上|凌晨|中午)?\s*(?P<hour>\d{1,2})[:点](?P<minute>\d{2})?',
            r'(?P<month>\d{1,2})[./]\s*(?P<day>\d{1,2})\s*[日号]?\s*(?P<period>上午|下午|晚上|凌晨|中午)?\s*(?P<hour>\d{1,2})[:点](?P<minute>\d{2})?',
            r'(?:(?P<month>\d{1,2})\s*月\s*(?P<day>\d{1,2})\s*[日号]?)(?=[^\n]{0,60}(?:开奖|抽取|截止|揪[0-9一二三四五六七八九十]|抽[0-9一二三四五六七八九十]|[0-9]+个))',
            r'(?:(?P<month>\d{1,2})\s*[/.-]\s*(?P<day>\d{1,2})\s*[日号]?)(?=[^\n]{0,40}(?:开奖|抽取|截止|抱走|抽[0-9一二三四五六七八九十]|[0-9]+个))',
            r'(?:开奖|抽奖|截止)(?:时间|日期)?\s*[:：]?\s*(?P<month>\d{1,2})[./]\s*(?P<day>\d{1,2})\s*[日号]?',
        )
        for pattern in patterns:
            for match in re.finditer(pattern, normalized):
                try:
                    month = int(match.group('month'))
                    day = int(match.group('day'))
                    groups = match.groupdict()
                    hour = int(groups.get('hour')) if groups.get('hour') else 23
                    minute = int(groups.get('minute') or 0) if groups.get('minute') else 59
                    period = groups.get('period') or ''
                    if ('下午' in period or '晚上' in period) and hour < 12:
                        hour += 12
                    elif '凌晨' in period and hour == 12:
                        hour = 0
                    year = int(groups.get('year')) if groups.get('year') else current.year
                    deadline = datetime(year, month, day, hour, minute, tzinfo=SHANGHAI_TZ)
                    if deadline < current - timedelta(days=30):
                        deadline = deadline.replace(year=year + 1)
                    return str(deadline.replace(tzinfo=None))
                except (TypeError, ValueError, OverflowError):
                    continue
        return None

    @staticmethod
    def _publish_time_from_item(item):
        if not isinstance(item, dict):
            return None
        modules = item.get('modules') or {}
        module_author = {}
        if isinstance(modules, dict):
            module_author = modules.get('module_author') or {}
        elif isinstance(modules, list):
            for module in modules:
                if isinstance(module, dict) and module.get('module_author'):
                    module_author = module.get('module_author') or {}
                    break
        raw = module_author.get('pub_ts') or module_author.get('pub_time')
        try:
            ts = int(raw)
        except (TypeError, ValueError):
            return None
        if ts > 10_000_000_000:
            ts //= 1000
        try:
            return datetime.fromtimestamp(ts, SHANGHAI_TZ)
        except (OSError, OverflowError, ValueError):
            return None

    @staticmethod
    def _has_official_lottery_hint(text):
        normalized = str(text or '')
        return any(
            word in normalized for word in (
                '互动抽奖', '官方平台抽奖', '官方抽奖', '动态抽奖',
                '参与抽奖', '抽奖详情', '预约抽奖',
            )
        )

    def _plain_text_notice_result(self, bro, item, classification):
        self.lottery_source = 'plain_text'
        text_deadline = self._parse_plain_text_deadline(
            classification.get('text') or '',
            now=self._publish_time_from_item(item),
        )
        try:
            metadata = self.get_dynamic_time_metadata(bro)
        except Exception:
            metadata = {}
        official_end_ts = metadata.get('lottery_end_ts')
        plain_text_deadline = (
            self._notice_datetime(official_end_ts)
            if official_end_ts
            else text_deadline
        )
        return {
            'confirmed': True,
            'retryable': False,
            'reason': '',
            'source': 'plain_text',
            'lottery_rule': classification,
            'lottery_id': self._extract_official_lottery_id(item),
            'lottery_end_time': plain_text_deadline,
            'status': None,
        }

    def _page_text_with_comments(self, bro, wait_seconds=4):
        """Read the rendered page, loading comments when the post has a reserve card."""
        try:
            body = bro.find_element(By.TAG_NAME, 'body').text or ''
        except Exception:
            body = ''
        if not isinstance(body, str):
            return ''
        if self.is_manual_requirement(body):
            return body
        if not any(marker in body for marker in ('预约', '视频评论区', '评论区')):
            return body
        try:
            comments = bro.find_element(By.CSS_SELECTOR, 'bili-comments')
            bro.execute_script(
                "arguments[0].scrollIntoView({block: 'center'});", comments
            )
        except Exception:
            return body
        deadline = time.monotonic() + max(0, float(wait_seconds))
        while time.monotonic() < deadline:
            time.sleep(0.5)
            try:
                body = bro.find_element(By.TAG_NAME, 'body').text or ''
            except Exception:
                break
            if not isinstance(body, str):
                return ''
            if self.is_manual_requirement(body):
                return body
        return body

    def _request_lottery_notice_http(self, dynamic_id, business_id, business_type):
        """Query the official lottery notice endpoint over HTTP.

        Returns the same flattened payload shape as ``LOTTERY_NOTICE_SCRIPT``
        or ``None`` when the request cannot be made, in which case the caller
        falls back to Selenium.
        """
        endpoint = self._notice_endpoint(business_id, business_type)
        try:
            session = self._get_readonly_http_session()
            self._ensure_buvid_cookies(session)
            response = session.get(
                endpoint,
                headers={
                    'Referer': 'https://www.bilibili.com/opus/' + str(dynamic_id),
                    'Accept': 'application/json, text/plain, */*',
                },
                timeout=15,
            )
            if getattr(response, 'status_code', None) != 200:
                return None
            payload = response.json()
        except Exception:
            return None
        if not isinstance(payload, dict):
            return None
        result = {}
        data = payload.get('data')
        if isinstance(data, dict):
            result.update(data)
        result['code'] = payload.get('code')
        result['message'] = str(payload.get('message') or payload.get('msg') or '')
        return result

    def fetch_official_lottery_notice(self, bro, lucky_dynamic_url, retries=3):
        """返回结构化官方抽奖校验结果，不执行任何社交动作。"""
        match = re.search(r'/(\d+)(?:\?|$)', str(lucky_dynamic_url))
        if not match:
            return {
                'confirmed': False,
                'retryable': False,
                'reason': 'invalid_dynamic_url',
            }

        dynamic_id = match.group(1)
        self._detail_page_opened = False
        # 互动抽奖固定 business_type=1；预约抽奖需要先解析 reserve.rid，
        # 再用 business_type=10 查询。不能把这两种查询混成一个参数。
        item = self._fetch_dynamic_detail_item(bro, lucky_dynamic_url)
        try:
            current_url = str(getattr(bro, 'current_url', '') or '')
            if not getattr(self, '_detail_page_opened', False) and str(lucky_dynamic_url) not in current_url:
                bro.get(lucky_dynamic_url)
                self.wait_page_ready(bro)
                self._detail_page_opened = True
        except Exception:
            pass
        page_text = self._page_text_with_comments(bro)
        if self.is_manual_requirement(page_text):
            return {
                'confirmed': False,
                'retryable': False,
                'reason': 'requires_video_comment',
            }
        if item is None:
            reason = self.last_api_reason or 'detail_unavailable'
            if (
                reason == 'api_code:4101152'
                and '动态不可见' in str(self.last_api_message or '')
            ):
                return {
                    'confirmed': False,
                    'retryable': False,
                    'reason': 'dynamic_not_visible',
                    'api_message': self.last_api_message,
                }
            # Both detail endpoints occasionally return an empty item for a
            # perfectly readable opus page.  Recover only the content region
            # from the already-open page; never use the whole body because it
            # contains comments and recommendations that can poison the
            # classifier.
            recovered_text = ''
            try:
                recovered_text = self._recover_opus_content_text(bro)
            except Exception:
                recovered_text = ''
            recovered_text = str(recovered_text or '').strip()
            if recovered_text:
                item = {
                    'modules': {
                        'module_dynamic': {
                            'desc': {'text': recovered_text},
                        },
                    },
                }
            else:
                return {
                    'confirmed': False,
                    'retryable': True,
                    'reason': reason,
                }
        # Picture/draw cards can expose an empty desc in the detail API while
        # the opus page still contains the actual giveaway text. Recover that
        # text before classification; otherwise we incorrectly fall through to
        # the official lottery endpoint (and later see -9999).
        if not self._dynamic_item_text(item).strip():
            self._restore_draw_text_from_page(bro, item, lucky_dynamic_url)
        classification = self.classify_lottery_item(item)
        classification_kind = classification.get('kind')
        has_official_component = self._has_official_lottery_component(item)
        # Collection/index posts and result announcements are not a single
        # participable lottery.  They are also the main source of spurious
        # api_code:-9999 responses: the official lottery notice endpoint only
        # understands one interactive lottery, not a catalog page.  Exclude
        # them as soon as the text classifier proves the type, before making
        # any official-notice request.
        if classification_kind in ('context_or_ad', 'result_or_notice') and not has_official_component:
            return {
                'confirmed': False,
                'retryable': False,
                'reason': classification.get('reason') or classification_kind,
                'lottery_rule': classification,
            }
        if (
            isinstance(item, dict)
            and not self._dynamic_item_text(item).strip()
            and not has_official_component
            and str(item.get('type') or '') in ('DYNAMIC_TYPE_DRAW', '0')
        ):
            # An image album with no recoverable caption/rules cannot prove a
            # participable lottery.  Do not send it to lottery_notice and let
            # it wedge the queue with a permanent -9999.
            return {
                'confirmed': False,
                'retryable': False,
                'reason': 'image_only_draw',
            }
        if classification_kind == 'manual_requirement':
            return {
                'confirmed': False,
                'retryable': False,
                'reason': classification.get('reason') or 'manual_requirement',
                'lottery_rule': classification,
            }
        required_actions = classification.get('required_actions') or []
        if classification.get('confirmed') and 'coin' in required_actions:
            # Coin is a scarce, user-owned asset. Do not spend it without an
            # explicit opt-in; exclude this row instead of retrying forever.
            return {
                'confirmed': False,
                'retryable': False,
                'reason': 'requires_coin',
                'lottery_rule': classification,
            }
        official_hint = self._has_official_lottery_hint(
            classification.get('text') or ''
        )
        if (
            isinstance(item, dict)
            and classification.get('confirmed')
            and not has_official_component
            and not official_hint
        ):
            # Explicit text rules are executable even when the dynamic also
            # exposes an official component. This avoids spurious -9999
            # failures from lottery_notice and still preserves the verified
            # action set for the executor.
            return self._plain_text_notice_result(bro, item, classification)
        if isinstance(item, dict) and not has_official_component:
            if classification.get('kind') == 'not_lottery' and classification.get('text'):
                # The detail body is available and contains no giveaway
                # vocabulary at all. Do not send every ordinary post to the
                # official notice endpoint; that is what generated most
                # spurious -9999 errors.
                return {
                    'confirmed': False,
                    'retryable': False,
                    'reason': 'not_lottery',
                }
            # 详情里没有官方组件时，不能仅凭关键词判断不是抽奖；
            # 仍保留一次接口查询，避免把普通互动抽奖或接口隐藏组件漏掉。
        reserve_rid = self._extract_reserve_rid(item)
        # 互动抽奖先查 business_type=1；预约抽奖必须使用 reserve.rid。
        # 不应在详情接口失败时用动态 ID 冒充预约业务 ID 重复查询。
        requests = [(1, dynamic_id)]
        if reserve_rid:
            requests.append((10, reserve_rid))

        last_reason = 'empty_response'
        last_api_message = ''
        last_http_status = None
        attempts = max(1, int(retries))
        for candidate_type, candidate_id in requests:
            endpoint = self._notice_endpoint(candidate_id, candidate_type)
            for attempt in range(attempts):
                result = None
                if type(bro).__module__.startswith('selenium'):
                    result = self._request_lottery_notice_http(
                        dynamic_id, candidate_id, candidate_type
                    )
                if result is None:
                    result = bro.execute_async_script(
                        self.LOTTERY_NOTICE_SCRIPT, endpoint
                    )
                if not isinstance(result, dict):
                    last_reason = 'invalid_response'
                elif result.get('invalid_json'):
                    last_reason = 'invalid_response'
                    last_http_status = result.get('http_status')
                elif result.get('timeout'):
                    last_reason = 'timeout'
                    break
                elif result.get('error'):
                    last_reason = 'request_error'
                    break
                else:
                    code = result.get('code')
                    last_api_message = str(result.get('message') or '')
                    if code == 0 and result.get('lottery_id'):
                        self.lottery_source = 'official_notice'
                        self.notice_lottery_time = self._coerce_datetime(
                            result.get('lottery_time')
                        )
                        explicit_actions = classification.get('required_actions') or []
                        required_actions = []
                        for action in ('follow', 'comment', 'like', 'favorite', 'forward', 'reserve', 'coin'):
                            if action in explicit_actions:
                                required_actions.append(action)
                        # The official H5 lottery page exposes whether the
                        # account already followed/reposted. Only trust these
                        # fields when the API actually returned them; legacy
                        # mocks and reserve responses may omit them.
                        if result.get('followed') is True and 'follow' in required_actions:
                            required_actions.remove('follow')
                        if result.get('reposted') is True and 'forward' in required_actions:
                            required_actions.remove('forward')
                        try:
                            need_post = int(result.get('need_post'))
                        except (TypeError, ValueError):
                            need_post = None
                        # ``followed``/``reposted`` describe the account's
                        # current state, not the activity's requirements.
                        # The official reserve notice often returns
                        # need_post=0 and reposted=false for a pure “预约有奖”
                        # activity; blindly appending forward/follow there
                        # created extra reposts and follows.  Only infer
                        # those actions when the notice says a post is
                        # actually required.
                        if need_post != 0:
                            if 'followed' in result and result.get('followed') is not True:
                                if 'follow' not in required_actions:
                                    required_actions.insert(0, 'follow')
                            if 'reposted' in result and result.get('reposted') is not True:
                                if 'forward' not in required_actions:
                                    required_actions.append('forward')
                        official_rule = dict(classification) if isinstance(classification, dict) else {}
                        reserve_component = self._reserve_component(item)
                        official_rule.update({
                            'required_actions': required_actions,
                            'official_business_type': candidate_type,
                            'official_business_id': str(candidate_id),
                            'official_reserve_id': str(reserve_component.get('rid') or ''),
                            'official_reserve_total': int(
                                reserve_component.get('reserve_total') or 0
                            ),
                            'official_followed': result.get('followed'),
                            'official_reposted': result.get('reposted'),
                            'official_participated': result.get('participated'),
                            'official_reserved': self._reserve_component_done(item),
                            'official_status': result.get('status'),
                            'need_post': result.get('need_post'),
                            'lottery_feed_limit': result.get('lottery_feed_limit'),
                            'prize': (
                                result.get('first_prize_cmt')
                                or result.get('second_prize_cmt')
                                or result.get('third_prize_cmt')
                                or ''
                            ),
                        })
                        return {
                            'confirmed': True,
                            'retryable': False,
                            'reason': '',
                            'lottery_id': str(result.get('lottery_id')),
                            'lottery_business_type': candidate_type,
                            'lottery_business_id': candidate_id,
                            'lottery_end_time': self._notice_datetime(
                                result.get('lottery_time')
                            ),
                            'status': result.get('status'),
                            'lottery_status': result.get('status'),
                            'followed': result.get('followed'),
                            'reposted': result.get('reposted'),
                            'participated': result.get('participated'),
                            # Keep the text-derived action rule even when the
                            # official component supplies the lottery id.
                            'source': (
                                'official+text'
                                if classification.get('confirmed')
                                else 'official_notice'
                            ),
                            'lottery_rule': official_rule,
                        }
                    if code == 0:
                        # code=0 但没有 lottery_id 不足以证明“不是抽奖”；
                        # 官方接口可能正常返回空 data，保留为未知并继续尝试其它业务类型。
                        last_reason = 'code0_without_lottery_id'
                        break
                    last_reason = 'api_code:%s' % code
                    if code == 4101152 and '动态不可见' in last_api_message:
                        return {
                            'confirmed': False,
                            'retryable': False,
                            'reason': 'dynamic_not_visible',
                            'api_message': last_api_message,
                        }
                    # -9999/429/412 等系统性错误重试会继续放大限流。
                    # 交给上层批级冷却，下一轮再验证该条。
                    if code in (-9999, -429, 429, -412, 412, -352, -509):
                        break
                if attempt < attempts - 1:
                    if last_reason in (
                        'api_code:-9999', 'api_code:-429', 'api_code:429',
                        'api_code:-412', 'api_code:412',
                        'api_code:-352', 'api_code:-509',
                    ):
                        break
                    time.sleep(0.4 * (attempt + 1))
            if last_reason == 'code0_without_lottery_id':
                continue
        if classification.get('confirmed'):
            # A confirmed text rule remains executable when the optional
            # official endpoint is temporarily unavailable. Do not downgrade
            # a valid follow/repost/comment rule to a retry-only tombstone.
            return self._plain_text_notice_result(bro, item, classification)
        if (
            classification_kind == 'suspected_giveaway'
            and classification.get('reason') == 'missing_action'
            and not has_official_component
            and not official_hint
            and last_reason == 'api_code:-9999'
        ):
            # There is no official lottery and no executable social action
            # in the text.  Retrying this forever only creates a permanent
            # -9999 tombstone; it is not a participable dynamic.
            return {
                'confirmed': False,
                'retryable': False,
                'reason': 'no_executable_action',
                'lottery_rule': classification,
                'api_message': last_api_message,
            }
        result = {
            'confirmed': False,
            'retryable': True,
            'reason': last_reason,
        }
        if last_api_message:
            result['api_message'] = last_api_message
        if last_reason == 'invalid_response' and last_http_status:
            result['http_status'] = last_http_status
        return result

    def verify_official_lottery(self, bro, lucky_dynamic_url):
        """只有查到官方互动抽奖 lottery_id 才允许执行关注/评论/转发。"""
        result = self.fetch_official_lottery_notice(bro, lucky_dynamic_url)
        if result.get('confirmed'):
            return True, ''
        return False, result.get('reason') or 'not_confirmed'

    @staticmethod
    def get_risk_control_evidence(text):
        normalized = re.sub(r"\s+", " ", str(text or "")).strip().lower()
        patterns = (
            ("错误号: 412", r"错误号\s*[:：]\s*412"),
            ("错误号 412", r"错误号\s+412"),
            ("安全风控策略", r"触发哔哩哔哩安全风控策略"),
            ("请求被拒绝", r"该次访问请求被拒绝"),
            ("security control policy", r"security control policy"),
            ("request was rejected", r"request was rejected"),
        )
        for label, pattern in patterns:
            if re.search(pattern, normalized):
                return label
        return None

    def wait_page_ready(self, bro, timeout=20):
        WebDriverWait(bro, timeout).until(EC.presence_of_element_located((By.CSS_SELECTOR, 'body')))
        WebDriverWait(bro, timeout).until(lambda driver: self.is_dynamic_page_ready(driver))

    def is_dynamic_page_ready(self, bro):
        if self.is_bili_error_page(bro):
            raise Exception("B站错误页：" + str(bro.current_url))
        return len(bro.find_elements(By.CSS_SELECTOR, self.PAGE_READY_CSS)) > 0

    def is_bili_error_page(self, bro):
        title = bro.title or ''
        if '出错啦' in title:
            return True
        try:
            body_text = bro.find_element(By.TAG_NAME, 'body').text or ''
        except Exception:
            return False
        return '返回上一页' in body_text and '换一张' in body_text

    def wait_css(self, bro, selector, timeout=10):
        return WebDriverWait(bro, timeout).until(EC.presence_of_element_located((By.CSS_SELECTOR, selector)))

    def wait_clickable_css(self, bro, selector, timeout=10):
        return WebDriverWait(bro, timeout).until(EC.element_to_be_clickable((By.CSS_SELECTOR, selector)))

    def click_by_js(self, bro, ele):
        bro.execute_script("arguments[0].scrollIntoView({block:'center'});", ele)
        bro.execute_script("arguments[0].click();", ele)

    def _restore_dynamic_page(self, bro, url):
        """Return to a dynamic page and wait until its SPA handlers are ready.

        Verification walks the account's space feed, then navigates back to the
        lottery post before clicking forward.  The driver uses
        page_load_strategy=none, so bro.get() can return while the previous
        document is still being replaced.  Clicking the toolbar in that window
        finds the button but the Vue click handler is not attached yet, which
        leaves the share dialog unopened and produced repeated
        ``SHARE_EDITOR_CSS`` timeouts.  Wait for both the dynamic shell and a
        settled document before returning.
        """
        try:
            bro.get(url)
        except Exception:
            return False
        target_id = self._dynamic_id_from_url(url)
        if target_id and type(bro).__module__.startswith('selenium'):
            try:
                WebDriverWait(bro, 20).until(
                    lambda driver: self._dynamic_id_from_url(
                        getattr(driver, 'current_url', '') or ''
                    ) == target_id
                )
            except Exception:
                mylogger.warning('返回抽奖动态页后地址未切换到目标动态：%s', url)
                return False
        try:
            self.wait_page_ready(bro, timeout=20)
        except Exception:
            # Let the caller retry; the page may still be usable after a
            # transient timeout and a second click now has a chance to bind.
            mylogger.warning('返回抽奖动态页后等待页面就绪超时：%s', url)
            return False
        if type(bro).__module__.startswith('selenium'):
            try:
                WebDriverWait(bro, 10).until(
                    lambda driver: driver.execute_script(
                        'return document.readyState'
                    ) in ('interactive', 'complete')
                )
                # Give the SPA one short tick to attach the toolbar handlers.
                time.sleep(0.8)
            except Exception:
                pass
        return True

    def click_first_by_text(self, bro, texts, timeout=3):
        xpath = "//*[self::button or self::div or self::span or self::a][" + " or ".join(
            ["contains(normalize-space(.), '%s')" % text for text in texts]
        ) + "]"
        ele = WebDriverWait(bro, timeout).until(EC.element_to_be_clickable((By.XPATH, xpath)))
        self.click_by_js(bro, ele)
        return ele

    def get_visible_elements(self, bro, selector):
        return [ele for ele in bro.find_elements(By.CSS_SELECTOR, selector) if ele.is_displayed()]

    def get_up_info(self, bro):
        self.upId = None
        self.upUrl = None
        self.upIds = []
        self.upUrls = []
        up_id = self.get_up_id_from_initial_state(bro)
        if up_id:
            self.add_up_id(up_id)
        else:
            up_id = self.get_up_id_from_dynamic_api(bro)
            if up_id:
                self.add_up_id(up_id)
        for link in self.get_visible_elements(bro, self.UP_AT_CSS):
            up_id = (link.get_attribute('data-oid') or '').strip()
            if up_id.isdigit():
                self.add_up_id(up_id)
        if self.upIds:
            self.upId = self.upIds[0]
            self.upUrl = self.upUrls[0]
            return

        # t.bilibili.com pages sometimes render without author metadata. The
        # canonical opus URL uses the same dynamic id and exposes module_author.
        dynamic_id = self.get_dynamic_id_from_url(bro.current_url)
        if dynamic_id:
            try:
                bro.get('https://www.bilibili.com/opus/' + dynamic_id)
                up_id = self.get_up_id_from_initial_state(bro)
                if not up_id:
                    up_id = self.get_up_id_from_dynamic_api(bro)
                if up_id:
                    self.add_up_id(up_id)
                    self.upId = self.upIds[0]
                    self.upUrl = self.upUrls[0]
                    return
            except Exception:
                mylogger.warning('opus UID 兜底失败：%s', dynamic_id, exc_info=True)
        raise Exception("未能从动态标题解析UP主UID")

    def add_up_id(self, up_id):
        up_id = str(up_id)
        if up_id.isdigit() and up_id not in self.upIds:
            self.upIds.append(up_id)
            self.upUrls.append('https://space.bilibili.com/' + up_id)

    def get_up_id_from_initial_state(self, bro):
        try:
            up_id = bro.execute_script("""
const state = window.__INITIAL_STATE__ || {};
const basicUid = state.detail && state.detail.basic && state.detail.basic.uid;
if (basicUid) return String(basicUid);
const modules = state.detail && Array.isArray(state.detail.modules) ? state.detail.modules : [];
for (const module of modules) {
  const author = module.module_author || {};
  const mid = author.mid || author.uid;
  if (mid) return String(mid);
}
return null;
""")
            if up_id and str(up_id).isdigit():
                return str(up_id)
        except Exception:
            return None
        return None

    def get_up_id_from_dynamic_api(self, bro):
        dynamic_id = self.get_dynamic_id_from_url(bro.current_url)
        if not dynamic_id:
            return None
        try:
            up_id = bro.execute_async_script("""
const dynamicId = arguments[0];
const done = arguments[1];
let finished = false;
let timer = null;
const finish = (payload) => {
  if (finished) return;
  finished = true;
  clearTimeout(timer);
  done(payload);
};
timer = setTimeout(() => finish(null), 12000);
const controller = new AbortController();
const abortTimer = setTimeout(() => controller.abort(), 9000);
fetch('https://api.bilibili.com/x/polymer/web-dynamic/v1/detail?id=' + encodeURIComponent(dynamicId), {credentials: 'include', signal: controller.signal})
  .then(response => response.json())
  .then(data => {
    clearTimeout(abortTimer);
    const item = data.data && data.data.item;
    const modules = item && item.modules;
    let author = modules && modules.module_author;
    if (!author && Array.isArray(modules)) {
      const mod = modules.find((entry) => entry && entry.module_author);
      author = mod && mod.module_author;
    }
    const mid = author && (author.mid || author.uid);
    finish(mid ? String(mid) : null);
  })
  .catch(() => { clearTimeout(abortTimer); finish(null); });
""", dynamic_id)
            if up_id and str(up_id).isdigit():
                return str(up_id)
        except Exception:
            return None
        return None

    def get_dynamic_id_from_url(self, url):
        path = urlparse(url).path.strip('/')
        match = re.search(r'(\d+)$', path)
        if match:
            return match.group(1)
        return None

    def get_dynamic_author_name(self, bro):
        for ele in self.get_visible_elements(bro, self.UP_TITLE_CSS):
            text = self.get_element_text(ele).replace('\u200b', '').strip()
            if text:
                return text
        raise Exception("未能从动态标题获取UP主名称")

    def parse_up_id(self, href):
        if href is None:
            return None
        path = urlparse(href).path.strip('/')
        if path.isdigit():
            return path
        return None

    def is_done_text(self, ele, done_words):
        text = (ele.get_attribute('innerText') or ele.text or '').strip()
        cls = ele.get_attribute('class') or ''
        return any(word in text for word in done_words) or any(word in cls for word in done_words)

    def has_text(self, ele, words):
        text = (ele.get_attribute('innerText') or ele.text or '').strip()
        return any(word in text for word in words)

    @staticmethod
    def _is_expired_deadline(value, now=None):
        if value is None:
            return False
        if isinstance(value, datetime):
            deadline = value
        else:
            try:
                deadline = datetime.fromisoformat(str(value))
            except (TypeError, ValueError):
                return False
        if deadline.tzinfo is None:
            deadline = deadline.replace(tzinfo=SHANGHAI_TZ)
        current = now or datetime.now(SHANGHAI_TZ)
        if current.tzinfo is None:
            current = current.replace(tzinfo=SHANGHAI_TZ)
        return current.timestamp() >= deadline.timestamp()

    def is_expired_dynamic(self, bro):
        if self.lottery_time is None:
            return False
        self.expire_date = str(self.lottery_time)
        return self._is_expired_deadline(self.lottery_time)

    def resolve_lottery_time(self, bro):
        metadata = self.get_dynamic_time_metadata(bro)
        publish_ts = metadata.get('publish_ts')
        lottery_end_ts = metadata.get('lottery_end_ts')

        if publish_ts is not None:
            self.publish_time = datetime.fromtimestamp(publish_ts)

        candidates = []
        if lottery_end_ts is not None:
            candidate = datetime.fromtimestamp(lottery_end_ts)
            if self.publish_time is None or candidate > self.publish_time:
                candidates.append(candidate)
            elif candidate <= self.publish_time:
                mylogger.warning(
                    "开奖接口时间不晚于动态发布时间，忽略接口时间：开奖=%s，发布=%s",
                    candidate, self.publish_time
                )

        text_date = self.parse_expire_date(
            self.get_dynamic_text(bro),
            self.publish_time
        )
        if text_date is not None:
            candidates.append(text_date)

        if candidates:
            self.lottery_time = max(candidates)
            self.lottery_source = 'explicit'
            return

        if self.publish_time is not None:
            self.lottery_time = self.publish_time + timedelta(days=120)
            self.lottery_source = 'fallback_120d'
            mylogger.info("未找到明确开奖时间，使用动态发布时间+120天：%s" % self.lottery_time)
        else:
            mylogger.warning("未获取到动态发布时间，无法计算120天保底时间")

    def get_dynamic_time_metadata(self, bro):
        dynamic_id = self.get_dynamic_id_from_url(bro.current_url)
        if not dynamic_id:
            return {}
        try:
            result = bro.execute_async_script("""
const dynamicId = arguments[0];
const done = arguments[1];
const timeKeys = [
  'lottery_time', 'lottery_end_time', 'end_time', 'end_ts',
  'draw_time', 'award_time', 'deadline'
];

function toTimestamp(value) {
  if (typeof value === 'number' && Number.isFinite(value)) {
    return value > 100000000000 ? Math.floor(value / 1000) : Math.floor(value);
  }
  if (typeof value !== 'string' || value.trim() === '') return null;
  const numberValue = Number(value);
  if (Number.isFinite(numberValue)) {
    return numberValue > 100000000000 ? Math.floor(numberValue / 1000) : Math.floor(numberValue);
  }
  const parsed = Date.parse(value);
  return Number.isFinite(parsed) ? Math.floor(parsed / 1000) : null;
}

function findLotteryTimestamp(value, visited) {
  if (!value || typeof value !== 'object' || visited.has(value)) return null;
  visited.add(value);
  for (const key of timeKeys) {
    if (value[key] != null) {
      const timestamp = toTimestamp(value[key]);
      if (timestamp != null) return timestamp;
    }
  }
  for (const key of Object.keys(value)) {
    const timestamp = findLotteryTimestamp(value[key], visited);
    if (timestamp != null) return timestamp;
  }
  return null;
}

Promise.all([
  fetch('https://api.bilibili.com/x/polymer/web-dynamic/v1/detail?id='
    + encodeURIComponent(dynamicId), {credentials: 'include'})
    .then(response => response.json())
    .catch(() => ({})),
  fetch('https://api.vc.bilibili.com/lottery_svr/v1/lottery_svr/lottery_notice'
    + '?business_type=4&business_id=' + encodeURIComponent(dynamicId),
    {credentials: 'include'})
    .then(response => response.json())
    .catch(() => ({}))
]).then(results => {
  const detail = results[0] || {};
  const lottery = results[1] || {};
  const item = detail.data && (detail.data.item || detail.data);
  const author = item && item.modules && item.modules.module_author;
  const publishTs = author && Number(author.pub_ts);
  const lotteryData = lottery.data || {};
  const lotteryEndTs = findLotteryTimestamp(lotteryData, new Set());
  done({
    publish_ts: Number.isFinite(publishTs) && publishTs > 0 ? publishTs : null,
    lottery_end_ts: lotteryEndTs
  });
}).catch(() => done({}));
""", dynamic_id)
            return result if isinstance(result, dict) else {}
        except Exception as e:
            mylogger.warning("获取动态发布时间/开奖时间失败：%s" % e)
            return {}

    def get_dynamic_text(self, bro):
        texts = []
        for ele in self.get_visible_elements(bro, self.DYNAMIC_TEXT_CSS):
            text = (ele.get_attribute('innerText') or ele.text or '').strip()
            if text:
                texts.append(text)
        if len(texts) == 0:
            body = bro.find_element(By.TAG_NAME, 'body')
            texts.append((body.get_attribute('innerText') or body.text or '').strip())
        return "\n".join(texts)

    def parse_expire_date(self, text, publish_time=None):
        primary_keyword_pattern = (
            r'(开奖|开獎|抽奖结果|抽獎結果|中奖名单|中獎名單|公布名单|公布名單|'
            r'公布结果|公布結果|抽送|抽奖|抽獎)'
        )
        secondary_keyword_pattern = (
            r'(截止|截至|报名截止|報名截止|参与截止|參與截止|'
            r'结束时间|結束時間|结束|結束)'
        )
        giveaway_keyword_pattern = r'(揪|抽取|抽奖|抽中|抽到|幸运粉丝|幸运观众)'
        keyword_candidates = []
        secondary_candidates = []
        all_dates = []
        current_year = publish_time.year if publish_time is not None else date.today().year
        base_date = (
            publish_time.date()
            if isinstance(publish_time, datetime)
            else (publish_time if isinstance(publish_time, date) else date.today())
        )
        weekday_map = {
            '一': 0, '二': 1, '三': 2, '四': 3,
            '五': 4, '六': 5, '日': 6, '天': 6,
        }
        relative_weekday = re.search(
            r'(下|本|这)?\s*周\s*([一二三四五六日天])', text
        )
        if relative_weekday:
            prefix = relative_weekday.group(1) or ''
            target = weekday_map[relative_weekday.group(2)]
            # Monday=0. "本周" means the current calendar week's target;
            # "下周" means the next calendar week's target.
            week_start = base_date - timedelta(days=base_date.weekday())
            if prefix == '下':
                week_start += timedelta(days=7)
            target_date = week_start + timedelta(days=target)
            if target_date < base_date:
                target_date += timedelta(days=7)
            hour = 23
            minute = 59
            time_match = re.search(
                r'(上午|下午|晚上|凌晨|中午)?\s*(\d{1,2})\s*[:点]\s*(\d{2})?',
                text[
                    relative_weekday.end():
                    relative_weekday.end() + 30
                ],
            )
            if time_match:
                hour = int(time_match.group(2))
                minute = int(time_match.group(3) or 0)
                period = time_match.group(1) or ''
                if ('下午' in period or '晚上' in period) and hour < 12:
                    hour += 12
            return datetime.combine(target_date, datetime_time(hour, minute))

        relative_duration = re.search(
            r'(?:一|1|两|2|三|3|四|4|五|5|六|6|七|7|八|8|九|9|十|10|十一|11|十二|12)\s*个?\s*月后',
            text,
        )
        if relative_duration:
            chunk = relative_duration.group(0)
            number_match = re.search(r'\d+', chunk)
            if number_match:
                months = int(number_match.group(0))
            else:
                cn_map = {
                    '一': 1, '两': 2, '二': 2, '三': 3, '四': 4, '五': 5,
                    '六': 6, '七': 7, '八': 8, '九': 9, '十': 10,
                    '十一': 11, '十二': 12,
                }
                months = 1
                for cn in sorted(cn_map, key=len, reverse=True):
                    if cn in chunk:
                        months = cn_map[cn]
                        break
            base = publish_time or datetime.now(SHANGHAI_TZ)
            if isinstance(base, date) and not isinstance(base, datetime):
                base = datetime.combine(base, datetime_time.min)
            month_index = base.month - 1 + months
            year = base.year + month_index // 12
            month = month_index % 12 + 1
            day = min(base.day, calendar.monthrange(year, month)[1])
            deadline = base.replace(
                year=year, month=month, day=day,
                hour=23, minute=59, second=0, microsecond=0,
            )
            return deadline

        relative_days = re.search(
            r'(?:一|1|两|2|三|3|四|4|五|5|六|6|七|7|八|8|九|9|十|10)\s*(?:天|日)后',
            text,
        )
        relative_weeks = re.search(
            r'(?:一|1|两|2|三|3|四|4|五|5|六|6|七|7|八|8|九|9|十|10)\s*(?:周|星期)后',
            text,
        )
        if relative_days or relative_weeks:
            match = relative_days or relative_weeks
            chunk = match.group(0)
            number_match = re.search(r'\d+', chunk)
            if number_match:
                amount = int(number_match.group(0))
            else:
                cn_map = {
                    '一': 1, '两': 2, '二': 2, '三': 3, '四': 4, '五': 5,
                    '六': 6, '七': 7, '八': 8, '九': 9, '十': 10,
                }
                amount = 1
                for cn in sorted(cn_map, key=len, reverse=True):
                    if cn in chunk:
                        amount = cn_map[cn]
                        break
            if relative_weeks:
                amount *= 7
            base = publish_time or datetime.now(SHANGHAI_TZ)
            if isinstance(base, date) and not isinstance(base, datetime):
                base = datetime.combine(base, datetime_time.min)
            deadline = base + timedelta(days=amount)
            return deadline.replace(
                hour=23, minute=59, second=0, microsecond=0
            )

        month_only = re.search(
            r'(\d{1,2})\s*月\s*(?:影驰日|活动|抽奖|福利日|粉丝日)',
            text,
        )
        if month_only:
            month = int(month_only.group(1))
            year = current_year
            if publish_time is not None and month < publish_time.month:
                year += 1
            last_day = calendar.monthrange(year, month)[1]
            return datetime(
                year, month, last_day, 23, 59, tzinfo=SHANGHAI_TZ
            )

        # Activity ranges such as "活动时间：10月2日-11月16日" state their
        # real participation deadline as the end date. The generic keyword
        # matcher intentionally ignores dates without 开奖/截止, so handle
        # this explicit range form before it.
        range_match = re.search(
            r'(?:活动时间|活动日期|活动期间|参与时间)\s*[:：]?\s*'
            r'(?:20\d{2}年)?\d{1,2}\s*月\s*\d{1,2}\s*[日号]?'
            r'\s*(?:-|~|～|至|到)\s*'
            r'((?:20\d{2})年)?\s*(\d{1,2})\s*月\s*(\d{1,2})\s*[日号]?',
            text,
        )
        if range_match:
            year = (
                int(range_match.group(1)[:-1])
                if range_match.group(1) else current_year
            )
            end = self.parse_date_time_nearby(
                text, range_match.start(2), range_match.end(),
                year, int(range_match.group(2)), int(range_match.group(3)),
            )
            if end is not None and (
                publish_time is None or end > publish_time
            ):
                return end
        date_pattern = r'((?:20\d{2})年)?\s*(\d{1,2})\s*月\s*(\d{1,2})\s*[日号]?'
        for match in re.finditer(date_pattern, text):
            year = int(match.group(1)[:-1]) if match.group(1) else current_year
            parsed = self.parse_date_time_nearby(
                text, match.start(), match.end(), year,
                int(match.group(2)), int(match.group(3))
            )
            if parsed is not None:
                all_dates.append(parsed)
        for match in re.finditer(r'(?<!\d)(\d{1,2})[./](\d{1,2})(?!\d)', text):
            parsed = self.parse_date_time_nearby(
                text, match.start(), match.end(), current_year,
                int(match.group(1)), int(match.group(2))
            )
            if parsed is not None:
                all_dates.append(parsed)
        for match in re.finditer(r'(\d{1,2})\s*月\s*(?:初|上旬?|中旬?|底|末)', text):
            month = int(match.group(1))
            year = current_year
            try:
                vague_date = date(year + (1 if month == 12 else 0), month % 12 + 1, 1)
                all_dates.append(datetime.combine(vague_date, datetime_time.min))
            except ValueError:
                pass
        chinese_months = {
            '一': 1, '二': 2, '三': 3, '四': 4, '五': 5, '六': 6,
            '七': 7, '八': 8, '九': 9, '十': 10, '十一': 11, '十二': 12,
        }
        for match in re.finditer(r'([一二三四五六七八九十]+)\s*月\s*(?:初|上旬?|中旬?|底|末)', text):
            month = chinese_months.get(match.group(1))
            if month is None:
                continue
            year = current_year + (1 if month == 12 else 0)
            vague_date = date(year, month % 12 + 1, 1)
            all_dates.append(datetime.combine(vague_date, datetime_time.min))

        all_dates = self.filter_lottery_candidates(all_dates, publish_time)
        keyword_matches = []
        keyword_matches.extend(
            (match, True)
            for match in re.finditer(primary_keyword_pattern, text, re.IGNORECASE)
        )
        keyword_matches.extend(
            (match, False)
            for match in re.finditer(secondary_keyword_pattern, text, re.IGNORECASE)
        )
        for keyword, is_primary in keyword_matches:
            start = max(0, keyword.start() - 40)
            end = min(len(text), keyword.end() + 60)
            context = text[start:end]
            preceding_candidates = []
            following_candidates = []
            for match in re.finditer(date_pattern, context):
                year = int(match.group(1)[:-1]) if match.group(1) else current_year
                parsed = self.parse_date_time_nearby(
                    context, match.start(), match.end(), year,
                    int(match.group(2)), int(match.group(3))
                )
                if parsed is not None:
                    absolute_start = start + match.start()
                    target = preceding_candidates if absolute_start < keyword.start() else following_candidates
                    target.append((abs(absolute_start - keyword.start()), parsed))
            for match in re.finditer(r'(?<!\d)(\d{1,2})[./](\d{1,2})(?!\d)', context):
                parsed = self.parse_date_time_nearby(
                    context, match.start(), match.end(), current_year,
                    int(match.group(1)), int(match.group(2))
                )
                if parsed is not None:
                    absolute_start = start + match.start()
                    target = preceding_candidates if absolute_start < keyword.start() else following_candidates
                    target.append((abs(absolute_start - keyword.start()), parsed))
            for match in re.finditer(r'(\d{1,2})\s*月\s*(?:初|上旬?|中旬?|底|末)', context):
                month = int(match.group(1))
                year = current_year + (1 if month == 12 else 0)
                vague_date = date(year, month % 12 + 1, 1)
                absolute_start = start + match.start()
                target = preceding_candidates if absolute_start < keyword.start() else following_candidates
                target.append((
                    abs((start + match.start()) - keyword.start()),
                    datetime.combine(vague_date, datetime_time.min)
                ))
            for match in re.finditer(r'([一二三四五六七八九十]+)\s*月\s*(?:初|上旬?|中旬?|底|末)', context):
                month = chinese_months.get(match.group(1))
                if month is None:
                    continue
                year = current_year + (1 if month == 12 else 0)
                vague_date = date(year, month % 12 + 1, 1)
                absolute_start = start + match.start()
                target = preceding_candidates if absolute_start < keyword.start() else following_candidates
                target.append((
                    abs((start + match.start()) - keyword.start()),
                    datetime.combine(vague_date, datetime_time.min)
                ))
            context_candidates = preceding_candidates or following_candidates
            if context_candidates:
                target = min(context_candidates, key=lambda item: item[0])[1]
                (keyword_candidates if is_primary else secondary_candidates).append(target)
        keyword_candidates = self.filter_lottery_candidates(
            keyword_candidates, publish_time
        )
        if keyword_candidates:
            return max(keyword_candidates)
        if secondary_candidates:
            secondary_candidates = self.filter_lottery_candidates(
                secondary_candidates, publish_time
            )
            if secondary_candidates:
                return max(secondary_candidates)
        # Never use every date on the page as a deadline. The rendered page
        # contains the publication timestamp (often later in the day than
        # pub_ts), and treating it as a draw deadline made no-date giveaways
        # expire immediately. A date is only a deadline when it is adjacent
        # to explicit draw/deadline wording.
        return None

    @staticmethod
    def filter_lottery_candidates(candidates, publish_time):
        if publish_time is None:
            return candidates
        return [candidate for candidate in candidates if candidate > publish_time]

    @staticmethod
    def parse_date_time_nearby(text, start, end, year, month, day):
        try:
            base = date(year, month, day)
        except ValueError:
            return None
        nearby = text[end:min(len(text), end + 20)]
        time_match = re.search(
            r'(上午|下午|晚上|凌晨|中午)?\s*(\d{1,2})(?::(\d{2}))?\s*点半?',
            nearby
        )
        if not time_match:
            time_match = re.search(
                r'(上午|下午|晚上|凌晨|中午)?\s*(\d{1,2}):(\d{2})',
                nearby
            )
        if not time_match:
            return datetime.combine(base, datetime_time(23, 59, 59))
        period = time_match.group(1) or ''
        hour = int(time_match.group(2))
        minute = int(time_match.group(3) or 0)
        if '下午' in period or '晚上' in period:
            if hour < 12:
                hour += 12
        elif '凌晨' in period and hour == 12:
            hour = 0
        if '半' in time_match.group(0):
            minute = 30
        if hour > 23 or minute > 59:
            return None
        return datetime.combine(base, datetime_time(hour, minute, 0))

    def append_valid_date(self, dates, year, month, day):
        try:
            dates.append(date(year, month, day))
        except ValueError:
            return

    def ensure_publish_cookie(self, bro):
        names = [cookie.get('name') for cookie in bro.get_cookies()]
        if 'bili_jct' not in names:
            raise Exception("缺少 bili_jct Cookie，无法提交评论/转发，已停止执行防止假成功")

    def get_current_user_id(self, bro):
        for avatar in self.get_visible_elements(
                bro, 'a.header-entry-mini, .header-entry-avatar, .right-entry-avatar'):
            href = avatar.get_attribute('href')
            if not href:
                try:
                    href = avatar.find_element(By.XPATH, './ancestor-or-self::a[1]').get_attribute('href')
                except Exception:
                    href = None
            user_id = self.parse_up_id(href)
            if user_id:
                return user_id
        return None

    def get_current_user_name(self, bro):
        if self.current_user_name:
            return self.current_user_name
        try:
            result = bro.execute_async_script("""
const done = arguments[0];
fetch('https://api.bilibili.com/x/web-interface/nav', {credentials: 'include'})
  .then(response => response.json())
  .then(data => done(data.data || {}))
  .catch(() => done({}));
""")
            self.current_user_name = result.get('uname')
        except Exception:
            self.current_user_name = None
        return self.current_user_name

    COMMENT_API_MARKER = '/x/v2/reply/wbi/main'
    COMMENT_API_ENDPOINT = 'https://api.bilibili.com/x/v2/reply/wbi/main'
    COMMENT_API_PAGE_SIZE = 20
    COMMENT_API_MAX_PAGES = 20
    COMMENT_API_TIMEOUT = 20
    # The WBI keys currently embedded in Bilibili's comment bundle. They are
    # used only to sign the read-only comment-list request; the page session
    # still supplies the login cookies.
    WBI_IMG_KEY = '839c8b697b0d44dc80e9a604592bb432'
    WBI_SUB_KEY = '02cd020b04d64aacad6b3a08d06f8eb0'
    WBI_MIXIN_TABLE = (
        46, 47, 18, 2, 53, 8, 23, 32, 15, 50, 10, 31, 58, 3, 45, 35,
        27, 43, 5, 49, 33, 9, 42, 19, 29, 28, 14, 39, 12, 38, 41, 13,
        37, 48, 7, 16, 24, 55, 40, 61, 26, 17, 0, 1, 60, 51, 30, 4,
        22, 25, 54, 21, 56, 59, 6, 63, 57, 62, 11, 36, 20, 34, 44, 52,
    )

    COMMENT_API_SCRIPT = r"""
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
    """

    @staticmethod
    def normalize_comment_text(value):
        return re.sub(r'[\s\u200b]+', '', str(value or ''))

    def reset_comment_log(self, bro):
        try:
            bro.get_log('performance')
        except Exception:
            pass

    def get_comment_context(self, bro):
        """Return the current dynamic's comment subject context."""
        # The Bilibili comment custom element publishes its authoritative
        # subject as data-params="type,oid".  Prefer it over performance logs,
        # which can contain requests from a previous navigation.
        try:
            params = bro.execute_script("""
const root = document.querySelector('bili-comments');
return root ? root.getAttribute('data-params') : null;
""")
        except Exception:
            params = None
        if isinstance(params, str):
            parts = [part.strip() for part in params.split(',')]
            if len(parts) >= 2 and parts[0].isdigit() and parts[1].isdigit():
                return {'oid': parts[1], 'type': parts[0]}
        try:
            entries = bro.get_log('performance') or []
        except Exception:
            return None
        if not isinstance(entries, (list, tuple)):
            return None
        for entry in reversed(entries):
            try:
                message = json.loads(entry.get('message') or '{}').get('message', {})
                if message.get('method') != 'Network.requestWillBeSent':
                    continue
                request = message.get('params', {}).get('request', {})
                url = str(request.get('url') or '')
                if self.COMMENT_API_MARKER not in url:
                    continue
                query = parse_qs(urlparse(url).query)
                oid = str((query.get('oid') or [''])[0]).strip()
                comment_type = str((query.get('type') or [''])[0]).strip()
                if oid and comment_type:
                    return {'oid': oid, 'type': comment_type}
            except (AttributeError, TypeError, ValueError, json.JSONDecodeError):
                continue
        return None

    def wait_for_comment_context(self, bro, timeout=10):
        deadline = time.monotonic() + max(0, float(timeout))
        while time.monotonic() <= deadline:
            context = self.get_comment_context(bro)
            if context:
                return context
            time.sleep(0.5)
        return None

    @classmethod
    def _wbi_key(cls):
        raw = cls.WBI_IMG_KEY + cls.WBI_SUB_KEY
        return ''.join(raw[index] for index in cls.WBI_MIXIN_TABLE)[:32]

    @classmethod
    def _sign_wbi_params(cls, params):
        signed = {key: str(value) for key, value in params.items()}
        signed['wts'] = str(int(time.time()))
        query = urlencode(sorted(signed.items()))
        signed['w_rid'] = hashlib.md5((query + cls._wbi_key()).encode()).hexdigest()
        return signed

    def _get_readonly_http_session(self):
        if self._readonly_http_session is not None:
            return self._readonly_http_session
        session = requests.Session()
        session.headers.update({
            'User-Agent': (
                'Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 '
                '(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36'
            ),
            'Referer': 'https://www.bilibili.com/',
        })
        proxy = str(getattr(globals, 'verification_proxy_url', '') or '').strip()
        if proxy:
            session.proxies.update({'http': proxy, 'https': proxy})
        self._readonly_http_session = session
        return session

    def fetch_comment_page(self, bro, context, page=1, offset=None):
        if not isinstance(context, dict):
            return None
        oid = str(context.get('oid') or '').strip()
        comment_type = str(context.get('type') or '').strip()
        if not oid or not comment_type:
            return None
        if offset is None:
            offset = ''
        params = {
            'oid': oid,
            'type': comment_type,
            'mode': 2,
            'pagination_str': json.dumps(
                {'offset': str(offset)}, separators=(',', ':')
            ),
            'plat': 1,
            'seek_rpid': '',
            'web_location': 1315875,
        }
        signed = self._sign_wbi_params(params)
        endpoint = self.COMMENT_API_ENDPOINT + '?' + urlencode(sorted(signed.items()))
        if type(bro).__module__.startswith('selenium'):
            try:
                dynamic_id = self._dynamic_id_from_url(self.share_url or '')
                referer_id = dynamic_id or oid
                response = self._get_readonly_http_session().get(
                    endpoint,
                    timeout=self.COMMENT_API_TIMEOUT,
                    headers={
                        'Referer': 'https://www.bilibili.com/opus/' + str(referer_id)
                    },
                )
                result = response.json()
            except Exception:
                result = None
            if isinstance(result, dict) and result.get('code') == 0:
                data = result.get('data')
                return data if isinstance(data, dict) else None
            # Keep an explicit fallback to the page context. A proxy outage
            # must not be interpreted as "no comment".
        try:
            bro.set_script_timeout(self.COMMENT_API_TIMEOUT)
        except Exception:
            pass
        try:
            result = bro.execute_async_script(self.COMMENT_API_SCRIPT, endpoint)
        except Exception:
            return None
        if not isinstance(result, dict):
            return None
        if result.get('timeout') or result.get('error') or result.get('code') != 0:
            return None
        data = result.get('data')
        return data if isinstance(data, dict) else None

    @classmethod
    def extract_current_user_comments(cls, data, user_id):
        user_id = str(user_id or '').strip()
        if not user_id or not isinstance(data, dict):
            return []
        comments = []
        seen = set()
        pending = []
        for key in ('replies', 'hots', 'top_replies'):
            value = data.get(key)
            if isinstance(value, list):
                pending.extend(value)
        while pending:
            reply = pending.pop(0)
            if not isinstance(reply, dict):
                continue
            nested = reply.get('replies')
            if isinstance(nested, list):
                pending.extend(nested)
            member = reply.get('member') or {}
            reply_mid = str(reply.get('mid') or member.get('mid') or '').strip()
            if reply_mid != user_id:
                continue
            rpid = str(reply.get('rpid_str') or reply.get('rpid') or '').strip()
            if not rpid or rpid in seen:
                continue
            seen.add(rpid)
            comments.append({
                'rpid': rpid,
                'content': str((reply.get('content') or {}).get('message') or ''),
            })
        return comments

    def get_current_user_comments(
        self, bro, context=None, pages=None, require_complete=True
    ):
        """Return a current-user comment snapshot, or None if unknown."""
        user_id = str(self.user_id or '').strip()
        if not user_id:
            user_id = str(self.get_current_user_id(bro) or '').strip()
        if not user_id:
            return None
        context = context or self.wait_for_comment_context(bro)
        if not context:
            return None
        max_pages = max(1, int(pages or self.COMMENT_API_MAX_PAGES))
        collected = []
        seen = set()
        complete = False
        expected_total = None
        offset = ''
        for page in range(1, max_pages + 1):
            data = self.fetch_comment_page(
                bro, context, page=page, offset=offset if page > 1 else None
            )
            if data is None:
                return None
            replies = data.get('replies')
            for comment in self.extract_current_user_comments(data, user_id):
                if comment['rpid'] not in seen:
                    seen.add(comment['rpid'])
                    collected.append(comment)
            page_info = data.get('page') or {}
            if page_info:
                try:
                    total = int(page_info.get('count') or 0)
                    size = int(page_info.get('size') or self.COMMENT_API_PAGE_SIZE)
                except (TypeError, ValueError):
                    return None
                size = max(1, size)
                next_offset = ''
                complete = total <= 0 or page * size >= total
            else:
                cursor = data.get('cursor') or {}
                try:
                    total = int(cursor.get('all_count') or 0)
                except (TypeError, ValueError):
                    return None
                next_offset = str(
                    ((cursor.get('pagination_reply') or {}).get('next_offset') or '')
                )
                complete = bool(cursor.get('is_end')) or not next_offset
            if expected_total is None:
                expected_total = total
            elif total != expected_total:
                # A page count that changes or drops mid-pagination means the
                # snapshot is not trustworthy.
                return None
            if total <= 0:
                complete = True
                break
            if not isinstance(replies, list) or not replies:
                # A positive total with an empty page is an inconsistent
                # response, not proof that the user has no comment.
                return None
            if complete:
                break
            if not next_offset:
                return None
            offset = next_offset
        if collected:
            # Finding an exact rpid for this account is definitive even when
            # a very large thread has more pages than the bounded scan.
            return {'known': True, 'comments': collected}
        if not complete and require_complete:
            # We stopped at the page cap with comments still unread. Do not
            # report a false "known no comment" result.
            return None
        return {'known': True, 'comments': collected}

    def _visible_current_comment_matches(self, bro, comments, expected_content=None):
        """Check the rendered comment list for this account's comment.

        The comment API can return a "known" empty snapshot even while the
        page visibly renders the account's own comment (mode=2 pagination
        sometimes disagrees with the DOM). Treat the rendered list as the
        final fallback so a successful comment is not mistaken for a failed
        one and reposted.
        """
        try:
            raw_text = comments.text
        except Exception:
            raw_text = None
        if not isinstance(raw_text, str) or not raw_text.strip():
            try:
                raw_text = comments.get_attribute('innerText')
            except Exception:
                raw_text = None
        if not isinstance(raw_text, str) or not raw_text.strip():
            return False
        try:
            current_name = self.get_current_user_name(bro)
        except Exception:
            current_name = None
        if not current_name:
            return False
        lines = [line.strip() for line in raw_text.splitlines()]
        if not any(line == current_name for line in lines):
            return False
        if expected_content is None or not str(expected_content).strip():
            return True
        expected = self.normalize_comment_text(expected_content)
        return bool(expected and expected in self.normalize_comment_text(raw_text))

    def has_current_user_comment(self, bro, expected_content=None):
        """Return whether the definitive comment state satisfies the action."""
        comments = self.wait_css(bro, 'bili-comments', timeout=20)
        try:
            body_text = str(bro.find_element(By.TAG_NAME, 'body').text or '')
        except Exception:
            body_text = ''
        if (
            re.search(
                r'关注(?:UP主|主播)[^\n]{0,30}\d+天以上[^\n]{0,20}可发评论',
                body_text,
            )
            or '评论区已关闭' in body_text
            or '评论已关闭' in body_text
            or '评论功能已关闭' in body_text
        ):
            try:
                editor = self.find_comment_editor(bro)
            except Exception:
                editor = None
            if editor is None:
                raise Exception('评论权限不足：关注UP主未满7天，无法参与')
        state = None
        for attempt in range(3):
            try:
                bro.execute_script(
                    "arguments[0].scrollIntoView({block: 'center'});", comments
                )
            except Exception:
                try:
                    comments = bro.find_element(By.CSS_SELECTOR, 'bili-comments')
                    bro.execute_script(
                        "arguments[0].scrollIntoView({block: 'center'});",
                        comments,
                    )
                except Exception:
                    pass
            if not self.comment_context:
                self.comment_context = self.wait_for_comment_context(
                    bro, timeout=6
                )
            state = self.get_current_user_comments(
                bro,
                context=self.comment_context,
                pages=20,
                require_complete=False,
            )
            if state is not None:
                break
            if attempt < 2:
                # The comment component is lazy-loaded and the read-only
                # proxy occasionally races the page's own comment request.
                # Re-scroll and retry before declaring the state unknown.
                if type(bro).__module__.startswith('selenium'):
                    time.sleep(1.5)
        if state is None:
            # For very large comment threads the bounded API snapshot is
            # intentionally incomplete. If the rendered comment component is
            # loaded and the current username is not present, allow the
            # precheck to proceed; the post-submit rpid check is still
            # mandatory and prevents false success.
            if self._visible_current_comment_matches(
                bro, comments, expected_content
            ):
                return True
            try:
                current_name = self.get_current_user_name(bro)
            except Exception:
                current_name = None
            try:
                visible_text = comments.text if isinstance(comments.text, str) else ''
            except Exception:
                visible_text = ''
            if current_name and visible_text.strip():
                mylogger.warning(
                    '评论状态无法确认，且当前用户名未出现在可见评论中：%s',
                    self.share_url or '',
                )
            # If the rendered composer is available and the account name is
            # absent from the visible comment list, allow one comment attempt.
            # The post-submit DOM check still protects against a duplicate
            # when the comment was actually posted but the API lagged.
            try:
                editor_available = (
                    type(bro).__module__.startswith('selenium')
                    and self.find_comment_editor(bro) is not None
                )
            except Exception:
                editor_available = False
            if editor_available:
                self.comment_state_fallback_empty = True
                return False
            # A non-empty visible list is not a complete comment snapshot.
            # Treat absence as unknown, never as proof that no comment exists.
            return None
        own_comments = state.get('comments') or []
        if not own_comments:
            # The API may hide the current comment while the rendered DOM
            # already shows it. Check the DOM before declaring absence.
            if self._visible_current_comment_matches(
                bro, comments, expected_content
            ):
                return True
            self.comment_state_fallback_empty = True
            return False
        if expected_content is None:
            return True
        expected = self.normalize_comment_text(expected_content)
        return any(
            self.normalize_comment_text(comment.get('content')) == expected
            for comment in own_comments
        )

    def has_new_current_user_comment(
        self, bro, context, existing_rpids, expected_content
    ):
        state = self.get_current_user_comments(
            bro,
            context=context,
            pages=min(3, self.COMMENT_API_MAX_PAGES),
            require_complete=False,
        )
        if state is None:
            return False
        expected = self.normalize_comment_text(expected_content)
        existing_rpids = {str(rpid) for rpid in (existing_rpids or set())}
        for comment in state.get('comments') or []:
            rpid = str(comment.get('rpid') or '')
            if not rpid or rpid in existing_rpids:
                continue
            if self.normalize_comment_text(comment.get('content')) == expected:
                return True
        # The API and the visible comment list can disagree during the first
        # seconds after publishing. Use the rendered list as a fallback.
        try:
            comments = self.wait_css(bro, 'bili-comments', timeout=3)
        except Exception:
            comments = None
        if comments is not None and self._visible_current_comment_matches(
            bro, comments, expected_content
        ):
            return True
        return False

    @staticmethod
    def _forward_fingerprint_windows(original_text):
        fingerprints = original_text if isinstance(original_text, (tuple, list)) else [original_text]
        windows = set()
        for fingerprint in fingerprints:
            normalized = re.sub(
                r'[^0-9a-z\u4e00-\u9fff]+', '',
                str(fingerprint or '').lower(),
            )
            if len(normalized) < 15:
                continue
            windows.update(
                normalized[index:index + 15]
                for index in range(len(normalized) - 14)
            )
        return windows

    @staticmethod
    def _forward_text_matches(text, fingerprint_windows):
        normalized = re.sub(
            r'[^0-9a-z\u4e00-\u9fff]+', '',
            str(text or '').lower(),
        )
        return any(fragment in normalized for fragment in fingerprint_windows)

    def _fetch_forward_list_page(self, bro, reference_id, offset=''):
        endpoint = (
            self.FORWARD_LIST_API
            + '?id=' + quote(str(reference_id), safe='')
            + '&offset=' + quote(str(offset), safe='')
        )
        if type(bro).__module__.startswith('selenium'):
            try:
                response = self._get_readonly_http_session().get(
                    endpoint,
                    timeout=20,
                    headers={
                        'Referer': (
                            'https://www.bilibili.com/opus/' + str(reference_id)
                        )
                    },
                )
                return response.json()
            except Exception:
                return None
        return bro.execute_async_script(self.FORWARD_LIST_SCRIPT, endpoint)

    def _find_forward_in_forward_list(self, bro, reference_ids, pages=20):
        """Check the official forwarder list for the current account.

        This list is authoritative even when Bilibili flattens a repost of a
        repost to its root dynamic (so the own feed does not expose the
        intermediate dynamic id).
        """
        wanted = []
        for value in (reference_ids or []):
            value = str(value).strip()
            if value.isdigit() and value not in wanted:
                wanted.append(value)
        if not wanted:
            return False
        saw_valid_items = False
        for reference_id in wanted:
            offset = ''
            for _ in range(max(1, int(pages))):
                result = self._fetch_forward_list_page(
                    bro, reference_id, offset
                )
                if not isinstance(result, dict):
                    return None
                if result.get('timeout') or result.get('error') or result.get('invalid_json'):
                    return None
                if result.get('code') != 0:
                    return None
                data = result.get('data') or {}
                items = data.get('items')
                if not isinstance(items, list):
                    return None
                for item in items:
                    if not isinstance(item, dict):
                        continue
                    user = item.get('user')
                    if not isinstance(user, dict) or user.get('mid') is None:
                        continue
                    saw_valid_items = True
                    if str(user.get('mid')) == str(self.user_id):
                        return True
                next_offset = str(data.get('offset') or '')
                if (
                    not data.get('has_more')
                    or not next_offset
                    or next_offset == offset
                ):
                    break
                offset = next_offset
                if type(bro).__module__.startswith('selenium'):
                    time.sleep(0.1)
        # A successful list response with real user rows but no current UID is
        # enough to allow the first repost. Do not use similar text as proof.
        return False if saw_valid_items else None

    def _find_forward_in_own_feed(self, bro, reference_ids, pages=10, not_before_ts=None):
        """Return exact forward evidence from the account's own feed.

        A repost of a repost is flattened by Bilibili to the root dynamic, so
        callers pass both the target id and its optional root orig id. Text
        similarity is deliberately not accepted as proof: campaign reposts
        often share identical copy and caused duplicate forwards.
        """
        wanted = {
            str(value).strip()
            for value in (reference_ids or [])
            if str(value).strip()
        }
        if not wanted:
            return False
        space_url = 'https://space.bilibili.com/%s/dynamic' % self.user_id
        try:
            current_host = urlparse(str(bro.current_url or '')).hostname or ''
        except Exception:
            current_host = ''
        try:
            if current_host != 'space.bilibili.com':
                bro.get(space_url)
                # The real Selenium driver uses page_load_strategy=none; give
                # the SPA time to attach the space-page referer before the
                # feed API call, otherwise Bilibili can answer -352.
                if type(bro).__module__.startswith('selenium'):
                    time.sleep(2)
                # The real Selenium driver uses page_load_strategy=none; wait
                # for the SPA so the feed request carries the right referer.
                if type(bro).__module__.startswith('selenium'):
                    try:
                        WebDriverWait(bro, 15).until(
                            lambda driver: driver.execute_script(
                                'return document.readyState'
                            ) in ('interactive', 'complete')
                        )
                    except Exception:
                        pass
        except Exception:
            return None
        offset = ''
        for _ in range(max(1, int(pages))):
            endpoint = self.OWN_FEED_API_TEMPLATE % (
                self.user_id,
                quote(str(offset), safe=''),
            )
            result = bro.execute_async_script(self.OWN_FEED_SCRIPT, endpoint)
            if not isinstance(result, dict):
                return None
            if result.get('timeout') or result.get('error') or result.get('invalid_json'):
                return None
            if result.get('code') != 0:
                return None
            items = result.get('items')
            if not isinstance(items, list) or not items:
                return None
            page_pub_times = []
            for item in items:
                if not isinstance(item, dict):
                    continue
                item_ids = {
                    str(item.get('orig_id') or ''),
                    str(item.get('id') or ''),
                }
                if wanted.intersection(item_ids):
                    return True
                try:
                    pub_ts = int(item.get('pub_ts') or 0)
                except (TypeError, ValueError):
                    pub_ts = 0
                if pub_ts > 0:
                    page_pub_times.append(pub_ts)
            cutoff = not_before_ts
            if cutoff is None:
                cutoff = getattr(self, 'target_publish_ts', None)
            try:
                cutoff = int(cutoff) if cutoff is not None else 0
            except (TypeError, ValueError):
                cutoff = 0
            if cutoff and page_pub_times and min(page_pub_times) < cutoff:
                # The feed is reverse chronological. Any repost of this target
                # must have happened after the target was published, so an
                # older page proves there is no existing repost.
                return False
            next_offset = str(result.get('offset') or '')
            if (
                not result.get('has_more')
                or not next_offset
                or next_offset == offset
            ):
                return False
            offset = next_offset
        # We stopped while the feed still had more pages. Do not claim that
        # the repost is absent; the caller should verify through the DOM or
        # leave the action uncertain.
        return None

    @staticmethod
    def _dynamic_id_from_url(url):
        match = re.search(r'/(\d+)(?:\?|$)', str(url or ''))
        return match.group(1) if match else None

    def get_forward_reference_ids(self, bro):
        """Return target dynamic id and, for a repost, its root orig id."""
        dynamic_id = self._dynamic_id_from_url(getattr(bro, 'current_url', ''))
        if not dynamic_id:
            return []
        ids = [dynamic_id]
        try:
            item = self._request_detail_endpoint(
                bro,
                dynamic_id,
                'https://api.bilibili.com/x/polymer/web-dynamic/v1/detail',
            )
        except Exception:
            item = None
        if not isinstance(item, dict) and type(bro).__module__.startswith('selenium'):
            # The browser detail endpoint occasionally returns HTML/412 on
            # the action IP. The read-only verification proxy is independent
            # and can recover the root id needed for duplicate protection.
            try:
                response = self._get_readonly_http_session().get(
                    'https://api.bilibili.com/x/polymer/web-dynamic/v1/detail',
                    params={'id': dynamic_id},
                    timeout=20,
                    headers={
                        'Referer': 'https://www.bilibili.com/opus/' + dynamic_id
                    },
                )
                payload = response.json()
                item = ((payload.get('data') or {}).get('item'))
            except Exception:
                item = None
        if isinstance(item, dict):
            modules = item.get('modules') or {}
            if isinstance(modules, list):
                author = next(
                    (
                        (module or {}).get('module_author') or {}
                        for module in modules
                        if isinstance(module, dict) and module.get('module_author')
                    ),
                    {},
                )
            else:
                author = modules.get('module_author') or {}
            pub_ts = author.get('pub_ts')
            if pub_ts is not None:
                try:
                    self.target_publish_ts = int(pub_ts)
                except (TypeError, ValueError):
                    self.target_publish_ts = None
            orig = item.get('orig') or {}
            orig_id = str(orig.get('id_str') or orig.get('id') or '').strip()
            if orig_id.isdigit() and orig_id not in ids:
                ids.append(orig_id)
        return ids

    def is_already_forwarded(self, bro, current_url=None, original_text='', reference_ids=None):
        buttons = self.get_visible_elements(bro, self.FORWARD_CSS)
        for button in buttons:
            text = (button.get_attribute('innerText') or button.text or '').strip()
            cls = (button.get_attribute('class') or '').lower()
            aria_pressed = button.get_attribute('aria-pressed')
            if (
                any(word in text for word in ["已转发", "已分享"])
                or "forwarded" in cls
                or aria_pressed == "true"
            ):
                return True
        if not current_url:
            return False
        dynamic_id = self._dynamic_id_from_url(current_url)
        if not dynamic_id:
            return False
        wanted = [dynamic_id]
        for value in (reference_ids or getattr(self, 'forward_reference_ids', []) or []):
            value = str(value).strip()
            if value and value not in wanted:
                wanted.append(value)
        original_url = current_url
        list_result = self._find_forward_in_forward_list(bro, wanted, pages=20)
        if list_result is True:
            return True
        api_result = self._find_forward_in_own_feed(bro, wanted, pages=50)
        if api_result is not None:
            # _find_forward_in_own_feed may navigate to the profile feed for
            # a reliable referer; restore the lottery page before any click.
            self._restore_dynamic_page(bro, original_url)
        if api_result is True:
            return True
        if list_result is False:
            # The recent forward list is definitive enough to allow the first
            # repost; a later own-feed miss does not undo that decision.
            return False
        if api_result is False:
            return False
        # Both structured checks were inconclusive; fall through to the DOM
        # exact-id check below.
        # DOM fallback: only exact dynamic ids count; matching copied text is
        # not proof and would create duplicate root reposts.
        try:
            space_url = 'https://space.bilibili.com/%s/dynamic' % self.user_id
            bro.get(space_url)
            if type(bro).__module__.startswith('selenium'):
                try:
                    WebDriverWait(bro, 15).until(
                        lambda driver: driver.execute_script(
                            'return document.readyState'
                        ) in ('interactive', 'complete')
                    )
                except Exception:
                    pass
            deadline = time.monotonic() + float(self.forward_confirm_timeout_seconds)
            reloaded = False
            started = time.monotonic()
            while time.monotonic() < deadline:
                cards = self.get_visible_elements(bro, '.bili-dyn-item')
                for card in cards:
                    html = card.get_attribute('outerHTML') or ''
                    text = (card.get_attribute('innerText') or card.text or '')
                    if any(value in html or value in text for value in wanted):
                        self._restore_dynamic_page(bro, original_url)
                        return True
                    for link in card.find_elements(By.TAG_NAME, 'a'):
                        href = link.get_attribute('href') or ''
                        if any(value in href for value in wanted):
                            self._restore_dynamic_page(bro, original_url)
                            return True
                if not reloaded and time.monotonic() - started >= 12:
                    reloaded = True
                    try:
                        bro.refresh()
                    except Exception:
                        bro.get(space_url)
                bro.execute_script('window.scrollBy(0, 900)')
                time.sleep(1.5)
            mylogger.warning('个人动态页未加载出目标动态，无法确认是否已转发')
            self._restore_dynamic_page(bro, original_url)
            return None
        except Exception:
            self._restore_dynamic_page(bro, original_url)
            return None

    def click_follow_all(self, bro, chains):
        dynamic_url = bro.current_url
        self.get_up_info(bro)
        for up_id, up_url in zip(self.upIds, self.upUrls):
            self.upId = up_id
            self.upUrl = up_url
            self.click_follow_one(bro, chains, dynamic_url)
        self.upId = self.upIds[0]
        self.upUrl = self.upUrls[0]

    def click_follow_author(self, bro, chains):
        """Follow only the dynamic author, never unrelated @ mentions."""
        dynamic_url = bro.current_url
        self.get_up_info(bro)
        if not self.upIds:
            raise Exception('未解析到抽奖动态作者UID')
        self.upId = self.upIds[0]
        self.upUrl = self.upUrls[0]
        self.click_follow_one(bro, chains, dynamic_url)

    def click_follow_one(self, bro, chains, dynamic_url):
        """
        点击关注，并且返回相关的up主信息
        :param bro:
        :param chains:
        :return:
        """
        try:
            relation = self.get_follow_relation(bro)
            if relation.get('followed'):
                mylogger.info("UP主已关注，跳过关注")
                return
            self.follow_by_api(bro, self.upId)
            random_sleep(start=1, end=2)
            if not self.wait_follow_relation(bro, expected=True):
                raise Exception("关注操作结果无法确认")
        except Exception as e:
            mylogger.error("[click_follow 点击“关注” 出错 %s]" % e, exc_info=True)
            raise

    def follow_by_api(self, bro, up_id=None):
        """使用当前登录会话的 CSRF Cookie 关注 UP，避免依赖空间页按钮渲染。"""
        fid = str(up_id or self.upId or '').strip()
        if not fid.isdigit():
            raise Exception('关注接口缺少有效 UP UID')
        csrf = next(
            (
                cookie.get('value')
                for cookie in bro.get_cookies()
                if cookie.get('name') == 'bili_jct' and cookie.get('value')
            ),
            None,
        )
        if not csrf:
            raise Exception('缺少 bili_jct Cookie，无法执行关注')
        result = bro.execute_async_script("""
const fid = arguments[0];
const csrf = arguments[1];
const done = arguments[2];
const body = new URLSearchParams({fid: fid, act: '1', re_src: '11', csrf: csrf, jsonp: 'jsonp'});
let timer = setTimeout(() => done({code: -1, message: 'timeout'}), 10000);
fetch('https://api.bilibili.com/x/relation/modify', {
  method: 'POST',
  credentials: 'include',
  headers: {'Content-Type': 'application/x-www-form-urlencoded'},
  body: body.toString(),
}).then(response => response.json())
  .then(data => { clearTimeout(timer); done(data); })
  .catch(error => { clearTimeout(timer); done({code: -1, message: String(error)}); });
""", fid, csrf)
        if not isinstance(result, dict):
            raise Exception('关注接口返回格式异常')
        if result.get('code') != 0:
            raise Exception(
                '关注接口失败：code=%s，message=%s'
                % (result.get('code'), result.get('message') or '未知')
            )
        return result

    def get_element_text(self, ele):
        return (ele.get_attribute('innerText') or ele.text or '').strip()

    def get_space_follow_button(self, bro):
        for selector in ['.space-follow-btn', '.follow-btn', '.space-head-follow']:
            for button in self.get_visible_elements(bro, selector):
                if self.has_text(button, ["关注", "已关注", "已互粉"]):
                    return button
        return None

    def is_followed_on_space(self, bro):
        button = self.get_space_follow_button(bro)
        return button is not None and self.has_text(button, ["已关注", "已互粉"])

    def is_followed_by_relation_api(self, bro):
        return self.get_follow_relation(bro).get('followed', False)

    def get_follow_relation(self, bro):
        if not self.upId:
            return {'ok': False, 'followed': False, 'code': None}
        try:
            result = bro.execute_async_script("""
const fid = arguments[0];
const done = arguments[1];
let timer = setTimeout(() => done({code: -1}), 8000);
fetch('https://api.bilibili.com/x/relation?fid=' + encodeURIComponent(fid), {credentials: 'include'})
  .then(response => response.json())
  .then(data => { clearTimeout(timer); done(data); })
  .catch(() => { clearTimeout(timer); done({}); });
""", self.upId)
            if result.get('code') != 0:
                return {'ok': False, 'followed': False, 'code': result.get('code')}
            attribute = int(result.get('data', {}).get('attribute') or 0)
            return {'ok': True, 'followed': (attribute & 2) == 2, 'code': 0}
        except Exception:
            return {'ok': False, 'followed': False, 'code': None}

    def wait_follow_relation(self, bro, expected, attempts=3):
        for attempt in range(attempts):
            relation = self.get_follow_relation(bro)
            if relation.get('followed') is expected:
                mylogger.info("关注状态确认成功：%s", "已关注" if expected else "已取关")
                return True
            if relation.get('code') in (429, -429):
                mylogger.warning("关注状态查询触发 429，第 %s/%s 次重试", attempt + 1, attempts)
            if attempt < attempts - 1:
                random_sleep(start=2, end=4)
        return False

    def click_like(self, bro, chains):
        """
        点赞
        :param bro:
        :param chains:
        :return:
        """
        try:
            like_btn = self.wait_clickable_css(bro, self.LIKE_CSS)
            if self.is_done_text(like_btn, ["active", "liked", "已赞"]):
                mylogger.info("动态已点赞，跳过点赞")
                return
            self.click_by_js(bro, like_btn)
            random_sleep(start=1, end=2)
            like_btn = self.wait_clickable_css(bro, self.LIKE_CSS)
            if not self.is_done_text(like_btn, ["active", "liked", "已赞"]):
                raise Exception("点赞操作提交后未确认")
        except Exception as e:
            mylogger.error("[click_like 点击“点赞” 出错 %s]" % e, exc_info=True)
            raise

    def click_favorite(self, bro, chains):
        """Collect/favorite the current dynamic when the rule asks for it."""
        try:
            button = self.wait_clickable_css(bro, self.FAVORITE_CSS)
            cls = (button.get_attribute('class') or '').lower()
            if 'active' in cls or 'favorited' in cls:
                mylogger.info('当前动态已收藏，跳过收藏')
                return
            self.click_by_js(bro, button)
            random_sleep(start=1, end=2)
            button = self.wait_clickable_css(bro, self.FAVORITE_CSS)
            cls = (button.get_attribute('class') or '').lower()
            if 'active' not in cls and 'favorited' not in cls:
                raise Exception('收藏操作提交后未确认')
        except Exception:
            mylogger.error('[click_favorite 点击收藏出错]', exc_info=True)
            raise

    def is_reserved_on_page(self, bro):
        """Return whether the current page shows a completed reservation."""
        for selector in (
            '.reserve-btn', '[class*="reserve"] button',
            '.bili-dyn-card-reserve button', '[class*="reserve"]',
        ):
            try:
                elements = self.get_visible_elements(bro, selector)
            except Exception:
                elements = []
            for element in elements:
                try:
                    value = str(
                        element.get_attribute('innerText') or element.text or ''
                    ).strip()
                except Exception:
                    continue
                if any(marker in value for marker in ('已预约', '预约成功')):
                    return True
        try:
            body_text = str(bro.find_element(By.TAG_NAME, 'body').text or '')
        except Exception:
            return False
        if any(marker in body_text for marker in ('直播预约', '预约有奖')) and any(
            marker in body_text for marker in ('已预约', '预约成功')
        ):
            return True
        return False

    def reserve_by_api(self, bro, reserve_id, dynamic_id, reserve_total=0):
        """Submit a reservation through the dynamic reservation endpoint."""
        reserve_id = str(reserve_id or '').strip()
        dynamic_id = str(dynamic_id or '').strip()
        if not reserve_id.isdigit() or not dynamic_id.isdigit():
            raise Exception('预约接口缺少有效参数')
        csrf = next(
            (
                cookie.get('value')
                for cookie in bro.get_cookies()
                if cookie.get('name') == 'bili_jct' and cookie.get('value')
            ),
            None,
        )
        if not csrf:
            raise Exception('缺少 bili_jct Cookie，无法执行预约')
        result = bro.execute_async_script("""
const reserveId = arguments[0];
const dynamicId = arguments[1];
const reserveTotal = arguments[2];
const csrf = arguments[3];
const done = arguments[4];
const url = 'https://api.bilibili.com/x/dynamic/feed/reserve/click?csrf=' + encodeURIComponent(csrf);
let timer = setTimeout(() => done({code: -1, message: 'timeout'}), 10000);
fetch(url, {
  method: 'POST',
  credentials: 'include',
  headers: {'Content-Type': 'application/json'},
  body: JSON.stringify({
    reserve_id: Number(reserveId),
    cur_btn_status: 1,
    dynamic_id_str: dynamicId,
    reserve_total: Number(reserveTotal),
    spmid: '333.1369.0.0',
  }),
}).then(response => response.json())
  .then(data => { clearTimeout(timer); done(data); })
  .catch(error => { clearTimeout(timer); done({code: -1, message: String(error)}); });
""", reserve_id, dynamic_id, reserve_total, csrf)
        if not isinstance(result, dict):
            raise Exception('预约接口返回格式异常')
        if result.get('code') == 7604003:
            return True
        if result.get('code') != 0:
            raise Exception(
                '预约接口失败：code=%s，message=%s'
                % (result.get('code'), result.get('message') or '未知')
            )
        data = result.get('data') or {}
        final_status = int(data.get('final_btn_status') or 0)
        toast = str(data.get('toast') or '')
        if final_status == 2 or any(
            marker in toast for marker in ('预约成功', '已参与', '已预约')
        ):
            return True
        raise Exception(
            '预约接口状态未确认：status=%s，toast=%s'
            % (final_status, toast or '空')
        )

    def click_reserve(self, bro, chains):
        """
        预约抽奖
        :param bro:
        :param chains:
        :return:
        """
        try:
            try:
                self.click_first_by_text(bro, ["预约", "参与"], timeout=3)
            except TimeoutException:
                mylogger.info("未找到预约/参与按钮，跳过预约")
        except Exception as e:
            mylogger.error("[click_like 点击“预约抽奖” 出错 %s]" % e, exc_info=True)
            raise

    def commit_comment(self, bro, chains, comment_content):
        """
        评论
        :param comment_content:
        :param bro:
        :param chains:
        :return:
        """
        try:
            comments = self.wait_css(bro, 'bili-comments', timeout=20)
            bro.execute_script(
                "arguments[0].scrollIntoView({block: 'center'});", comments
            )
            try:
                body_text = str(bro.find_element(By.TAG_NAME, 'body').text or '')
            except Exception:
                body_text = ''
            if (
                re.search(
                    r'关注(?:UP主|主播)[^\n]{0,30}\d+天以上[^\n]{0,20}可发评论',
                    body_text,
                )
                or '评论已关闭' in body_text
                or '评论功能已关闭' in body_text
            ):
                raise Exception('评论权限不足：关注UP主未满7天，无法参与')
            context = self.comment_context or self.wait_for_comment_context(
                bro, timeout=10
            )
            if not context:
                raise RuntimeError('评论状态无法确认：评论接口未加载')
            state = self.get_current_user_comments(
                bro, context=context, pages=20, require_complete=False
            )
            if state is None and self.comment_state_fallback_empty:
                mylogger.warning(
                    '评论列表分页不完整，沿用可见评论预检查结果继续：%s',
                    self.share_url or '',
                )
                state = {'known': True, 'comments': []}
            if state is None:
                raise RuntimeError('评论状态无法确认：评论列表读取失败')
            expected_text = self.normalize_comment_text(comment_content)
            existing_comments = state.get('comments') or []
            if any(
                self.normalize_comment_text(comment.get('content'))
                == expected_text
                for comment in existing_comments
            ):
                # The precheck may have raced with the same comment posted
                # elsewhere. Do not create a duplicate.
                mylogger.info('发布前发现相同评论已存在，跳过重复评论')
                return
            existing_rpids = {
                str(comment.get('rpid') or '')
                for comment in state.get('comments') or []
                if comment.get('rpid')
            }
            try:
                editor = WebDriverWait(bro, 10).until(self.find_comment_editor)
            except TimeoutException as exc:
                raise RuntimeError('评论区已加载，但评论输入框不可用') from exc
            self.click_by_js(bro, editor)
            # Bilibili may restore a previous draft/reply quote into the
            # contenteditable (for example ``//@user: ...``).  Clear and
            # verify the editor before publishing so a stale quote can never
            # be submitted with the configured comment.
            entered_text = ''
            for attempt in range(2):
                self.clear_contenteditable(bro, editor)
                editor.send_keys(str(comment_content))
                time.sleep(0.4)
                entered_text = self.get_contenteditable_text(editor)
                if self.normalize_comment_text(entered_text) == expected_text:
                    break
                if attempt == 0:
                    mylogger.warning(
                        '评论输入框仍有额外内容，清空后重试一次：%r',
                        str(entered_text)[:160],
                    )
            if self.normalize_comment_text(entered_text) != expected_text:
                raise RuntimeError(
                    '评论输入框内容异常，拒绝发布：%r'
                    % str(entered_text)[:160]
                )
            ok = bro.execute_script("""
function visible(el) {
  const r = el.getBoundingClientRect();
  const s = getComputedStyle(el);
  return r.width > 0 && r.height > 0 && s.display !== 'none' && s.visibility !== 'hidden';
}
function walk(root) {
  const buttons = root.querySelectorAll ? root.querySelectorAll('button') : [];
  for (const btn of buttons) {
    const text = (btn.innerText || btn.textContent || '').trim();
    const cls = String(btn.className || '');
    if (visible(btn) && text === '发布' && !btn.disabled && !cls.includes('disabled')) {
      btn.click();
      return true;
    }
  }
  const all = root.querySelectorAll ? root.querySelectorAll('*') : [];
  for (const el of all) {
    if (el.shadowRoot && walk(el.shadowRoot)) return true;
  }
  return false;
}
return walk(document);
""")
            if not ok:
                raise Exception("未找到评论发布按钮")
            try:
                WebDriverWait(bro, 15).until(
                    lambda driver: self.has_new_current_user_comment(
                        driver, context, existing_rpids, comment_content
                    )
                )
                # Do not accept a mocked/evolving wait as proof: verify the
                # new rpid explicitly once more before declaring success.
                if not self.has_new_current_user_comment(
                    bro, context, existing_rpids, comment_content
                ):
                    raise TimeoutException('new comment rpid not visible')
            except TimeoutException as exc:
                # A click on 发布 is not proof that the comment was accepted.
                # Mark the participation incomplete so the outer layer can
                # retry instead of writing a false success.
                raise Exception("评论提交后未确认，稍后重试") from exc
        except Exception as e:
            mylogger.error("[commit_comment 点击“评论” 出错 %s]" % e, exc_info=True)
            raise

    def find_comment_editor(self, bro):
        return bro.execute_script("""
function visible(el) {
  const r = el.getBoundingClientRect();
  const s = getComputedStyle(el);
  return r.width > 0 && r.height > 0 && s.display !== 'none' && s.visibility !== 'hidden';
}
function walk(root) {
  const editor = root.querySelector && root.querySelector('.brt-editor[contenteditable="true"], [contenteditable="true"].brt-editor');
  if (editor && visible(editor)) return editor;
  const all = root.querySelectorAll ? root.querySelectorAll('*') : [];
  for (const el of all) {
    if (el.shadowRoot) {
      const found = walk(el.shadowRoot);
      if (found) return found;
    }
  }
  return null;
}
return walk(document);
""")

    def click_share(self, bro, chains, share_content):
        """
        执行转发动态
        :param bro:
        :param chains:
        :return:
        """
        try:
            # The post page may have just been restored after own-feed
            # verification.  Do not click a toolbar button that belongs to
            # the space feed: with page_load_strategy=none the old document
            # remains visible until the navigation commits, and its
            # ``bili-dyn-action.forward`` buttons match the same selector.
            if type(bro).__module__.startswith('selenium'):
                expected_id = self._dynamic_id_from_url(
                    getattr(self, 'share_url', '') or ''
                )
                current_id = self._dynamic_id_from_url(
                    getattr(bro, 'current_url', '') or ''
                )
                if expected_id and current_id != expected_id:
                    mylogger.warning(
                        '分享前页面不是目标动态（当前=%s），重新打开：%s',
                        getattr(bro, 'current_url', ''),
                        self.share_url,
                    )
                    self._restore_dynamic_page(bro, self.share_url)
                try:
                    self.wait_page_ready(bro, timeout=15)
                except Exception:
                    mylogger.warning('分享前等待动态页面就绪超时，继续尝试点击分享')
            share_text = None
            last_share_error = None
            for attempt in range(3):
                try:
                    share_btn = self.wait_clickable_css(
                        bro, self.FORWARD_CSS, timeout=8
                    )
                    self.click_by_js(bro, share_btn)
                    share_text = self.wait_css(
                        bro, self.SHARE_EDITOR_CSS, timeout=6
                    )
                    break
                except Exception as exc:
                    last_share_error = exc
                    if attempt < 2:
                        mylogger.warning(
                            '分享编辑框未出现，重试点击分享按钮（第 %s 次）',
                            attempt + 1,
                        )
                        time.sleep(1)
            if share_text is None:
                raise last_share_error
            # A forward dialog can restore an old draft just like the comment
            # editor. Clear it and verify the final text before publishing.
            expected_text = self.normalize_comment_text(share_content)
            entered_text = ''
            for attempt in range(2):
                self.clear_contenteditable(bro, share_text)
                self.focus_contenteditable_start(bro, share_text)
                share_text.send_keys(str(share_content))
                random_sleep(start=1, end=2)
                entered_text = self.get_contenteditable_text(share_text)
                if self.normalize_comment_text(entered_text) == expected_text:
                    break
                if attempt == 0:
                    mylogger.warning(
                        '转发输入框仍有额外内容，清空后重试一次：%r',
                        str(entered_text)[:160],
                    )
            if self.normalize_comment_text(entered_text) != expected_text:
                raise RuntimeError(
                    '转发输入框内容异常，拒绝发布：%r'
                    % str(entered_text)[:160]
                )
            publish_btn = WebDriverWait(bro, 10).until(lambda driver: self.find_share_publish_btn(driver))
            self.click_by_js(bro, publish_btn)
            try:
                self.wait_share_success(bro)
            except StaleElementReferenceException:
                # 发布成功后页面会重渲染，轮询中的弹窗节点可能立刻失效；
                # 此时发布动作已经提交，不能把一次真实转发误记为失败后重复提交。
                mylogger.info('转发已提交，发布确认期间弹窗刷新，继续后续校验')
        except Exception as e:
            mylogger.error("[click_share 点击“分享” 出错 %s]" % e, exc_info=True)
            raise

    @staticmethod
    def get_contenteditable_text(ele):
        for attribute in ('innerText', 'textContent'):
            try:
                value = ele.get_attribute(attribute)
            except Exception:
                value = None
            if isinstance(value, str):
                return value
        try:
            value = ele.text
        except Exception:
            value = None
        return value if isinstance(value, str) else ''

    def clear_contenteditable(self, bro, ele):
        bro.execute_script("""
const ele = arguments[0];
ele.focus();
ele.innerHTML = '';
ele.textContent = '';
ele.dispatchEvent(new Event('input', {bubbles: true}));
""", ele)

    def focus_contenteditable_start(self, bro, ele):
        bro.execute_script("""
const ele = arguments[0];
ele.focus();
const range = document.createRange();
range.selectNodeContents(ele);
range.collapse(true);
const selection = window.getSelection();
selection.removeAllRanges();
selection.addRange(range);
""", ele)

    def wait_share_success(self, bro, timeout=20):
        def result(driver):
            modal = self.get_visible_elements(driver, '.bili-dyn-share-publishing')
            modal_text = " ".join(
                (element.get_attribute('innerText') or element.text or '').strip()
                for element in modal
            )
            # 转发弹窗会引用原动态正文，正文可能出现“操作失败”等词。
            # 只把明确的发布结果提示当作失败；同时优先识别成功提示。
            fail_words = [
                "发布失败", "转发失败", "提交失败", "csrf",
                "验证码", "请求过于频繁", "系统繁忙",
            ]
            if "发布成功" in modal_text or "转发成功" in modal_text:
                return True
            if any(word in modal_text for word in fail_words):
                raise Exception("转发提交失败，页面提示：" + self.get_page_tip(modal_text))
            if len(modal) == 0:
                message_text = self.get_visible_message_text(driver)
                if any(word in message_text for word in fail_words):
                    raise Exception("转发提交失败，页面提示：" + self.get_page_tip(message_text))
                return True
            return False

        WebDriverWait(bro, timeout).until(result)

    def get_visible_message_text(self, bro):
        messages = bro.find_elements(
            By.CSS_SELECTOR,
            '[role="alert"], [class*="toast"], [class*="Toast"], '
            '[class*="notification"], [class*="Notification"]'
        )
        return " ".join(
            (element.get_attribute('innerText') or element.text or '').strip()
            for element in messages
            if element.is_displayed()
        )

    def get_page_tip(self, body):
        text = body.replace('\n', ' ').strip()
        if len(text) > 200:
            return text[-200:]
        return text

    def find_share_publish_btn(self, bro):
        buttons = self.get_visible_elements(bro, self.SHARE_PUBLISH_CSS)
        for button in buttons:
            text = (button.get_attribute('innerText') or button.text or '').strip()
            cls = button.get_attribute('class') or ''
            if "发布" in text and "disabled" not in cls:
                return button
        return False

    def to_old_version(self, bro, chains):
        """
        新版转旧版
        :param bro:
        :param chains:
        :return:
        """
        mylogger.info("当前已使用新版动态页结构，跳过旧版切换")
