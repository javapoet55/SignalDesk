"""Email verification limits and browser flows, using a fake clock and mailbox."""
import os
import unittest
from unittest.mock import patch

import login_otp as otp
import server
from test_server import LiveServer, _REAL_PROTECTED_CHANGE_LABEL


class EmailLimits(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.multiple(otp, _PENDING={}, _SENDS=[], _FAILURES=[]))
        self.enterContext(patch.object(otp, "configured", return_value=True))
        self.email = self.enterContext(patch.object(otp, "_email"))
        self.clock = self.enterContext(patch.object(otp, "time")).time
        self.clock.return_value = 10000

    def test_login_and_all_change_ids_have_separate_rolling_limits(self):
        otp.start()
        for i in range(5):
            otp.start(purpose=f"change:{i}")
            self.clock.return_value += 30
        with self.assertRaises(otp.SendLimited) as blocked:
            otp.start(purpose="change:another")
        self.assertEqual(blocked.exception.retry_after, 3450)
        self.assertIn("57 minutes 30 seconds", str(blocked.exception))
        otp.start()
        self.clock.return_value = 13599.9
        with self.assertRaisesRegex(otp.SendLimited, "wait 1 second before"):
            otp.start(purpose="change:new")
        self.clock.return_value = 13600
        otp.start(purpose="change:new")
        self.assertEqual(self.email.call_count, 8)

    def test_delivery_failure_keeps_cooldown_and_previous_code_without_using_hourly_slot(self):
        token = otp.start()
        code = self.email.call_args.args[0]
        for _ in range(5):
            self.clock.return_value += 30
            self.email.side_effect = otp.OTPError("Delivery failed")
            with self.assertRaisesRegex(otp.OTPError, "Delivery failed"):
                otp.start(previous=token)
            with self.assertRaisesRegex(otp.SendLimited, "wait 30 seconds"):
                otp.start(previous=token)
        self.assertTrue(otp.verify(token, code))
        self.email.side_effect = None
        self.clock.return_value += 30
        otp.start()

    def test_concurrent_requests_share_the_reservation(self):
        def while_sending(*args):
            with self.assertRaises(otp.SendLimited):
                otp.start()

        self.email.side_effect = while_sending
        otp.start()
        self.email.assert_called_once()

    def portal(self):
        self.enterContext(patch.dict(os.environ, LOGIN_OTP_ENABLED="true", CHANGE_OTP_ENABLED="false",
                                     LOGIN_OTP_EMAIL="owner@example.test"))
        self.enterContext(patch.object(server, "protected_change_label", _REAL_PROTECTED_CHANGE_LABEL))
        self.enterContext(patch.object(server, "_BROWSER_SESSIONS", {}))
        self.enterContext(patch.object(server, "_CHANGES", server.cg.PendingChanges()))
        self.host = LiveServer()
        self.addCleanup(self.host.close)
        self.credentials = {"username": "admin", "password": "pw-123"}

    def post(self, path, form, cookie=""):
        return self.host.request("POST", path, auth=None, form=form,
                                 headers={"Cookie": cookie, "Origin": f"http://127.0.0.1:{self.host.port}"})

    def test_repeat_login_reuses_only_the_same_browser_challenge(self):
        self.portal()
        response, _ = self.post("/login", self.credentials)
        cookie = response.getheader("Set-Cookie").split(";")[0]
        self.clock.return_value += 40
        response, _ = self.post("/login", self.credentials, cookie)
        self.assertEqual(response.getheader("Location"), "/verify")
        self.assertIsNone(response.getheader("Set-Cookie"))
        self.email.assert_called_once()
        response, _ = self.post("/verify/resend", {}, cookie)
        self.assertEqual(response.getheader("Location"), "/verify")
        self.assertEqual(self.email.call_count, 2)
        self.assertFalse(otp.pending(cookie.split("=")[1]))
        response, body = self.post("/login", self.credentials)
        self.assertEqual((response.status, response.getheader("Retry-After")), (429, "30"))
        self.assertIn(b"wait 30 seconds", body)

    def test_optional_change_codes_do_not_lock_out_sign_in(self):
        self.portal()
        self.enterContext(patch.dict(os.environ, CHANGE_OTP_ENABLED="true"))
        response, _ = self.post("/login", self.credentials)
        cookie = response.getheader("Set-Cookie").split(";")[0]
        response, _ = self.post("/verify", {"code": self.email.call_args.args[0]}, cookie)
        session = response.getheader("Set-Cookie").split(";")[0]
        store = self.host.app.schedules
        job = store.add(["scanner"], "latest", "close", "weekdays", "", "13:00")
        path = "/strategies/schedule/cancel"
        for _ in range(5):
            response, _ = self.post(path, {"id": job["id"]}, session)
            location = response.getheader("Location")
            self.assertTrue(location.startswith("/confirm-change?id="))
            self.clock.return_value += 30
        response, _ = self.post("/confirm-change/resend", {"id": location.split("=")[1]}, session)
        self.assertEqual((response.status, response.getheader("Retry-After")), (429, "3450"))
        response, _ = self.post(path, {"id": job["id"]}, session)
        self.assertEqual((response.status, response.getheader("Retry-After")), (429, "3450"))
        self.assertTrue(any(j["id"] == job["id"] and j["status"] == "scheduled" for j in store.jobs()))
        response, _ = self.post("/login", self.credentials)
        self.assertEqual(response.getheader("Location"), "/verify")
        self.assertEqual(self.email.call_count, 7)

    def test_full_login_quota_still_allows_verification_and_schedule_cancellation(self):
        self.portal()
        for _ in range(5):
            response, _ = self.post("/login", self.credentials)
            self.assertEqual(response.getheader("Location"), "/verify")
            self.clock.return_value += 30
        cookie = response.getheader("Set-Cookie").split(";")[0]
        response, body = self.post("/verify/resend", {}, cookie)
        self.assertEqual((response.status, response.getheader("Retry-After")), (429, "3450"))
        self.assertIn(b"57 minutes 30 seconds", body)
        response, _ = self.post("/verify", {"code": self.email.call_args.args[0]}, cookie)
        self.assertEqual(response.getheader("Location"), "/")
        session = response.getheader("Set-Cookie").split(";")[0]
        store = self.host.app.schedules
        job = store.add(["scanner"], "latest", "close", "weekdays", "", "13:00")
        response, _ = self.post("/strategies/schedule/cancel", {"id": job["id"]}, session)
        self.assertEqual(response.getheader("Location"), "/strategies#activity")
        self.assertEqual(self.email.call_count, 5)
        self.assertFalse(any(j["id"] == job["id"] and j["status"] == "scheduled" for j in store.jobs()))
