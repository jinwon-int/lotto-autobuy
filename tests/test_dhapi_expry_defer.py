import unittest
from unittest.mock import Mock

from dhapi_expry_defer import (
    DEFER_URL,
    LOGIN_PROBE_URL,
    LOGIN_SUCCESS_URL,
    defer_password_change,
    is_expiry_notice_error,
    is_logged_in,
    wrap_login,
)


class ExpiryNoticeDetectionTest(unittest.TestCase):
    def test_matches_the_18_sep_cron_error(self):
        message = (
            "로그인에 실패했습니다. (Status: 200, URL: "
            "https://www.dhlottery.co.kr/mbrsrvc/ExpryPswdNoti)"
        )
        self.assertTrue(is_expiry_notice_error(message))

    def test_wrong_password_is_not_deferred(self):
        self.assertFalse(
            is_expiry_notice_error("로그인에 실패했습니다. 아이디 또는 비밀번호를 확인해주세요.")
        )


def _resp(status=200, json_body=None, location=None):
    resp = Mock(status_code=status)
    resp.headers = {"Location": location} if location else {}
    if isinstance(json_body, Exception):
        resp.json.side_effect = json_body
    else:
        resp.json.return_value = json_body
    return resp


class DeferPasswordChangeTest(unittest.TestCase):
    def test_posts_empty_json_to_expiry_page_endpoint(self):
        session = Mock()
        session.post.return_value = _resp(json_body={"data": {"resultCnt": 1}})

        body = defer_password_change(session)

        self.assertEqual(body["data"]["resultCnt"], 1)
        session.post.assert_called_once()
        args, kwargs = session.post.call_args
        self.assertEqual(args[0], DEFER_URL)
        self.assertTrue(DEFER_URL.endswith("/mbrsrvc/nxtChngProc.do"))
        self.assertEqual(kwargs["json"], {})
        self.assertEqual(kwargs["headers"]["requestMenuUri"], "/mbrsrvc/ExpryPswdNoti")
        self.assertNotIn("password", str(kwargs).lower())
        self.assertNotIn("userPswd", str(kwargs))

    def test_rejects_bad_status_non_json_and_shape(self):
        session = Mock()
        for resp in (
            _resp(status=500),
            _resp(json_body=ValueError("not json")),
            _resp(json_body=["not", "a", "dict"]),
            _resp(json_body={"resultCode": None}),
        ):
            session.post.return_value = resp
            with self.assertRaises(RuntimeError):
                defer_password_change(session)

    def test_18_dec_answer_is_not_success(self):
        # What /sy/updatePswdChgLate.do returned on 2026-12-18 while logged out:
        # 200, resultCode null, empty userId. The old check took it as success.
        session = Mock()
        session.post.return_value = _resp(json_body={
            "resultCode": None, "resultMessage": None, "data": {"userId": ""},
        })
        with self.assertRaises(RuntimeError):
            defer_password_change(session)

    def test_zero_result_count_reports_site_message(self):
        session = Mock()
        session.post.return_value = _resp(
            json_body={"data": {"resultCnt": 0, "resultMsg": "유예 불가"}}
        )
        with self.assertRaisesRegex(RuntimeError, "유예 불가"):
            defer_password_change(session)


class LoginProbeTest(unittest.TestCase):
    def test_redirect_to_login_means_logged_out(self):
        session = Mock()
        session.get.return_value = _resp(
            status=302, location="https://www.dhlottery.co.kr/login"
        )
        self.assertFalse(is_logged_in(session))
        args, kwargs = session.get.call_args
        self.assertEqual(args[0], LOGIN_PROBE_URL)
        self.assertFalse(kwargs["allow_redirects"])

    def test_page_means_logged_in(self):
        session = Mock()
        session.get.return_value = _resp(status=200)
        self.assertTrue(is_logged_in(session))


def _client(get_side_effect):
    client = Mock()
    client._base_url = "https://www.dhlottery.co.kr"
    client._game645_page = "https://ol.dhlottery.co.kr/olotto/game/game645.do"
    client._session.get.side_effect = get_side_effect
    return client


def _site(logged_in):
    def get(url, **kwargs):
        if url == LOGIN_PROBE_URL:
            if logged_in:
                return _resp(status=200)
            return _resp(status=302, location="https://www.dhlottery.co.kr/login")
        return _resp(status=200)
    return get


class WrapLoginTest(unittest.TestCase):
    EXPIRY = RuntimeError(
        "로그인에 실패했습니다. (Status: 200, URL: "
        "https://www.dhlottery.co.kr/mbrsrvc/ExpryPswdNoti)"
    )

    def test_defers_then_completes_login_on_expiry_notice(self):
        client = _client(_site(logged_in=True))
        client._session.post.return_value = _resp(json_body={"data": {"resultCnt": 1}})

        wrap_login(Mock(side_effect=self.EXPIRY))(client)

        client._session.post.assert_called_once()
        self.assertEqual(client._session.post.call_args[0][0], DEFER_URL)
        urls = [c.args[0] for c in client._session.get.call_args_list]
        self.assertEqual(urls, [
            LOGIN_SUCCESS_URL,
            LOGIN_PROBE_URL,
            "https://www.dhlottery.co.kr/main",
            client._game645_page,
        ])

    def test_stops_before_purchase_when_still_logged_out(self):
        client = _client(_site(logged_in=False))
        client._session.post.return_value = _resp(json_body={"data": {"resultCnt": 1}})

        with self.assertRaisesRegex(RuntimeError, "로그인이 완료되지 않았습니다"):
            wrap_login(Mock(side_effect=self.EXPIRY))(client)
        urls = [c.args[0] for c in client._session.get.call_args_list]
        self.assertNotIn(client._game645_page, urls)

    def test_refused_deferral_does_not_continue(self):
        client = _client(_site(logged_in=True))
        client._session.post.return_value = _resp(json_body={"data": {"userId": ""}})
        with self.assertRaises(RuntimeError):
            wrap_login(Mock(side_effect=self.EXPIRY))(client)
        client._session.get.assert_not_called()

    def test_wrong_password_is_not_swallowed(self):
        original = Mock(
            side_effect=RuntimeError("로그인에 실패했습니다. 아이디 또는 비밀번호를 확인해주세요.")
        )
        client = Mock()
        with self.assertRaises(RuntimeError):
            wrap_login(original)(client)
        client._session.post.assert_not_called()


class ExecCommandTest(unittest.TestCase):
    def test_lotto_buy_keeps_audit_command_and_wraps_exec(self):
        from lotto_buy import DHAPI_EXPRY_WRAPPER, dhapi_exec_command

        audit = ["dhapi", "buy-lotto645", "1,2,3,4,5,6", "-y"]
        exec_cmd = dhapi_exec_command(audit)
        self.assertEqual(exec_cmd[1], str(DHAPI_EXPRY_WRAPPER))
        self.assertEqual(exec_cmd[2:], ["buy-lotto645", "1,2,3,4,5,6", "-y"])
        self.assertEqual(audit[0], "dhapi")


if __name__ == "__main__":
    unittest.main()
