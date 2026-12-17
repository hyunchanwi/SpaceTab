import io
import unittest
from unittest.mock import Mock, patch
import subprocess
import notify_release as notify


class NotifyReleaseTests(unittest.TestCase):
    endpoint = "https://spacetab.owner.workers.dev/publish"
    plan = {"version": "1.0.118", "build": "20261217081758"}

    @patch("notify_release.time.sleep")
    def test_check_retries_timeout_and_stale_replay_without_republishing(self, sleep):
        run = Mock(side_effect=[subprocess.TimeoutExpired("swift", 40), Mock(returncode=1), Mock(returncode=0)])
        notify.check_replay(self.endpoint, self.plan, run)
        self.assertEqual(run.call_count, 3)
        self.assertEqual(sleep.call_count, 2)
        self.assertEqual(run.call_args.args[0][-3:], ["wss://spacetab.owner.workers.dev/events",
                                                     self.plan["build"], self.plan["version"]])

    @patch("notify_release.time.sleep")
    def test_failed_replay_requires_attention(self, sleep):
        run = Mock(return_value=Mock(returncode=1))
        with self.assertRaises(RuntimeError):
            notify.check_replay(self.endpoint, self.plan, run)
        self.assertEqual(run.call_count, 3)

    def test_bad_probe_inputs_do_not_run(self):
        run = Mock()
        with self.assertRaises(ValueError):
            notify.check_replay("https://other.invalid/publish", self.plan, run)
        with self.assertRaises(ValueError):
            notify.check_replay(self.endpoint, dict(self.plan, build="bad"), run)
        run.assert_not_called()

    def test_only_public_feed_bytes_are_posted_without_credentials(self):
        opener = Mock()
        result = io.BytesIO(b'{"accepted":true}')
        opener.open.return_value.__enter__ = Mock(return_value=result)
        opener.open.return_value.__exit__ = Mock(return_value=False)
        self.assertTrue(notify.publish("https://spacetab.owner.workers.dev/publish", b"signed public feed", opener))
        request = opener.open.call_args.args[0]
        self.assertEqual(request.data, b"signed public feed")
        self.assertEqual(request.method, "POST")
        self.assertNotIn("Authorization", request.headers)

    def test_untrusted_endpoints_and_oversized_payloads_are_rejected_before_network(self):
        opener = Mock()
        for url in ["http://owner.workers.dev/publish", "https://127.0.0.1/publish", "https://owner.workers.dev.evil.invalid/publish",
                    "https://key:secret@owner.workers.dev/publish", "https://owner.workers.dev/publish?token=secret"]:
            with self.assertRaises(ValueError):
                notify.publish(url, b"feed", opener)
        for feed in [b"", b"x" * 16385]:
            with self.assertRaises(ValueError):
                notify.publish("https://owner.workers.dev/publish", feed, opener)
        opener.open.assert_not_called()

    def test_redirects_are_not_followed(self):
        self.assertIsNone(notify.NoRedirect().redirect_request(None, None, 302, "redirect", {}, "http://127.0.0.1"))


if __name__ == "__main__":
    unittest.main()
