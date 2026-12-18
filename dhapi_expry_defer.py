#!/usr/bin/env python3
"""Defer dhlottery 90-day password-change nag without changing the password.

After the login POST the site may redirect to /mbrsrvc/ExpryPswdNoti instead of
loginSuccess. At that point the session is NOT logged in yet. The page's
"다음에 변경" button (ExpryPswdNotiM.fn_nxtChg) does:

    POST /mbrsrvc/nxtChngProc.do  {}         -> {"data": {"resultCnt": N, ...}}
    if resultCnt > 0: location.href = /login/loginSuccess.do?returnUrl=/main

dhapi 4.2.4 treats the redirect as login failure. This module monkeypatches
LotteryClient._login to do the same two steps, then checks the session really is
logged in before the purchase continues. It never submits a new password.

History: the first version (#18, 2026-09-19) called /sy/updatePswdChgLate.do,
the header's old confirm handler (removed from the site on 2026-03-19). On the
expiry page that endpoint answers 200 with data.userId="" and changes nothing,
and loginSuccess was never reached, so the 2026-12-18 purchase ran logged out
and failed with KeyError: 'result'.
"""
from __future__ import annotations

import json
import sys

BASE_URL = "https://www.dhlottery.co.kr"
EXPRY_URL_MARK = "ExpryPswdNoti"
EXPRY_PAGE = "/mbrsrvc/ExpryPswdNoti"
DEFER_URL = f"{BASE_URL}/mbrsrvc/nxtChngProc.do"
DEFER_REFERER = f"{BASE_URL}{EXPRY_PAGE}"
LOGIN_SUCCESS_URL = f"{BASE_URL}/login/loginSuccess.do?returnUrl=/main"
LOGIN_PROBE_URL = f"{BASE_URL}/mypage/mylotteryledger"
REDIRECT_CODES = (301, 302, 303, 307, 308)


def is_expiry_notice_error(message: str) -> bool:
    return EXPRY_URL_MARK in (message or "")


def _result_count(data) -> int:
    try:
        return int(data.get("resultCnt") or 0)
    except (TypeError, ValueError):
        return 0


def defer_password_change(session, timeout: int = 10):
    """POST what the expiry page's 다음에 변경 sends. Raises on failure. No password."""
    headers = {
        "Accept": "application/json, text/javascript, */*; q=0.01",
        "Content-Type": "application/json;charset=UTF-8",
        "X-Requested-With": "XMLHttpRequest",
        "AJAX": "true",
        "requestMenuUri": EXPRY_PAGE,
        "Origin": BASE_URL,
        "Referer": DEFER_REFERER,
    }
    resp = session.post(DEFER_URL, headers=headers, json={}, timeout=timeout)
    if resp.status_code != 200:
        raise RuntimeError(
            f"비밀번호 다음에 변경 요청 실패 (Status: {resp.status_code})"
        )
    try:
        body = resp.json()
    except (ValueError, json.JSONDecodeError) as exc:
        raise RuntimeError("비밀번호 다음에 변경 응답이 JSON이 아닙니다") from exc
    if not isinstance(body, dict) or not isinstance(body.get("data"), dict):
        raise RuntimeError("비밀번호 다음에 변경 응답 형식이 올바르지 않습니다")
    data = body["data"]
    if _result_count(data) <= 0:
        reason = data.get("resultMsg") or body.get("resultMessage") or "resultCnt=0"
        raise RuntimeError(f"비밀번호 다음에 변경이 거절됐습니다 ({reason})")
    return body


def is_logged_in(session, timeout: int = 10) -> bool:
    """A logged-out session is redirected from the my-page ledger to /login."""
    resp = session.get(LOGIN_PROBE_URL, timeout=timeout, allow_redirects=False)
    if resp.status_code in REDIRECT_CODES:
        return "/login" not in (resp.headers.get("Location") or "")
    return resp.status_code == 200


def finish_dhapi_login_session(client, timeout: int = 10) -> None:
    """Complete the login like the page does, then the tail of dhapi 4.2.4 _login."""
    session = client._session
    session.get(LOGIN_SUCCESS_URL, timeout=timeout, allow_redirects=True)
    if not is_logged_in(session, timeout=timeout):
        raise RuntimeError(
            "비밀번호 다음에 변경 뒤에도 로그인이 완료되지 않았습니다 (구매하지 않음)"
        )
    session.get(f"{client._base_url}/main", timeout=timeout)
    session.get(client._game645_page, timeout=timeout, allow_redirects=True)


def wrap_login(original_login):
    def _login(self):
        try:
            return original_login(self)
        except RuntimeError as exc:
            if not is_expiry_notice_error(str(exc)):
                raise
            defer_password_change(self._session)
            print(
                "dhlottery password expiry notice: deferred with 다음에 변경 "
                "(no password change)",
                file=sys.stderr,
            )
            finish_dhapi_login_session(self)
            return None

    return _login


def install() -> None:
    from dhapi.port.lottery_client import LotteryClient

    if getattr(LotteryClient._login, "_expry_defer_installed", False):
        return
    patched = wrap_login(LotteryClient._login)
    patched._expry_defer_installed = True
    LotteryClient._login = patched


def main(argv: list[str] | None = None) -> None:
    install()
    args = list(sys.argv[1:] if argv is None else argv)
    sys.argv = ["dhapi", *args]
    from dhapi.main import main as dhapi_main

    dhapi_main()


if __name__ == "__main__":
    main()
