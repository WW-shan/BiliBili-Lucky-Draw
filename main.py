import time

from service.bilibili_errors import (
    BilibiliAuthenticationRequired,
    BilibiliVerificationRequired,
)
from service.log_service.log_printer_service import MyLogger
from service.lottery_service.verify_lottery_service import VerifyLotteryService
from service.search_draw_dynamic_service.SearchDynamicByUps import SearchDynamicByUps
from service.share_service.multi_users_share import MultiUsersShareService
from utils import globals
from utils.webdriver_util import cleanup_stale_selenium_sessions


mylogger = MyLogger('main.py').getLogger()
_workflow_paused = False
_workflow_pause_until = 0.0
_last_discovery_monotonic = None


def get_queue_counts():
    """Read ready, eligible-pending, and cooling-pending queue counts."""
    verify_service = VerifyLotteryService(globals.my_user_id)
    queue = verify_service.draw_dao.verification_queue_counts(
        retry_minutes=VerifyLotteryService.RETRY_BACKOFF_MINUTES,
        semantic_retry_minutes=VerifyLotteryService.SEMANTIC_RETRY_BACKOFF_MINUTES,
    )
    pending = int(queue.get('eligible') or 0)
    total = int(queue.get('total') or 0)
    ready = any(
        verify_service.ready_dao.query_ready(limit=1, user_id=user_id)
        for user_id in globals.get_multi_infos('multi_users')
    )
    return {
        'ready': int(ready),
        'pending': pending,
        'blocked': max(0, total - pending),
    }


def _discovery_due():
    """Run discovery on its own interval, even with pending work."""
    global _last_discovery_monotonic
    now = time.monotonic()
    interval_minutes = getattr(
        globals,
        'discovery_interval_minutes',
        max(1, int(globals.discovery_interval_hours)) * 60,
    )
    interval = max(1, int(interval_minutes)) * 60
    if (
        _last_discovery_monotonic is None
        or now - _last_discovery_monotonic >= interval
    ):
        _last_discovery_monotonic = now
        return True
    return False


def run_actions():
    if not globals.ups:
        raise RuntimeError('没有配置 ups 订阅源，本轮不执行验证和转发。')
    stats = VerifyLotteryService(globals.my_user_id).verify_pending(
        globals.verify_batch_limit
    )
    MultiUsersShareService().do_multi_uses_share()
    return stats


def run_discovery():
    if not globals.ups:
        raise RuntimeError('没有配置 ups 订阅源，本轮不执行发现。')
    try:
        return SearchDynamicByUps(globals.my_user_id).init_search()
    except BilibiliVerificationRequired as direct_error:
        proxy_url = str(getattr(globals, 'verification_proxy_url', '') or '').strip()
        if not proxy_url:
            raise
        mylogger.warning(
            '直连发现触发B站风控，改用验证代理重试本轮发现：%s',
            direct_error,
        )
        return SearchDynamicByUps(globals.my_user_id).init_search(
            proxy_url=proxy_url
        )


def _share_ready_queue():
    return MultiUsersShareService().do_multi_uses_share()


def run_pipeline_iteration():
    """One continuous unit of work: drain ready work, verify, then discover."""
    counts = get_queue_counts()
    ready = counts.get('ready', 0)
    progressed = False

    if ready:
        progressed = bool(_share_ready_queue())

    counts = get_queue_counts()
    pending = counts.get('pending', 0)
    if pending:
        stats = VerifyLotteryService(globals.my_user_id).verify_pending(
            globals.verify_batch_limit
        )
        stats = stats if isinstance(stats, dict) else {}
        # The per-URL scan cache already enforces a 15-minute retry backoff
        # for entries that hit -9999/risk control. Do not block the whole
        # worker here: other pending entries and ready actions must continue.
        if stats.get('cooldown_started'):
            return False
        progressed = progressed or bool(
            stats.get('checked')
            or stats.get('confirmed')
            or stats.get('excluded')
            or stats.get('expired')
        )
        # Newly-confirmed rows must be executed immediately, not on a timer.
        if (get_queue_counts().get('ready') or 0):
            progressed = bool(_share_ready_queue()) or progressed

    # An endless backlog of retries must not prevent discovery of new work.
    if _discovery_due():
        run_discovery()
        progressed = True
    return progressed


def _run_safely(job):
    global _workflow_paused, _workflow_pause_until
    if _workflow_paused:
        return False
    now = time.monotonic()
    if _workflow_pause_until and _workflow_pause_until > now:
        return False
    try:
        result = job()
        if _workflow_pause_until:
            _workflow_pause_until = 0.0
        return result
    except BilibiliVerificationRequired as exc:
        cooldown_seconds = max(
            1, int(globals.verification_cooldown_minutes)
        ) * 60
        _workflow_pause_until = time.monotonic() + cooldown_seconds
        mylogger.warning(
            'Bilibili 返回验证/412；自动任务冷却 %s 分钟后用新会话恢复：%s',
            globals.verification_cooldown_minutes,
            exc,
        )
        return False
    except BilibiliAuthenticationRequired as exc:
        _workflow_paused = True
        mylogger.error(
            'Bilibili 登录会话无效；自动任务已暂停。更新会话后重启 worker 恢复：%s',
            exc,
        )
    except Exception as exc:
        mylogger.error('自动任务执行失败：%s', exc, exc_info=True)
        # A transient Selenium session exhaustion must not permanently stop the
        # continuous queue. Let the next short poll retry.
        if 'Could not start a new session' in str(exc) or 'SessionNotCreated' in type(exc).__name__:
            return False
    return False


def run_safely():
    return _run_safely(run_pipeline_iteration)


def run_continuous_worker():
    """Run immediately and continuously; sleep only when no work progressed."""
    try:
        removed = cleanup_stale_selenium_sessions()
        if removed:
            mylogger.warning('启动时清理 Selenium 残留会话：%s', removed)
    except Exception:
        mylogger.warning('启动时清理 Selenium 残留会话失败', exc_info=True)
    mylogger.info('连续流水线已启动：无固定 5 分钟/4 小时等待。')
    while True:
        try:
            progressed = run_safely()
            if not progressed:
                time.sleep(max(1, int(globals.idle_poll_seconds)))
        except KeyboardInterrupt:
            raise
        except Exception as exc:
            mylogger.error('连续流水线出错：%s', exc, exc_info=True)
            time.sleep(max(1, int(globals.idle_poll_seconds)))


if __name__ == '__main__':
    run_continuous_worker()
