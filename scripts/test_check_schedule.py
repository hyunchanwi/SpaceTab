import datetime as dt
import unittest
from check_schedule import check
from recover_schedule import REHEARSAL, REPO


class ScheduleTests(unittest.TestCase):
    now = dt.datetime(2026, 12, 16, tzinfo=dt.timezone.utc)

    def run_at(self, hours, event="schedule", status="completed"):
        return dict(id=92, created_at=(self.now - dt.timedelta(hours=hours)).isoformat(),
                    event=event, status=status, head_branch="main")

    def test_timely(self):
        self.assertFalse(check([self.run_at(6), self.run_at(1, status="queued")], self.now))

    def test_manual_does_not_hide_silence(self):
        self.assertEqual(len(check([self.run_at(13), self.run_at(1, "workflow_dispatch")], self.now)), 1)

    def test_stuck(self):
        self.assertIn("Run 92", check([self.run_at(3, status="queued")], self.now)[0])

    def test_no_history(self):
        self.assertTrue(check([], self.now))

    def test_ignore_stalled_rehearsal_only(self):
        trial = dict(self.run_at(3, "workflow_dispatch", "queued"), display_title=REHEARSAL,
                     path=".github/workflows/maintenance.yml", head_repository={"full_name": REPO})
        self.assertFalse(check([self.run_at(6), trial], self.now))
        self.assertTrue(check([self.run_at(6), dict(trial, head_repository=None)], self.now))


if __name__ == "__main__":
    unittest.main()
