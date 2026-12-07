import unittest
from datetime import datetime, timedelta
from unittest.mock import Mock, patch

from service.lottery_service.verify_lottery_service import VerifyLotteryService, SHANGHAI_TZ
from utils import globals


class VerifyLotteryServiceTests(unittest.TestCase):
    def test_constructor_defers_browser_until_there_are_candidates(self):
        with patch(
            'service.lottery_service.verify_lottery_service.init_db'
        ), patch(
            'service.lottery_service.verify_lottery_service.DrawDynamicDao'
        ), patch(
            'service.lottery_service.verify_lottery_service.LotteryReadyDao'
        ), patch(
            'service.lottery_service.verify_lottery_service.ScanCacheDao'
        ), patch(
            'service.lottery_service.verify_lottery_service.DynamicShareBase'
        ), patch(
            'service.lottery_service.verify_lottery_service.init_webdriver'
        ) as webdriver:
            service = VerifyLotteryService('35549700')

        webdriver.assert_not_called()
        self.assertTrue(service.owns_browser)
        self.assertIsNone(service.bro)

    def build_service(self):
        service = VerifyLotteryService.__new__(VerifyLotteryService)
        service.user_id = '35549700'
        service.bro = Mock()
        service.chains = Mock()
        service.owns_browser = False
        service.draw_dao = Mock()
        service.ready_dao = Mock()
        service.scan_cache_dao = Mock()
        service.checker = Mock()
        service.pause_seconds = 0
        service.min_current_dynamic_id = 0
        service.draw_dao.query_by_verification_priority.return_value = [
            {'dyn_url': 'https://www.bilibili.com/opus/1', 'status': '0'},
            {'dyn_url': 'https://www.bilibili.com/opus/2', 'status': '0'},
            {'dyn_url': 'https://www.bilibili.com/opus/3', 'status': '0'},
        ]
        service.scan_cache_dao.has_recent_failure.return_value = False
        return service

    def test_empty_candidate_queue_does_not_start_a_browser(self):
        service = self.build_service()
        service.owns_browser = True
        service.bro = None
        service.chains = None
        service.draw_dao.query_by_verification_priority.return_value = []

        with patch(
            'service.lottery_service.verify_lottery_service.init_webdriver'
        ) as webdriver:
            stats = service.verify_pending(limit=3)

        webdriver.assert_not_called()
        self.assertEqual(stats['checked'], 0)

    def test_newer_pending_candidate_is_verified_before_older_cooling_rows(self):
        service = self.build_service()
        service.draw_dao.query_by_verification_priority.return_value = [
            {'dyn_url': 'https://www.bilibili.com/opus/new', 'status': '0'},
            {'dyn_url': 'https://www.bilibili.com/opus/old', 'status': '0'},
        ]
        service.scan_cache_dao.has_recent_failure.side_effect = [False, True]
        service.checker.fetch_official_lottery_notice.return_value = {
            'confirmed': False,
            'retryable': False,
            'reason': 'not_lottery',
        }

        service.verify_pending(limit=1)

        service.checker.fetch_official_lottery_notice.assert_called_once_with(
            service.bro, 'https://www.bilibili.com/opus/new'
        )

    def test_semantic_failures_use_extended_retry_window(self):
        service = self.build_service()
        service.draw_dao.query_by_verification_priority.return_value = [
            {'dyn_url': 'https://www.bilibili.com/opus/semantic', 'status': '0'}
        ]
        service.scan_cache_dao.query.return_value = {
            'status': '3', 'last_error': 'missing_action',
        }
        service.scan_cache_dao.has_recent_failure.return_value = False
        service.checker.fetch_official_lottery_notice.return_value = {
            'confirmed': False, 'retryable': False, 'reason': 'not_lottery',
        }

        service.verify_pending(limit=1)

        service.scan_cache_dao.has_recent_failure.assert_called_once_with(
            'lottery',
            'https://www.bilibili.com/opus/semantic',
            VerifyLotteryService.SEMANTIC_RETRY_BACKOFF_MINUTES / 60.0,
        )

    def test_candidate_verification_starts_browser_before_fetching_notice(self):
        service = self.build_service()
        service.owns_browser = True
        service.bro = None
        service.chains = None
        service.draw_dao.query_by_verification_priority.return_value = [
            {'dyn_url': 'https://www.bilibili.com/opus/1', 'status': '0'}
        ]
        service.checker.fetch_official_lottery_notice.return_value = {
            'confirmed': False,
            'retryable': False,
            'reason': 'not_lottery',
        }
        browser = Mock()
        chains = Mock()
        login = Mock()

        with patch(
            'service.lottery_service.verify_lottery_service.init_webdriver',
            return_value=(browser, chains),
        ) as webdriver, patch(
            'service.lottery_service.verify_lottery_service.LoginService',
            return_value=login,
        ) as login_service:
            service.verify_pending(limit=1)

        webdriver.assert_called_once_with(proxy_url=globals.verification_proxy_url or None)
        login_service.assert_called_once_with(browser, chains, '35549700')
        login.login_by_cookie.assert_called_once_with()
        service.checker.fetch_official_lottery_notice.assert_called_once_with(
            browser, 'https://www.bilibili.com/opus/1'
        )
        browser.quit.assert_called_once()

    def test_confirmed_and_explicit_non_lottery_are_moved_to_separate_queues(self):
        service = self.build_service()
        deadline = (datetime.now(SHANGHAI_TZ) + timedelta(days=2)).strftime(
            '%Y-%m-%d %H:%M:%S'
        )
        service.checker.fetch_official_lottery_notice.side_effect = [
            {
                'confirmed': True,
                'lottery_id': '456',
                'lottery_end_time': deadline,
                'reason': '',
            },
            {
                'confirmed': False,
                'code': 0,
                'reason': 'not_lottery',
            },
            {
                'confirmed': False,
                'retryable': True,
                'reason': 'api_code:-9999',
            },
        ]

        stats = service.verify_pending(limit=3)

        self.assertEqual(stats['checked'], 3)
        self.assertEqual(stats['confirmed'], 1)
        self.assertEqual(stats['excluded'], 1)
        self.assertEqual(stats['deferred'], 1)
        service.ready_dao.upsert.assert_called_once_with(
            'https://www.bilibili.com/opus/1',
            '456',
            deadline,
            lottery_kind='official',
            lottery_rule='',
            required_actions='',
        )
        self.assertEqual(
            service.draw_dao.update_sharedUrl.call_args_list,
            [
                unittest.mock.call(url='https://www.bilibili.com/opus/1', status='5'),
                unittest.mock.call(url='https://www.bilibili.com/opus/2', status='4'),
            ],
        )
        service.scan_cache_dao.save_failure.assert_called_once()

    def test_confirmed_lottery_deadline_today_is_not_expired_in_utc(self):
        service = self.build_service()
        service.draw_dao.query_by_verification_priority.return_value = [
            {'dyn_url': 'https://www.bilibili.com/opus/1', 'status': '0'}
        ]
        deadline = (datetime.now(SHANGHAI_TZ) + timedelta(hours=2)).strftime(
            '%Y-%m-%d %H:%M:%S'
        )
        service.checker.fetch_official_lottery_notice.return_value = {
            'confirmed': True,
            'lottery_id': '456',
            'lottery_end_time': deadline,
            'reason': '',
        }

        stats = service.verify_pending(limit=1)

        self.assertEqual(stats['confirmed'], 1)
        self.assertEqual(stats['expired'], 0)
        service.ready_dao.upsert.assert_called_once()

    def test_confirmed_but_expired_lottery_is_not_queued_for_action(self):
        service = self.build_service()
        service.draw_dao.query_by_verification_priority.return_value = [
            {'dyn_url': 'https://www.bilibili.com/opus/1', 'status': '0'}
        ]
        service.checker.fetch_official_lottery_notice.return_value = {
            'confirmed': True,
            'lottery_id': '456',
            'lottery_end_time': '2020-01-01 00:00:00',
            'reason': '',
        }

        stats = service.verify_pending(limit=1)

        self.assertEqual(stats['confirmed'], 1)
        self.assertEqual(stats['expired'], 1)
        service.ready_dao.upsert.assert_not_called()
        service.draw_dao.update_sharedUrl.assert_called_once_with(
            url='https://www.bilibili.com/opus/1', status='2'
        )

    def test_official_ended_status_is_expired_without_deadline(self):
        service = self.build_service()
        service.draw_dao.query_by_verification_priority.return_value = [
            {'dyn_url': 'https://www.bilibili.com/opus/1', 'status': '0'},
        ]
        service.checker.fetch_official_lottery_notice.return_value = {
            'confirmed': True,
            'lottery_id': '432907',
            'lottery_status': 2,
            'lottery_end_time': None,
            'reason': '',
        }

        stats = service.verify_pending(limit=1)

        self.assertEqual(stats['expired'], 1)
        service.ready_dao.upsert.assert_not_called()
        service.draw_dao.update_sharedUrl.assert_called_once_with(
            url='https://www.bilibili.com/opus/1', status='2'
        )

    def test_action_failure_is_reverified_instead_of_being_terminal(self):
        service = self.build_service()
        service.draw_dao.query_by_verification_priority.return_value = [
            {'dyn_url': 'https://www.bilibili.com/opus/9', 'status': '3'},
        ]
        service.checker.fetch_official_lottery_notice.return_value = {
            'confirmed': True,
            'lottery_id': '999',
            'lottery_end_time': '2099-01-01 00:00:00',
            'reason': '',
        }

        stats = service.verify_pending(limit=1)

        self.assertEqual(stats['reverified_after_failure'], 1)
        service.draw_dao.query_by_verification_priority.assert_called_once_with(
            limit=4
        )
        service.ready_dao.upsert.assert_called_once_with(
            'https://www.bilibili.com/opus/9', '999', '2099-01-01 00:00:00',
            lottery_kind='official', lottery_rule='', required_actions=''
        )
        service.draw_dao.update_sharedUrl.assert_called_with(
            url='https://www.bilibili.com/opus/9', status='5'
        )

    def test_plain_text_rule_without_deadline_is_queued(self):
        service = self.build_service()
        service.draw_dao.query_by_verification_priority.return_value = [
            {'dyn_url': 'https://www.bilibili.com/opus/1', 'status': '0'}
        ]
        service.checker.fetch_official_lottery_notice.return_value = {
            'confirmed': True,
            'source': 'plain_text',
            'lottery_rule': {
                'text': '关注并转发，抽取3位粉丝送出礼包。',
                'required_actions': ['follow', 'forward'],
            },
            'lottery_id': '',
            'lottery_end_time': None,
            'reason': '',
        }

        stats = service.verify_pending(limit=1)

        self.assertEqual(stats['confirmed'], 1)
        self.assertEqual(stats['deferred'], 0)
        service.ready_dao.upsert.assert_called_once_with(
            'https://www.bilibili.com/opus/1', '', None,
            lottery_kind='plain_text',
            lottery_rule="{'text': '关注并转发，抽取3位粉丝送出礼包。', 'required_actions': ['follow', 'forward']}",
            required_actions="['follow', 'forward']",
        )
        service.draw_dao.update_sharedUrl.assert_called_once_with(
            url='https://www.bilibili.com/opus/1', status='5'
        )

    def test_plain_text_rule_with_unparsed_deadline_is_still_queued(self):
        service = self.build_service()
        service.draw_dao.query_by_verification_priority.return_value = [
            {'dyn_url': 'https://www.bilibili.com/opus/1', 'status': '0'}
        ]
        service.checker.fetch_official_lottery_notice.return_value = {
            'confirmed': True,
            'source': 'plain_text',
            'lottery_rule': {
                'text': '关注并转发，12月15日抽取一位送出礼包。',
                'required_actions': ['follow', 'forward'],
            },
            'lottery_id': '',
            'lottery_end_time': None,
            'reason': '',
        }

        stats = service.verify_pending(limit=1)

        self.assertEqual(stats['confirmed'], 1)
        self.assertEqual(stats['deferred'], 0)
        service.ready_dao.upsert.assert_called_once()
        service.draw_dao.update_sharedUrl.assert_called_once_with(
            url='https://www.bilibili.com/opus/1', status='5'
        )


    def test_recent_action_failure_blocks_rule_shortcut(self):
        service = self.build_service()
        service.draw_dao.query_by_verification_priority.return_value = [
            {'dyn_url': 'https://www.bilibili.com/opus/1270000000000000001', 'status': '0'},
        ]
        service.scan_cache_dao.has_recent_failure.return_value = True
        service.ready_dao.query_by_url.return_value = {
            'dyn_url': 'https://www.bilibili.com/opus/1270000000000000001',
            'lottery_end_time': '2099-01-01 00:00:00',
        }

        stats = service.verify_pending(limit=1)

        self.assertEqual(stats['checked'], 0)
        self.assertEqual(stats['skipped_recent'], 1)
        service.ready_dao.query_by_url.assert_not_called()
        service.draw_dao.update_sharedUrl.assert_not_called()

    def test_existing_live_rule_is_not_downgraded_by_duplicate_verification(self):
        service = self.build_service()
        service.draw_dao.query_by_verification_priority.return_value = [
            {'dyn_url': 'https://www.bilibili.com/opus/1268647448530649174', 'status': '0'}
        ]
        service.ready_dao.query_by_url.return_value = {
            'dyn_url': 'https://www.bilibili.com/opus/1268647448530649174',
            'lottery_end_time': '2099-01-01 00:00:00',
        }
        service.checker.fetch_official_lottery_notice.return_value = {
            'confirmed': False, 'retryable': True, 'reason': 'timeout'
        }

        stats = service.verify_pending(limit=1)

        self.assertEqual(stats['checked'], 0)
        service.checker.fetch_official_lottery_notice.assert_not_called()
        service.draw_dao.update_sharedUrl.assert_called_once_with(
            url='https://www.bilibili.com/opus/1268647448530649174', status='5'
        )

    def test_unknown_response_is_deferred_not_excluded(self):
        service = self.build_service()
        service.draw_dao.query_by_verification_priority.return_value = [
            {'dyn_url': 'https://www.bilibili.com/opus/1', 'status': '0'}
        ]
        service.checker.fetch_official_lottery_notice.return_value = {
            'confirmed': False,
            'retryable': True,
            'reason': 'code0_without_lottery_id',
        }

        stats = service.verify_pending(limit=1)

        self.assertEqual(stats['deferred'], 1)
        self.assertEqual(stats['excluded'], 0)
        service.draw_dao.update_sharedUrl.assert_not_called()
        service.ready_dao.upsert.assert_not_called()

    def test_first_risk_control_response_ends_batch_immediately(self):
        service = self.build_service()
        service.draw_dao.query_by_verification_priority.return_value = [
            {'dyn_url': 'https://www.bilibili.com/opus/1', 'status': '0'},
            {'dyn_url': 'https://www.bilibili.com/opus/2', 'status': '0'},
        ]
        service.checker.fetch_official_lottery_notice.return_value = {
            'confirmed': False,
            'retryable': True,
            'reason': 'html_risk_control',
        }

        stats = service.verify_pending(limit=2)

        self.assertEqual(stats['checked'], 1)
        self.assertEqual(stats['deferred'], 1)
        self.assertEqual(stats['cooldown_started'], 1)
        self.assertEqual(
            service.checker.fetch_official_lottery_notice.call_count,
            1,
        )

    def test_detail_failure_is_single_item_and_does_not_stop_batch(self):
        service = self.build_service()
        service.draw_dao.query_by_verification_priority.return_value = [
            {'dyn_url': 'https://www.bilibili.com/opus/1', 'status': '0'},
            {'dyn_url': 'https://www.bilibili.com/opus/2', 'status': '0'},
        ]
        service.checker.fetch_official_lottery_notice.return_value = {
            'confirmed': False,
            'retryable': True,
            'reason': 'opus_detail_invalid_response',
        }

        stats = service.verify_pending(limit=2)

        self.assertEqual(stats['checked'], 2)
        self.assertEqual(stats['deferred'], 2)
        self.assertEqual(stats['cooldown_started'], 0)
        self.assertEqual(service.checker.fetch_official_lottery_notice.call_count, 2)

    def test_repeated_system_errors_and_empty_details_do_not_stop_batch(self):
        service = self.build_service()
        service.draw_dao.query_by_verification_priority.return_value = [
            {'dyn_url': 'https://www.bilibili.com/opus/%s' % index, 'status': '0'}
            for index in range(6)
        ]
        service.checker.fetch_official_lottery_notice.side_effect = [
            {'confirmed': False, 'retryable': True, 'reason': 'api_code:-9999'},
            {'confirmed': False, 'retryable': True, 'reason': 'api_code:-9999'},
            {'confirmed': False, 'retryable': True, 'reason': 'opus_detail_empty_detail'},
            {'confirmed': False, 'retryable': False, 'reason': 'not_lottery'},
            {'confirmed': False, 'retryable': True, 'reason': 'timeout'},
            {'confirmed': False, 'retryable': False, 'reason': 'not_lottery'},
        ]

        stats = service.verify_pending(limit=6)

        self.assertEqual(stats['checked'], 6)
        self.assertEqual(stats['deferred'], 4)
        self.assertEqual(stats['excluded'], 2)
        self.assertEqual(stats['cooldown_started'], 0)
        self.assertEqual(service.checker.fetch_official_lottery_notice.call_count, 6)

    def test_risk_control_stops_immediately_but_timeout_does_not(self):
        service = self.build_service()
        service.draw_dao.query_by_verification_priority.return_value = [
            {'dyn_url': 'https://www.bilibili.com/opus/1', 'status': '0'},
            {'dyn_url': 'https://www.bilibili.com/opus/2', 'status': '0'},
            {'dyn_url': 'https://www.bilibili.com/opus/3', 'status': '0'},
        ]
        service.scan_cache_dao.has_recent_failure.return_value = False
        service.checker.fetch_official_lottery_notice.side_effect = [
            {'confirmed': False, 'retryable': True, 'reason': 'timeout'},
            {'confirmed': False, 'retryable': True, 'reason': 'html_risk_control'},
            {'confirmed': False, 'retryable': False, 'reason': 'not_lottery'},
        ]

        stats = service.verify_pending(limit=3)

        self.assertEqual(stats['checked'], 2)
        self.assertEqual(stats['deferred'], 2)
        self.assertEqual(stats['cooldown_started'], 1)
        self.assertEqual(service.checker.fetch_official_lottery_notice.call_count, 2)

    def test_semantic_unknowns_do_not_circuit_break_rotation(self):
        service = self.build_service()
        service.draw_dao.query_by_verification_priority.return_value = [
            {'dyn_url': 'https://www.bilibili.com/opus/%s' % index, 'status': '0'}
            for index in range(30)
        ]
        service.checker.fetch_official_lottery_notice.side_effect = [
            {'confirmed': False, 'retryable': True, 'reason': 'missing_prize'},
            {'confirmed': False, 'retryable': True, 'reason': 'missing_action'},
            {'confirmed': False, 'retryable': True, 'reason': 'api_code:4101152'},
        ] + [
            {'confirmed': False, 'retryable': False, 'reason': 'not_lottery'}
            for _ in range(27)
        ]

        stats = service.verify_pending(limit=30)

        self.assertEqual(stats['checked'], 30)
        self.assertEqual(stats['deferred'], 3)
        self.assertEqual(stats['excluded'], 27)
        # A semantic ambiguity from an otherwise responsive endpoint does not
        # imply that the endpoint is failing, so no batch-wide cooldown.
        self.assertEqual(stats['cooldown_started'], 0)

    def test_api_message_is_written_to_scan_cache_for_diagnostics(self):
        service = self.build_service()
        service.draw_dao.query_by_verification_priority.return_value = [
            {'dyn_url': 'https://www.bilibili.com/opus/1', 'status': '0'}
        ]
        service.checker.fetch_official_lottery_notice.return_value = {
            'confirmed': False,
            'retryable': True,
            'reason': 'api_code:4101152',
            'api_message': '稍后再试',
        }

        service.verify_pending(limit=1)

        service.scan_cache_dao.save_failure.assert_called_once_with(
            'lottery',
            'https://www.bilibili.com/opus/1',
            '',
            '',
            'api_code:4101152: 稍后再试',
        )

    def test_risk_control_still_stops_the_batch_immediately(self):
        service = self.build_service()
        service.draw_dao.query_by_verification_priority.return_value = [
            {'dyn_url': 'https://www.bilibili.com/opus/%s' % index, 'status': '0'}
            for index in range(30)
        ]
        service.checker.fetch_official_lottery_notice.return_value = {
            'confirmed': False,
            'retryable': True,
            'reason': 'html_risk_control',
        }

        stats = service.verify_pending(limit=30)

        self.assertEqual(stats['checked'], 1)
        self.assertEqual(stats['cooldown_started'], 1)

    def test_stale_dynamic_ids_are_not_sent_to_notice_api(self):
        service = self.build_service()
        service.min_current_dynamic_id = service.MIN_CURRENT_DYNAMIC_ID
        service.draw_dao.query_by_verification_priority.return_value = [
            {'dyn_url': 'https://t.bilibili.com/597242548574751438', 'status': '0'},
            {'dyn_url': 'https://www.bilibili.com/opus/1273160016054976528', 'status': '0'},
        ]
        service.ready_dao.query_by_url.return_value = None
        service.scan_cache_dao.has_recent_failure.return_value = False
        service.checker.fetch_official_lottery_notice.return_value = {
            'confirmed': False, 'retryable': False, 'reason': 'not_lottery'
        }

        stats = service.verify_pending(limit=2)

        self.assertEqual(stats['checked'], 1)
        service.checker.fetch_official_lottery_notice.assert_called_once_with(
            service.bro, 'https://www.bilibili.com/opus/1273160016054976528'
        )

    def test_duplicate_url_forms_are_verified_only_once(self):
        service = self.build_service()
        service.draw_dao.query_by_verification_priority.return_value = [
            {'dyn_url': 'https://t.bilibili.com/123', 'status': '0'},
            {'dyn_url': 'https://www.bilibili.com/opus/123', 'status': '0'},
            {'dyn_url': 'https://www.bilibili.com/opus/456', 'status': '0'},
        ]
        service.scan_cache_dao.has_recent_failure.return_value = False
        service.checker.fetch_official_lottery_notice.return_value = {
            'confirmed': False, 'retryable': False, 'reason': 'not_lottery'
        }

        stats = service.verify_pending(limit=3)

        self.assertEqual(stats['checked'], 2)
        self.assertEqual(
            [c.args[1] for c in service.checker.fetch_official_lottery_notice.call_args_list],
            ['https://t.bilibili.com/123', 'https://www.bilibili.com/opus/456'],
        )

    def test_stale_cached_url_is_not_rechecked_before_new_candidate(self):
        service = self.build_service()
        service.draw_dao.query_by_verification_priority.return_value = [
            {'dyn_url': 'https://www.bilibili.com/opus/1', 'status': '0'},
            {'dyn_url': 'https://www.bilibili.com/opus/2', 'status': '0'},
        ]
        service.scan_cache_dao.has_recent_failure.side_effect = [True, False]
        service.checker.fetch_official_lottery_notice.return_value = {
            'confirmed': False, 'retryable': False, 'reason': 'not_lottery'
        }

        service.verify_pending(limit=2)

        service.checker.fetch_official_lottery_notice.assert_called_once_with(
            service.bro, 'https://www.bilibili.com/opus/2'
        )

    def test_consecutive_transport_failures_stop_the_batch_early(self):
        service = self.build_service()
        service.draw_dao.query_by_verification_priority.return_value = [
            {'dyn_url': 'https://www.bilibili.com/opus/%s' % index, 'status': '0'}
            for index in range(30)
        ]
        service.checker.fetch_official_lottery_notice.return_value = {
            'confirmed': False,
            'retryable': True,
            'reason': 'timeout',
        }

        stats = service.verify_pending(limit=30)

        self.assertLess(stats['checked'], 30)
        self.assertEqual(stats['deferred'], stats['checked'])
        self.assertEqual(stats['cooldown_started'], 1)

    def test_verification_batch_rotates_with_small_limit(self):
        service = self.build_service()
        service.draw_dao.query_by_verification_priority.return_value = [
            {'dyn_url': 'https://www.bilibili.com/opus/%s' % index, 'status': '0'}
            for index in range(10)
        ]
        service.checker.fetch_official_lottery_notice.return_value = {
            'confirmed': False,
            'retryable': False,
            'reason': 'not_lottery',
        }

        stats = service.verify_pending(limit=5)

        self.assertEqual(stats['checked'], 5)
        service.draw_dao.query_by_verification_priority.assert_called_with(limit=20)

    def test_recent_verification_failure_is_skipped(self):
        service = self.build_service()
        service.scan_cache_dao.has_recent_failure.side_effect = [True, False, False, True, False, False]
        service.checker.fetch_official_lottery_notice.return_value = {
            'confirmed': False,
            'code': 0,
            'reason': 'not_lottery',
        }

        stats = service.verify_pending(limit=3)

        self.assertEqual(stats['checked'], 2)
        self.assertEqual(stats['skipped_recent'], 1)
        self.assertEqual(stats['reverified_after_failure'], 0)
        service.checker.fetch_official_lottery_notice.assert_any_call(
            service.bro,
            'https://www.bilibili.com/opus/2',
        )


if __name__ == '__main__':
    unittest.main()
