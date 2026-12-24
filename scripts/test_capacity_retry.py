import unittest
import capacity_retry as cr
import resume_mac


class RetryTests(unittest.TestCase):
    def setUp(self):
        self.notes = [dict(annotation_level="failure", message=cr.NO_HOST),
                      dict(annotation_level="notice", message=cr.CAPACITY + " may experience longer queue times.")]
        self.jobs = [dict(name="plan", conclusion="success")] + [
            dict(name=s, conclusion="skipped") for s in cr.STAGES]
        self.mark_unassigned(1)

    def mark_unassigned(self, index=1):
        # Model job allocation before the first step ran.
        for i, job in enumerate(self.jobs):
            job["conclusion"] = "success" if i < index else "skipped"
        self.jobs[index].update(conclusion="cancelled", labels=["macos-26"],
                                runner_id=0, runner_name="", steps=[], id=42)

    def check(self, runner="macos-26", retries=0):
        return cr.retryable(self.jobs, lambda _: self.notes, runner, retries)

    def test_all_stages(self):
        for i, name in enumerate(cr.STAGES, 1):
            self.mark_unassigned(i)
            self.assertEqual(self.check(), (name, "macos-15"))

    def test_rotate_and_stop(self):
        self.jobs[1]["labels"] = ["macos-15"]
        self.assertEqual(self.check("macos-15", 1), ("build", "xcode-27"))
        self.assertIsNone(self.check("macos-15", 2))
        self.jobs[1]["labels"] = ["xcode-27"]
        self.assertEqual(self.check("xcode-27"), ("build", "macos-26"))
        self.jobs[1]["labels"] = ["self-hosted"]
        self.assertIsNone(self.check("self-hosted"))
        self.jobs[1]["labels"] = ["xcode-27-xlarge"]
        self.assertIsNone(self.check("xcode-27-xlarge"))

    def test_no_retry_after_execution(self):
        for field, value in [("runner_id", 23), ("runner_name", "Mac"), ("steps", [{"name": "Verify"}])]:
            self.mark_unassigned(1)
            self.jobs[1][field] = value
            self.assertIsNone(self.check())

    def test_hosted_runner_unassigned_without_optional_notice(self):
        self.notes = self.notes[:1]
        self.jobs[1]["labels"] = ["xcode-27"]
        self.assertEqual(self.check("xcode-27"), ("build", "macos-26"))
        self.jobs[1]["steps"] = [{"name": "Set up job"}]
        self.assertIsNone(self.check("xcode-27"))

    def test_no_retry_for_manual_cancellation_or_other_error(self):
        original = self.notes
        for notes in [[], original[1:], [dict(annotation_level="failure", message="Cancelled by user")],
                      original + [dict(annotation_level="failure", message="Other")]]:
            self.notes = notes
            self.assertIsNone(self.check())

    def test_no_retry_after_publication_or_failed_plan(self):
        self.jobs[0]["conclusion"] = "failure"
        self.assertIsNone(self.check())
        self.jobs[0]["conclusion"] = "success"
        self.jobs[-1]["conclusion"] = "success"
        self.assertIsNone(self.check())
        for job in self.jobs:
            job["conclusion"] = "success"
        self.assertIsNone(self.check())

    def resume(self, *, attempt=1, latest=1, head="pinned", **override):
        repo = "hyunchanwi/SpaceTab"
        run = dict(id=1, run_attempt=attempt, status="completed", conclusion="failure",
                   path=".github/workflows/maintenance.yml", event="schedule", head_branch="main",
                   head_sha="pinned", head_repository={"full_name": repo})
        run.update(override)
        routes = {
            "actions/runs/1": run,
            f"actions/runs/1/attempts/{attempt}/jobs?per_page=100": {"jobs": self.jobs},
            "check-runs/42/annotations": self.notes,
            "commits/main": {"sha": head},
            "actions/workflows/maintenance.yml/runs?branch=main&per_page=1": {"workflow_runs": [{"id": latest}]},
        }
        return resume_mac.target(routes.__getitem__, repo, "pinned", 1, attempt)

    def test_resume_only_after_a_successful_build(self):
        self.assertIsNone(self.resume())
        for i in (2, 3, 4):
            self.mark_unassigned(i)
            self.assertEqual(self.resume(), (42, cr.STAGES[i - 1], "macos-15"))
            self.assertEqual(self.resume(attempt=2), (42, cr.STAGES[i - 1], "macos-15"))
            self.assertIsNone(self.resume(attempt=3))
        self.jobs[4]["steps"] = [{"name": "Publish update"}]
        self.assertIsNone(self.resume())

    def test_only_resume_current_trusted_workflow(self):
        self.mark_unassigned(2)
        for bad in (dict(latest=2), dict(head="new"), dict(head_repository={"full_name":"other/project"}),
                    dict(status="queued"), dict(event="pull_request"), dict(head_branch="test"),
                    dict(head_sha="stale"), dict(run_attempt=2), dict(path="other.yml"),
                    dict(conclusion="cancelled")):
            self.assertIsNone(self.resume(**bad))
        self.jobs[2]["conclusion"] = "failure"
        self.jobs[2]["runner_id"] = 9
        self.assertIsNone(self.resume())


if __name__ == "__main__":
    unittest.main()
