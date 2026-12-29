import datetime as dt
import json
import unittest
from unittest.mock import Mock

from recover_schedule import decision, recover, REHEARSAL, REPO


class RecoveryTests(unittest.TestCase):
    now = dt.datetime(2026, 12, 16, 8, 39, tzinfo=dt.timezone.utc)

    def run_at(self, minutes, status="completed", event="schedule", branch="main"):
        return dict(head_branch=branch, event=event, status=status,
                    created_at=(self.now - dt.timedelta(minutes=minutes)).isoformat())

    def api(self, second=None, state="active"):
        old = json.dumps({"workflow_runs": [self.run_at(1119)]})
        return Mock(side_effect=[old, json.dumps(dict(state=state,
                    path=".github/workflows/maintenance.yml")), second or old, ""])

    def test_thresholds(self):
        for grace in (30, 90):
            for age in (0, 359, 360 + grace - 1, 360 + grace, 1200):
                self.assertEqual(decision([self.run_at(age)], self.now, grace)[0], age >= 360 + grace)

    def test_busy_or_recent_manual(self):
        for r in [self.run_at(700, "queued"), self.run_at(500, "waiting"),
                  self.run_at(500, "in_progress"), self.run_at(5, event="workflow_dispatch")]:
            self.assertFalse(decision([self.run_at(1000), r], self.now, 30)[0])

    def test_empty_and_other_branches(self):
        self.assertFalse(decision([], self.now, 30)[0])
        self.assertTrue(decision([self.run_at(600), self.run_at(1, branch="dev")], self.now, 30)[0])

    def test_rehearsal_does_not_reset_the_clock(self):
        for status in ("in_progress", "completed"):
            check = dict(self.run_at(1, status, "workflow_dispatch"), display_title=REHEARSAL,
                         path=".github/workflows/maintenance.yml", head_repository={"full_name": REPO})
            self.assertTrue(decision([self.run_at(600), check], self.now, 30)[0])
            self.assertFalse(decision([self.run_at(600), dict(check, display_title="Browser maintenance")],
                                      self.now, 30)[0])

    def test_disabled(self):
        call = self.api(state="disabled_manually")
        with self.assertRaises(RuntimeError):
            recover(call, lambda: self.now, 30, True)
        self.assertEqual(call.call_count, 2)

    def test_race(self):
        call = self.api(second=json.dumps({"workflow_runs": [self.run_at(0)]}))
        recover(call, lambda: self.now, 30, True)
        self.assertEqual(call.call_count, 3)

    def test_dry_run(self):
        call = self.api()
        recover(call, lambda: self.now, 90, False)
        self.assertEqual(call.call_count, 1)

    def test_gap_dispatch(self):
        call = self.api()
        recover(call, lambda: self.now, 30, True)
        self.assertEqual(call.call_count, 4)
        call.assert_called_with("workflow", "run", "maintenance.yml", "--repo",
                                "hyunchanwi/SpaceTab", "--ref", "main",
                                "-f", "force=false", "-f", "retries=0")


if __name__ == "__main__":
    unittest.main()
