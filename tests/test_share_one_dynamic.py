import json
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import Mock, patch
import unittest.mock

from selenium.common.exceptions import StaleElementReferenceException, TimeoutException

from service.bilibili_errors import BilibiliVerificationRequired
from service.share_service.share_one_dynamic import DynamicShareBase
from service.share_service.share_one_dynamic import SHANGHAI_TZ


class ShareOneDynamicTests(unittest.TestCase):
    def test_current_opus_page_uses_side_toolbar_action_selectors(self):
        self.assertIn('.side-toolbar__action.like', DynamicShareBase.LIKE_CSS)
        self.assertIn('.side-toolbar__action.forward', DynamicShareBase.FORWARD_CSS)

    def test_forward_detection_uses_own_feed_orig_id(self):
        share = DynamicShareBase()
        share.user_id = '35549700'
        browser = Mock()
        browser.current_url = 'https://www.bilibili.com/opus/1254184047385509893'
        browser.execute_async_script.return_value = {
            'code': 0,
            'items': [{'orig_id': '1254184047385509893', 'text': '转发内容'}],
            'has_more': False,
            'offset': '',
        }
        share.get_visible_elements = Mock(return_value=[])
        self.assertTrue(
            share.is_already_forwarded(
                browser, 'https://www.bilibili.com/opus/1254184047385509893'
            )
        )

    def test_forward_detection_allows_first_repost_when_own_feed_has_no_match(self):
        share = DynamicShareBase()
        share.user_id = '35549700'
        browser = Mock()
        browser.current_url = 'https://www.bilibili.com/opus/1254184047385509893'
        browser.execute_async_script.return_value = {
            'code': 0,
            'items': [{'orig_id': '1270000000000000001', 'text': '其他转发'}],
            'has_more': False,
            'offset': '',
        }
        share.get_visible_elements = Mock(return_value=[])
        self.assertIs(
            share.is_already_forwarded(
                browser, 'https://www.bilibili.com/opus/1254184047385509893'
            ),
            False,
        )

    def test_forward_detection_falls_back_to_dom_when_own_feed_api_fails(self):
        share = DynamicShareBase()
        share.user_id = '35549700'
        browser = Mock()
        browser.current_url = 'https://www.bilibili.com/opus/1254184047385509893'
        browser.execute_async_script.return_value = {'code': -352, 'message': '-352'}
        browser.execute_script.return_value = 'complete'
        card = Mock()
        card.get_attribute.side_effect = lambda name: (
            '1254184047385509893' if name == 'outerHTML' else ''
        )
        card.find_elements.return_value = []
        share.get_visible_elements = Mock(side_effect=[[], [card]])
        self.assertTrue(
            share.is_already_forwarded(
                browser, 'https://www.bilibili.com/opus/1254184047385509893'
            )
        )

    def test_forward_detection_checks_own_dynamic_feed_by_referenced_id(self):
        share = DynamicShareBase()
        share.user_id = '35549700'
        browser = Mock()
        browser.current_url = 'https://www.bilibili.com/opus/1264178958128119833'
        browser.execute_script.return_value = 'complete'
        card = Mock()
        card.get_attribute.return_value = '...1264178958128119833...'
        card.find_elements.return_value = []
        browser.find_elements.return_value = [card]
        share.get_visible_elements = Mock(side_effect=[[], [card]])
        self.assertTrue(
            share.is_already_forwarded(browser, 'https://www.bilibili.com/opus/1264178958128119833')
        )
        browser.get.assert_any_call('https://space.bilibili.com/35549700/dynamic')
        browser.get.assert_any_call('https://www.bilibili.com/opus/1264178958128119833')

    def test_ambiguous_forward_precheck_proceeds_once_then_marks_uncertain(self):
        browser = Mock()
        share = DynamicShareBase()
        with patch.object(share, 'wait_page_ready'), patch.object(
            share, 'resolve_lottery_time'
        ), patch.object(share, 'is_expired_dynamic', return_value=False), patch.object(
            share, 'verify_official_lottery', return_value=(True, '')
        ), patch.object(share, 'ensure_publish_cookie'), patch.object(
            share, 'click_follow_all'
        ), patch.object(share, 'click_like'), patch.object(
            share, 'click_reserve'
        ), patch.object(share, 'is_already_forwarded', return_value=None), patch.object(
            share, 'click_share'
        ) as click_share:
            share.share_one(
                browser, Mock(), 'https://www.bilibili.com/opus/1234567890123456789',
                'share', 'comment',
                lottery_end_time='2099-01-01 00:00:00',
                required_actions=['forward'],
            )
        click_share.assert_called_once()
        self.assertTrue(share.forward_attempted)
        self.assertEqual(share.share_status, 3)
        self.assertIn('提交后状态未能确认', share.last_error)

    def test_ambiguous_forward_precheck_can_be_confirmed_after_submit(self):
        browser = Mock()
        share = DynamicShareBase()
        with patch.object(share, 'wait_page_ready'), patch.object(
            share, 'resolve_lottery_time'
        ), patch.object(share, 'is_expired_dynamic', return_value=False), patch.object(
            share, 'verify_official_lottery', return_value=(True, '')
        ), patch.object(share, 'ensure_publish_cookie'), patch.object(
            share, 'click_follow_all'
        ), patch.object(share, 'click_like'), patch.object(
            share, 'click_reserve'
        ), patch.object(
            share, 'is_already_forwarded', side_effect=[None, True]
        ), patch.object(share, 'click_share') as click_share:
            share.share_one(
                browser, Mock(), 'https://www.bilibili.com/opus/1234567890123456789',
                'share', 'comment',
                lottery_end_time='2099-01-01 00:00:00',
                lottery_kind='plain_text',
                required_actions=['forward'],
            )
        click_share.assert_called_once()
        self.assertTrue(share.forward_attempted)
        self.assertEqual(share.share_status, 0)
        self.assertIsNone(share.last_error)

    def test_click_share_timeout_after_publish_is_uncertain_not_retryable(self):
        browser = Mock()
        share = DynamicShareBase()
        with patch.object(share, 'wait_page_ready'), patch.object(
            share, 'resolve_lottery_time'
        ), patch.object(share, 'is_expired_dynamic', return_value=False), patch.object(
            share, 'verify_official_lottery', return_value=(True, '')
        ), patch.object(share, 'ensure_publish_cookie'), patch.object(
            share, 'click_follow_all'
        ), patch.object(share, 'click_like'), patch.object(
            share, 'click_reserve'
        ), patch.object(share, 'is_already_forwarded', return_value=False), patch.object(
            share, 'click_share', side_effect=TimeoutException('modal did not appear')
        ) as click_share:
            share.share_one(
                browser, Mock(), 'https://www.bilibili.com/opus/1234567890123456789',
                'share', 'comment',
                lottery_end_time='2099-01-01 00:00:00',
                lottery_kind='plain_text',
                required_actions=['forward'],
            )
        click_share.assert_called_once()
        self.assertTrue(share.forward_attempted)
        self.assertEqual(share.share_status, 3)
        self.assertIn('提交后状态未能确认', share.last_error)

    def test_like_must_be_confirmed_on_the_page(self):
        browser = Mock()
        share = DynamicShareBase()
        button = Mock()
        button.get_attribute.return_value = 'side-toolbar__action like'
        share.wait_clickable_css = Mock(return_value=button)
        with patch.object(share, 'click_by_js'), patch(
            'service.share_service.share_one_dynamic.random_sleep'
        ):
            with self.assertRaises(Exception):
                share.click_like(browser, Mock())

    def test_favorite_must_be_confirmed_on_the_page(self):
        browser = Mock()
        share = DynamicShareBase()
        button = Mock()
        button.get_attribute.return_value = 'side-toolbar__action favorite'
        share.wait_clickable_css = Mock(return_value=button)
        with patch.object(share, 'click_by_js'), patch(
            'service.share_service.share_one_dynamic.random_sleep'
        ):
            with self.assertRaises(Exception):
                share.click_favorite(browser, Mock())

    def test_forward_list_detects_current_user_by_mid(self):
        share = DynamicShareBase()
        share.user_id = '35549700'
        browser = Mock()
        browser.execute_async_script.return_value = {
            'code': 0,
            'data': {
                'items': [{'user': {'mid': 35549700, 'name': '梦与时光遇--'}}],
                'has_more': False,
                'offset': '',
            },
        }

        self.assertTrue(share._find_forward_in_forward_list(browser, ['1272633315574153218']))

    def test_forward_list_checks_root_reference_for_duplicate_repost(self):
        share = DynamicShareBase()
        share.user_id = '35549700'
        browser = Mock()
        browser.execute_async_script.side_effect = [
            {
                'code': 0,
                'data': {
                    'items': [{'user': {'mid': 12345}}],
                    'has_more': False,
                    'offset': '',
                },
            },
            {
                'code': 0,
                'data': {
                    'items': [{'user': {'mid': 35549700}}],
                    'has_more': False,
                    'offset': '',
                },
            },
        ]

        self.assertTrue(share._find_forward_in_forward_list(
            browser, ['1272633315574153218', '1272349813424259107']
        ))

    def test_forward_list_reports_absent_user_definitively(self):
        share = DynamicShareBase()
        share.user_id = '35549700'
        browser = Mock()
        browser.execute_async_script.return_value = {
            'code': 0,
            'data': {
                'items': [{'user': {'mid': 12345, 'name': '其他用户'}}],
                'has_more': False,
                'offset': '',
            },
        }

        self.assertFalse(share._find_forward_in_forward_list(browser, ['1268224235297308675']))

    def test_forward_detection_matches_explicit_forward_root_reference(self):
        share = DynamicShareBase()
        share.user_id = '35549700'
        browser = Mock()
        browser.current_url = 'https://www.bilibili.com/opus/1272633315574153218'
        browser.execute_async_script.return_value = {
            'code': 0,
            'items': [{'id': '1277000000000000000', 'orig_id': '1272349813424259107', 'text': '来了'}],
            'has_more': False,
            'offset': '',
        }
        share.get_visible_elements = Mock(return_value=[])
        result = share.is_already_forwarded(
            browser,
            'https://www.bilibili.com/opus/1272633315574153218',
            reference_ids=['1272633315574153218', '1272349813424259107'],
        )
        self.assertTrue(result)

    def test_forward_list_miss_falls_back_to_exact_own_feed_match(self):
        share = DynamicShareBase()
        share.user_id = '35549700'
        browser = Mock()
        browser.current_url = 'https://www.bilibili.com/opus/1276309820527345682'
        share.get_visible_elements = Mock(return_value=[])
        share._find_forward_in_forward_list = Mock(return_value=False)
        share._find_forward_in_own_feed = Mock(return_value=True)

        self.assertTrue(share.is_already_forwarded(
            browser, 'https://www.bilibili.com/opus/1276309820527345682'
        ))

    def test_forward_detection_rejects_similar_text_without_exact_id(self):
        share = DynamicShareBase()
        share.user_id = '35549700'
        share.forward_confirm_timeout_seconds = 0.2
        browser = Mock()
        browser.current_url = 'https://www.bilibili.com/opus/1268630998801711121'
        browser.execute_async_script.return_value = {
            'code': 0,
            'items': [{
                'id': '1277000000000000000',
                'orig_id': '1270000000000000001',
                'text': '主人早上好 突然的降温还没准备好 转发+关注 抽1位主人送冬季温暖新品',
                'orig_text': '主人早上好 突然的降温还没准备好 转发+关注@三只松鼠官方 抽1位主人送冬季温暖新品',
            }],
            'has_more': False,
            'offset': '',
        }
        browser.execute_script.return_value = 'complete'
        share.get_visible_elements = Mock(return_value=[])
        with patch('service.share_service.share_one_dynamic.time.sleep'):
            result = share.is_already_forwarded(
                browser,
                'https://www.bilibili.com/opus/1268630998801711121',
                ['主人早上好 突然的降温还没准备好 转发+关注 抽1位主人送冬季温暖新品'],
            )
        self.assertIsNot(result, True)

    def test_forward_detection_rechecks_slow_dynamic_feed(self):
        share = DynamicShareBase()
        share.user_id = '35549700'
        browser = Mock()
        browser.current_url = 'https://www.bilibili.com/opus/1270719989304786947'
        browser.execute_script.return_value = 'complete'
        card = Mock()
        card.get_attribute.return_value = '...1270719989304786947...'
        card.find_elements.return_value = []
        # First feed read is empty while the SPA is still loading; the second
        # read contains the actual card.
        share.get_visible_elements = Mock(side_effect=[[], [card]])
        with patch('service.share_service.share_one_dynamic.time.sleep'):
            result = share.is_already_forwarded(
                browser, 'https://www.bilibili.com/opus/1270719989304786947'
            )
        self.assertTrue(result)
        self.assertGreaterEqual(share.get_visible_elements.call_count, 2)

    def test_saved_official_text_rule_skips_second_official_query(self):
        browser = Mock()
        share = DynamicShareBase()
        with patch.object(share, 'wait_page_ready'), patch.object(
            share, 'resolve_lottery_time'
        ), patch.object(share, 'is_expired_dynamic', return_value=False), patch.object(
            share, 'ensure_publish_cookie'
        ), patch.object(
            share,
            'verify_official_participation',
            return_value={'completed': True, 'expired': False, 'message': ''},
        ), patch.object(
            share, 'verify_official_lottery', return_value=(False, 'missing_action')
        ) as verify_official, patch(
            'service.share_service.share_one_dynamic.random_sleep'
        ):
            share.share_one(
                browser,
                Mock(),
                'https://www.bilibili.com/opus/1274187758789722114',
                'share',
                'comment',
                lottery_end_time='2026-12-01 23:59:00',
                lottery_kind='official',
                lottery_rule='{"text": "关注、评论、转发，抽一位送礼物"}',
                required_actions='[]',
            )

        verify_official.assert_not_called()
        self.assertEqual(share.share_status, 0)
        self.assertIsNone(share.last_error)

    def test_python_repr_required_actions_do_not_fall_back_to_defaults(self):
        browser = Mock()
        chains = Mock()
        share = DynamicShareBase()
        with patch.object(share, 'wait_page_ready'), patch.object(
            share, 'get_dynamic_text', return_value='关注我，抽一位送礼物'
        ), patch.object(share, 'resolve_lottery_time'), patch.object(
            share, 'is_expired_dynamic', return_value=False
        ), patch.object(share, 'ensure_publish_cookie'), patch.object(
            share, 'click_follow_all'
        ) as click_follow, patch.object(
            share, 'click_like'
        ) as click_like, patch.object(
            share, 'click_reserve'
        ) as click_reserve, patch.object(
            share, 'has_current_user_comment', return_value=False
        ), patch.object(
            share, 'commit_comment'
        ) as commit_comment, patch.object(
            share, 'is_already_forwarded', return_value=False
        ), patch.object(
            share, 'click_share'
        ) as click_share, patch(
            'service.share_service.share_one_dynamic.random_sleep'
        ):
            share.share_one(
                browser,
                chains,
                'https://www.bilibili.com/opus/1273348285941153816',
                'share',
                'comment',
                lottery_kind='plain_text',
                lottery_rule="{'text': '只要是我的粉丝都可以参与抽奖'}",
                required_actions="['follow']",
            )

        click_follow.assert_called_once_with(browser, chains)
        click_like.assert_not_called()
        click_reserve.assert_not_called()
        commit_comment.assert_not_called()
        click_share.assert_not_called()
        self.assertEqual(share.share_status, 0)
        self.assertIsNone(share.last_error)

    def test_malformed_required_actions_fail_closed_without_social_actions(self):
        browser = Mock()
        share = DynamicShareBase()
        with patch.object(share, 'wait_page_ready'), patch.object(
            share, 'get_dynamic_text', return_value='关注我，抽一位送礼物'
        ), patch.object(share, 'resolve_lottery_time'), patch.object(
            share, 'is_expired_dynamic', return_value=False
        ), patch.object(share, 'ensure_publish_cookie'), patch.object(
            share, 'has_current_user_comment', return_value=False
        ), patch.object(share, 'is_already_forwarded', return_value=False), patch(
            'service.share_service.share_one_dynamic.random_sleep'
        ), patch.object(
            share, 'click_follow_all'
        ) as click_follow, patch.object(
            share, 'click_like'
        ) as click_like, patch.object(
            share, 'click_reserve'
        ) as click_reserve, patch.object(
            share, 'commit_comment'
        ) as commit_comment, patch.object(
            share, 'click_share'
        ) as click_share:
            share.share_one(
                browser,
                Mock(),
                'https://www.bilibili.com/opus/1273348285941153816',
                'share',
                'comment',
                lottery_kind='plain_text',
                lottery_rule="{'text': '只要是我的粉丝都可以参与抽奖'}",
                required_actions='not-a-list',
            )

        click_follow.assert_not_called()
        click_like.assert_not_called()
        click_reserve.assert_not_called()
        commit_comment.assert_not_called()
        click_share.assert_not_called()
        self.assertEqual(share.share_status, 3)
        self.assertIn('required_actions', share.last_error)

    def test_reserved_page_state_is_detected_before_reserve_action(self):
        share = DynamicShareBase()
        browser = Mock()
        body = Mock()
        body.text = '预约有奖\n已预约\n评论 26'
        browser.find_element.return_value = body

        self.assertTrue(share.is_reserved_on_page(browser))
        body.text = '预约有奖\n预约\n评论 26'
        self.assertFalse(share.is_reserved_on_page(browser))

    def test_reserve_component_check_text_confirms_reservation(self):
        share = DynamicShareBase()
        item = {'modules': {'module_dynamic': {'additional': {'reserve': {
            'rid': '5906384',
            'button': {'check': {'text': '已预约', 'status': 1}},
        }}}}}

        self.assertTrue(share._reserve_component_done(item))
        self.assertFalse(share._reserve_component_done({
            'modules': {'module_dynamic': {'additional': {'reserve': {
                'button': {'check': {'text': '预约', 'status': 0}},
            }}}}}
        ))

    def test_reserve_component_success_survives_h5_page_network_failure(self):
        share = DynamicShareBase()
        share.wait_page_ready = Mock()
        share.is_expired_dynamic = Mock(return_value=False)
        share.ensure_publish_cookie = Mock()
        share.click_reserve = Mock()
        share.is_already_forwarded = Mock(return_value=True)
        share.verify_official_participation = Mock(return_value={
            'completed': False,
            'expired': False,
            'message': '官方抽奖页面加载失败：临时',
        })
        browser = Mock()

        with patch(
            'service.share_service.share_one_dynamic.random_sleep'
        ):
            share.share_one(
                browser, Mock(), 'https://www.bilibili.com/opus/123',
                'share', 'comment', lottery_kind='official',
                lottery_rule={
                    'text': '预约有奖：答题资格',
                    'official_business_type': 10,
                    'official_business_id': '5906384',
                    'official_reserved': True,
                },
                lottery_end_time='2099-12-31 00:00:00',
                required_actions=['reserve', 'forward'],
            )

        share.click_reserve.assert_not_called()
        self.assertEqual(share.share_status, 0)
        self.assertIsNone(share.last_error)

    def test_reserve_by_api_confirms_success(self):
        browser = Mock()
        browser.get_cookies.return_value = [
            {'name': 'bili_jct', 'value': 'csrf-token'}
        ]
        browser.execute_async_script.return_value = {
            'code': 0,
            'data': {'final_btn_status': 2, 'toast': '预约成功'},
        }

        result = DynamicShareBase().reserve_by_api(
            browser, '5909856', '1276053702974636038', 113
        )

        self.assertTrue(result)
        script, reserve_id, dynamic_id, reserve_total, csrf = (
            browser.execute_async_script.call_args.args
        )
        self.assertIn('/x/dynamic/feed/reserve/click', script)
        self.assertEqual(reserve_id, '5909856')
        self.assertEqual(dynamic_id, '1276053702974636038')
        self.assertEqual(reserve_total, 113)
        self.assertEqual(csrf, 'csrf-token')

    def test_official_reserve_rule_detects_page_state_even_without_action(self):
        share = DynamicShareBase()
        share.wait_page_ready = Mock()
        share.is_expired_dynamic = Mock(return_value=False)
        share.ensure_publish_cookie = Mock()
        share.is_reserved_on_page = Mock(return_value=True)
        share.is_already_forwarded = Mock(return_value=True)
        share.verify_official_participation = Mock(return_value={
            'completed': False,
            'expired': False,
            'message': '官方抽奖页面加载失败',
        })

        with patch(
            'service.share_service.share_one_dynamic.random_sleep'
        ):
            share.share_one(
                Mock(), Mock(), 'https://www.bilibili.com/opus/123',
                'share', 'comment', lottery_kind='official',
                lottery_rule={
                    'official_business_type': 10,
                    'official_business_id': '5909856',
                },
                lottery_end_time='2099-12-31 00:00:00',
                required_actions=['forward'],
            )

        self.assertEqual(share.share_status, 0)
        self.assertIsNone(share.last_error)

    def test_reserve_api_is_preferred_over_click_and_h5(self):
        share = DynamicShareBase()
        share.wait_page_ready = Mock()
        share.is_expired_dynamic = Mock(return_value=False)
        share.ensure_publish_cookie = Mock()
        share.reserve_by_api = Mock(return_value=True)
        share.click_reserve = Mock()
        share.is_already_forwarded = Mock(return_value=True)
        share.verify_official_participation = Mock(return_value={
            'completed': False,
            'expired': False,
            'message': '官方抽奖页面加载失败',
        })

        browser = Mock()
        with patch(
            'service.share_service.share_one_dynamic.random_sleep'
        ):
            share.share_one(
                browser, Mock(), 'https://www.bilibili.com/opus/1276053702974636038',
                'share', 'comment', lottery_kind='official',
                lottery_rule={
                    'official_business_type': 10,
                    'official_business_id': '5909856',
                    'official_reserve_id': '5909856',
                    'official_reserve_total': 113,
                },
                lottery_end_time='2099-12-31 00:00:00',
                required_actions=['reserve', 'forward'],
            )

        share.reserve_by_api.assert_called_once_with(
            browser, '5909856', '1276053702974636038', 113
        )
        share.click_reserve.assert_not_called()
        self.assertEqual(share.share_status, 0)
        self.assertIsNone(share.last_error)

    def test_reserved_component_survives_h5_failure_without_explicit_reserve_action(self):
        share = DynamicShareBase()
        share.wait_page_ready = Mock()
        share.is_expired_dynamic = Mock(return_value=False)
        share.ensure_publish_cookie = Mock()
        share.click_reserve = Mock()
        share.is_already_forwarded = Mock(return_value=True)
        share.verify_official_participation = Mock(return_value={
            'completed': False,
            'expired': False,
            'message': '官方抽奖页面加载失败',
        })

        with patch(
            'service.share_service.share_one_dynamic.random_sleep'
        ):
            share.share_one(
                Mock(), Mock(), 'https://www.bilibili.com/opus/123',
                'share', 'comment', lottery_kind='official',
                lottery_rule={
                    'official_business_type': 10,
                    'official_business_id': '5909856',
                    'official_reserved': True,
                },
                lottery_end_time='2099-12-31 00:00:00',
                required_actions=['forward'],
            )

        share.click_reserve.assert_not_called()
        self.assertEqual(share.share_status, 0)
        self.assertIsNone(share.last_error)

    def test_successful_reserve_click_survives_h5_network_failure(self):
        share = DynamicShareBase()
        share.wait_page_ready = Mock()
        share.is_expired_dynamic = Mock(return_value=False)
        share.ensure_publish_cookie = Mock()
        share.click_reserve = Mock()
        share.is_reserved_on_page = Mock(side_effect=[False, True])
        share.reserve_by_api = Mock(return_value=False)
        share.is_already_forwarded = Mock(return_value=True)
        share.verify_official_participation = Mock(return_value={
            'completed': False,
            'expired': False,
            'message': '官方抽奖页面加载失败',
        })

        with patch(
            'service.share_service.share_one_dynamic.random_sleep'
        ):
            share.share_one(
                Mock(), Mock(), 'https://www.bilibili.com/opus/123',
                'share', 'comment', lottery_kind='official',
                lottery_rule={
                    'official_business_type': 10,
                    'official_business_id': '5905176',
                },
                lottery_end_time='2099-12-31 00:00:00',
                required_actions=['reserve', 'forward'],
            )

        share.click_reserve.assert_called_once()
        self.assertEqual(share.share_status, 0)
        self.assertIsNone(share.last_error)

    def test_generic_rule_reuses_existing_comment_without_posting_again(self):
        browser = Mock()
        share = DynamicShareBase()
        with patch.object(share, 'wait_page_ready'), patch.object(
            share, 'is_expired_dynamic', return_value=False
        ), patch.object(share, 'ensure_publish_cookie'), patch.object(
            share, 'has_current_user_comment', return_value=True
        ) as has_comment, patch.object(share, 'commit_comment') as commit_comment, patch(
            'service.share_service.share_one_dynamic.random_sleep'
        ):
            share.share_one(
                browser, Mock(), 'https://www.bilibili.com/opus/123',
                'share', '新的随机评论', lottery_kind='plain_text',
                lottery_rule={'text': '关注+评论，12.05随机抽1位。'},
                lottery_end_time='2099-12-31 00:00:00',
                required_actions=['comment'],
            )

        has_comment.assert_called_once_with(browser, expected_content=None)
        commit_comment.assert_not_called()

    def test_share_one_uses_required_comment_phrase(self):
        browser = Mock()
        chains = Mock()
        share = DynamicShareBase()
        with patch.object(share, 'wait_page_ready'), patch.object(
            share, 'is_expired_dynamic', return_value=False
        ), patch.object(share, 'ensure_publish_cookie'), patch.object(
            share, 'has_current_user_comment', return_value=False
        ), patch.object(share, 'commit_comment') as commit_comment, patch(
            'service.share_service.share_one_dynamic.random_sleep'
        ):
            share.share_one(
                browser, chains, 'https://www.bilibili.com/opus/123',
                'share', '随机评论', lottery_kind='plain_text',
                lottery_rule={'text': '关注+评论「想当体验官」，12.05随机抽1位。'},
                lottery_end_time='2099-12-31 00:00:00',
                required_actions=['comment'],
            )

        commit_comment.assert_called_once_with(browser, chains, '想当体验官')

    def test_unknown_comment_state_aborts_before_comment_action(self):
        browser = Mock()
        share = DynamicShareBase()
        with patch.object(share, 'wait_page_ready'), patch.object(
            share, 'is_expired_dynamic', return_value=False
        ), patch.object(share, 'ensure_publish_cookie'), patch.object(
            share, 'has_current_user_comment', return_value=None
        ), patch.object(share, 'commit_comment') as commit_comment, patch(
            'service.share_service.share_one_dynamic.random_sleep'
        ):
            share.share_one(
                browser, Mock(), 'https://www.bilibili.com/opus/123',
                'share', 'comment', lottery_kind='plain_text',
                lottery_end_time='2099-12-31 00:00:00',
                required_actions=['comment'],
            )

        commit_comment.assert_not_called()
        self.assertEqual(share.share_status, 3)
        self.assertIn('评论状态无法确认', share.last_error)

    def test_share_flow_uses_opus_toolbar_and_confirms_forward(self):
        browser = Mock()
        chains = Mock()
        share = DynamicShareBase()

        with patch.object(share, 'wait_page_ready'), patch.object(
            share, 'resolve_lottery_time'
        ), patch.object(share, 'is_expired_dynamic', return_value=False), patch.object(
            share, 'verify_official_lottery', return_value=(True, '')
        ), patch.object(
            share,
            'verify_official_participation',
            return_value={'completed': True, 'expired': False, 'message': ''},
        ), patch.object(
            share, 'ensure_publish_cookie'
        ) as ensure_publish_cookie, patch.object(
            share, 'click_follow_author'
        ) as click_follow, patch.object(
            share, 'click_like'
        ) as click_like, patch.object(
            share, 'click_reserve'
        ) as click_reserve, patch.object(
            share, 'has_current_user_comment', return_value=False
        ), patch.object(
            share, 'commit_comment'
        ) as commit_comment, patch.object(
            share, 'is_already_forwarded', side_effect=[False, True]
        ), patch.object(
            share, 'click_share'
        ) as click_share, patch(
            'service.share_service.share_one_dynamic.random_sleep'
        ):
            share.share_one(
                browser, chains, 'https://www.bilibili.com/opus/123', 'share', 'comment',
                required_actions=['follow', 'like', 'reserve', 'comment', 'forward'],
            )

        ensure_publish_cookie.assert_called_once_with(browser)
        click_follow.assert_called_once_with(browser, chains)
        click_like.assert_called_once_with(browser, chains)
        click_reserve.assert_called_once_with(browser, chains)
        commit_comment.assert_called_once_with(browser, chains, 'comment')
        click_share.assert_called_once_with(browser, chains, 'share')
        self.assertEqual(share.share_status, 0)
        self.assertIsNone(share.last_error)
        self.assertTrue(share.forward_attempted)
        self.assertEqual(share.share_url, 'https://www.bilibili.com/opus/123')

    def test_detail_fetch_runs_from_www_origin(self):
        browser = Mock()
        browser.current_url = 'https://api.bilibili.com/x/web-interface/nav'
        browser.execute_async_script.return_value = {
            'data': {'item': {'modules': {'module_dynamic': {'type': 'ADDITIONAL_TYPE_LOTTERY'}}}}
        }
        share = DynamicShareBase()
        share.detail_request_min_seconds = 0
        share.detail_request_max_seconds = 0

        share._fetch_dynamic_detail_item(
            browser, 'https://www.bilibili.com/opus/123'
        )

        browser.get.assert_called_once_with('https://www.bilibili.com/')

    def test_temporary_detail_timeout_retries_with_same_id_opus_origin_once(self):
        browser = Mock()
        browser.current_url = 'https://www.bilibili.com/'
        browser.execute_async_script.side_effect = [
            {'timeout': True},
            {'code': 0, 'data': {'item': {'modules': {'module_dynamic': {
                'type': 'ADDITIONAL_TYPE_LOTTERY'
            }}}}},
        ]
        share = DynamicShareBase()
        share.detail_request_min_seconds = 0
        share.detail_request_max_seconds = 0

        result = share._fetch_dynamic_detail_item(
            browser, 'https://www.bilibili.com/opus/1270912279290839112'
        )

        self.assertIsNotNone(result)
        self.assertEqual(browser.execute_async_script.call_count, 2)
        self.assertIn('opus/detail', browser.execute_async_script.call_args_list[-1].args[1])

    def test_html_detail_response_is_classified_as_risk_control(self):
        browser = Mock()
        browser.execute_async_script.return_value = {
            'error': "SyntaxError: Unexpected token '<', '<!DOCTYPE '... is not valid JSON"
        }
        share = DynamicShareBase()
        share.detail_request_min_seconds = 0
        share.detail_request_max_seconds = 0

        result = share._fetch_dynamic_detail_item(
            browser, 'https://www.bilibili.com/opus/1270912279290839112'
        )

        self.assertIsNone(result)
        self.assertEqual(share.last_api_reason, 'html_risk_control')

    def test_detail_fetch_wait_is_configurable_and_paced(self):
        browser = Mock()
        browser.execute_async_script.return_value = {
            'data': {'item': {'modules': {'module_dynamic': {'type': 'ADDITIONAL_TYPE_LOTTERY'}}}}
        }
        share = DynamicShareBase()
        share.detail_request_min_seconds = 8
        share.detail_request_max_seconds = 15

        with patch(
            'service.share_service.share_one_dynamic.random_sleep'
        ) as sleep:
            share._fetch_dynamic_detail_item(
                browser, 'https://www.bilibili.com/opus/123'
            )

        sleep.assert_called_once_with(start=8, end=15)

    def test_detail_fetch_reports_retryable_api_error(self):
        browser = Mock()
        browser.execute_async_script.return_value = {
            'code': -9999,
            'message': '服务系统错误',
        }
        share = DynamicShareBase()

        result = share._fetch_dynamic_detail_item(
            browser, 'https://www.bilibili.com/opus/123'
        )

        self.assertIsNone(result)
        self.assertEqual(share.last_api_reason, 'api_code:-9999')

    def test_major_draw_falls_back_to_current_page_text(self):
        item = {
            'modules': {'module_dynamic': {
                'desc': None,
                'major': {'type': 'MAJOR_TYPE_DRAW', 'draw': {'id': '416371293'}},
            }},
        }
        browser = Mock()
        browser.find_element.return_value.get_attribute.return_value = (
            '点赞、转发并关注 @HyperX极度未知 与 @极限竞速 Forza，'
            '评论区聊聊产品，即有机会赢取礼包。'
        )
        share = DynamicShareBase()

        with patch.object(share, 'get_dynamic_text', return_value='点赞、转发并关注，评论区聊聊产品，即有机会赢取礼包。'):
            restored = share._restore_draw_text_from_page(browser, item)

        self.assertTrue(restored)
        self.assertIn('转发并关注', DynamicShareBase._dynamic_item_text(item))

    def test_draw_card_text_recovery_uses_rendered_dynamic_text(self):
        item = {
            'type': 'DYNAMIC_TYPE_DRAW',
            'modules': {'module_dynamic': {'desc': None, 'major': {}}},
        }
        browser = Mock()
        browser.current_url = 'https://www.bilibili.com/opus/1277197040489594889'
        share = DynamicShareBase()
        share._recover_opus_content_text = Mock(return_value='')
        share.get_dynamic_text = Mock(
            return_value='康师傅请各位传承人吃面，关注、点赞、评论、转发本条动态，评论区抽3位。'
        )

        restored = share._restore_draw_text_from_page(
            browser, item, 'https://www.bilibili.com/opus/1277197040489594889'
        )

        self.assertTrue(restored)
        self.assertIn('评论区抽3位', DynamicShareBase._dynamic_item_text(item))

    def test_game_preregistration_words_do_not_add_reserve_action(self):
        item = {'modules': {'module_dynamic': {'desc': {'rich_text_nodes': [
            {'type': 'RICH_TEXT_NODE_TYPE_TEXT', 'text': (
                '转发就有机会领。关注并转发本条动态，即有机会抽取耳机*1。'
                '欢迎前往Steam和WeGame预约上岗！'
            )},
        ]}}}}
        result = DynamicShareBase.classify_lottery_item(item)
        self.assertTrue(result['confirmed'], result)
        self.assertNotIn('reserve', result['required_actions'])

    def test_open_preregistration_words_do_not_add_reserve_action(self):
        item = {'modules': {'module_dynamic': {'desc': {'rich_text_nodes': [
            {'type': 'RICH_TEXT_NODE_TYPE_TEXT', 'text': (
                '关注并转发本条动态，我们会抽取5位用户送出周边。'
                '新游戏现已开放预约！'
            )},
        ]}}}}
        result = DynamicShareBase.classify_lottery_item(item)
        self.assertTrue(result['confirmed'], result)
        self.assertNotIn('reserve', result['required_actions'])

    def test_live_reservation_prompt_adds_reserve_action(self):
        item = {'modules': {'module_dynamic': {'desc': {'rich_text_nodes': [
            {'type': 'RICH_TEXT_NODE_TYPE_TEXT', 'text': (
                '直播预约：答题资格！预约有奖：答题资格！*1份。'
            )},
        ]}}}}
        result = DynamicShareBase.classify_lottery_item(item)
        self.assertIn('reserve', result['required_actions'])

    def test_food_treat_is_recognized_as_prize(self):
        item = {'modules': {'module_dynamic': {'desc': {'rich_text_nodes': [
            {'type': 'RICH_TEXT_NODE_TYPE_TEXT', 'text': (
                '康师傅请各位传承人吃面，关注康宝、点赞、评论、转发本条动态，'
                '评论区抽3位，一起吃面庆祝！'
            )},
        ]}}}}
        result = DynamicShareBase.classify_lottery_item(item)
        self.assertTrue(result['confirmed'], result)
        self.assertEqual(
            set(result['required_actions']),
            {'follow', 'like', 'comment', 'forward'},
        )

    def test_major_opus_summary_text_is_extracted_for_lottery_classification(self):
        item = {'modules': {'module_dynamic': {
            'desc': None,
            'major': {
                'type': 'MAJOR_TYPE_OPUS',
                'opus': {'summary': {'rich_text_nodes': [
                    {'type': 'RICH_TEXT_NODE_TYPE_LOTTERY', 'text': '互动抽奖'},
                    {'type': 'RICH_TEXT_NODE_TYPE_TEXT', 'text': ' 恭喜BLG夺冠！抽奖 2W现金！关注我并且转发这个动态就可以！'},
                ]}},
            },
        }}}
        result = DynamicShareBase.classify_lottery_item(item)
        self.assertTrue(result['confirmed'], result)
        self.assertEqual(result['required_actions'], ['follow', 'forward'])

    def test_official_draw_with_explicit_opus_rules_uses_notice_metadata(self):
        item = {'modules': {'module_dynamic': {
            'desc': None,
            'major': {
                'type': 'MAJOR_TYPE_OPUS',
                'opus': {'summary': {'rich_text_nodes': [
                    {'type': 'RICH_TEXT_NODE_TYPE_LOTTERY', 'text': '互动抽奖'},
                    {'type': 'RICH_TEXT_NODE_TYPE_TEXT', 'text': ' 恭喜BLG夺冠！抽奖 2W现金！关注我并且转发这个动态就可以！'},
                ]}},
            },
        }}}
        share = DynamicShareBase()
        share._fetch_dynamic_detail_item = Mock(return_value=item)
        browser = Mock()
        browser.execute_async_script.return_value = {
            'code': 0,
            'message': '',
            'lottery_id': '430459',
            'lottery_time': 2099999999,
            'status': 0,
            'followed': False,
            'reposted': False,
            'participated': False,
            'need_post': 1,
            'lottery_feed_limit': 1,
            'first_prize_cmt': '2W现金',
        }

        result = share.fetch_official_lottery_notice(
            browser, 'https://www.bilibili.com/opus/1272729050457047049', retries=1
        )

        self.assertTrue(result['confirmed'], result)
        self.assertEqual(result['source'], 'official+text')
        self.assertEqual(result['lottery_id'], '430459')
        self.assertEqual(result['lottery_rule']['required_actions'], ['follow', 'forward'])
        browser.execute_async_script.assert_called_once()

    def test_opus_detail_rich_topic_node_keeps_compact_action_rule(self):
        item = {
            'modules': [
                {'module_type': 'MODULE_TYPE_CONTENT', 'module_content': {
                    'paragraphs': [
                        {'text': {'nodes': [
                            {'type': 'TEXT_NODE_TYPE_WORD', 'word': {
                                'words': '12月8日抽一位董事送科睿帆布袋周边*1 ',
                            }},
                            {'type': 'TEXT_NODE_TYPE_RICH', 'word': None, 'rich': {
                                'type': 'RICH_TEXT_NODE_TYPE_TOPIC',
                                'text': '#关+转+评#',
                                'orig_text': '#关+转+评#',
                            }},
                        ]}},
                    ],
                }},
            ],
        }

        normalized = DynamicShareBase._normalize_dynamic_item(item)
        result = DynamicShareBase.classify_lottery_item(normalized)

        self.assertIn('#关+转+评#', DynamicShareBase._dynamic_item_text(normalized))
        self.assertTrue(result['confirmed'], result)
        self.assertEqual(
            result['required_actions'],
            ['follow', 'comment', 'forward'],
        )

    def test_opus_detail_modules_list_is_normalized_with_text(self):
        item = {
            'modules': [
                {'module_type': 'MODULE_TYPE_TITLE', 'module_title': {
                    'text': '转发抽奖：好龙谷 1/35 古生物 恐象'
                }},
                {'module_type': 'MODULE_TYPE_AUTHOR', 'module_author': {
                    'mid': '386837540',
                    'name': '萌猴爱模玩',
                }},
                {'module_type': 'MODULE_TYPE_CONTENT', 'module_content': {
                    'paragraphs': [
                        {'text': {'nodes': [
                            {'type': 'TEXT_NODE_TYPE_WORD', 'word': {
                                'words': '福利抽奖：好龙谷 1/35 古生物 恐象\n抽奖规则：关注+评论+点赞+转发参与，12月5号开奖。',
                            }},
                        ]}},
                    ],
                }},
            ],
        }

        normalized = DynamicShareBase._normalize_dynamic_item(item)

        self.assertIn('module_dynamic', normalized['modules'])
        self.assertIn('12月5号开奖', DynamicShareBase._dynamic_item_text(normalized))

    def test_opus_page_initial_state_recovers_module_content(self):
        html = (
            '<html><script>window.__INITIAL_STATE__='
            '{"detail":{"id_str":"123","modules":[{"module_type":'
            '"MODULE_TYPE_CONTENT","module_content":{"paragraphs":'
            '[{"text":{"nodes":[{"type":"TEXT_NODE_TYPE_WORD",'
            '"word":{"words":"#互动抽奖# 12月福利 留言+转发 抽一盒"}}]}}]}}]}};'
            '</script></html>'
        )
        response = Mock(status_code=200)
        response.text = html
        session = Mock()
        session.get.return_value = response
        share = DynamicShareBase()
        share._get_readonly_http_session = Mock(return_value=session)
        share._ensure_buvid_cookies = Mock()

        item = share._fetch_opus_page_item_http('123')

        self.assertIsInstance(item, dict)
        self.assertIn('12月福利', DynamicShareBase._dynamic_item_text(item))

    def test_short_primary_text_falls_back_to_longer_opus_text(self):
        browser = Mock()
        browser.current_url = 'https://www.bilibili.com/'
        share = DynamicShareBase()
        share.detail_request_min_seconds = 0
        share.detail_request_max_seconds = 0
        short_item = {'modules': {'module_dynamic': {'desc': {'rich_text_nodes': [
            {'type': 'RICH_TEXT_NODE_TYPE_TEXT', 'text': '短视频预告'},
        ]}}}}
        long_item = {'modules': [{'module_content': {'summary': {'rich_text_nodes': [
            {'type': 'RICH_TEXT_NODE_TYPE_TEXT', 'text': '关注并转发，11月25日抽1位送零食箱。'},
        ]}}}]}
        browser.execute_async_script.side_effect = [
            {'code': 0, 'data': {'item': short_item}},
            {'code': 0, 'data': {'item': long_item}},
        ]

        item = share._fetch_dynamic_detail_item(
            browser, 'https://www.bilibili.com/opus/1271215276335038485'
        )

        self.assertIn('11月25日', share._dynamic_item_text(item))
        self.assertEqual(browser.execute_async_script.call_count, 2)
        self.assertIn('opus/detail', browser.execute_async_script.call_args_list[-1].args[1])

    def test_http_session_installs_buvid_fingerprint(self):
        cookies = Mock()
        cookies.get.return_value = ''
        session = Mock()
        session.cookies = cookies
        response = Mock(status_code=200)
        response.json.return_value = {
            'code': 0,
            'data': {'b_3': 'BUVUD3-VALUE', 'b_4': 'BUVID4-VALUE'},
        }
        session.get.return_value = response
        share = DynamicShareBase()

        share._ensure_buvid_cookies(session)

        self.assertEqual(
            cookies.set.call_args_list,
            [
                unittest.mock.call('buvid3', 'BUVUD3-VALUE', domain='.bilibili.com'),
                unittest.mock.call('buvid4', 'BUVID4-VALUE', domain='.bilibili.com'),
            ],
        )

    def test_http_detail_fallback_parses_item_and_carries_cookies(self):
        browser = Mock()
        browser.get_cookies.return_value = [
            {'name': 'SESSDATA', 'value': 'cookie-value', 'domain': '.bilibili.com', 'path': '/'},
        ]
        response = Mock(status_code=200)
        response.json.return_value = {
            'code': 0,
            'message': '0',
            'data': {'item': {
                'id_str': '123',
                'modules': {'module_dynamic': {'desc': {'text': '关注转发，12月5日抽1位送耳机。'}}},
            }},
        }
        session = Mock()
        session.get.return_value = response
        share = DynamicShareBase()
        share._get_readonly_http_session = Mock(return_value=session)

        item = share._fetch_dynamic_detail_item_http(browser, '123')

        self.assertIsInstance(item, dict)
        self.assertIn('12月5日', DynamicShareBase._dynamic_item_text(item))
        session.cookies.set.assert_called_once_with(
            'SESSDATA', 'cookie-value', domain='.bilibili.com', path='/'
        )
        self.assertEqual(session.get.call_args.kwargs['params'], {'id': '123'})

    def test_http_detail_fallback_retries_intermittent_352(self):
        browser = Mock()
        browser.get_cookies.return_value = []
        failed = Mock(status_code=200)
        failed.json.return_value = {'code': -352, 'message': '-352', 'data': {}}
        ok = Mock(status_code=200)
        ok.json.return_value = {
            'code': 0,
            'message': '0',
            'data': {'item': {'id_str': '123', 'modules': {'module_dynamic': {
                'desc': {'text': '关注转发，12月5日抽1位送耳机。'},
            }}}},
        }
        session = Mock()
        session.get.side_effect = [failed, ok]
        share = DynamicShareBase()
        share._get_readonly_http_session = Mock(return_value=session)

        with patch('service.share_service.share_one_dynamic.time.sleep'):
            item = share._fetch_dynamic_detail_item_http(browser, '123')

        self.assertIsInstance(item, dict)
        self.assertEqual(session.get.call_count, 2)

    def test_http_detail_fallback_rejects_persistent_error_code(self):
        browser = Mock()
        browser.get_cookies.return_value = []
        response = Mock(status_code=200)
        response.json.return_value = {'code': -352, 'message': '-352', 'data': {}}
        session = Mock()
        session.get.return_value = response
        share = DynamicShareBase()
        share._get_readonly_http_session = Mock(return_value=session)

        with patch('service.share_service.share_one_dynamic.time.sleep'):
            self.assertIsNone(share._fetch_dynamic_detail_item_http(browser, '123'))
        self.assertEqual(share.last_api_message, '-352')
        self.assertEqual(session.get.call_count, 3)

    def test_detail_api_falls_back_to_opus_detail_before_giving_up(self):
        browser = Mock()
        browser.execute_async_script.side_effect = [
            {'code': -9999, 'message': '服务系统错误'},
            {'code': 0, 'data': {'item': {
                'id_str': '1271215276335038485',
                'modules': {'module_dynamic': {'desc': {'text': '12月5日抽奖'}}},
            }}},
        ]
        share = DynamicShareBase()
        share.detail_request_min_seconds = 0
        share.detail_request_max_seconds = 0

        result = share._fetch_dynamic_detail_item(
            browser, 'https://www.bilibili.com/opus/1271215276335038485'
        )

        self.assertIsInstance(result, dict)
        self.assertIn('opus/detail', browser.execute_async_script.call_args_list[-1].args[1])
        self.assertEqual(browser.execute_async_script.call_count, 2)

    def test_http_notice_endpoint_flattens_official_payload(self):
        response = Mock(status_code=200)
        response.json.return_value = {
            'code': 0,
            'message': '',
            'data': {
                'lottery_id': 433288,
                'status': 2,
                'lottery_time': 1795882440,
                'need_post': 0,
                'followed': False,
                'reposted': False,
            },
        }
        session = Mock()
        session.get.return_value = response
        share = DynamicShareBase()
        share._get_readonly_http_session = Mock(return_value=session)
        share._ensure_buvid_cookies = Mock()

        result = share._request_lottery_notice_http(
            '1275423966303879172', '1275423966303879172', 1
        )

        self.assertEqual(result['code'], 0)
        self.assertEqual(result['lottery_id'], 433288)
        self.assertEqual(result['need_post'], 0)
        self.assertIn(
            'business_type=1',
            session.get.call_args.args[0],
        )
        self.assertIn(
            'business_id=1275423966303879172',
            session.get.call_args.args[0],
        )

    def test_notice_retries_stop_after_first_system_error(self):
        browser = Mock()
        browser.execute_async_script.return_value = {
            'code': -9999,
            'message': '服务系统错误',
            'lottery_id': '',
            'status': None,
        }
        share = DynamicShareBase()
        share._fetch_dynamic_detail_item = Mock(return_value={
            'modules': {'module_dynamic': {'type': 'ADDITIONAL_TYPE_LOTTERY'}}
        })

        result = share.fetch_official_lottery_notice(
            browser, 'https://www.bilibili.com/opus/123', retries=3
        )

        self.assertFalse(result['confirmed'])
        self.assertTrue(result['retryable'])
        self.assertEqual(result['reason'], 'api_code:-9999')
        self.assertEqual(browser.execute_async_script.call_count, 1)

    def test_detail_fetch_has_hard_timeout(self):
        browser = Mock()
        browser.set_script_timeout.side_effect = Exception('must not change global timeout')
        browser.execute_async_script.return_value = {'timeout': True}
        share = DynamicShareBase()

        result = share._fetch_dynamic_detail_item(
            browser, 'https://www.bilibili.com/opus/123'
        )

        self.assertIsNone(result)
        self.assertIn('setTimeout', browser.execute_async_script.call_args.args[0])

    def test_preverified_deadline_uses_bilibili_timezone(self):
        deadline = datetime.now(SHANGHAI_TZ) + timedelta(hours=1)
        self.assertFalse(DynamicShareBase._is_expired_deadline(deadline))

    def test_naive_db_deadline_is_interpreted_as_shanghai_time(self):
        deadline = datetime(2026, 11, 23, 10, 0)
        now = datetime(2026, 11, 22, 16, 45, tzinfo=timezone.utc)
        self.assertFalse(DynamicShareBase._is_expired_deadline(deadline, now=now))

    def test_plain_text_without_deadline_skips_page_expiry_guess(self):
        share = DynamicShareBase()
        browser = Mock()
        with patch.object(share, 'wait_page_ready'), patch.object(
            share, 'get_dynamic_text', return_value=''
        ), patch.object(share, 'ensure_publish_cookie'), patch.object(
            share, 'resolve_lottery_time'
        ) as resolve:
            share.share_one(
                browser,
                Mock(),
                'https://www.bilibili.com/opus/1272686422850011137',
                'share',
                'comment',
                lottery_kind='plain_text',
                required_actions=[],
            )

        self.assertEqual(share.share_status, 0)
        resolve.assert_not_called()

    def test_preverified_expired_lottery_stops_before_page_time_parsing_or_actions(self):
        share = DynamicShareBase()
        with patch.object(share, 'wait_page_ready'), patch.object(
            share, 'verify_official_lottery', return_value=(True, '')
        ), patch.object(share, 'resolve_lottery_time') as resolve_time, patch.object(
            share, 'click_follow_all'
        ) as click_follow, patch.object(
            share, 'click_like'
        ) as click_like, patch.object(
            share, 'click_share'
        ) as click_share:
            share.share_one(
                Mock(),
                Mock(),
                'https://www.bilibili.com/opus/123',
                'share',
                'comment',
                lottery_end_time='2020-01-01 00:00:00',
            )

        resolve_time.assert_not_called()
        click_follow.assert_not_called()
        click_like.assert_not_called()
        click_share.assert_not_called()
        self.assertEqual(share.share_status, 2)

    def test_reserve_lottery_uses_rid_and_business_type_10(self):
        browser = Mock()
        browser.get_cookies.return_value = [
            {'name': 'bili_jct', 'value': 'csrf-token'},
        ]
        browser.execute_async_script.side_effect = [
            {'code': 0, 'data': {'item': {'modules': {'module_dynamic': {
                'additional': {
                    'reserve': {'rid': '987654321'},
                    'type': 'ADDITIONAL_TYPE_RESERVE',
                },
            }}}}},
            {'code': -9999, 'message': '服务系统错误', 'lottery_id': '', 'status': None},
            {'code': 0, 'message': '', 'lottery_id': '777', 'lottery_time': 2099999999, 'status': 0},
        ]
        share = DynamicShareBase()

        result = share.fetch_official_lottery_notice(
            browser, 'https://www.bilibili.com/opus/1273146113244790787'
        )

        self.assertTrue(result['confirmed'])
        self.assertEqual(result['lottery_id'], '777')
        self.assertEqual(
            result['lottery_rule']['official_reserve_id'], '987654321'
        )
        self.assertIn(
            'web-dynamic/v1/detail',
            browser.execute_async_script.call_args_list[0].args[1],
        )
        self.assertIn(
            'business_type=10', browser.execute_async_script.call_args_list[-1].args[1]
        )
        self.assertIn(
            'business_id=987654321', browser.execute_async_script.call_args_list[-1].args[1]
        )

    def test_verification_does_not_treat_missing_detail_as_non_lottery(self):
        share = DynamicShareBase()
        share._fetch_dynamic_detail_item = Mock(return_value=None)
        result = share.fetch_official_lottery_notice(
            Mock(), 'https://www.bilibili.com/opus/123'
        )
        self.assertFalse(result['confirmed'])
        self.assertTrue(result['retryable'])
        self.assertEqual(result['reason'], 'detail_unavailable')

    def test_empty_detail_recovers_content_text_from_opus_page(self):
        browser = Mock()
        browser.current_url = 'https://www.bilibili.com/opus/123'
        share = DynamicShareBase()
        share._fetch_dynamic_detail_item = Mock(return_value=None)
        share.last_api_reason = 'opus_detail_empty_detail'
        share.last_api_message = ''
        share._recover_opus_content_text = Mock(
            return_value='关注并转发，12月5日抽1位送耳机。'
        )
        share._page_text_with_comments = Mock(return_value='')
        share.get_dynamic_time_metadata = Mock(return_value={})

        result = share.fetch_official_lottery_notice(
            browser, 'https://www.bilibili.com/opus/123'
        )

        self.assertTrue(result['confirmed'], result)
        self.assertEqual(result['source'], 'plain_text')
        self.assertEqual(
            result['lottery_rule']['required_actions'],
            ['follow', 'forward'],
        )
        browser.execute_async_script.assert_not_called()

    def test_dynamic_not_visible_is_excluded_instead_of_retried(self):
        share = DynamicShareBase()
        share._fetch_dynamic_detail_item = Mock(return_value=None)
        share.last_api_reason = 'api_code:4101152'
        share.last_api_message = '动态不可见'

        result = share.fetch_official_lottery_notice(
            Mock(), 'https://www.bilibili.com/opus/1270908237708787713', retries=1
        )

        self.assertFalse(result['confirmed'])
        self.assertFalse(result['retryable'])
        self.assertEqual(result['reason'], 'dynamic_not_visible')
        self.assertEqual(result['api_message'], '动态不可见')

    def test_notice_api_dynamic_not_visible_is_excluded(self):
        browser = Mock()
        browser.execute_async_script.return_value = {
            'code': 4101152,
            'message': '动态不可见',
            'lottery_id': '',
            'status': None,
        }
        share = DynamicShareBase()
        share._fetch_dynamic_detail_item = Mock(return_value={
            'modules': {'module_dynamic': {'type': 'ADDITIONAL_TYPE_LOTTERY'}}
        })

        result = share.fetch_official_lottery_notice(
            browser, 'https://www.bilibili.com/opus/123', retries=3
        )

        self.assertFalse(result['confirmed'])
        self.assertFalse(result['retryable'])
        self.assertEqual(result['reason'], 'dynamic_not_visible')
        self.assertEqual(browser.execute_async_script.call_count, 1)

    def test_notice_api_risk_control_code_stops_without_retry(self):
        browser = Mock()
        browser.execute_async_script.return_value = {
            'code': -352, 'message': '-352', 'lottery_id': '', 'status': None,
        }
        share = DynamicShareBase()
        share._fetch_dynamic_detail_item = Mock(return_value={
            'modules': {'module_dynamic': {'type': 'ADDITIONAL_TYPE_LOTTERY'}}
        })

        result = share.fetch_official_lottery_notice(
            browser, 'https://www.bilibili.com/opus/123', retries=3
        )

        self.assertTrue(result['retryable'])
        self.assertEqual(result['reason'], 'api_code:-352')
        self.assertEqual(browser.execute_async_script.call_count, 1)

    def test_notice_api_invalid_json_is_retryable_transport(self):
        browser = Mock()
        browser.execute_async_script.return_value = {
            'http_status': 200, 'invalid_json': True, 'raw': '<html>',
        }
        share = DynamicShareBase()
        share._fetch_dynamic_detail_item = Mock(return_value={
            'modules': {'module_dynamic': {'type': 'ADDITIONAL_TYPE_LOTTERY'}}
        })

        result = share.fetch_official_lottery_notice(
            browser, 'https://www.bilibili.com/opus/123', retries=1
        )

        self.assertFalse(result['confirmed'])
        self.assertTrue(result['retryable'])
        self.assertEqual(result['reason'], 'invalid_response')

    def test_notice_api_preserves_server_message_for_diagnostics(self):
        browser = Mock()
        browser.execute_async_script.return_value = {
            'code': 4101152, 'message': '稍后再试', 'lottery_id': '', 'status': None,
        }
        share = DynamicShareBase()
        share._fetch_dynamic_detail_item = Mock(return_value={
            'modules': {'module_dynamic': {'type': 'ADDITIONAL_TYPE_LOTTERY'}}
        })

        result = share.fetch_official_lottery_notice(
            browser, 'https://www.bilibili.com/opus/123', retries=1
        )

        self.assertFalse(result['confirmed'])
        self.assertEqual(result['reason'], 'api_code:4101152')
        self.assertEqual(result['api_message'], '稍后再试')

    def test_notice_api_timeout_is_retryable(self):
        browser = Mock()
        share = DynamicShareBase()
        share._fetch_dynamic_detail_item = Mock(return_value={'modules': {'module_dynamic': {'type': 'ADDITIONAL_TYPE_LOTTERY'}}})
        browser.execute_async_script.return_value = {'timeout': True}

        result = share.fetch_official_lottery_notice(
            browser, 'https://www.bilibili.com/opus/123', retries=1
        )

        self.assertFalse(result['confirmed'])
        self.assertTrue(result['retryable'])
        self.assertIn('timeout', result['reason'])

    def test_notice_api_has_short_fetch_timeout(self):
        browser = Mock()
        share = DynamicShareBase()
        share._fetch_dynamic_detail_item = Mock(return_value={'modules': {'module_dynamic': {'type': 'ADDITIONAL_TYPE_LOTTERY'}}})
        browser.execute_async_script.return_value = {'timeout': True}

        result = share.fetch_official_lottery_notice(
            browser, 'https://www.bilibili.com/opus/123', retries=1
        )

        self.assertTrue(result['retryable'])
        self.assertIn('10000', browser.execute_async_script.call_args.args[0])
        self.assertIn('setTimeout', browser.execute_async_script.call_args.args[0])

    def test_relative_weekday_giveaway_is_recognized(self):
        item = {'modules': {'module_dynamic': {'desc': {'rich_text_nodes': [
            {'type': 'RICH_TEXT_NODE_TYPE_TEXT', 'text': '转赞评本条动态，下周五抽取2位，送出周边礼包。'},
        ]}}}}
        result = DynamicShareBase.classify_lottery_item(item)
        self.assertTrue(result['confirmed'])
        self.assertEqual(result['kind'], 'plain_text_lottery')

    def test_required_actions_are_recorded_from_the_rule_text(self):
        item = {'modules': {'module_dynamic': {'desc': {'rich_text_nodes': [
            {'type': 'RICH_TEXT_NODE_TYPE_TEXT', 'text': '关注并转发，评论区留言，11月27日抽3人送出礼包。'},
        ]}}}}
        result = DynamicShareBase.classify_lottery_item(item)
        self.assertTrue(result['confirmed'])
        self.assertEqual(result['action'], 'forward')
        self.assertEqual(result['required_actions'], ['follow', 'comment', 'forward'])

    def test_non_giveaway_social_text_does_not_call_official_notice(self):
        browser = Mock()
        share = DynamicShareBase()
        share._fetch_dynamic_detail_item = Mock(return_value={
            'modules': {'module_dynamic': {
                'desc': {'rich_text_nodes': [
                    {'type': 'RICH_TEXT_NODE_TYPE_TEXT', 'text': '比赛真看爽了吧'},
                ]},
                'major': {'type': 'MAJOR_TYPE_OPUS'},
            }},
        })

        result = share.fetch_official_lottery_notice(
            browser, 'https://www.bilibili.com/opus/123', retries=1
        )

        self.assertFalse(result['confirmed'])
        self.assertFalse(result['retryable'])
        browser.execute_async_script.assert_not_called()

    def test_page_text_helper_loads_comments_before_manual_check(self):
        share = DynamicShareBase()
        browser = Mock()
        first_body = Mock()
        first_body.text = '预约有奖：答题资格'
        comments = Mock()
        second_body = Mock()
        second_body.text = '预约有奖：答题资格'
        manual_body = Mock()
        manual_body.text = '评论区：把截图发在这个视频的评论区，不要发在动态。'
        browser.find_element.side_effect = [
            first_body, comments, second_body, manual_body,
        ]

        with patch('service.share_service.share_one_dynamic.time.sleep'):
            text = share._page_text_with_comments(browser, wait_seconds=1)

        self.assertIn('视频的评论区', text)

    def test_official_notice_opens_current_dynamic_before_manual_page_check(self):
        share = DynamicShareBase()
        item = {'modules': {'module_dynamic': {'desc': {'rich_text_nodes': [
            {'type': 'RICH_TEXT_NODE_TYPE_TEXT', 'text': '预约有奖'},
        ]}}}}
        share._fetch_dynamic_detail_item = Mock(return_value=item)
        share._page_text_with_comments = Mock(return_value='预约有奖')
        browser = Mock()
        browser.current_url = 'https://www.bilibili.com/'

        share.fetch_official_lottery_notice(
            browser, 'https://www.bilibili.com/opus/123', retries=1
        )

        browser.get.assert_called_once_with('https://www.bilibili.com/opus/123')

    def test_page_body_manual_video_comment_blocks_official_notice(self):
        share = DynamicShareBase()
        item = {'modules': {'module_dynamic': {'desc': {'rich_text_nodes': [
            {'type': 'RICH_TEXT_NODE_TYPE_TEXT', 'text': '预约有奖：答题资格'},
        ]}}}}
        share._fetch_dynamic_detail_item = Mock(return_value=item)
        share._has_official_lottery_component = Mock(return_value=True)
        browser = Mock()
        browser.find_element.return_value.text = (
            '评论区：把截图发在这个视频的评论区，不要发在动态，也不要转发动态。'
        )

        result = share.fetch_official_lottery_notice(
            browser, 'https://www.bilibili.com/opus/123', retries=1
        )

        self.assertFalse(result['confirmed'])
        self.assertFalse(result['retryable'])
        self.assertEqual(result['reason'], 'requires_video_comment')
        browser.execute_async_script.assert_not_called()

    def test_video_comment_requirement_is_not_sent_to_official_notice(self):
        share = DynamicShareBase()
        text = (
            '预约有奖 答题资格。把三连和分享成功的截图发在这个视频的评论区，即可参与抽奖。'
            '不要发在动态，也不要转发动态！'
        )
        item = {'modules': {'module_dynamic': {'desc': {'rich_text_nodes': [
            {'type': 'RICH_TEXT_NODE_TYPE_TEXT', 'text': text},
        ]}}}}
        share._fetch_dynamic_detail_item = Mock(return_value=item)
        share._has_official_lottery_component = Mock(return_value=True)
        browser = Mock()

        result = share.fetch_official_lottery_notice(
            browser, 'https://www.bilibili.com/opus/123', retries=1
        )

        self.assertFalse(result['confirmed'])
        self.assertFalse(result['retryable'])
        self.assertEqual(result['reason'], 'requires_video_comment')
        browser.execute_async_script.assert_not_called()

    def test_ambiguous_prize_wording_is_not_auto_confirmed(self):
        item = {'modules': {'module_dynamic': {
            'desc': {'rich_text_nodes': [
                {'type': 'RICH_TEXT_NODE_TYPE_TEXT', 'text': '参与此次抽奖的人可以获得一张无偿呀'},
            ]},
            'major': {'type': 'MAJOR_TYPE_OPUS'},
        }}}
        result = DynamicShareBase.classify_lottery_item(item)
        self.assertFalse(result['confirmed'])
        self.assertIn(result['kind'], ('suspected_giveaway', 'context_or_ad'))

    def test_giveaway_without_action_is_reviewed_not_auto_confirmed(self):
        item = {'modules': {'module_dynamic': {
            'desc': {'rich_text_nodes': [
                {'type': 'RICH_TEXT_NODE_TYPE_TEXT', 'text': '给大伙送点夜宵吧，50份螺丝粉大套装'},
            ]},
            'major': {'type': 'MAJOR_TYPE_OPUS'},
        }}}
        result = DynamicShareBase.classify_lottery_item(item)
        self.assertFalse(result['confirmed'])
        self.assertEqual(result['reason'], 'missing_action')

    def test_incomplete_giveaway_still_exposes_explicit_actions(self):
        item = {'modules': {'module_dynamic': {'desc': {'rich_text_nodes': [
            {'type': 'RICH_TEXT_NODE_TYPE_TEXT', 'text': '关注转发评论即可参加。本次抽奖由舰长支持。'},
        ]}}}}

        result = DynamicShareBase.classify_lottery_item(item)

        self.assertFalse(result['confirmed'])
        self.assertEqual(result['reason'], 'missing_prize')
        self.assertEqual(
            result['required_actions'],
            ['follow', 'comment', 'forward'],
        )

    def test_negative_giveaway_examples_are_rejected(self):
        samples = (
            '抽奖结果公布，恭喜以下3位中奖粉丝，开奖时间11月20日。',
            '抽奖合集更新，上期传送门，本期完。',
            '关注我，优惠券购买链接在商城，限时福利。',
            '直播间预约，直播中，人看过。',
        )
        for text in samples:
            with self.subTest(text=text):
                item = {'modules': {'module_dynamic': {'desc': {'rich_text_nodes': [
                    {'type': 'RICH_TEXT_NODE_TYPE_TEXT', 'text': text},
                ]}}}}
                result = DynamicShareBase.classify_lottery_item(item)
                self.assertFalse(result['confirmed'])

    def test_explicit_no_forward_rule_does_not_require_forward(self):
        item = {'modules': {'module_dynamic': {'desc': {'rich_text_nodes': [
            {'type': 'RICH_TEXT_NODE_TYPE_TEXT', 'text': '关注并评论即可参与，不要转发动态，抽1位送鼠标垫。'},
        ]}}}}

        result = DynamicShareBase.classify_lottery_item(item)

        self.assertTrue(result['confirmed'], result)
        self.assertIn('follow', result['required_actions'])
        self.assertIn('comment', result['required_actions'])
        self.assertNotIn('forward', result['required_actions'])

    def test_video_comment_manual_requirement_is_rejected(self):
        text = (
            '抽复兴号单机测试资格！！抽奖！！！转发主播的视频换更多热度！'
            '直播预约：答题资格！预约有奖：答题资格！*1份。'
            '把三连和分享成功的截图发在这个视频的评论区，即可参与抽奖。'
            '注意！是视频评论区，三连、分享的内容也是针对这一个视频！'
            '不要发在动态，也不要转发动态！'
        )
        item = {'modules': {'module_dynamic': {'desc': {'rich_text_nodes': [
            {'type': 'RICH_TEXT_NODE_TYPE_TEXT', 'text': text},
        ]}}}}

        result = DynamicShareBase.classify_lottery_item(item)

        self.assertFalse(result['confirmed'])
        self.assertEqual(result['reason'], 'requires_video_comment')

    def test_text_giveaway_with_cape_prize_is_confirmed(self):
        item = {'modules': {'module_dynamic': {'desc': {'rich_text_nodes': [
            {'type': 'RICH_TEXT_NODE_TYPE_TEXT', 'text': '【互动抽奖】评论区答对这件神器是海韵什么产品，随机抽三件 ✨秋冬海韵限定Watty斗篷✨给大家。'},
        ]}}}}

        result = DynamicShareBase.classify_lottery_item(item)

        self.assertTrue(result['confirmed'], result)
        self.assertEqual(result['required_actions'], ['comment'])

    def test_product_giveaway_with_nonstandard_short_action_is_confirmed(self):
        item = {'modules': {'module_dynamic': {'desc': {'rich_text_nodes': [
            {'type': 'RICH_TEXT_NODE_TYPE_TEXT', 'text': '点👈，关+转就可以了\n送的是主播准备用来收藏的海斗大赛zynooQ65键盘'},
        ]}}}}
        result = DynamicShareBase.classify_lottery_item(item)
        self.assertTrue(result['confirmed'], result)
        self.assertEqual(result['required_actions'], ['follow', 'forward'])

    def test_giveaway_that_only_requires_replying_in_comments_is_confirmed(self):
        item = {'modules': {'module_dynamic': {'desc': {'rich_text_nodes': [
            {'type': 'RICH_TEXT_NODE_TYPE_TEXT', 'text': '毛到两个雷蛇虎抱枕，挺可爱的，抽给两位同学，评论区留言即可。'},
        ]}}}}
        result = DynamicShareBase.classify_lottery_item(item)
        self.assertTrue(result['confirmed'], result)
        self.assertEqual(result['required_actions'], ['comment'])

    def test_giveaway_without_explicit_action_is_not_auto_confirmed(self):
        item = {'modules': {'module_dynamic': {'desc': {'rich_text_nodes': [
            {'type': 'RICH_TEXT_NODE_TYPE_TEXT', 'text': '毛到两个雷蛇虎抱枕，挺可爱的，抽给两位同学'},
        ]}}}}
        result = DynamicShareBase.classify_lottery_item(item)
        self.assertFalse(result['confirmed'])
        self.assertEqual(result['reason'], 'missing_action')

    def test_ambiguous_giveaway_examples_are_not_auto_confirmed(self):
        samples = (
            '抽奖活动即将开始，敬请期待。',
            '评论区随机掉落一张鼠标垫。',
            '抽奖合集链接，详情见专栏。',
            '关注并转发，奖品稍后公布。',
        )
        for text in samples:
            with self.subTest(text=text):
                item = {'modules': {'module_dynamic': {'desc': {'rich_text_nodes': [
                    {'type': 'RICH_TEXT_NODE_TYPE_TEXT', 'text': text},
                ]}}}}
                result = DynamicShareBase.classify_lottery_item(item)
                self.assertFalse(result['confirmed'])

    def test_short_compressed_giveaway_records_follow_comment_forward(self):
        item = {
            'modules': {'module_dynamic': {'desc': {'rich_text_nodes': [
                {'type': 'RICH_TEXT_NODE_TYPE_TEXT', 'text': '关转评，猜猜价格，11.27 抽一位送外设盲盒。'},
            ]}}},
        }

        result = DynamicShareBase.classify_lottery_item(item)

        self.assertTrue(result['confirmed'])
        self.assertEqual(
            result['required_actions'], ['follow', 'comment', 'forward']
        )

    def test_compressed_giveaway_actions_are_recognized(self):
        samples = (
            ('转赞评本条动态，11月27日抽取2位，送出周边礼包。', 'forward'),
            ('评论区抽1人，11月27日送出机械臂。', 'comment'),
            ('关&转&赞&评本动态，11月27日抽5位送出轴体。', 'forward'),
        )
        for text, action in samples:
            with self.subTest(text=text):
                item = {'modules': {'module_dynamic': {'desc': {'rich_text_nodes': [
                    {'type': 'RICH_TEXT_NODE_TYPE_TEXT', 'text': text},
                ]}}}}
                result = DynamicShareBase.classify_lottery_item(item)
                self.assertTrue(result['confirmed'])
                self.assertEqual(result['action'], action)

    def test_plain_text_giveaway_with_rules_is_confirmed_without_official_component(self):
        item = {
            'modules': {'module_dynamic': {
                'desc': {'rich_text_nodes': [
                    {'type': 'RICH_TEXT_NODE_TYPE_TEXT', 'text': '关注并转发本条动态，12月5日抽取3位粉丝，每人送出一份零食礼包，评论也可参与。'},
                ]},
                'major': {'type': 'MAJOR_TYPE_OPUS'},
            }},
        }
        result = DynamicShareBase.classify_lottery_item(item)
        self.assertEqual(result['action'], 'forward')
        self.assertEqual(result['kind'], 'plain_text_lottery')
        self.assertTrue(result['confirmed'])

    def test_plain_follow_only_giveaway_is_confirmed_as_follow_action(self):
        item = {'modules': {'module_dynamic': {'desc': {'rich_text_nodes': [
            {'type': 'RICH_TEXT_NODE_TYPE_TEXT', 'text': '关注UP主，12月1日抽3人送出周边礼包。'},
        ]}}}}
        result = DynamicShareBase.classify_lottery_item(item)
        self.assertTrue(result['confirmed'])
        self.assertEqual(result['action'], 'follow')

    def test_plain_comment_only_giveaway_is_confirmed_as_comment_action(self):
        item = {'modules': {'module_dynamic': {'desc': {'rich_text_nodes': [
            {'type': 'RICH_TEXT_NODE_TYPE_TEXT', 'text': '在评论区留言，12月1日抽3人送出周边礼包。'},
        ]}}}}
        result = DynamicShareBase.classify_lottery_item(item)
        self.assertTrue(result['confirmed'])
        self.assertEqual(result['action'], 'comment')

    def test_plain_text_giveaway_without_a_concrete_date_is_confirmed(self):
        item = {
            'modules': {'module_dynamic': {
                'desc': {'rich_text_nodes': [
                    {'type': 'RICH_TEXT_NODE_TYPE_TEXT', 'text': '关注并转发，抽取3位粉丝送上礼包。'},
                ]},
                'major': {'type': 'MAJOR_TYPE_OPUS'},
            }},
        }
        result = DynamicShareBase.classify_lottery_item(item)
        self.assertTrue(result['confirmed'])
        self.assertEqual(result['reason'], 'verified_text_rules')
        self.assertEqual(result['required_actions'], ['follow', 'forward'])

    def test_giveaway_need_with_repost_and_prize_is_confirmed(self):
        item = {'modules': {'module_dynamic': {'desc': {'rich_text_nodes': [
            {'type': 'RICH_TEXT_NODE_TYPE_TEXT', 'text': '转发这条动态，并关注UP主，12月1日抽3人送出周边。'},
        ]}, 'major': {'type': 'MAJOR_TYPE_OPUS'}}}}
        result = DynamicShareBase.classify_lottery_item(item)
        self.assertTrue(result['confirmed'])
        self.assertEqual(result['action'], 'forward')

    def test_detail_html_response_is_unknown_not_non_lottery(self):
        browser = Mock()
        browser.execute_async_script.return_value = {
            'error': 'SyntaxError: Unexpected token <'
        }
        share = DynamicShareBase()

        result = share.fetch_official_lottery_notice(
            browser, 'https://www.bilibili.com/opus/123'
        )

        self.assertFalse(result['confirmed'])
        self.assertTrue(result['retryable'])
        self.assertIn('detail', result['reason'])

    def test_real_giveaway_mentioning_follow_me_is_not_filtered_as_ad(self):
        item = {'modules': {'module_dynamic': {'desc': {'rich_text_nodes': [
            {'type': 'RICH_TEXT_NODE_TYPE_TEXT', 'text': (
                '做视频这么久，离不开各位小伙伴的陪伴。福利安排上！抽1位宝子送1个【尼康礼盒】。'
                '开奖时间为11月25日下午17:00。【参与方式】：转发本条动态+评论+关注我，就可以参与抽奖啦！'
            )},
        ]}}}}
        result = DynamicShareBase.classify_lottery_item(item)
        self.assertTrue(result['confirmed'])
        self.assertEqual(result['kind'], 'plain_text_lottery')
        self.assertEqual(result['required_actions'], ['follow', 'comment', 'forward'])

    def test_product_promotion_with_price_is_not_treated_as_giveaway(self):
        item = {'modules': {'module_dynamic': {'desc': {'rich_text_nodes': [
            {'type': 'RICH_TEXT_NODE_TYPE_TEXT', 'text': (
                '🎁首发福利价199送智能充电底座！\n'
                '一块 1.47 寸高清智控屏\n'
                '自研TMR悬浮摇杆 无接触结构 告别漂移磨损\n'
                '有线 / 无线双模式 1000Hz 低延迟回报率\n'
                '解锁属于你的竞技手感'
            )},
        ]}}}}
        result = DynamicShareBase.classify_lottery_item(item)

        self.assertFalse(result['confirmed'], result)
        self.assertEqual(result['kind'], 'context_or_ad')
        self.assertEqual(result['reason'], 'product_promotion')

    def test_real_collection_post_is_still_filtered_as_context(self):
        item = {'modules': {'module_dynamic': {'desc': {'rich_text_nodes': [
            {'type': 'RICH_TEXT_NODE_TYPE_TEXT', 'text': (
                '抽奖合集更新！【置顶抽奖①】开奖日期12.20，奖品为手机。'
                '【置顶抽奖②】开奖日期12.1，奖品为耳机。给up添加特别关注，第一时间收到合集更新通知。'
            )},
        ]}}}}
        result = DynamicShareBase.classify_lottery_item(item)
        self.assertFalse(result['confirmed'])
        self.assertEqual(result['kind'], 'context_or_ad')

    def test_live_giveaway_with_draw_and_prize_is_not_result_notice(self):
        item = {'modules': {'module_dynamic': {'desc': {'rich_text_nodes': [
            {'type': 'RICH_TEXT_NODE_TYPE_TEXT', 'text': (
                '十一月抽奖来了！【关注点赞转发评论抽奖】参与方式：关注+点赞+评论+转发本条动态，即可参与抽奖！'
                '奖品：南卡Clip E耳夹式耳机*1。【开奖日期】2026年11月25日晚上20:00开奖！名单届时也会动态公布！'
            )},
        ]}}}}
        result = DynamicShareBase.classify_lottery_item(item)
        self.assertTrue(result['confirmed'])
        self.assertEqual(result['kind'], 'plain_text_lottery')

    def test_deadline_or_draw_wording_does_not_make_live_giveaway_a_result(self):
        item = {'modules': {'module_dynamic': {'desc': {'rich_text_nodes': [
            {'type': 'RICH_TEXT_NODE_TYPE_TEXT', 'text': (
                '即日起~11月27日14:00关注+评论本条动态，抽5位送【哈根达斯兑换券35元*1】。'
                '11月27日开奖，我们会在评论区公布获奖名单，并私信获奖用户。'
            )},
        ]}}}}
        result = DynamicShareBase.classify_lottery_item(item)
        self.assertTrue(result['confirmed'])
        self.assertEqual(result['required_actions'], ['follow', 'comment'])

    def test_future_winner_announcement_does_not_make_live_giveaway_a_result(self):
        item = {'modules': {'module_dynamic': {'desc': {'rich_text_nodes': [
            {'type': 'RICH_TEXT_NODE_TYPE_TEXT', 'text': (
                '【动态抽奖】11 月 30 日送苹果 iPhone 18 Pro Max 手机 1TB 版。'
                '参与方式：关注，转发、评论、点赞此动态即可。'
                '开奖时间：11 月 30 日，第二天公布中奖名单。'
            )},
        ]}}}}
        result = DynamicShareBase.classify_lottery_item(item)
        self.assertTrue(result['confirmed'], result)
        self.assertTrue(
            {'follow', 'comment', 'like', 'forward'}.issubset(result['required_actions'])
        )

    def test_conditional_prize_return_clause_does_not_make_live_giveaway_a_result(self):
        item = {'modules': {'module_dynamic': {'desc': {'rich_text_nodes': [
            {'type': 'RICH_TEXT_NODE_TYPE_TEXT', 'text': (
                '本期好礼：记忆绵腰靠*10。参与方式：关注并评论。'
                '如奖项已发放，请退回相应奖品。'
            )},
        ]}}}}

        result = DynamicShareBase.classify_lottery_item(item)

        self.assertTrue(result['confirmed'], result)
        self.assertEqual(result['required_actions'], ['follow', 'comment'])

    def test_homophone_forward_comment_shorthand_is_recognized(self):
        item = {'modules': {'module_dynamic': {'desc': {'rich_text_nodes': [
            {'type': 'RICH_TEXT_NODE_TYPE_TEXT', 'text': '【卷+瓶】揪2位爱犬人士各送实体书*1'},
        ]}}}}

        result = DynamicShareBase.classify_lottery_item(item)

        self.assertTrue(result['confirmed'], result)
        self.assertEqual(result['required_actions'], ['comment', 'forward'])

    def test_five_lian_emoji_is_parsed_as_like_comment_forward(self):
        item = {'modules': {'module_dynamic': {'desc': {'rich_text_nodes': [
            {'type': 'RICH_TEXT_NODE_TYPE_TEXT', 'text': (
                '🎁邀请尝鲜🎁 📝：5️⃣连 💬：你喜欢联名零食的哪一个口味？ '
                '⏰：即日起～12月18日15:00 🎁：揪1️⃣只小龙包→联名零食*1箱'
            )},
        ]}}}}
        result = DynamicShareBase.classify_lottery_item(item)
        self.assertTrue(result['confirmed'])
        self.assertEqual(
            sorted(result['required_actions']),
            sorted(['follow', 'comment', 'like', 'favorite', 'forward']),
        )

    def test_collection_with_incidental_forward_comment_instruction_is_rejected(self):
        item = {'modules': {'module_dynamic': {'desc': {'rich_text_nodes': [
            {'type': 'RICH_TEXT_NODE_TYPE_TEXT', 'text': (
                '【给up添加特别关注，可以第一时间收到抽奖合集更新通知哦！】（置顶抽奖可以多多参与）\n'
                '【本专栏点赞到一百五的话，工具人光速去制作新的抽奖合集】\n'
                '【温馨提示：转发加码抽奖，要选择转发并评论哦，而不是评论并转发哦】\n'
                '【置顶抽奖①】开奖日期：12.20 DJI OSMO Pocket 4 一台*1\n'
                '抽奖UP的名字和uid：【王卡卡Ken】、【81437098】\n'
                '【置顶抽奖②】开奖日期：12.1 努比亚手机*1\n'
                '抽奖UP的名字和uid：【测测君】、【2873935】\n'
                '链接在评论区'
            )},
        ]}}}}
        result = DynamicShareBase.classify_lottery_item(item)
        self.assertFalse(result['confirmed'], result)
        self.assertEqual(result['kind'], 'context_or_ad')

    def test_random_select_wording_is_recognized_as_giveaway(self):
        item = {'modules': {'module_dynamic': {'desc': {'rich_text_nodes': [
            {'type': 'RICH_TEXT_NODE_TYPE_TEXT', 'text': (
                '【转发+评论】本动态：\n'
                '爱国者星璨大岚智能中控版机箱（1名）\n'
                'D-COOLING 雪界 DF360 一体水冷（1名）\n'
                '分别从动态/视频评论区随机选出\n'
                '参与方式：关注 评论+点赞+转发这条动态/视频，就能参与！\n'
                '截止时间：2026年12月6日'
            )},
        ]}}}}
        result = DynamicShareBase.classify_lottery_item(item)
        self.assertTrue(result['confirmed'], result)
        self.assertEqual(
            sorted(result['required_actions']),
            sorted(['follow', 'comment', 'like', 'forward']),
        )

    def test_favorite_zang_shorthand_is_recognized(self):
        item = {'modules': {'module_dynamic': {'desc': {'rich_text_nodes': [
            {'type': 'RICH_TEXT_NODE_TYPE_TEXT', 'text': (
                '参与方式：关+赞 + 转 + 藏\n'
                '评论区留言【用相机定格生活，用小黄人照顾日常】\n'
                '活动时间：11月4号-12月5号，随机抽取1位送出【相机】。'
            )},
        ]}}}}
        result = DynamicShareBase.classify_lottery_item(item)
        self.assertTrue(result['confirmed'], result)
        self.assertIn('favorite', result['required_actions'])

    def test_explicit_collect_in_participation_steps_is_recognized(self):
        item = {'modules': {'module_dynamic': {'desc': {'rich_text_nodes': [
            {'type': 'RICH_TEXT_NODE_TYPE_TEXT', 'text': (
                '怎么报名：关注 + 点赞 + 收藏 + 评论「想当体验官」，12.05随机抽1位。'
            )},
        ]}}}}
        result = DynamicShareBase.classify_lottery_item(item)
        self.assertTrue(result['confirmed'])
        self.assertIn('favorite', result['required_actions'])

    def test_one_click_three_lian_requires_like_and_favorite_without_comment(self):
        item = {'modules': {'module_dynamic': {'desc': {'rich_text_nodes': [
            {'type': 'RICH_TEXT_NODE_TYPE_TEXT', 'text': (
                '和柴西聊了超多有意思的旅行奇遇，正该来杯大红袍歇歇脚～ '
                '本期依旧揪1位小伙伴送《多新鲜呐》定制谦茶大红袍礼盒，'
                '出门看风景，喝茶解乏超舒服！记得【关注 + 转发】参与，'
                '别忘了一键三连哦！'
            )},
        ]}}}}
        result = DynamicShareBase.classify_lottery_item(item)
        self.assertTrue(result['confirmed'], result)
        actions = set(result['required_actions'])
        self.assertEqual(actions, {'follow', 'like', 'favorite', 'forward'})

    def test_win_prize_wording_is_recognized_as_giveaway(self):
        item = {'modules': {'module_dynamic': {'desc': {'rich_text_nodes': [
            {'type': 'RICH_TEXT_NODE_TYPE_TEXT', 'text': (
                '点赞、转发并关注官方，评论区聊聊，即有机会赢取：'
                '《极限竞速：地平线 6》尊享版1份、XBOX手柄1份。'
            )},
        ]}}}}
        result = DynamicShareBase.classify_lottery_item(item)
        self.assertTrue(result['confirmed'], result)
        self.assertEqual(
            sorted(result['required_actions']),
            sorted(['follow', 'comment', 'like', 'forward']),
        )

    def test_no_forward_instruction_removes_forward_action(self):
        item = {'modules': {'module_dynamic': {'desc': {'rich_text_nodes': [
            {'type': 'RICH_TEXT_NODE_TYPE_TEXT', 'text': (
                '抽一个价值399元小米手环10Pro，开奖日期：12月31日。'
                '关注我+评论该动态，不需转发！'
            )},
        ]}}}}
        result = DynamicShareBase.classify_lottery_item(item)
        self.assertTrue(result['confirmed'], result)
        self.assertNotIn('forward', result['required_actions'])
        self.assertIn('follow', result['required_actions'])
        self.assertIn('comment', result['required_actions'])

    def test_multiline_draw_card_with_carpet_prize_is_recognized(self):
        item = {'modules': {'module_dynamic': {'desc': {'rich_text_nodes': [
            {'type': 'RICH_TEXT_NODE_TYPE_TEXT', 'text': (
                '自适应追背小弹腰 / Nappa真皮腰托 / 空调座舱 / 石墨烯速热 / 坐垫延长模块/恒温舒适坐感……你想要的，这次都安排上了\n'
                '🆒硬核竞技玩家首选曜黑款、猎鹰款\n'
                '🌟颜值党闭眼冲星紫款\n'
                '❤️要体感持久舒适就选织物款\n\n'
                '👍🏻➕评，评论区抽一位粉丝送出傲风限定地毯\n'
                '#傲风M6新品# #想赢坐傲风# #傲风电竞椅#'
            )},
        ]}}}}

        result = DynamicShareBase.classify_lottery_item(item)

        self.assertTrue(result['confirmed'], result)
        self.assertIn('comment', result['required_actions'])
        self.assertIn('like', result['required_actions'])

    def test_carpet_prize_with_emoji_like_and_comment_is_recognized(self):
        item = {'modules': {'module_dynamic': {'desc': {'rich_text_nodes': [
            {'type': 'RICH_TEXT_NODE_TYPE_TEXT', 'text': (
                '👍🏻➕评，评论区抽一位粉丝送出傲风限定地毯'
            )},
        ]}}}}

        result = DynamicShareBase.classify_lottery_item(item)

        self.assertTrue(result['confirmed'], result)
        self.assertIn('comment', result['required_actions'])
        self.assertIn('like', result['required_actions'])

    def test_brand_prefixed_warm_hand_prize_is_recognized(self):
        item = {'modules': {'module_dynamic': {'desc': {'rich_text_nodes': [
            {'type': 'RICH_TEXT_NODE_TYPE_TEXT', 'text': (
                '关注+转发+评论+点赞，抽一位送中国平安暖手宝，快来参加吧。'
            )},
        ]}}}}

        result = DynamicShareBase.classify_lottery_item(item)

        self.assertTrue(result['confirmed'], result)
        self.assertEqual(
            result['required_actions'],
            ['follow', 'comment', 'like', 'forward'],
        )

    def test_brand_prefixed_mechanical_arm_prize_is_recognized(self):
        item = {'modules': {'module_dynamic': {'desc': {'rich_text_nodes': [
            {'type': 'RICH_TEXT_NODE_TYPE_TEXT', 'text': (
                '关注+评论+点赞+转发，抽4位送AutoFull傲风机械臂，快来参与吧'
            )},
        ]}}}}

        result = DynamicShareBase.classify_lottery_item(item)

        self.assertTrue(result['confirmed'], result)
        self.assertEqual(
            result['required_actions'],
            ['follow', 'comment', 'like', 'forward'],
        )

    def test_compact_action_hashtag_is_not_discarded(self):
        item = {'modules': {'module_dynamic': {'desc': {'rich_text_nodes': [
            {'type': 'RICH_TEXT_NODE_TYPE_TEXT', 'text': (
                '本周显示器推荐：科睿Q50X4\n'
                '#关+转+评#\n'
                '-从评论"科睿Q50X4"中随机抽取一位董事送【科睿帆布袋周边*1】\n'
                '-12月8日开奖抽'
            )},
        ]}}}}

        result = DynamicShareBase.classify_lottery_item(item)

        self.assertTrue(result['confirmed'], result)
        self.assertEqual(
            result['required_actions'],
            ['follow', 'comment', 'forward'],
        )

    def test_spoken_product_name_prompt_is_comment_action(self):
        item = {'modules': {'module_dynamic': {'desc': {'rich_text_nodes': [
            {'type': 'RICH_TEXT_NODE_TYPE_TEXT', 'text': (
                'HKC猎鹰27Q275新品来了。说出这款显示器的名字，'
                '12.10抽一位小伙伴送【HKC周边礼包】'
            )},
        ]}}}}

        result = DynamicShareBase.classify_lottery_item(item)

        self.assertTrue(result['confirmed'], result)
        self.assertEqual(result['required_actions'], ['comment'])

    def test_emoji_engagement_sequence_requires_favorite(self):
        item = {'modules': {'module_dynamic': {'desc': {'rich_text_nodes': [
            {'type': 'RICH_TEXT_NODE_TYPE_TEXT', 'text': (
                '傲风M6 3.0新品倒计时。'
                '❤️+⭐️+💬+🐷 评论区聊聊本次新品你最喜欢哪一种质感，抽4位送傲风机械臂'
            )},
        ]}}}}
        result = DynamicShareBase.classify_lottery_item(item)
        self.assertTrue(result['confirmed'], result)
        self.assertIn('favorite', result['required_actions'])
        self.assertIn('like', result['required_actions'])
        self.assertIn('comment', result['required_actions'])
        self.assertIn('follow', result['required_actions'])

    def test_warning_emoji_with_three_lian_requires_favorite_action(self):
        item = {'modules': {'module_dynamic': {'desc': {'rich_text_nodes': [
            {'type': 'RICH_TEXT_NODE_TYPE_TEXT', 'text': (
                '【转发+评论】本动态：爱国者机箱（1名）\n'
                '分别从动态/视频评论区随机选出\n'
                '参与方式：关注 评论+点赞+转发这条动态/视频\n'
                '注意⚠️：一定要关注并评论+三连+转发，才能成功参与！'
            )},
        ]}}}}
        result = DynamicShareBase.classify_lottery_item(item)
        self.assertTrue(result['confirmed'], result)
        self.assertIn('favorite', result['required_actions'])

    def test_product_star_copy_does_not_add_favorite_action(self):
        item = {'modules': {'module_dynamic': {'desc': {'rich_text_nodes': [
            {'type': 'RICH_TEXT_NODE_TYPE_TEXT', 'text': (
                '来京东购机赠YOYO钉扣表带套装哦~⭐ '
                '关注+评论本条抽粉丝送OPPO数据线'
            )},
        ]}}}}
        result = DynamicShareBase.classify_lottery_item(item)
        self.assertTrue(result['confirmed'])
        self.assertNotIn('favorite', result['required_actions'])

    def test_deadline_after_draw_keyword_wins_over_other_date(self):
        text = (
            '开奖时间：12月30号\n'
            '参与需求：关注，评论转发本条帖子\n'
            '主页还有抽键盘的贴子 12月1号开奖'
        )
        result = DynamicShareBase._parse_plain_text_deadline(
            text, now=datetime(2026, 11, 25)
        )
        self.assertEqual(result, '2026-12-30 23:59:00')

    def test_spaced_chinese_month_day_deadline(self):
        result = DynamicShareBase._parse_plain_text_deadline(
            '12 月 5 日将会抽取 1 位幸运儿',
            now=datetime(2026, 11, 25),
        )
        self.assertEqual(result, '2026-12-05 23:59:00')

    def test_plq_comment_abbreviation_is_parsed_as_comment(self):
        item = {'modules': {'module_dynamic': {'desc': {'rich_text_nodes': [
            {'type': 'RICH_TEXT_NODE_TYPE_TEXT', 'text': (
                '在本条plq💬对腾哥的获奖祝福，11月23日12点随机🤏1位送早餐蛋！'
            )},
        ]}}}}
        result = DynamicShareBase.classify_lottery_item(item)
        self.assertTrue(result['confirmed'])
        self.assertEqual(result['required_actions'], ['comment'])

    def test_giveaway_with_prize_and_date_but_no_action_needs_review(self):
        item = {'modules': {'module_dynamic': {'desc': {'rich_text_nodes': [
            {'type': 'RICH_TEXT_NODE_TYPE_TEXT', 'text': (
                'PS5/Xbox接上领航M8，HDR把霓虹氛围感拉满。11.26抽一位小伙伴送【HKC帆布袋】'
            )},
        ]}}}}
        result = DynamicShareBase.classify_lottery_item(item)
        self.assertFalse(result['confirmed'])
        self.assertEqual(result['reason'], 'missing_action')

    def test_topic_prompt_becomes_comment_action_with_topic_phrase(self):
        text = (
            '强强联合，默契拉满 攻防衔接干脆利落，团战稳住节奏 LEV/AG 4:1 '
            '力克 JDG/GEN 厦门源能国际邀请赛再下一城！ 带话题 #西伯利亚T10#，'
            '为 LEV 加油，揪一位宝送西伯利亚 T10 耳机 x1（颜色版本随机）！'
        )
        item = {'modules': {'module_dynamic': {'desc': {'rich_text_nodes': [
            {'type': 'RICH_TEXT_NODE_TYPE_TEXT', 'text': text},
        ]}}}}

        result = DynamicShareBase.classify_lottery_item(item)

        self.assertTrue(result['confirmed'], result)
        self.assertIn('comment', result['required_actions'])
        self.assertEqual(
            DynamicShareBase.required_comment_phrase(original_texts=[result.get('text')]),
            '#西伯利亚T10#',
        )

    def test_topic_tagged_prize_with_quantity_is_confirmed(self):
        item = {'modules': {'module_dynamic': {'desc': {'rich_text_nodes': [
            {'type': 'RICH_TEXT_NODE_TYPE_TEXT', 'text': (
                '#互动抽奖# 虾米大模王12月福利来啦 [打call] '
                '模寿 先锋级湖中骑士大货一盒 [doge_金箍] '
                '感兴趣的朋友可以留言+转发来试试手气啦'
            )},
        ]}}}}
        result = DynamicShareBase.classify_lottery_item(item)
        self.assertTrue(result['confirmed'], result)
        self.assertEqual(
            sorted(result['required_actions']),
            sorted(['comment', 'forward']),
        )

    def test_ampersand_compact_four_actions_include_comment(self):
        item = {'modules': {'module_dynamic': {'desc': {'rich_text_nodes': [
            {'type': 'RICH_TEXT_NODE_TYPE_TEXT', 'text': '关&转&赞&评本动态，11月25日抽5位送出轴体。'},
        ]}}}}
        result = DynamicShareBase.classify_lottery_item(item)
        self.assertTrue(result['confirmed'])
        self.assertEqual(
            sorted(result['required_actions']),
            sorted(['follow', 'comment', 'like', 'forward']),
        )

    def test_emoji_pig_heart_star_comment_maps_to_social_actions(self):
        item = {'modules': {'module_dynamic': {'desc': {'rich_text_nodes': [
            {'type': 'RICH_TEXT_NODE_TYPE_TEXT', 'text': '参与方式：🐷+❤️+⭐️+💬，11月25日抽1位送耳机。'},
        ]}}}}
        result = DynamicShareBase.classify_lottery_item(item)
        self.assertTrue(result['confirmed'])
        self.assertEqual(
            sorted(result['required_actions']),
            sorted(['follow', 'like', 'comment', 'favorite']),
        )

    def test_compressed_single_character_actions_are_confirmed(self):
        item = {'modules': {'module_dynamic': {'desc': {'rich_text_nodes': [
            {'type': 'RICH_TEXT_NODE_TYPE_TEXT', 'text': (
                'GT3 六连劝，条条对你好 239首发价，新品已发售，速速冲鸭~ 关转赞评，11.25竞妹jiu一宝带走新品GT3！'
            )},
        ]}}}}
        result = DynamicShareBase.classify_lottery_item(item)
        self.assertTrue(result['confirmed'], result)
        self.assertEqual(
            sorted(result['required_actions']),
            sorted(['follow', 'like', 'comment', 'forward']),
        )

    def test_brick_apple_thumb_emoji_maps_to_forward_comment_like(self):
        item = {'modules': {'module_dynamic': {'desc': {'rich_text_nodes': [
            {'type': 'RICH_TEXT_NODE_TYPE_TEXT', 'text': '关注我！🧱🍎👍揪2个宝随机同款'},
        ]}}}}

        result = DynamicShareBase.classify_lottery_item(item)

        self.assertTrue(result['confirmed'], result)
        self.assertEqual(
            result['required_actions'],
            ['follow', 'comment', 'like', 'forward'],
        )

    def test_emoji_and_symbol_compressed_giveaway_actions_are_confirmed(self):
        item = {'modules': {'module_dynamic': {'desc': {'rich_text_nodes': [
            {'type': 'RICH_TEXT_NODE_TYPE_TEXT', 'text': (
                '抓1位幸运玩家🉐 🎁【那个游戏6➕游戏手柄】*1 参与方式：关+赞 + 转+评 活动时间：11.17-11.26'
            )},
        ]}}}}
        result = DynamicShareBase.classify_lottery_item(item)
        self.assertTrue(result['confirmed'], result)
        self.assertEqual(
            sorted(result['required_actions']),
            sorted(['follow', 'like', 'comment', 'forward']),
        )

    def test_book_giveaway_with_follow_and_forward_is_confirmed(self):
        item = {'modules': {'module_dynamic': {'desc': {'rich_text_nodes': [
            {'type': 'RICH_TEXT_NODE_TYPE_TEXT', 'text': (
                '以防你不知道《地图谜案》中文版引进了 关注+转发此动态，抽3位送出《地图谜案》一本～'
            )},
        ]}}}}
        result = DynamicShareBase.classify_lottery_item(item)
        self.assertTrue(result['confirmed'])
        self.assertEqual(result['required_actions'], ['follow', 'forward'])

    def test_real_pocket_prize_word_is_recognized(self):
        item = {'modules': {'module_dynamic': {'desc': {'rich_text_nodes': [
            {'type': 'RICH_TEXT_NODE_TYPE_TEXT', 'text': '恭喜BLG夺冠！给大家抽一台Pocket4助助兴！参与方式：关注+转发+评论本条动态。'},
        ]}}}}
        result = DynamicShareBase.classify_lottery_item(item)
        self.assertTrue(result['has_prize'])
        self.assertTrue(result['confirmed'])

    def test_real_bracket_product_prize_is_recognized(self):
        item = {'modules': {'module_dynamic': {'desc': {'rich_text_nodes': [
            {'type': 'RICH_TEXT_NODE_TYPE_TEXT', 'text': '<转发+关注>抽1个【来酷笔记本支架】'},
        ]}}}}
        result = DynamicShareBase.classify_lottery_item(item)
        self.assertTrue(result['has_prize'])
        self.assertTrue(result['confirmed'])

    def test_four_action_slang_and_pocket_book_prize_is_confirmed(self):
        item = {'modules': {'module_dynamic': {'desc': {'rich_text_nodes': [
            {'type': 'RICH_TEXT_NODE_TYPE_TEXT', 'text': '（此条有抽奖，卷管赞平4连揪1宝子迪士尼袖珍书！）'},
        ]}}}}
        result = DynamicShareBase.classify_lottery_item(item)
        self.assertTrue(result['confirmed'], result)
        self.assertTrue({'follow', 'like', 'comment', 'forward'}.issubset(result['required_actions']))

    def test_four_action_slang_and_new_book_prize_is_confirmed(self):
        item = {'modules': {'module_dynamic': {'desc': {'rich_text_nodes': [
            {'type': 'RICH_TEXT_NODE_TYPE_TEXT', 'text': '（此条有抽奖，卷管赞平4连揪1宝子看新书啦！）'},
        ]}}}}
        result = DynamicShareBase.classify_lottery_item(item)
        self.assertTrue(result['confirmed'], result)
        self.assertTrue({'follow', 'like', 'comment', 'forward'}.issubset(result['required_actions']))

    def test_comment_number_prompt_is_confirmed_as_comment_action(self):
        item = {'modules': {'module_dynamic': {'desc': {'rich_text_nodes': [
            {'type': 'RICH_TEXT_NODE_TYPE_TEXT', 'text': '在工位的扣 1，在罪恶城的扣 2，在工位但魂在罪恶城的扣 3。11.26抽一位小伙伴送【HKC帆布袋】'},
        ]}}}}
        result = DynamicShareBase.classify_lottery_item(item)
        self.assertTrue(result['confirmed'], result)
        self.assertEqual(result['required_actions'], ['comment'])

    def test_audio_ad_copy_does_not_count_as_giveaway(self):
        item = {'modules': {'module_dynamic': {'desc': {'rich_text_nodes': [
            {'type': 'RICH_TEXT_NODE_TYPE_TEXT', 'text': '🎵 抽到了别浪费：用傲希音响放这张原声，杜比全景声一开。🐷+❤️+⭐️+💬 评论区聊聊吧。'},
        ]}}}}
        result = DynamicShareBase.classify_lottery_item(item)
        self.assertFalse(result['confirmed'])
        self.assertNotEqual(result['kind'], 'plain_text_lottery')

    def test_explicit_collect_and_comment_requires_both_actions(self):
        item = {'modules': {'module_dynamic': {'desc': {'rich_text_nodes': [
            {'type': 'RICH_TEXT_NODE_TYPE_TEXT', 'text': '名流趣味答题福利上线～在评论区写下答案，完成点赞、收藏、转发三连，随机揪 2 位答对的宝子，赠送名流粉 MO 003！'},
        ]}}}}
        result = DynamicShareBase.classify_lottery_item(item)
        self.assertTrue(result['confirmed'])
        actions = set(result['required_actions'])
        self.assertTrue({'like', 'favorite', 'comment', 'forward'}.issubset(actions), actions)

    def test_explicit_like_comment_forward_set_requires_all_three_actions(self):
        item = {'modules': {'module_dynamic': {'desc': {'rich_text_nodes': [
            {'type': 'RICH_TEXT_NODE_TYPE_TEXT', 'text': '在评论区写下答案，完成点赞、收藏、转发三连，随机揪 2 位答对的宝子，赠送名流粉 MO 003！'},
        ]}}}}
        result = DynamicShareBase.classify_lottery_item(item)
        self.assertTrue(result['confirmed'])
        actions = set(result['required_actions'])
        self.assertTrue({'like', 'comment', 'forward'}.issubset(actions), actions)

    def test_draw_and_gift_without_interaction_is_not_forward_eligible(self):
        item = {'modules': {'module_dynamic': {'desc': {'rich_text_nodes': [
            {'type': 'RICH_TEXT_NODE_TYPE_TEXT', 'text': '抽取5位幸运小伙伴，每人赠送随机卡，截止下周六。'},
        ]}}}}
        result = DynamicShareBase.classify_lottery_item(item)
        self.assertFalse(result['confirmed'])
        self.assertEqual(result['reason'], 'missing_action')
        self.assertFalse(result['has_action'])
        self.assertTrue(result['has_prize'])

    def test_giveaway_with_unknown_prize_noun_but_explicit_actions_is_confirmed(self):
        item = {'modules': {'module_dynamic': {'desc': {'rich_text_nodes': [
            {'type': 'RICH_TEXT_NODE_TYPE_TEXT', 'text': (
                '关注+转发+评论，12月15日开奖，一等奖【运动水壶吨吨桶】，二等奖【京东卡50元】。'
            )},
        ]}}}}
        result = DynamicShareBase.classify_lottery_item(item)
        self.assertTrue(result['confirmed'])
        self.assertEqual(result['required_actions'], ['follow', 'comment', 'forward'])

    def test_giveaway_result_announcement_is_not_participable(self):
        item = {
            'modules': {'module_dynamic': {
                'desc': {'rich_text_nodes': [
                    {'type': 'RICH_TEXT_NODE_TYPE_TEXT', 'text': '上次抽奖中奖名单公布，恭喜以下3位粉丝，开奖时间11月20日。'},
                ]},
                'major': {'type': 'MAJOR_TYPE_OPUS'},
            }},
        }
        result = DynamicShareBase.classify_lottery_item(item)
        self.assertFalse(result['confirmed'])
        self.assertEqual(result['kind'], 'result_or_notice')

    def test_image_only_draw_without_text_is_excluded_without_notice(self):
        item = {
            'type': 'DYNAMIC_TYPE_DRAW',
            'modules': {'module_dynamic': {
                'desc': None,
                'major': {'type': 'MAJOR_TYPE_DRAW', 'draw': {'id': '418042176', 'items': [{'src': 'x.jpg'}]}},
            }},
        }
        browser = Mock()
        share = DynamicShareBase()
        share._fetch_dynamic_detail_item = Mock(return_value=item)
        share._page_text_with_comments = Mock(return_value='')
        share._restore_draw_text_from_page = Mock(return_value=False)

        result = share.fetch_official_lottery_notice(
            browser, 'https://www.bilibili.com/opus/1279047028919238709'
        )

        self.assertFalse(result['confirmed'])
        self.assertFalse(result['retryable'])
        self.assertEqual(result['reason'], 'image_only_draw')
        browser.execute_async_script.assert_not_called()

    def test_collection_post_is_excluded_without_official_notice_call(self):
        item = {'modules': {'module_dynamic': {
            'desc': {'rich_text_nodes': [
                {'type': 'RICH_TEXT_NODE_TYPE_TEXT', 'text': (
                    '【官方抽奖合集】本专栏点赞到一百五的话会更新新的抽奖合集。'
                    '【置顶抽奖】抽奖UP的名字和uid：【某UP】、【123456】，'
                    '奖品是手机*1，开奖日期12.20。'
                )},
            ]},
            'major': {'type': 'MAJOR_TYPE_OPUS'},
        }}}
        browser = Mock()
        share = DynamicShareBase()
        share._fetch_dynamic_detail_item = Mock(return_value=item)
        share._page_text_with_comments = Mock(return_value='')

        result = share.fetch_official_lottery_notice(
            browser, 'https://www.bilibili.com/opus/1277152888202723365'
        )

        self.assertFalse(result['confirmed'])
        self.assertFalse(result['retryable'])
        self.assertEqual(result['reason'], 'collection_or_ad')
        browser.execute_async_script.assert_not_called()

    def test_missing_action_non_official_post_is_not_retried_forever(self):
        item = {'modules': {'module_dynamic': {'desc': {'rich_text_nodes': [
            {'type': 'RICH_TEXT_NODE_TYPE_TEXT', 'text': (
                '税务师出分啦！报分接好运啦！抽专属好运签｜现金券随机掉落，'
                '报分单科第1名｜赢5年黄金会员卡'
            )},
        ]}}}}
        browser = Mock()
        browser.execute_async_script.return_value = {
            'code': -9999,
            'message': '服务系统错误',
            'lottery_id': '',
            'status': None,
        }
        share = DynamicShareBase()
        share._fetch_dynamic_detail_item = Mock(return_value=item)
        share._page_text_with_comments = Mock(return_value='')

        result = share.fetch_official_lottery_notice(
            browser, 'https://www.bilibili.com/opus/1280134072276877328'
        )

        self.assertFalse(result['confirmed'])
        self.assertFalse(result['retryable'])
        self.assertEqual(result['reason'], 'no_executable_action')

    def test_incomplete_text_giveaway_checks_official_notice_before_review(self):
        browser = Mock()
        browser.execute_async_script.return_value = {
            'code': -9999,
            'message': '服务系统错误',
            'lottery_id': '',
            'status': None,
        }
        share = DynamicShareBase()
        share._fetch_dynamic_detail_item = Mock(return_value={
            'modules': {'module_dynamic': {
                'desc': {'rich_text_nodes': [
                    {'type': 'RICH_TEXT_NODE_TYPE_TEXT', 'text': '关注转发评论参与抽奖'},
                ]},
                'major': {'type': 'MAJOR_TYPE_OPUS'},
            }},
        })

        result = share.fetch_official_lottery_notice(
            browser, 'https://www.bilibili.com/opus/123'
        )

        self.assertFalse(result['confirmed'])
        self.assertTrue(result['retryable'])
        self.assertEqual(result['reason'], 'api_code:-9999')
        browser.execute_async_script.assert_called_once()

    def test_deadline_is_parsed_from_numbered_chinese_giveaway_time(self):
        self.assertEqual(
            DynamicShareBase._parse_plain_text_deadline(
                '小金将在11月27日抽5个小可爱送出京东卡'
            ),
            '2026-11-27 23:59:00',
        )

    def test_explicit_month_only_activity_uses_month_end(self):
        text = '小驰的10月影驰日抽奖来啦，关注并转发此动态参与。'
        result = DynamicShareBase().parse_expire_date(
            text, publish_time=datetime(2026, 10, 1)
        )
        self.assertIsNotNone(result)
        self.assertEqual(result.date().isoformat(), '2026-10-31')

    def test_video_coin_requirement_is_recorded_when_explicit(self):
        item = {'modules': {'module_dynamic': {'desc': {'rich_text_nodes': [
            {'type': 'RICH_TEXT_NODE_TYPE_TEXT', 'text': '关注并转发+评论本动态，视频需投币。11月28日抽一位送耳机。'},
        ]}}}}
        result = DynamicShareBase.classify_lottery_item(item)
        self.assertTrue(result['confirmed'], result)
        self.assertIn('coin', result['required_actions'])

    def test_empty_non_draw_api_body_is_recovered_from_opus_content(self):
        share = DynamicShareBase()
        item = {'modules': {'module_dynamic': {'desc': None}}}
        share._fetch_dynamic_detail_item = Mock(return_value=item)
        share.wait_page_ready = Mock()
        share.get_dynamic_text = Mock(return_value='')
        page_content = Mock()
        page_content.get_attribute.return_value = (
            '关注并转发，11月28日抽一位送耳机。'
        )
        browser = Mock()
        browser.current_url = 'https://www.bilibili.com/'
        browser.find_elements.return_value = [page_content]
        browser.execute_async_script = Mock()

        result = share.fetch_official_lottery_notice(
            browser, 'https://www.bilibili.com/opus/1274109860959485957', retries=1
        )

        browser.get.assert_called_once_with('https://www.bilibili.com/opus/1274109860959485957')
        self.assertTrue(result['confirmed'], result)
        self.assertEqual(result['source'], 'plain_text')
        browser.execute_async_script.assert_not_called()

    def test_empty_draw_api_body_is_recovered_from_dynamic_page(self):
        share = DynamicShareBase()
        item = {'modules': {'module_dynamic': {
            'desc': None,
            'major': {'type': 'MAJOR_TYPE_DRAW'},
        }}}
        share._fetch_dynamic_detail_item = Mock(return_value=item)
        share.wait_page_ready = Mock()
        share.get_dynamic_text = Mock(return_value=(
            '关注并转发+评论本动态，视频需投币。11月28日抽一位送耳机。'
        ))
        browser = Mock()
        browser.current_url = 'https://www.bilibili.com/'
        browser.execute_async_script = Mock()

        result = share.fetch_official_lottery_notice(
            browser, 'https://www.bilibili.com/opus/1272294086184796176', retries=1
        )

        browser.get.assert_called_once_with('https://www.bilibili.com/opus/1272294086184796176')
        self.assertEqual(result['reason'], 'requires_coin')
        browser.execute_async_script.assert_not_called()

    def test_coin_requirement_is_not_auto_executed(self):
        share = DynamicShareBase()
        item = {'modules': {'module_dynamic': {
            'desc': {'rich_text_nodes': [
                {'type': 'RICH_TEXT_NODE_TYPE_TEXT', 'text': '关注并转发+评论本动态，视频需投币。11月28日抽一位送耳机。'},
            ]},
            'additional': {'reserve': {'rid': '123'}, 'type': 'ADDITIONAL_TYPE_RESERVE'},
        }}}
        share._fetch_dynamic_detail_item = Mock(return_value=item)
        browser = Mock()

        result = share.fetch_official_lottery_notice(
            browser, 'https://www.bilibili.com/opus/1272294086184796176', retries=1
        )

        self.assertFalse(result['confirmed'])
        self.assertFalse(result['retryable'])
        self.assertEqual(result['reason'], 'requires_coin')
        browser.execute_async_script.assert_not_called()

    def test_question_prompt_for_display_parameters_is_comment_action(self):
        item = {'modules': {'module_dynamic': {'desc': {'rich_text_nodes': [
            {'type': 'RICH_TEXT_NODE_TYPE_TEXT', 'text': '说说这块屏最吸引你的点。11.16抽一位小伙伴送【HKC精美周边】'},
        ]}}}}
        result = DynamicShareBase.classify_lottery_item(item)
        self.assertTrue(result['confirmed'], result)
        self.assertEqual(result['required_actions'], ['comment'])

    def test_question_prompt_for_product_preference_is_comment_action(self):
        item = {'modules': {'module_dynamic': {'desc': {'rich_text_nodes': [
            {'type': 'RICH_TEXT_NODE_TYPE_TEXT', 'text': '你挑显示器，最先看哪个参数？是尺寸、刷新率还是色域？11.24抽一个小伙伴送【HKC限定周边】'},
        ]}}}}
        result = DynamicShareBase.classify_lottery_item(item)
        self.assertTrue(result['confirmed'], result)
        self.assertEqual(result['required_actions'], ['comment'])

    def test_hashtags_do_not_create_social_actions(self):
        item = {'modules': {'module_dynamic': {'desc': {'rich_text_nodes': [
            {'type': 'RICH_TEXT_NODE_TYPE_TEXT', 'text': '老规矩～11月27日揪10位得同款 #转发抽奖# #互动抽奖#'},
        ]}}}}
        result = DynamicShareBase.classify_lottery_item(item)
        self.assertFalse(result['confirmed'], result)
        self.assertEqual(result['reason'], 'missing_action')

    def test_hashtags_do_not_add_actions_to_explicit_follow_rule(self):
        item = {'modules': {'module_dynamic': {'desc': {'rich_text_nodes': [
            {'type': 'RICH_TEXT_NODE_TYPE_TEXT', 'text': '关注我，11月27日揪10位得同款 #转发抽奖# #互动抽奖#'},
        ]}}}}
        result = DynamicShareBase.classify_lottery_item(item)
        self.assertTrue(result['confirmed'], result)
        self.assertEqual(result['required_actions'], ['follow'])

    def test_hashtag_forward_does_not_expand_explicit_actions_to_three_lian(self):
        item = {'modules': {'module_dynamic': {'desc': {'rich_text_nodes': [
            {'type': 'RICH_TEXT_NODE_TYPE_TEXT', 'text': '关注+点赞+评论，11月27日揪10位得同款 #转发抽奖#'},
        ]}}}}
        result = DynamicShareBase.classify_lottery_item(item)
        self.assertTrue(result['confirmed'], result)
        self.assertEqual(result['required_actions'], ['follow', 'comment', 'like'])

    def test_live_comment_prompt_and_mouse_prize_is_confirmed(self):
        item = {'modules': {'module_dynamic': {'desc': {'rich_text_nodes': [
            {'type': 'RICH_TEXT_NODE_TYPE_TEXT', 'text': (
                '线上抽奖｜聊聊你最喜欢的坦克 12月1日开奖，'
                'LunaFury 鼠标｜1位，每人1只'
            )},
        ]}}}}
        result = DynamicShareBase.classify_lottery_item(item)
        self.assertTrue(result['confirmed'], result)
        self.assertIn('comment', result['required_actions'])

    def test_generic_gift_phrase_counts_as_prize(self):
        item = {'modules': {'module_dynamic': {'desc': {'rich_text_nodes': [
            {'type': 'RICH_TEXT_NODE_TYPE_TEXT', 'text': (
                '赞转评+关注 抽送 PANDAER 好礼一份'
            )},
        ]}}}}
        result = DynamicShareBase.classify_lottery_item(item)
        self.assertTrue(result['confirmed'], result)
        self.assertEqual(result['required_actions'], ['follow', 'comment', 'like', 'forward'])

    def test_lucky_grand_prize_counts_as_prize(self):
        item = {'modules': {'module_dynamic': {'desc': {'rich_text_nodes': [
            {'type': 'RICH_TEXT_NODE_TYPE_TEXT', 'text': (
                '关注➕转发本条动态 一起参与每月一号由Up主 @戎震 为您抽出的幸运大奖！'
            )},
        ]}}}}
        result = DynamicShareBase.classify_lottery_item(item)
        self.assertTrue(result['confirmed'], result)
        self.assertEqual(result['required_actions'], ['follow', 'forward'])

    def test_pillow_product_counts_as_prize(self):
        item = {'modules': {'module_dynamic': {'desc': {'rich_text_nodes': [
            {'type': 'RICH_TEXT_NODE_TYPE_TEXT', 'text': (
                '抽10位幸运观众，每人送1份蓝盒子枕中枕N3。'
                '参与方式：关注，并转发本动态'
            )},
        ]}}}}
        result = DynamicShareBase.classify_lottery_item(item)
        self.assertTrue(result['confirmed'], result)
        self.assertIn('forward', result['required_actions'])

    def test_past_round_list_mention_does_not_block_current_draw(self):
        item = {'modules': {'module_dynamic': {'desc': {'rich_text_nodes': [
            {'type': 'RICH_TEXT_NODE_TYPE_TEXT', 'text': (
                '抽奖奖品：抱枕、T恤、雨伞和鼠标垫，抽奖方式：关注+点赞+评论，'
                '开奖时间：12月12日，上期抽奖名单已公布。'
            )},
        ]}}}}
        result = DynamicShareBase.classify_lottery_item(item)
        self.assertTrue(result['confirmed'], result)
        self.assertEqual(result['required_actions'], ['follow', 'comment', 'like'])

    def test_future_result_livestream_is_not_result_notice(self):
        item = {'modules': {'module_dynamic': {'desc': {'rich_text_nodes': [
            {'type': 'RICH_TEXT_NODE_TYPE_TEXT', 'text': (
                '关注+评论+转发此动态，参与抽奖送Switch掌机。'
                '本次抽奖会在全程直播，接受大家监督抽奖结果。'
            )},
        ]}}}}
        result = DynamicShareBase.classify_lottery_item(item)
        self.assertTrue(result['confirmed'], result)
        self.assertEqual(result['required_actions'], ['follow', 'comment', 'forward'])

    def test_accessory_calendar_prize_is_recognized(self):
        item = {'modules': {'module_dynamic': {'desc': {'rich_text_nodes': [
            {'type': 'RICH_TEXT_NODE_TYPE_TEXT', 'text': '评论区留下你的猜测，将随机抽5人送出「亚克力万年历」'},
        ]}}}}
        result = DynamicShareBase.classify_lottery_item(item)
        self.assertTrue(result['confirmed'], result)
        self.assertEqual(result['required_actions'], ['comment'])

    def test_cream_prize_is_recognized(self):
        item = {'modules': {'module_dynamic': {'desc': {'rich_text_nodes': [
            {'type': 'RICH_TEXT_NODE_TYPE_TEXT', 'text': '关注本喵并转发+评论这条动态，本喵将选出一位b友送出适乐肤单罐C霜'},
        ]}}}}
        result = DynamicShareBase.classify_lottery_item(item)
        self.assertTrue(result['confirmed'], result)
        self.assertTrue({'follow', 'comment', 'forward'}.issubset(result['required_actions']))

    def test_character_outfit_prize_and_turn_follow_comment_is_recognized(self):
        item = {'modules': {'module_dynamic': {'desc': {'rich_text_nodes': [
            {'type': 'RICH_TEXT_NODE_TYPE_TEXT', 'text': '转关评，抽6位送 鼠鼠滑雪大冒险 个性装扮1套'},
        ]}}}}
        result = DynamicShareBase.classify_lottery_item(item)
        self.assertTrue(result['confirmed'], result)
        self.assertTrue({'follow', 'comment', 'forward'}.issubset(result['required_actions']))

    def test_bracketed_book_title_counts_as_prize(self):
        item = {'modules': {'module_dynamic': {'desc': {'rich_text_nodes': [
            {'type': 'RICH_TEXT_NODE_TYPE_TEXT', 'text': '点赞评论转发随机抽一名。乔剑《WorkBuddy实战》'},
        ]}}}}
        result = DynamicShareBase.classify_lottery_item(item)
        self.assertTrue(result['confirmed'], result)
        self.assertTrue({'comment', 'like', 'forward'}.issubset(result['required_actions']))

    def test_bracketed_book_title_before_draw_verb_counts_as_prize(self):
        item = {'modules': {'module_dynamic': {'desc': {'rich_text_nodes': [
            {'type': 'RICH_TEXT_NODE_TYPE_TEXT', 'text': (
                '乔剑《WorkBuddy实战》从入门到交付。'
                '点赞评论转发随机抽一名。'
            )},
        ]}}}}
        result = DynamicShareBase.classify_lottery_item(item)
        self.assertTrue(result['confirmed'], result)
        self.assertTrue({'comment', 'like', 'forward'}.issubset(result['required_actions']))

    def test_follower_eligibility_is_recognized_as_follow_action(self):
        item = {'modules': {'module_dynamic': {'desc': {'rich_text_nodes': [
            {'type': 'RICH_TEXT_NODE_TYPE_TEXT', 'text': (
                '十万粉抽奖活动，只要你是我的粉丝都可以参与抽奖喔~ '
                '一等奖：机械键盘 x1'
            )},
        ]}}}}
        result = DynamicShareBase.classify_lottery_item(item)
        self.assertTrue(result['confirmed'], result)
        self.assertEqual(result['required_actions'], ['follow'])

    def test_past_draw_mention_does_not_block_current_giveaway(self):
        item = {'modules': {'module_dynamic': {'desc': {'rich_text_nodes': [
            {'type': 'RICH_TEXT_NODE_TYPE_TEXT', 'text': '转发+关注+评论11月28号开奖，送出品牌玩偶+帆布袋+徽章。往期皆已开奖寄出。'},
        ]}}}}
        result = DynamicShareBase.classify_lottery_item(item)
        self.assertTrue(result['confirmed'], result)
        self.assertTrue({'follow', 'comment', 'forward'}.issubset(result['required_actions']))

    def test_roundup_talk_copy_does_not_add_comment_action(self):
        item = {'modules': {'module_dynamic': {'desc': {'rich_text_nodes': [
            {'type': 'RICH_TEXT_NODE_TYPE_TEXT', 'text': '聊聊本期播客，转+关抽两位送抱枕。'},
        ]}}}}
        result = DynamicShareBase.classify_lottery_item(item)
        self.assertTrue(result['confirmed'])
        self.assertNotIn('comment', result['required_actions'])
        self.assertEqual(result['required_actions'], ['follow', 'forward'])

    def test_plain_text_deadline_parses_dot_date_before_chinese_draw_count(self):
        result = DynamicShareBase._parse_plain_text_deadline(
            '说说这块屏最吸引你的点。11.16抽一位小伙伴送【HKC精美周边】',
            now=datetime(2026, 11, 10),
        )
        self.assertEqual(result, '2026-11-16 23:59:00')

    def test_plain_text_deadline_parses_dot_date_with_day_suffix(self):
        result = DynamicShareBase._parse_plain_text_deadline(
            '开奖时间：11.28日',
            now=datetime(2026, 11, 20),
        )
        self.assertEqual(result, '2026-11-28 23:59:00')

    def test_plain_text_deadline_parses_chinese_year_month_time(self):
        result = DynamicShareBase._parse_plain_text_deadline(
            '开奖时间：2026年12月15日下午18:00',
            now=datetime(2026, 11, 20),
        )
        self.assertEqual(result, '2026-12-15 18:00:00')

    def test_draw_song_wording_with_date_is_parsed(self):
        text = '关注并转发本动态，我们将于11月16日抽送以下周边。'
        result = DynamicShareBase().parse_expire_date(
            text, publish_time=datetime(2026, 11, 1)
        )
        self.assertIsNotNone(result)
        self.assertEqual(result.date().isoformat(), '2026-11-16')

    def test_publish_date_is_not_used_as_deadline_without_draw_wording(self):
        text = (
            '蔚来_NIO 2026年11月20日 18:32 川西山河，自有一番辽阔气象。'
            '关注并转发，评论区分享，我们将抽取1位朋友送出随行杯。'
        )
        self.assertIsNone(
            DynamicShareBase().parse_expire_date(
                text, publish_time=datetime(2026, 11, 20, 8, 32)
            )
        )

    def test_one_month_after_publish_is_relative_deadline(self):
        result = DynamicShareBase().parse_expire_date(
            '参与方式：关注并转发，一个月后开奖。',
            publish_time=datetime(2026, 10, 25, 11, 18),
        )
        self.assertIsNotNone(result)
        self.assertEqual(result.date().isoformat(), '2026-11-25')

    def test_plain_text_deadline_parses_month_only_activity(self):
        result = DynamicShareBase._parse_plain_text_deadline(
            '小驰的10月影驰日抽奖来啦，关注并转发。',
            now=datetime(2026, 10, 1),
        )
        self.assertEqual(result, '2026-10-31 23:59:00')

    def test_plain_text_deadline_parses_one_month_after(self):
        result = DynamicShareBase._parse_plain_text_deadline(
            '参与方式：关注并转发，一个月后开奖。',
            now=datetime(2026, 10, 25, 11, 18, tzinfo=SHANGHAI_TZ),
        )
        self.assertEqual(result, '2026-11-25 23:59:00')

    def test_plain_text_deadline_parses_next_friday(self):
        result = DynamicShareBase._parse_plain_text_deadline(
            '转赞评本条动态，下周五抽取两名幸运小伙伴。',
            now=datetime(2026, 11, 16, 8, 45, tzinfo=SHANGHAI_TZ),
        )
        self.assertEqual(result, '2026-11-27 23:59:00')

    def test_next_friday_relative_deadline_is_future_from_publish(self):
        text = '转赞评本条动态，下周五抽取两名幸运小伙伴。'
        result = DynamicShareBase().parse_expire_date(
            text, publish_time=datetime(2026, 11, 16)
        )
        self.assertIsNotNone(result)
        self.assertEqual(result.date().isoformat(), '2026-11-27')

    def test_this_friday_relative_deadline_is_current_week(self):
        text = '转赞评本条动态，本周五抽取两名幸运小伙伴。'
        result = DynamicShareBase().parse_expire_date(
            text, publish_time=datetime(2026, 11, 16)
        )
        self.assertIsNotNone(result)
        self.assertEqual(result.date().isoformat(), '2026-11-20')

    def test_plain_text_deadline_parses_activity_range_end(self):
        result = DynamicShareBase._parse_plain_text_deadline(
            '活动时间：10月2日-11月16日 上午10:00，关注并转发抽1台手机。',
            now=datetime(2026, 10, 2, tzinfo=SHANGHAI_TZ),
        )
        self.assertEqual(result, '2026-11-16 10:00:00')

    def test_range_activity_end_date_is_parsed_as_deadline(self):
        text = '活动时间：10月2日-11月16日 上午10:00，关注并转发抽1台手机。'
        result = DynamicShareBase().parse_expire_date(
            text, publish_time=datetime(2026, 10, 2)
        )
        self.assertIsNotNone(result)
        self.assertEqual(result.month, 11)
        self.assertEqual(result.day, 16)

    def test_plain_text_branch_prefers_official_lottery_end_timestamp(self):
        browser = Mock()
        share = DynamicShareBase()
        share._fetch_dynamic_detail_item = Mock(return_value={
            'modules': {'module_dynamic': {
                'desc': {'rich_text_nodes': [
                    {'type': 'RICH_TEXT_NODE_TYPE_TEXT', 'text': '关注并转发，抽1位送周边。'},
                ]},
            }},
        })
        share.get_dynamic_time_metadata = Mock(return_value={
            'lottery_end_ts': 1795190400, 'publish_ts': 1794542405,
        })

        result = share.fetch_official_lottery_notice(
            browser, 'https://www.bilibili.com/opus/1270039030789046355', retries=1
        )

        self.assertTrue(result['confirmed'])
        self.assertEqual(result['lottery_end_time'], '2026-11-21 00:00:00')

    def test_plain_text_giveaway_returns_parsed_deadline(self):
        browser = Mock()
        browser.execute_async_script.return_value = {
            'code': 0,
            'data': {'item': {'modules': {'module_dynamic': {
                'desc': {'rich_text_nodes': [
                    {'type': 'RICH_TEXT_NODE_TYPE_TEXT', 'text': '关注并转发，11月30日20:00抽取1位粉丝送出礼包。'},
                ]},
                'major': {'type': 'MAJOR_TYPE_OPUS'},
            }}}},
        }
        share = DynamicShareBase()
        share.detail_request_min_seconds = 0
        share.detail_request_max_seconds = 0

        with patch.object(
            share, '_parse_plain_text_deadline', return_value='2026-11-30 20:00:00'
        ) as parser:
            result = share.fetch_official_lottery_notice(
                browser, 'https://www.bilibili.com/opus/123', retries=1
            )

        self.assertTrue(result['confirmed'])
        self.assertEqual(result['lottery_end_time'], '2026-11-30 20:00:00')
        parser.assert_called_once()

    def test_plain_text_giveaway_is_accepted_by_notice_verifier_without_lottery_id(self):
        browser = Mock()
        browser.execute_async_script.return_value = {
            'code': 0,
            'data': {'item': {'modules': {'module_dynamic': {
                'desc': {'rich_text_nodes': [
                    {'type': 'RICH_TEXT_NODE_TYPE_TEXT', 'text': '关注并转发，12月5日抽取3位粉丝，每人送出礼包。'},
                ]},
                'major': {'type': 'MAJOR_TYPE_OPUS'},
            }}}},
        }
        share = DynamicShareBase()

        result = share.fetch_official_lottery_notice(
            browser, 'https://www.bilibili.com/opus/123', retries=1
        )

        self.assertTrue(result['confirmed'])
        self.assertEqual(result['source'], 'plain_text')
        self.assertEqual(result['lottery_rule']['action'], 'forward')

    def test_unrelated_rid_field_is_not_treated_as_reserve_lottery(self):
        item = {'basic': {'rid_str': '999'}, 'modules': {'module_dynamic': {
            'desc': {'rich_text_nodes': [
                {'type': 'RICH_TEXT_NODE_TYPE_TEXT', 'text': '关注并转发，11月25日抽1位送零食箱。'},
            ]},
            'additional': None,
            'major': {'rid': '123'},
        }}}
        self.assertFalse(DynamicShareBase._has_official_lottery_component(item))
        self.assertIsNone(DynamicShareBase._extract_reserve_rid(item))

    def test_plain_text_title_does_not_count_as_official_lottery_component(self):
        item = {'basic': {'title': '互动抽奖'}, 'modules': {'module_dynamic': {
            'desc': {'rich_text_nodes': [
                {'type': 'RICH_TEXT_NODE_TYPE_TEXT', 'text': '关注并转发，11月25日抽1位送零食箱。'},
            ]},
            'additional': None,
        }}}
        self.assertFalse(DynamicShareBase._has_official_lottery_component(item))

    def test_suspected_giveaway_queries_hidden_official_lottery(self):
        browser = Mock()
        browser.execute_async_script.return_value = {
            'code': 0,
            'message': '',
            'lottery_id': '433288',
            'lottery_time': 1795882440,
            'status': 0,
            'followed': True,
            'reposted': True,
            'participated': False,
            'need_post': 0,
            'lottery_feed_limit': 1,
            'first_prize_cmt': '52R',
            'second_prize_cmt': None,
            'third_prize_cmt': '',
        }
        share = DynamicShareBase()
        share._fetch_dynamic_detail_item = Mock(return_value={'modules': {'module_dynamic': {
            'desc': {'rich_text_nodes': [
                {'type': 'RICH_TEXT_NODE_TYPE_TEXT', 'text': '给大家抽个52元红包。'},
            ]},
            'additional': None,
        }}})

        result = share.fetch_official_lottery_notice(
            browser, 'https://www.bilibili.com/opus/1275423966303879172', retries=1
        )

        self.assertTrue(result['confirmed'])
        self.assertEqual(result['source'], 'official_notice')
        self.assertEqual(result['lottery_id'], '433288')
        browser.execute_async_script.assert_called_once()

    def test_reserve_notice_with_need_post_zero_does_not_add_follow_or_forward(self):
        browser = Mock()
        browser.execute_async_script.return_value = {
            'code': 0,
            'message': '',
            'lottery_id': '433700',
            'lottery_time': 1798286400,
            'status': 0,
            'followed': False,
            'reposted': False,
            'participated': False,
            'need_post': 0,
            'lottery_feed_limit': 1,
            'first_prize_cmt': '红包',
        }
        item = {'modules': {'module_dynamic': {
            'desc': {'rich_text_nodes': [
                {'type': 'RICH_TEXT_NODE_TYPE_TEXT', 'text': '直播预约：答题资格！预约有奖：红包*1份。'},
            ]},
            'additional': {'reserve': {'rid': '5904662'}},
        }}}
        share = DynamicShareBase()
        share._fetch_dynamic_detail_item = Mock(return_value=item)

        result = share.fetch_official_lottery_notice(
            browser, 'https://www.bilibili.com/opus/1275385582205272068', retries=1
        )

        self.assertTrue(result['confirmed'], result)
        self.assertEqual(result['lottery_rule']['required_actions'], ['reserve'])

    def test_official_notice_derives_actions_from_account_state(self):
        browser = Mock()
        browser.execute_async_script.return_value = {
            'code': 0,
            'message': '',
            'lottery_id': '433144',
            'lottery_time': 1798286400,
            'status': 0,
            'followed': False,
            'reposted': False,
            'participated': False,
            'need_post': 1,
            'lottery_feed_limit': 1,
            'first_prize_cmt': '联想灵迅自带线100W移动电源',
            'second_prize_cmt': None,
            'third_prize_cmt': '',
        }
        share = DynamicShareBase()
        share._fetch_dynamic_detail_item = Mock(return_value={'modules': {'module_dynamic': {
            'desc': {'rich_text_nodes': [
                {'type': 'RICH_TEXT_NODE_TYPE_TEXT', 'text': '本月官方平台抽奖，送移动电源。'},
            ]},
            'additional': None,
        }}})

        result = share.fetch_official_lottery_notice(
            browser, 'https://www.bilibili.com/opus/1274983830969647105', retries=1
        )

        self.assertTrue(result['confirmed'])
        self.assertEqual(
            result['lottery_rule']['required_actions'],
            ['follow', 'forward'],
        )
        self.assertEqual(result['lottery_rule']['official_business_type'], 1)
        self.assertEqual(
            result['lottery_rule']['official_business_id'],
            '1274983830969647105',
        )

    def test_official_notice_merges_explicit_comment_with_account_state(self):
        browser = Mock()
        browser.execute_async_script.return_value = {
            'code': 0,
            'message': '',
            'lottery_id': '432970',
            'lottery_time': 2099999999,
            'status': 0,
            'followed': True,
            'reposted': False,
            'participated': False,
            'need_post': 0,
            'lottery_feed_limit': 1,
            'first_prize_cmt': '狐狸套',
        }
        share = DynamicShareBase()
        share._fetch_dynamic_detail_item = Mock(return_value={'modules': {'module_dynamic': {
            'desc': {'rich_text_nodes': [
                {'type': 'RICH_TEXT_NODE_TYPE_TEXT', 'text': '关注转发评论即可参加。本次抽奖由舰长支持。'},
            ]},
            'additional': None,
        }}})

        result = share.fetch_official_lottery_notice(
            browser, 'https://www.bilibili.com/opus/1274388668724805640', retries=1
        )

        self.assertTrue(result['confirmed'])
        self.assertEqual(
            result['lottery_rule']['required_actions'],
            ['comment', 'forward'],
        )

    def test_rule_payload_parses_mysql_unescaped_newlines(self):
        raw = (
            "{'text': '第一行\n第二行', "
            "'official_business_type': 10, 'official_reserved': True}"
        )

        parsed = DynamicShareBase._coerce_rule_payload(raw)

        self.assertEqual(parsed['text'], '第一行\n第二行')
        self.assertTrue(parsed['official_reserved'])
        self.assertEqual(parsed['official_business_type'], 10)

    def test_official_participation_marks_offline_activity_expired(self):
        browser = Mock()
        body = Mock(text='开奖倒计时\n活动已经下线')
        browser.find_element.return_value = body
        button = Mock()
        button.text = '一键预约抽奖'
        button.get_attribute.return_value = 'reserve-btn v-btn v-btn--primary'
        browser.find_elements.return_value = [button]
        share = DynamicShareBase()
        share.wait_css = Mock(return_value=Mock())

        with patch(
            'service.share_service.share_one_dynamic.time.sleep'
        ):
            result = share.verify_official_participation(
                browser, business_type=10, business_id='5909856'
            )

        self.assertFalse(result['completed'])
        self.assertTrue(result['expired'])

    def test_official_participation_accepts_h5_success_state(self):
        browser = Mock()
        browser.find_element.return_value = Mock(
            text='开奖倒计时 1 天\n已成功参与\n该抽奖已自动过滤异常行为'
        )
        browser.find_elements.return_value = []
        share = DynamicShareBase()
        share.wait_css = Mock(return_value=Mock())

        result = share.verify_official_participation(
            browser, business_type=1, business_id='1275423966303879172'
        )

        self.assertTrue(result['completed'])
        self.assertFalse(result['expired'])

    def test_official_participation_clicks_reservation_button_and_confirms_success(self):
        browser = Mock()
        body = Mock()
        body.text = '抽奖条件：预约直播\n一键预约抽奖'
        browser.find_element.return_value = body
        reserve_button = Mock()
        reserve_button.text = '一键预约抽奖'
        reserve_button.get_attribute.side_effect = lambda name: (
            'reserve-btn v-btn v-btn--primary' if name == 'class' else ''
        )
        browser.find_elements.side_effect = lambda by, selector: (
            [reserve_button] if selector == '.join-button, .reserve-btn' else []
        )
        share = DynamicShareBase()
        share.wait_css = Mock(return_value=Mock())
        share.click_by_js = Mock(side_effect=lambda driver, button: setattr(
            body, 'text', '已预约并抽奖\n预约成功，已参与抽奖'
        ) or setattr(reserve_button, 'text', '已预约并抽奖'))

        result = share.verify_official_participation(
            browser, business_type=10, business_id='5899067'
        )

        share.click_by_js.assert_called_once_with(browser, reserve_button)
        self.assertTrue(result['completed'])
        self.assertFalse(result['expired'])

    def test_official_participation_retries_after_click_without_success_state(self):
        browser = Mock()
        body = Mock()
        body.text = '抽奖条件：预约直播\n一键预约抽奖'
        browser.find_element.return_value = body
        pending_button = Mock()
        pending_button.text = '一键预约抽奖'
        pending_button.get_attribute.return_value = 'reserve-btn v-btn v-btn--primary'
        success_button = Mock()
        success_button.text = '已预约并抽奖'
        success_button.get_attribute.return_value = 'reserve-btn v-btn v-btn--info'
        states = {'clicked': 0, 'reads': 0}

        def find_elements(by, selector):
            states['reads'] += 1
            if states['clicked'] and states['reads'] >= 3:
                body.text = '抽奖条件：预约直播\n已预约并抽奖'
                return [success_button]
            return [pending_button]

        def click(driver, button):
            states['clicked'] += 1

        browser.find_elements.side_effect = find_elements
        share = DynamicShareBase()
        share.wait_css = Mock(return_value=Mock())
        share.click_by_js = Mock(side_effect=click)

        with patch(
            'service.share_service.share_one_dynamic.time.sleep'
        ):
            result = share.verify_official_participation(
                browser, business_type=10, business_id='5899067'
            )

        self.assertIsNotNone(result)
        self.assertTrue(result['completed'])
        self.assertFalse(result['expired'])

    def test_official_participation_accepts_existing_reservation_state(self):
        browser = Mock()
        browser.find_element.return_value = Mock(
            text='抽奖条件：预约直播\n已预约并抽奖'
        )
        reserve_button = Mock()
        reserve_button.text = '已预约并抽奖'
        reserve_button.get_attribute.return_value = 'reserve-btn v-btn v-btn--info'
        browser.find_elements.side_effect = lambda by, selector: (
            [reserve_button] if selector == '.join-button, .reserve-btn' else []
        )
        share = DynamicShareBase()
        share.wait_css = Mock(return_value=Mock())
        share.click_by_js = Mock()

        result = share.verify_official_participation(
            browser, business_type=10, business_id='5899067'
        )

        share.click_by_js.assert_not_called()
        self.assertTrue(result['completed'])
        self.assertFalse(result['expired'])

    def test_official_participation_ignores_stale_button_during_rerender(self):
        browser = Mock()
        browser.find_element.return_value = Mock(
            text='抽奖条件：预约直播\n已预约并抽奖\n预约成功，已参与抽奖'
        )
        stale_button = Mock()
        type(stale_button).text = unittest.mock.PropertyMock(
            side_effect=StaleElementReferenceException('stale')
        )
        browser.find_elements.return_value = [stale_button]
        share = DynamicShareBase()
        share.wait_css = Mock(return_value=Mock())

        result = share.verify_official_participation(
            browser, business_type=10, business_id='5899067'
        )

        self.assertTrue(result['completed'])
        self.assertFalse(result['expired'])

    def test_official_participation_waits_for_delayed_reservation_content(self):
        browser = Mock()
        body = Mock()
        body.text = '抽奖条件：预约直播'
        browser.find_element.return_value = body
        reserve_button = Mock()
        reserve_button.text = '已预约并抽奖'
        reserve_button.get_attribute.return_value = 'reserve-btn v-btn v-btn--info'
        calls = {'count': 0}

        def find_elements(by, selector):
            calls['count'] += 1
            if calls['count'] == 1:
                return []
            body.text = '抽奖条件：预约直播\n已预约并抽奖'
            return [reserve_button]

        browser.find_elements.side_effect = find_elements
        share = DynamicShareBase()
        share.wait_css = Mock(return_value=Mock())

        with patch(
            'service.share_service.share_one_dynamic.time.sleep'
        ):
            result = share.verify_official_participation(
                browser, business_type=10, business_id='5899067'
            )

        self.assertTrue(result['completed'])
        self.assertFalse(result['expired'])

    def test_official_participation_refreshes_transient_invalid_page(self):
        browser = Mock()
        body = Mock()
        body.text = '抽奖条件：预约直播\n抽奖已失效'
        browser.find_element.return_value = body
        invalid_button = Mock()
        invalid_button.text = '抽奖已失效'
        invalid_button.get_attribute.return_value = 'join-button join-button--disable'
        reserve_button = Mock()
        reserve_button.text = '已预约并抽奖'
        reserve_button.get_attribute.return_value = 'reserve-btn v-btn v-btn--info'
        calls = {'count': 0}

        def find_elements(by, selector):
            calls['count'] += 1
            if calls['count'] == 1:
                return [invalid_button]
            body.text = '抽奖条件：预约直播\n已预约并抽奖'
            return [reserve_button]

        browser.find_elements.side_effect = find_elements
        share = DynamicShareBase()
        share.wait_css = Mock(return_value=Mock())

        with patch(
            'service.share_service.share_one_dynamic.time.sleep'
        ):
            result = share.verify_official_participation(
                browser, business_type=10, business_id='5899067'
            )

        self.assertGreaterEqual(browser.get.call_count, 2)
        self.assertTrue(result['completed'])
        self.assertFalse(result['expired'])

    def test_official_participation_retries_transient_shell_timeout(self):
        browser = Mock()
        body = Mock(text='抽奖条件：预约直播\n已预约并抽奖')
        browser.find_element.return_value = body
        reserve_button = Mock()
        reserve_button.text = '已预约并抽奖'
        reserve_button.get_attribute.return_value = 'reserve-btn v-btn v-btn--info'
        browser.find_elements.return_value = [reserve_button]
        share = DynamicShareBase()
        share.wait_css = Mock(side_effect=[
            TimeoutException('first load timed out'),
            Mock(),
        ])

        with patch(
            'service.share_service.share_one_dynamic.time.sleep'
        ):
            result = share.verify_official_participation(
                browser, business_type=10, business_id='5899067'
            )

        self.assertEqual(browser.get.call_count, 2)
        self.assertTrue(result['completed'])
        self.assertFalse(result['expired'])

    def test_official_participation_stops_after_bounded_shell_timeouts(self):
        browser = Mock()
        share = DynamicShareBase()
        share.wait_css = Mock(side_effect=TimeoutException('shell unavailable'))

        with patch(
            'service.share_service.share_one_dynamic.time.sleep'
        ):
            result = share.verify_official_participation(
                browser, business_type=10, business_id='5899067'
            )

        self.assertEqual(browser.get.call_count, 5)
        self.assertFalse(result['completed'])
        self.assertFalse(result['expired'])
        self.assertEqual(result['message'], '官方抽奖页面未加载完成')

    def test_official_participation_logs_sanitized_state_on_failure(self):
        browser = Mock()
        browser.find_element.return_value = Mock(text='抽奖条件：预约直播\n抽奖已失效')
        invalid_button = Mock()
        invalid_button.text = '抽奖已失效'
        invalid_button.get_attribute.return_value = 'join-button join-button--disable'
        browser.find_elements.return_value = [invalid_button]
        share = DynamicShareBase()
        share.wait_css = Mock(return_value=Mock())

        with patch(
            'service.share_service.share_one_dynamic.time.sleep'
        ), patch(
            'service.share_service.share_one_dynamic.time.monotonic',
            side_effect=[0, 0, 0, 0, 0, 0, 16, 16, 16],
        ), patch(
            'service.share_service.share_one_dynamic.mylogger.warning'
        ) as warning:
            result = share.verify_official_participation(
                browser, business_type=10, business_id='5899067'
            )

        self.assertFalse(result['completed'])
        warning.assert_called()
        log_text = ' '.join(str(call.args) for call in warning.call_args_list)
        self.assertIn('抽奖已失效', log_text)
        self.assertNotIn('SESSDATA', log_text)
        self.assertNotIn('bili_jct', log_text)

    def test_official_participation_waits_for_stale_condition_text_to_settle(self):
        browser = Mock()
        body = Mock()
        body.text = '互动条件：关注我、转发本动态\n关注UP主并转发抽奖动态'
        browser.find_element.return_value = body
        stale_button = Mock()
        stale_button.text = '关注UP主并转发抽奖动态'
        stale_button.get_attribute.return_value = 'join-button'
        browser.find_elements.return_value = [stale_button]
        share = DynamicShareBase()
        share.wait_css = Mock(return_value=Mock())
        calls = {'count': 0}

        def find_element(by, selector):
            calls['count'] += 1
            if calls['count'] >= 4:
                body.text = '抽奖条件：预约直播\n已预约并抽奖'
                stale_button.text = '已预约并抽奖'
                stale_button.get_attribute.return_value = 'reserve-btn v-btn v-btn--info'
            return body

        browser.find_element.side_effect = find_element
        with patch(
            'service.share_service.share_one_dynamic.time.sleep'
        ):
            result = share.verify_official_participation(
                browser, business_type=10, business_id='5899067'
            )

        self.assertTrue(result['completed'])
        self.assertFalse(result['expired'])

    def test_official_participation_refreshes_network_error_page(self):
        browser = Mock()
        body = Mock(text='电波无法到达，请检查网络，稍后再试')
        browser.find_element.return_value = body
        browser.find_elements.return_value = []
        share = DynamicShareBase()
        share.wait_css = Mock(return_value=Mock())
        reserve_button = Mock()
        reserve_button.text = '已预约并抽奖'
        reserve_button.get_attribute.return_value = 'reserve-btn v-btn v-btn--info'
        calls = {'count': 0}

        def navigate(url):
            calls['count'] += 1
            if calls['count'] >= 2:
                body.text = '抽奖条件：预约直播\n已预约并抽奖'
                browser.find_elements.return_value = [reserve_button]

        browser.get.side_effect = navigate
        with patch(
            'service.share_service.share_one_dynamic.time.sleep'
        ):
            result = share.verify_official_participation(
                browser, business_type=10, business_id='5899067'
            )

        self.assertEqual(browser.get.call_count, 2)
        self.assertTrue(result['completed'])
        self.assertFalse(result['expired'])

    def test_official_participation_retries_network_error_after_first_deadline(self):
        browser = Mock()
        body = Mock(text='电波无法到达，请检查网络，稍后再试')
        browser.find_element.return_value = body
        browser.find_elements.return_value = []
        share = DynamicShareBase()
        share.wait_css = Mock(return_value=Mock())
        reserve_button = Mock()
        reserve_button.text = '已预约并抽奖'
        reserve_button.get_attribute.return_value = 'reserve-btn v-btn v-btn--info'
        calls = {'count': 0}

        def navigate(url):
            calls['count'] += 1
            if calls['count'] == 3:
                body.text = '抽奖条件：预约直播\n已预约并抽奖'
                browser.find_elements.return_value = [reserve_button]

        browser.get.side_effect = navigate
        with patch(
            'service.share_service.share_one_dynamic.time.sleep'
        ), patch(
            'service.share_service.share_one_dynamic.time.monotonic',
            side_effect=range(0, 100, 10),
        ):
            result = share.verify_official_participation(
                browser, business_type=10, business_id='5899067'
            )

        self.assertEqual(browser.get.call_count, 3)
        self.assertTrue(result['completed'])
        self.assertFalse(result['expired'])

    def test_official_participation_uses_bounded_backoff_for_network_errors(self):
        browser = Mock()
        browser.find_element.return_value = Mock(
            text='电波无法到达，请检查网络，稍后再试'
        )
        browser.find_elements.return_value = []
        share = DynamicShareBase()
        share.wait_css = Mock(return_value=Mock())

        with patch(
            'service.share_service.share_one_dynamic.time.sleep'
        ) as sleep, patch(
            'service.share_service.share_one_dynamic.time.monotonic',
            side_effect=[0] * 16 + [100],
        ):
            result = share.verify_official_participation(
                browser, business_type=10, business_id='5899067'
            )

        self.assertEqual(browser.get.call_count, 5)
        self.assertFalse(result['completed'])
        self.assertFalse(result['expired'])
        backoff_delays = [
            call.args[0] for call in sleep.call_args_list
            if call.args and call.args[0] >= 2
        ]
        self.assertEqual(backoff_delays, [2, 4, 8, 8])

    def test_official_participation_keeps_persistent_network_error_incomplete(self):
        browser = Mock()
        browser.find_element.return_value = Mock(
            text='电波无法到达，请检查网络，稍后再试'
        )
        browser.find_elements.return_value = []
        share = DynamicShareBase()
        share.wait_css = Mock(return_value=Mock())

        with patch(
            'service.share_service.share_one_dynamic.time.sleep'
        ), patch(
            'service.share_service.share_one_dynamic.time.monotonic',
            side_effect=[0] * 16 + [100],
        ):
            result = share.verify_official_participation(
                browser, business_type=10, business_id='5899067'
            )

        self.assertEqual(browser.get.call_count, 5)
        self.assertFalse(result['completed'])
        self.assertFalse(result['expired'])
        self.assertEqual(result['message'], '官方抽奖页面加载失败')

    def test_official_participation_keeps_persistent_invalid_page_incomplete(self):
        browser = Mock()
        browser.find_element.return_value = Mock(text='抽奖条件：预约直播\n抽奖已失效')
        invalid_button = Mock()
        invalid_button.text = '抽奖已失效'
        invalid_button.get_attribute.return_value = 'join-button join-button--disable'
        browser.find_elements.return_value = [invalid_button]
        share = DynamicShareBase()
        share.wait_css = Mock(return_value=Mock())

        with patch(
            'service.share_service.share_one_dynamic.time.sleep'
        ), patch(
            'service.share_service.share_one_dynamic.time.monotonic',
            side_effect=[0, 0, 0, 0, 0, 0, 16, 16, 16],
        ):
            result = share.verify_official_participation(
                browser, business_type=10, business_id='5899067'
            )

        self.assertFalse(result['completed'])
        self.assertFalse(result['expired'])
        self.assertEqual(result['message'], '抽奖已失效')

    def test_official_participation_returns_failure_after_final_click_without_success(self):
        browser = Mock()
        body = Mock(text='抽奖条件：预约直播\n一键预约抽奖')
        browser.find_element.return_value = body
        pending_button = Mock()
        pending_button.text = '一键预约抽奖'
        pending_button.get_attribute.side_effect = lambda name: (
            'reserve-btn v-btn v-btn--primary' if name == 'class' else ''
        )
        states = {'clicks': 0, 'reads': 0}

        def find_elements(by, selector):
            if selector != '.join-button, .reserve-btn':
                return []
            states['reads'] += 1
            return [pending_button]

        def click(driver, button):
            states['clicks'] += 1

        browser.find_elements.side_effect = find_elements
        share = DynamicShareBase()
        share.wait_css = Mock(return_value=Mock())
        share.click_by_js = Mock(side_effect=click)

        with patch(
            'service.share_service.share_one_dynamic.time.sleep'
        ), patch(
            'service.share_service.share_one_dynamic.time.monotonic',
            side_effect=lambda: 9 * states['reads'],
        ):
            result = share.verify_official_participation(
                browser, business_type=10, business_id='5899067'
            )

        self.assertIsNotNone(result)
        self.assertFalse(result['completed'])
        self.assertFalse(result['expired'])
        self.assertEqual(result['message'], '一键预约抽奖')
        self.assertEqual(states['clicks'], 5)

    def test_official_participation_clicks_repost_join_button(self):
        browser = Mock()
        body = Mock(text='互动条件：关注我、转发本动态\n转发抽奖动态')
        browser.find_element.return_value = body
        join_button = Mock()
        join_button.text = '转发抽奖动态'
        join_button.get_attribute.return_value = 'join-button'
        browser.find_elements.return_value = [join_button]
        share = DynamicShareBase()
        share.wait_css = Mock(return_value=Mock())
        clicks = {'count': 0}

        def click(driver, button):
            clicks['count'] += 1
            body.text = '已成功参与'
            join_button.text = '已成功参与'

        share.click_by_js = Mock(side_effect=click)

        with patch('service.share_service.share_one_dynamic.time.sleep'):
            result = share.verify_official_participation(
                browser, business_type=1, business_id='1274983830969647105'
            )

        self.assertTrue(result['completed'])
        self.assertFalse(result['expired'])
        self.assertEqual(clicks['count'], 1)

    def test_official_share_flow_does_not_succeed_when_h5_is_incomplete(self):
        share = DynamicShareBase()
        share.wait_page_ready = Mock()
        share.get_dynamic_text = Mock(return_value='官方平台抽奖')
        share.is_expired_dynamic = Mock(return_value=False)
        share.ensure_publish_cookie = Mock()
        share.verify_official_participation = Mock(return_value={
            'completed': False,
            'expired': False,
            'message': '关注UP主并转发抽奖动态',
        })

        share.share_one(
            Mock(),
            Mock(),
            'https://www.bilibili.com/opus/1274983830969647105',
            'share',
            'comment',
            lottery_end_time='2099-12-31 00:00:00',
            lottery_kind='official',
            lottery_rule=(
                "{'text': '官方平台抽奖', 'required_actions': [], "
                "'official_business_type': 1, "
                "'official_business_id': '1274983830969647105'}"
            ),
            required_actions='[]',
        )

        self.assertEqual(share.share_status, 3)
        self.assertIn('官方抽奖', share.last_error)

    def test_official_share_flow_follows_author_and_confirms_h5(self):
        share = DynamicShareBase()
        share.wait_page_ready = Mock()
        share.get_dynamic_text = Mock(return_value='关注并转发官方抽奖')
        share.is_expired_dynamic = Mock(return_value=False)
        share.ensure_publish_cookie = Mock()
        share.verify_official_participation = Mock(return_value={
            'completed': True,
            'expired': False,
            'message': '',
        })

        with patch.object(share, 'click_follow_author') as click_follow, patch.object(
            share, 'is_already_forwarded', side_effect=[False, True]
        ), patch.object(share, 'click_share') as click_share, patch(
            'service.share_service.share_one_dynamic.random_sleep'
        ):
            share.share_one(
                Mock(),
                Mock(),
                'https://www.bilibili.com/opus/1274983830969647105',
                'share',
                'comment',
                lottery_end_time='2099-12-31 00:00:00',
                lottery_kind='official',
                lottery_rule=(
                    "{'text': '关注并转发官方抽奖', "
                    "'required_actions': ['follow', 'forward'], "
                    "'official_business_type': 1, "
                    "'official_business_id': '1274983830969647105'}"
                ),
                required_actions="['follow', 'forward']",
            )

        click_follow.assert_called_once()
        click_share.assert_called_once()
        self.assertEqual(share.share_status, 0)
        self.assertIsNone(share.last_error)

    def test_missing_required_actions_do_not_default_to_all_social_actions(self):
        share = DynamicShareBase()
        share.wait_page_ready = Mock()
        share.get_dynamic_text = Mock(return_value='官方平台抽奖')
        share.is_expired_dynamic = Mock(return_value=False)
        share.ensure_publish_cookie = Mock()
        share.verify_official_participation = Mock(return_value={
            'completed': True,
            'expired': False,
            'message': '',
        })

        with patch.object(share, 'click_follow_author') as click_follow, patch.object(
            share, 'click_like'
        ) as click_like, patch.object(
            share, 'click_reserve'
        ) as click_reserve, patch.object(
            share, 'commit_comment'
        ) as commit_comment, patch.object(
            share, 'click_share'
        ) as click_share:
            share.share_one(
                Mock(),
                Mock(),
                'https://www.bilibili.com/opus/1274983830969647105',
                'share',
                'comment',
                lottery_end_time='2099-12-31 00:00:00',
                lottery_kind='official',
                lottery_rule=(
                    "{'text': '官方平台抽奖', "
                    "'official_business_type': 1, "
                    "'official_business_id': '1274983830969647105'}"
                ),
                required_actions=None,
            )

        click_follow.assert_not_called()
        click_like.assert_not_called()
        click_reserve.assert_not_called()
        commit_comment.assert_not_called()
        click_share.assert_not_called()
        self.assertEqual(share.share_status, 0)

    def test_confirmed_text_giveaway_does_not_require_notice_when_component_is_only_hint(self):
        browser = Mock()
        browser.execute_async_script.return_value = {
            'code': -9999, 'message': '服务系统错误', 'lottery_id': '', 'status': None,
        }
        share = DynamicShareBase()
        share._fetch_dynamic_detail_item = Mock(return_value={'modules': {'module_dynamic': {
            'desc': {'rich_text_nodes': [
                {'type': 'RICH_TEXT_NODE_TYPE_TEXT', 'text': '关注并转发，11月25日抽1位送零食箱。'},
            ]},
            'additional': {'lottery': {'lottery_id': ''}},
        }}})

        result = share.fetch_official_lottery_notice(
            browser, 'https://www.bilibili.com/opus/1269266233012781059', retries=1
        )

        self.assertTrue(result['confirmed'])
        self.assertEqual(result['source'], 'plain_text')
        browser.execute_async_script.assert_not_called()

    def test_official_lottery_preserves_confirmed_text_actions(self):
        browser = Mock()
        browser.execute_async_script.return_value = {
            'code': 0, 'message': '', 'lottery_id': '430459',
            'lottery_time': 2099999999, 'status': 0,
        }
        share = DynamicShareBase()
        share._fetch_dynamic_detail_item = Mock(return_value={'modules': {'module_dynamic': {
            'desc': {'rich_text_nodes': [
                {'type': 'RICH_TEXT_NODE_TYPE_TEXT', 'text': '关注我，转发此动态参与互动抽奖，奖品显卡。'},
            ]},
            'additional': {'lottery': {'lottery_id': '430459'}},
        }}})

        result = share.fetch_official_lottery_notice(
            browser, 'https://www.bilibili.com/opus/1265584402380881924', retries=1
        )

        self.assertTrue(result['confirmed'])
        self.assertEqual(result['lottery_id'], '430459')
        self.assertEqual(
            result['lottery_rule']['required_actions'],
            ['follow', 'forward'],
        )

    def test_confirmed_text_with_official_hint_checks_notice_then_falls_back(self):
        browser = Mock()
        browser.execute_async_script.return_value = {
            'code': -9999,
            'message': '服务系统错误',
            'lottery_id': '',
            'status': None,
        }
        share = DynamicShareBase()
        share._fetch_dynamic_detail_item = Mock(return_value={'modules': {'module_dynamic': {
            'desc': {'rich_text_nodes': [
                {'type': 'RICH_TEXT_NODE_TYPE_TEXT', 'text': '关注并转发，参与互动抽奖，11月30日送耳机。'},
            ]},
            'additional': None,
        }}})

        result = share.fetch_official_lottery_notice(
            browser, 'https://www.bilibili.com/opus/1274109860959485957', retries=1
        )

        browser.execute_async_script.assert_called_once()
        self.assertTrue(result['confirmed'])
        self.assertEqual(result['source'], 'plain_text')
        self.assertEqual(result['lottery_rule']['required_actions'], ['follow', 'forward'])

    def test_zero_without_lottery_id_is_unknown_not_explicit_non_lottery(self):
        browser = Mock()
        browser.execute_async_script.side_effect = [
            {'code': 0, 'data': {'item': {}}},
            {'code': 0, 'message': '', 'lottery_id': '', 'status': None},
        ]
        share = DynamicShareBase()

        result = share.fetch_official_lottery_notice(
            browser, 'https://www.bilibili.com/opus/123'
        )

        self.assertFalse(result['confirmed'])
        self.assertTrue(result['retryable'])
        self.assertNotEqual(result['reason'], 'not_lottery')

    def test_confirmed_activity_notice_is_not_treated_as_not_lottery(self):
        browser = Mock()
        share = DynamicShareBase()
        share._fetch_dynamic_detail_item = Mock(return_value={'modules': {'module_dynamic': {'type': 'ADDITIONAL_TYPE_LOTTERY'}}})
        browser.execute_async_script.return_value = {
            'code': 0, 'message': '', 'lottery_id': '999',
            'lottery_time': 2099999999, 'status': 0,
        }

        result = share.fetch_official_lottery_notice(
            browser, 'https://www.bilibili.com/opus/123'
        )

        self.assertTrue(result['confirmed'])
        self.assertEqual(result['lottery_id'], '999')

    def test_share_success_detection_ignores_original_card_failure_words(self):
        share = DynamicShareBase()
        browser = Mock()
        browser.find_elements.return_value = []
        modal = Mock()
        modal.get_attribute.return_value = '参与抽奖 操作失败 发布 999'
        modal.text = ''
        share.get_visible_elements = Mock(return_value=[modal])

        with patch.object(share, 'get_visible_message_text', return_value=''):
            with self.assertRaises(TimeoutException):
                share.wait_share_success(browser, timeout=1)

    def test_comment_is_not_reported_successful_without_confirmation(self):
        share = DynamicShareBase()
        browser = Mock()
        browser.execute_script.return_value = True
        editor = Mock()
        editor.get_attribute.return_value = 'hello'
        share.wait_css = Mock(return_value=Mock())
        share.find_comment_editor = Mock(return_value=editor)
        share.click_by_js = Mock()
        share.clear_contenteditable = Mock()
        share.get_comment_context = Mock(return_value={'oid': '417133530', 'type': '11'})
        share.get_current_user_comments = Mock(return_value={'known': True, 'comments': []})
        share.has_new_current_user_comment = Mock(return_value=False)

        with patch(
            'service.share_service.share_one_dynamic.WebDriverWait'
        ) as wait, patch(
            'service.share_service.share_one_dynamic.random_sleep'
        ), patch(
            'service.share_service.share_one_dynamic.time.sleep'
        ):
            wait.return_value.until.side_effect = [
                editor,
                TimeoutException('comment not visible'),
            ]
            with self.assertRaisesRegex(Exception, '评论提交后未确认'):
                share.commit_comment(browser, Mock(), 'hello')

    def test_comment_clears_prefilled_editor_before_typing(self):
        share = DynamicShareBase()
        browser = Mock()
        comments = Mock()
        editor = Mock()
        editor.get_attribute.return_value = '新评论'
        share.wait_css = Mock(return_value=comments)
        share.find_comment_editor = Mock(return_value=editor)
        share.click_by_js = Mock()
        share.clear_contenteditable = Mock()
        share.has_current_user_comment = Mock(return_value=True)
        share.get_comment_context = Mock(return_value={'oid': '417133530', 'type': '11'})
        share.get_current_user_comments = Mock(return_value={'known': True, 'comments': []})
        share.has_new_current_user_comment = Mock(return_value=True)
        editor.get_attribute.return_value = '真心不错啊'
        browser.execute_script.return_value = True

        with patch(
            'service.share_service.share_one_dynamic.WebDriverWait'
        ) as wait, patch(
            'service.share_service.share_one_dynamic.random_sleep'
        ), patch(
            'service.share_service.share_one_dynamic.time.sleep'
        ):
            wait.return_value.until.side_effect = [editor, True]
            share.commit_comment(browser, Mock(), '真心不错啊')

        share.clear_contenteditable.assert_called_once_with(browser, editor)
        editor.send_keys.assert_called_once_with('真心不错啊')

    def test_comment_does_not_publish_when_editor_contains_extra_quote(self):
        share = DynamicShareBase()
        browser = Mock()
        comments = Mock()
        editor = Mock()
        editor.get_attribute.return_value = '新评论//@user:旧引用'
        share.wait_css = Mock(return_value=comments)
        share.find_comment_editor = Mock(return_value=editor)
        share.click_by_js = Mock()
        share.clear_contenteditable = Mock()
        share.has_current_user_comment = Mock(return_value=False)
        share.get_comment_context = Mock(return_value={'oid': '417133530', 'type': '11'})
        share.get_current_user_comments = Mock(return_value={'known': True, 'comments': []})
        browser.execute_script.return_value = True

        with patch(
            'service.share_service.share_one_dynamic.WebDriverWait'
        ) as wait, patch(
            'service.share_service.share_one_dynamic.random_sleep'
        ):
            wait.return_value.until.side_effect = [editor, True]
            with self.assertRaisesRegex(Exception, '评论输入框内容异常'):
                share.commit_comment(browser, Mock(), '新评论')

    def test_comment_unknown_state_blocks_submission_instead_of_duplicating(self):
        share = DynamicShareBase()
        browser = Mock()
        comments = Mock()
        share.wait_css = Mock(return_value=comments)
        share.get_comment_context = Mock(return_value=None)
        share.find_comment_editor = Mock(return_value=Mock())
        share.click_by_js = Mock()

        with self.assertRaisesRegex(Exception, '评论状态无法确认'):
            share.commit_comment(browser, Mock(), '新评论')

    def test_comment_content_uses_required_quoted_phrase(self):
        share = DynamicShareBase()

        content = share.comment_content_for_rule(
            '随机评论',
            {'text': '关注+评论「想当体验官」，12.05随机抽1位。'},
        )

        self.assertEqual(content, '想当体验官')

    def test_comment_phrase_ignores_prize_bracket_after_action_list(self):
        share = DynamicShareBase()

        content = share.required_comment_phrase(
            {'text': '关注+评论+点赞+转发，抽1位送【礼盒】'},
        )

        self.assertEqual(content, '')

    def test_comment_content_extracts_bracket_required_phrase(self):
        share = DynamicShareBase()

        content = share.comment_content_for_rule(
            '随机评论',
            {'text': (
                '参与方式：关+赞+转+藏\n'
                '评论区留言👇\n'
                '【用相机定格生活，用小黄人照顾日常】\n'
                '开奖时间12.5'
            )},
        )

        self.assertEqual(content, '用相机定格生活，用小黄人照顾日常')

    def test_comment_content_extracts_colon_required_phrase(self):
        share = DynamicShareBase()

        content = share.comment_content_for_rule(
            '随机评论',
            {'text': '关注+评论：「想当体验官」，抽1位。'},
        )

        self.assertEqual(content, '想当体验官')

    def test_comment_unknown_pagination_detects_visible_current_user(self):
        share = DynamicShareBase()
        share.user_id = '35549700'
        comments = Mock()
        comments.text = '别人评论内容\n梦与时光遇--\n超级幸运\n'
        share.wait_css = Mock(return_value=comments)
        share.get_comment_context = Mock(return_value={'oid': '1', 'type': '11'})
        share.get_current_user_comments = Mock(return_value=None)
        share.get_current_user_name = Mock(return_value='梦与时光遇--')

        result = share.has_current_user_comment(Mock())

        self.assertTrue(result)
        self.assertFalse(share.comment_state_fallback_empty)

    def test_comment_precheck_uses_visible_dom_when_api_snapshot_is_empty(self):
        share = DynamicShareBase()
        share.user_id = '35549700'
        comments = Mock()
        comments.text = '其他用户\n梦与时光遇--\nNO. 057276\n那就继续努力\n6分钟前'
        share.wait_css = Mock(return_value=comments)
        share.get_comment_context = Mock(return_value={'oid': '1', 'type': '11'})
        share.get_current_user_comments = Mock(return_value={
            'known': True, 'comments': [],
        })
        share.get_current_user_name = Mock(return_value='梦与时光遇--')

        result = share.has_current_user_comment(
            Mock(), expected_content='那就继续努力'
        )

        self.assertTrue(result)
        self.assertFalse(share.comment_state_fallback_empty)

    def test_new_comment_visible_dom_fallback_finds_just_posted_text(self):
        share = DynamicShareBase()
        share.user_id = '35549700'
        share.get_current_user_comments = Mock(return_value={
            'known': True, 'comments': [],
        })
        comments = Mock()
        comments.text = '其他用户\n梦与时光遇--\nNO. 057276\n新评论内容\n刚刚'
        share.wait_css = Mock(return_value=comments)
        share.get_current_user_name = Mock(return_value='梦与时光遇--')

        self.assertTrue(share.has_new_current_user_comment(
            Mock(), {'oid': '1', 'type': '11'}, set(), '新评论内容'
        ))

    def test_follower_age_comment_restriction_stops_retries(self):
        share = DynamicShareBase()
        browser = Mock()
        comments = Mock()
        body = Mock()
        body.text = '评论区\n关注UP主7天以上的人可发评论'
        share.wait_css = Mock(return_value=comments)
        browser.find_element.return_value = body

        with self.assertRaisesRegex(Exception, '评论权限不足'):
            share.commit_comment(browser, Mock(), '测试评论')

    def test_comment_precheck_accepts_first_comment_on_large_thread(self):
        share = DynamicShareBase()
        share.user_id = '35549700'
        comments = Mock()
        comments.text = '大量热门评论，当前用户还没有评论'
        share.wait_css = Mock(return_value=comments)
        share.get_comment_context = Mock(return_value={'oid': '1', 'type': '11'})
        share.get_current_user_comments = Mock(return_value={
            'known': True, 'comments': [],
        })

        result = share.has_current_user_comment(Mock())

        self.assertFalse(result)
        self.assertTrue(share.comment_state_fallback_empty)

    def test_comment_unknown_pagination_does_not_assume_absent(self):
        share = DynamicShareBase()
        share.user_id = '35549700'
        comments = Mock()
        comments.text = '别人评论内容一，内容比较长一些\n另一个用户的评论内容也比较长\n'
        share.wait_css = Mock(return_value=comments)
        share.get_comment_context = Mock(return_value={'oid': '1', 'type': '11'})
        share.get_current_user_comments = Mock(return_value=None)
        share.get_current_user_name = Mock(return_value='35549700')
        share.get_visible_elements = Mock(return_value=[])

        result = share.has_current_user_comment(Mock())

        self.assertIsNone(result)
        self.assertFalse(share.comment_state_fallback_empty)

    def test_comment_precheck_requires_matching_required_phrase(self):
        share = DynamicShareBase()
        share.user_id = '35549700'
        share.wait_css = Mock(return_value=Mock())
        share.get_comment_context = Mock(return_value={'oid': '1', 'type': '11'})
        share.get_current_user_comments = Mock(return_value={
            'known': True,
            'comments': [{'rpid': 'old', 'content': '随机评论'}],
        })

        self.assertFalse(share.has_current_user_comment(Mock(), expected_content='想当体验官'))
        self.assertTrue(share.has_current_user_comment(Mock()))

    def test_comment_commit_skips_if_existing_comment_appears_before_publish(self):
        share = DynamicShareBase()
        browser = Mock()
        comments = Mock()
        editor = Mock()
        editor.get_attribute.return_value = '新评论'
        share.wait_css = Mock(return_value=comments)
        share.find_comment_editor = Mock(return_value=editor)
        share.click_by_js = Mock()
        share.clear_contenteditable = Mock()
        share.get_comment_context = Mock(return_value={'oid': '417133530', 'type': '11'})
        share.comment_context = {'oid': '417133530', 'type': '11'}
        share.get_current_user_comments = Mock(return_value={
            'known': True,
            'comments': [{'rpid': 'old', 'content': '新评论'}],
        })

        share.commit_comment(browser, Mock(), '新评论')

        share.click_by_js.assert_not_called()
        editor.send_keys.assert_not_called()

    def test_comment_commit_does_not_accept_old_comment_as_new_success(self):
        share = DynamicShareBase()
        browser = Mock()
        comments = Mock()
        editor = Mock()
        editor.get_attribute.return_value = '新评论'
        share.wait_css = Mock(return_value=comments)
        share.find_comment_editor = Mock(return_value=editor)
        share.click_by_js = Mock()
        share.clear_contenteditable = Mock()
        share.has_current_user_comment = Mock(return_value=True)
        share.get_comment_context = Mock(return_value={'oid': '417133530', 'type': '11'})
        old_comment = {'rpid': '321634483201', 'content': '旧评论'}
        share.get_current_user_comments = Mock(side_effect=[
            {'known': True, 'comments': []},
            {'known': True, 'comments': [old_comment]},
        ])
        browser.execute_script.return_value = True

        with patch(
            'service.share_service.share_one_dynamic.WebDriverWait'
        ) as wait, patch(
            'service.share_service.share_one_dynamic.random_sleep'
        ):
            wait.return_value.until.side_effect = [editor, True]
            with self.assertRaisesRegex(Exception, '评论提交后未确认'):
                share.commit_comment(browser, Mock(), '新评论')

    def test_new_comment_requires_new_rpid_and_matching_content(self):
        share = DynamicShareBase()
        share.get_current_user_comments = Mock(return_value={
            'known': True,
            'comments': [
                {'rpid': 'old', 'content': '旧评论'},
                {'rpid': 'new', 'content': '新评论'},
            ],
        })

        self.assertTrue(share.has_new_current_user_comment(
            Mock(), {'oid': '1', 'type': '11'}, {'old'}, '新评论'
        ))
        self.assertFalse(share.has_new_current_user_comment(
            Mock(), {'oid': '1', 'type': '11'}, {'old', 'new'}, '新评论'
        ))

    def test_comment_context_uses_current_comment_element_params(self):
        share = DynamicShareBase()
        browser = Mock()
        browser.execute_script.return_value = '11,417133530'

        context = share.get_comment_context(browser)

        self.assertEqual(context, {'oid': '417133530', 'type': '11'})

    def test_comment_api_uses_signed_wbi_time_sort(self):
        share = DynamicShareBase()
        browser = Mock()
        browser.execute_async_script.return_value = {
            'code': 0,
            'data': {
                'cursor': {
                    'all_count': 1,
                    'is_end': True,
                    'pagination_reply': {'next_offset': ''},
                },
                'replies': [],
            },
        }

        share.fetch_comment_page(
            browser, {'oid': '417133530', 'type': '11'}, page=1
        )

        endpoint = browser.execute_async_script.call_args.args[1]
        self.assertIn('/x/v2/reply/wbi/main?', endpoint)
        self.assertIn('mode=2', endpoint)
        self.assertIn('w_rid=', endpoint)
        self.assertIn('wts=', endpoint)

    def test_comment_wbi_cursor_pagination_finds_current_user(self):
        share = DynamicShareBase()
        share.user_id = '35549700'
        share.fetch_comment_page = Mock(side_effect=[
            {
                'cursor': {
                    'all_count': 40,
                    'is_end': False,
                    'pagination_reply': {'next_offset': 'next-page'},
                },
                'replies': [{'rpid': 'other', 'member': {'mid': 123}, 'content': {'message': '别人'}}],
            },
            {
                'cursor': {
                    'all_count': 40,
                    'is_end': True,
                    'pagination_reply': {'next_offset': ''},
                },
                'replies': [{'rpid': 'mine', 'member': {'mid': 35549700}, 'content': {'message': '我的评论'}}],
            },
        ])

        state = share.get_current_user_comments(
            Mock(), context={'oid': '1', 'type': '11'}, pages=2
        )

        self.assertEqual(state['comments'], [{'rpid': 'mine', 'content': '我的评论'}])
        self.assertEqual(
            share.fetch_comment_page.call_args_list[1].kwargs.get('offset'),
            'next-page',
        )

    def test_comment_context_reset_discards_previous_navigation_logs(self):
        share = DynamicShareBase()
        browser = Mock()
        old_entry = {'message': json.dumps({'message': {
            'method': 'Network.requestWillBeSent',
            'params': {'request': {'url': 'https://api.bilibili.com/x/v2/reply/wbi/main?oid=old&type=11'}},
        }})}
        new_entry = {'message': json.dumps({'message': {
            'method': 'Network.requestWillBeSent',
            'params': {'request': {'url': 'https://api.bilibili.com/x/v2/reply/wbi/main?oid=new&type=11'}},
        }})}
        browser.get_log.side_effect = [[old_entry], [new_entry]]

        share.reset_comment_log(browser)
        context = share.get_comment_context(browser)

        self.assertEqual(context, {'oid': 'new', 'type': '11'})

    def test_truncated_comment_pagination_is_unknown_not_no_comment(self):
        share = DynamicShareBase()
        share.user_id = '35549700'
        share.fetch_comment_page = Mock(return_value={
            'page': {'count': 100, 'size': 20, 'num': 1},
            'replies': [],
        })

        state = share.get_current_user_comments(
            Mock(), context={'oid': '1', 'type': '11'}, pages=1
        )

        self.assertIsNone(state)

    def test_comment_pagination_rejects_total_regression(self):
        share = DynamicShareBase()
        share.user_id = '35549700'
        share.fetch_comment_page = Mock(side_effect=[
            {'page': {'count': 59, 'size': 20, 'num': 1}, 'replies': [{'rpid': 1}]},
            {'page': {'count': 0, 'size': 20, 'num': 2}, 'replies': []},
        ])

        state = share.get_current_user_comments(
            Mock(), context={'oid': '1', 'type': '11'}, pages=2
        )

        self.assertIsNone(state)

    def test_comment_api_extracts_hot_current_user_comment(self):
        data = {
            'replies': [],
            'hots': [{
                'rpid': 12,
                'member': {'mid': 35549700},
                'content': {'message': '热评也是我的'},
            }],
        }

        comments = DynamicShareBase.extract_current_user_comments(data, '35549700')

        self.assertEqual(comments, [{'rpid': '12', 'content': '热评也是我的'}])

    def test_comment_api_extracts_nested_current_user_reply(self):
        data = {
            'replies': [{
                'rpid': 10,
                'member': {'mid': 999},
                'content': {'message': '别人'},
                'replies': [{
                    'rpid': 11,
                    'member': {'mid': 35549700},
                    'content': {'message': '我的回复'},
                }],
            }],
        }

        comments = DynamicShareBase.extract_current_user_comments(data, '35549700')

        self.assertEqual(comments, [{'rpid': '11', 'content': '我的回复'}])

    def test_comment_api_extracts_only_current_users_comments(self):
        data = {
            'replies': [
                {'rpid': 1, 'member': {'mid': 999}, 'content': {'message': '别人'}},
                {'rpid': 2, 'member': {'mid': 35549700}, 'content': {'message': '我的'}},
            ],
            'top_replies': [
                {'rpid': 3, 'mid': 35549700, 'content': {'message': '置顶'}},
            ],
        }

        comments = DynamicShareBase.extract_current_user_comments(data, '35549700')

        self.assertEqual([item['rpid'] for item in comments], ['2', '3'])
        self.assertEqual([item['content'] for item in comments], ['我的', '置顶'])

    def test_comment_does_not_submit_when_editor_is_hidden(self):
        share = DynamicShareBase()
        browser = Mock()
        comments = Mock()
        share.wait_css = Mock(return_value=comments)
        share.click_by_js = Mock()
        share.get_comment_context = Mock(return_value={'oid': '417133530', 'type': '11'})
        share.get_current_user_comments = Mock(return_value={'known': True, 'comments': []})

        with patch('service.share_service.share_one_dynamic.WebDriverWait') as wait:
            wait.return_value.until.side_effect = TimeoutException()
            with self.assertRaisesRegex(RuntimeError, '评论输入框不可用'):
                share.commit_comment(browser, Mock(), 'hello')

        browser.execute_script.assert_called_once_with(
            "arguments[0].scrollIntoView({block: 'center'});", comments,
        )
        share.click_by_js.assert_not_called()

    def test_comment_editor_timeout_marks_participation_incomplete(self):
        share = DynamicShareBase()
        browser = Mock()
        chains = Mock()
        share.wait_page_ready = Mock()
        share.verify_official_lottery = Mock(return_value=(True, ''))
        share.resolve_lottery_time = Mock()
        share.is_expired_dynamic = Mock(return_value=False)
        share.ensure_publish_cookie = Mock()
        share.get_up_info = Mock()
        share.get_up_id_from_initial_state = Mock(return_value='123')
        share.add_up_id = Mock()
        share.upIds = ['123']
        share.upUrls = ['https://space.bilibili.com/123']
        share.get_follow_relation = Mock(return_value={'followed': True})
        share.wait_clickable_css = Mock(return_value=Mock())
        share.wait_css = Mock(side_effect=TimeoutException('comment editor missing'))
        share.click_by_js = Mock()
        share.wait_follow_relation = Mock(return_value=True)
        share.is_done_text = Mock(return_value=True)

        with patch.object(share, 'click_follow_all'), patch.object(
            share, 'click_like'
        ), patch.object(
            share, 'click_reserve'
        ), patch.object(
            share, 'has_current_user_comment', return_value=False
        ), patch.object(
            share, 'is_already_forwarded', side_effect=[False, True]
        ), patch.object(
            share, 'click_share'
        ) as click_share, patch(
            'service.share_service.share_one_dynamic.random_sleep'
        ):
            share.commit_comment = Mock(side_effect=TimeoutException('comment editor missing'))
            share.share_one(
                browser, chains, 'https://www.bilibili.com/opus/123', 'share', 'comment',
                required_actions=['follow', 'comment', 'forward'],
            )

        click_share.assert_not_called()
        self.assertEqual(share.share_status, 3)
        self.assertIn('comment editor missing', share.last_error)

    def test_share_one_uses_forward_root_reference_for_dedupe(self):
        share = DynamicShareBase()
        browser = Mock()
        browser.current_url = 'https://t.bilibili.com/1272633315574153218'
        seen = {}

        def fake_forwarded(driver, url, *args, **kwargs):
            seen['reference_ids'] = list(share.forward_reference_ids)
            return True

        with patch.object(share, 'wait_page_ready'), patch.object(
            share, 'is_expired_dynamic', return_value=False
        ), patch.object(share, 'ensure_publish_cookie'), patch.object(
            share, '_request_detail_endpoint',
            return_value={'orig': {'id_str': '1272349813424259107'}},
        ), patch.object(
            share, 'is_already_forwarded', side_effect=fake_forwarded
        ), patch.object(share, 'click_share') as click_share, patch(
            'service.share_service.share_one_dynamic.random_sleep'
        ):
            share.share_one(
                browser, Mock(),
                'https://t.bilibili.com/1272633315574153218',
                'share', 'comment', lottery_kind='plain_text',
                lottery_end_time='2099-12-31 00:00:00',
                required_actions=['forward'],
            )

        self.assertIn('1272633315574153218', seen['reference_ids'])
        self.assertIn('1272349813424259107', seen['reference_ids'])
        click_share.assert_not_called()
        self.assertEqual(share.share_status, 0)

    def test_plain_text_lottery_does_not_call_official_notice_before_actions(self):
        share = DynamicShareBase()
        share.wait_page_ready = Mock()
        share.is_expired_dynamic = Mock(return_value=False)
        share.ensure_publish_cookie = Mock()
        share.verify_official_lottery = Mock(
            side_effect=AssertionError('plain text must not call official API')
        )
        with patch.object(share, 'click_follow_all'), patch.object(
            share, 'click_like'
        ), patch.object(
            share, 'click_reserve'
        ), patch.object(
            share, 'has_current_user_comment', return_value=False
        ), patch.object(
            share, 'commit_comment'
        ), patch.object(
            share, 'is_already_forwarded', return_value=False
        ), patch.object(
            share, 'click_share'
        ) as click_share, patch(
            'service.share_service.share_one_dynamic.random_sleep'
        ):
            browser = Mock()
            chains = Mock()
            share.share_one(
                browser, chains, 'https://www.bilibili.com/opus/123',
                'share', 'comment', lottery_kind='plain_text',
                lottery_end_time='2099-12-31 00:00:00',
                required_actions=['forward'],
            )

        share.verify_official_lottery.assert_not_called()
        click_share.assert_called_once_with(browser, chains, 'share')

    def test_unconfirmed_lottery_stops_before_any_social_action(self):
        share = DynamicShareBase()
        with patch.object(share, 'wait_page_ready'), patch.object(
            share, 'verify_official_lottery', return_value=(False, 'not_lottery')
        ), patch.object(share, 'click_follow_all') as click_follow, patch.object(
            share, 'click_like'
        ) as click_like, patch.object(share, 'commit_comment') as commit_comment, patch.object(
            share, 'click_share'
        ) as click_share:
            share.share_one(
                Mock(), Mock(), 'https://www.bilibili.com/opus/123', 'share', 'comment'
            )

        click_follow.assert_not_called()
        click_like.assert_not_called()
        commit_comment.assert_not_called()
        click_share.assert_not_called()
        self.assertEqual(share.share_status, 4)
        self.assertIsNone(share.last_error)

    def test_verification_block_stops_before_any_dynamic_action(self):
        share = DynamicShareBase()
        with patch.object(
            share,
            'wait_page_ready',
            side_effect=BilibiliVerificationRequired('manual verification'),
        ), patch.object(share, 'click_follow_all') as click_follow, patch.object(
            share, 'click_like'
        ) as click_like, patch.object(share, 'click_share') as click_share:
            share.share_one(
                Mock(), Mock(), 'https://www.bilibili.com/opus/123', 'share', 'comment'
            )

        click_follow.assert_not_called()
        click_like.assert_not_called()
        click_share.assert_not_called()
        self.assertEqual(share.share_status, 3)
        self.assertIn('manual verification', share.last_error)

    def test_own_feed_request_includes_full_browser_feed_parameters(self):
        share = DynamicShareBase()
        share.user_id = '35549700'
        browser = Mock()
        browser.execute_async_script.return_value = {
            'code': 0, 'items': [], 'has_more': False, 'offset': '',
        }

        share._find_forward_in_own_feed(browser, {'123'}, pages=1)

        endpoint = browser.execute_async_script.call_args.args[1]
        self.assertIn('host_mid=35549700', endpoint)
        self.assertIn('platform=web', endpoint)
        self.assertIn('features=itemOpusStyle', endpoint)
        self.assertIn('web_location=333.1387', endpoint)

    def test_share_clears_prefilled_editor_before_typing(self):
        browser = Mock()
        share = DynamicShareBase()
        share.wait_clickable_css = Mock(return_value=Mock())
        editor = Mock()
        editor.get_attribute.return_value = 'share content'
        share.wait_css = Mock(return_value=editor)
        share.clear_contenteditable = Mock()
        share.focus_contenteditable_start = Mock()
        share.click_by_js = Mock()
        share.find_share_publish_btn = Mock(return_value=Mock())
        share.wait_share_success = Mock()

        with patch('service.share_service.share_one_dynamic.random_sleep'):
            share.click_share(browser, Mock(), 'share content')

        share.clear_contenteditable.assert_called_once_with(browser, editor)
        editor.send_keys.assert_called_once_with('share content')

    def test_share_retries_when_first_click_does_not_open_editor(self):
        browser = Mock()
        share = DynamicShareBase()
        share.wait_clickable_css = Mock(return_value=Mock())
        editor = Mock()
        editor.get_attribute.return_value = 'share content'
        share.wait_css = Mock(side_effect=[TimeoutException('hydrating'), editor])
        share.clear_contenteditable = Mock()
        share.focus_contenteditable_start = Mock()
        share.click_by_js = Mock()
        share.find_share_publish_btn = Mock(return_value=Mock())
        share.wait_share_success = Mock()

        with patch('service.share_service.share_one_dynamic.random_sleep'), \
                patch('service.share_service.share_one_dynamic.time.sleep'):
            share.click_share(browser, Mock(), 'share content')

        self.assertEqual(share.wait_css.call_count, 2)
        self.assertEqual(share.wait_clickable_css.call_count, 2)
        share.find_share_publish_btn.assert_called_once()

    def test_publish_success_survives_stale_modal_during_confirmation(self):
        browser = Mock()
        share = DynamicShareBase()
        share.wait_clickable_css = Mock(return_value=Mock())
        editor = Mock()
        editor.get_attribute.return_value = 'share content'
        share.wait_css = Mock(return_value=editor)
        share.clear_contenteditable = Mock()
        share.focus_contenteditable_start = Mock()
        share.click_by_js = Mock()
        share.find_share_publish_btn = Mock(return_value=Mock())
        share.wait_share_success = Mock(
            side_effect=StaleElementReferenceException('modal rerendered after publish')
        )

        with patch('service.share_service.share_one_dynamic.random_sleep'):
            share.click_share(browser, Mock(), 'share content')

        share.wait_share_success.assert_called_once_with(browser)

    def test_up_uid_falls_back_to_www_opus_without_dynamic_api(self):
        browser = Mock()
        browser.current_url = 'https://t.bilibili.com/1268647448530649174'
        share = DynamicShareBase()
        share.get_up_id_from_initial_state = Mock(side_effect=[None, '3546802148084393'])
        share.get_up_id_from_dynamic_api = Mock(return_value=None)
        share.get_visible_elements = Mock(return_value=[])

        share.get_up_info(browser)

        self.assertEqual(share.upId, '3546802148084393')

    def test_up_uid_falls_back_to_www_opus_when_t_bilibili_lacks_author(self):
        browser = Mock()
        browser.current_url = 'https://t.bilibili.com/1268647448530649174'
        share = DynamicShareBase()
        share.get_up_id_from_initial_state = Mock(side_effect=[None, '3546802148084393'])
        share.get_up_id_from_dynamic_api = Mock(side_effect=[None, '3546802148084393'])
        share.get_visible_elements = Mock(return_value=[])

        share.get_up_info(browser)

        self.assertEqual(share.upId, '3546802148084393')
        browser.get.assert_any_call('https://www.bilibili.com/opus/1268647448530649174')

    def test_follow_uses_csrf_relation_api_instead_of_requiring_profile_button(self):
        browser = Mock()
        browser.get_cookies.return_value = [
            {'name': 'bili_jct', 'value': 'csrf-token'},
            {'name': 'SESSDATA', 'value': 'session'},
        ]
        browser.execute_async_script.return_value = {'code': 0, 'message': '0'}
        share = DynamicShareBase()

        result = share.follow_by_api(browser, '12345')

        self.assertEqual(result, {'code': 0, 'message': '0'})
        args = browser.execute_async_script.call_args.args
        self.assertIn('x/relation/modify', args[0])
        self.assertEqual(args[1], '12345')
        self.assertEqual(args[2], 'csrf-token')

    def test_follow_api_stops_when_csrf_cookie_is_missing(self):
        browser = Mock()
        browser.get_cookies.return_value = [
            {'name': 'SESSDATA', 'value': 'session'},
        ]
        share = DynamicShareBase()

        with self.assertRaises(Exception):
            share.follow_by_api(browser, '12345')

        browser.execute_async_script.assert_not_called()


if __name__ == '__main__':
    unittest.main()
