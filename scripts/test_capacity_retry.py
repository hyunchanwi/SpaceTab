import json
import unittest
from unittest.mock import patch
import capacity_retry as cr
import resume_mac
from recover_schedule import REHEARSAL, REPO


class RetryTests(unittest.TestCase):
    def setUp(self):
        self.notes = [dict(annotation_level="failure", message=cr.NO_HOST),
                      dict(annotation_level="notice", message=cr.CAPACITY + " may experience longer queue times.")]
        self.jobs = [dict(name="plan", conclusion="success")] + [
            dict(name=s, conclusion="skipped") for s in cr.STAGES]
        self.mark_unassigned(1)
        self.selector = dict(name="select-builder", conclusion="success")
        self.source = dict(name="source-tests", conclusion="success")

    def graph(self):
        return [*self.jobs, self.selector, self.source]

    def mark_source_unassigned(self):
        self.source = dict(self.jobs[1], name="source-tests")
        self.jobs[1] = dict(name="build", conclusion="success")

    def mark_unassigned(self, index=1):
        # Model job allocation before the first step ran.
        for i, job in enumerate(self.jobs):
            job["conclusion"] = "success" if i < index else "skipped"
        label = "macos-26-intel" if self.jobs[index]["name"] == "sign" else "macos-26"
        self.jobs[index].update(conclusion="cancelled", labels=[label],
                                runner_id=0, runner_name="", steps=[], id=42)

    def check(self, runner="macos-26", retries=0):
        return cr.retryable(self.graph(), lambda _: self.notes, runner, retries)

    def test_all_stages(self):
        for i, name in enumerate(cr.STAGES, 1):
            self.mark_unassigned(i)
            if name == "sign":
                self.assertEqual(self.check("macos-26-intel"), (name, "macos-26"))
            else:
                self.assertEqual(self.check(), (name, "macos-15"))

    def test_intel_only_for_signing_and_only_on_initial_attempt(self):
        for i,name in enumerate(cr.STAGES,1):
            self.mark_unassigned(i)
            self.jobs[i]["labels"]=["macos-26-intel"]
            if name != "sign":
                self.assertIsNone(self.check("macos-26-intel"))
        self.mark_unassigned(1)
        self.mark_source_unassigned()
        self.assertEqual(self.check(), ("source-tests", "macos-15"))
        self.source["labels"]=["macos-26-intel"]
        self.assertIsNone(self.check("macos-26-intel"))

    def test_signing_retry_order_and_real_failure(self):
        self.mark_unassigned(2)
        self.assertEqual(self.resume(), (42, "sign", "macos-26"))
        self.assertIsNone(self.resume(attempt=2))
        self.jobs[2]["steps"]=[{"name":"Import signing identity"}]
        self.assertIsNone(self.resume())
        self.jobs[2]["steps"]=[]
        self.jobs[2]["labels"]=["macos-26"]
        self.assertIsNone(self.resume())
        self.assertEqual(self.resume(attempt=2), (42, "sign", "macos-15"))
        self.jobs[2]["labels"]=["macos-15"]
        self.assertIsNone(self.resume(attempt=3))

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

    def resume(self, *, attempt=1, latest=1, head="pinned", newer=(), current=None, retained=(), **override):
        repo = "hyunchanwi/SpaceTab"
        run = dict(id=1, run_attempt=attempt, status="completed", conclusion="failure",
                   path=".github/workflows/maintenance.yml", event="schedule", head_branch="main",
                   head_sha="pinned", head_repository={"full_name": repo},
                   display_title="Browser maintenance")
        run.update(override)
        if current is None:
            current = self.graph()
        attempt_jobs = [dict({"run_id": 1, "run_attempt": attempt}, **job) for job in current]
        routes = {
            "actions/runs/1": run,
            f"actions/runs/1/attempts/{attempt}/jobs?per_page=100": {"jobs": attempt_jobs},
            "actions/runs/1/jobs?filter=latest&per_page=100": {"jobs": [*retained, *attempt_jobs]},
            "check-runs/42/annotations": self.notes,
            "commits/main": {"sha": head},
            "actions/workflows/maintenance.yml/runs?branch=main&per_page=100":
                {"workflow_runs": [*newer, {"id": latest}]},
        }
        return resume_mac.target(routes.__getitem__, repo, "pinned", 1, attempt)

    def test_first_hosted_check_reuses_only_an_accepted_mini_app(self):
        step = dict(name=resume_mac.FORWARD_STEP, conclusion="success")
        selector = dict(name="select-builder", conclusion="success", steps=[step])
        self.selector = selector
        for attempt in (1, 2):
            self.assertEqual(self.resume(attempt=attempt), (42, "build", "macos-15"))
        self.assertIsNone(self.resume(attempt=3))
        self.assertIsNone(self.resume(event="workflow_dispatch", display_title=REHEARSAL))
        self.assertIsNone(self.resume(display_title="unrecognized"))
        for steps in ([], [step, step], [dict(step, conclusion="skipped")],
                      [dict(step, conclusion="failure")], [dict(step, name="different")]):
            selector["steps"] = steps
            self.assertIsNone(self.resume())
        selector.update(steps=[step], conclusion="failure")
        self.assertIsNone(self.resume())
        selector["conclusion"] = "success"
        self.jobs[1]["steps"] = [dict(name="Set up job")]
        self.assertIsNone(self.resume())

    def test_source_tests_only_resume_with_a_successful_parallel_build(self):
        self.mark_source_unassigned()
        for route in ("skipped", "success"):  # hosted build, accepted external build
            self.selector["steps"] = [dict(name=resume_mac.FORWARD_STEP, conclusion=route)]
            self.assertEqual(self.resume(), (42, "source-tests", "macos-15"))
        self.assertIsNone(self.resume(latest=99))
        self.assertIsNone(self.resume(event="workflow_dispatch", display_title=REHEARSAL))
        self.assertIsNone(self.resume(conclusion="cancelled"))
        self.assertIsNone(self.resume(attempt=3))
        self.source["steps"] = [{"name": "Run source tests"}]
        self.assertIsNone(self.resume())
        self.source["steps"] = []
        self.notes = [dict(annotation_level="failure", message="Cancelled by user")]
        self.assertIsNone(self.resume())

    def test_parallel_failures_cannot_trigger_either_handler(self):
        self.selector["steps"] = [dict(name=resume_mac.FORWARD_STEP, conclusion="success")]
        self.source = dict(self.jobs[1], name="source-tests", id=43)
        for result in ("failure", "cancelled", "abandoned", "skipped", None):
            self.source["conclusion"] = result
            self.assertIsNone(self.check())
            self.assertIsNone(self.resume())
        self.jobs[1]["conclusion"] = "success"
        self.source["conclusion"] = "failure"
        self.selector["conclusion"] = "failure"
        self.assertIsNone(self.check())
        self.assertIsNone(self.resume())

    def test_unassigned_source_tests_never_dispatch_another_build(self):
        self.mark_source_unassigned()
        env = dict(GITHUB_REPOSITORY=REPO, GITHUB_RUN_ID="1", GITHUB_RUN_ATTEMPT="1",
                   MAC_RUNNER="macos-26", RETRIES="0")
        responses = [json.dumps({"jobs": self.graph()}), json.dumps(self.notes)]
        with patch.dict(cr.os.environ, env), patch("builtins.print"), \
             patch.object(cr.subprocess, "check_output", side_effect=responses), \
             patch("builtins.open") as output:
            cr.main()
            output.assert_not_called()

    def test_require_complete_unambiguous_graph(self):
        self.mark_unassigned(2)
        self.assertIsNone(self.resume(current=self.jobs))  # legacy workflow without parallel checks
        self.assertIsNone(self.resume(current=self.graph() + [self.source]))
        self.assertIsNone(self.resume(current=self.jobs + [self.selector]))
        self.assertIsNone(self.resume(current=self.jobs + [self.source]))
        self.source["conclusion"] = "skipped"
        self.assertIsNone(self.resume())

    def test_second_attempt_reuses_only_proven_prior_successes(self):
        self.mark_source_unassigned()
        current = [self.source, *self.jobs[2:]]
        retained = [dict(job, run_id=1, run_attempt=1, status="completed")
                    for job in (self.jobs[0], self.selector, self.jobs[1])]
        def retry():
            return self.resume(attempt=2, current=current, retained=retained)
        self.assertEqual(retry(), (42, "source-tests", "macos-15"))
        with patch.dict(retained[-1], run_attempt=2):
            self.assertEqual(retry(), (42, "source-tests", "macos-15"))
        for invalid in (dict(run_id=9), dict(run_attempt=3), dict(status="in_progress"),
                        dict(conclusion="failure"), dict(conclusion="skipped")):
            with self.subTest(invalid=invalid), patch.dict(retained[-1], invalid):
                self.assertIsNone(retry())
        with patch.dict(self.source, run_attempt=1):
            self.assertIsNone(retry())
        with patch.dict(self.source, run_id=2):
            self.assertIsNone(retry())
        retained.pop()
        self.assertIsNone(retry())

    def test_partial_second_attempt_preserves_verified_sibling_and_build(self):
        self.mark_unassigned(3)
        retained = [dict(job, run_id=1, run_attempt=1, status="completed")
                    for job in (*self.jobs[:3], self.selector, self.source)]
        self.assertEqual(self.resume(attempt=2, current=self.jobs[3:], retained=retained),
                         (42, "verify-signed", "macos-15"))
        self.assertIsNone(self.resume(attempt=2, current=self.jobs[3:], retained=retained[:-1]))

    def test_recheck_before_job_rerun(self):
        env = dict(GITHUB_REPOSITORY=REPO, GITHUB_SHA="pinned", FAILED_RUN="1", FAILED_ATTEMPT="1")
        source = (42, "source-tests", "macos-15")
        for recheck in (None, (43, "source-tests", "macos-15"), source):
            with patch.dict(resume_mac.os.environ, env), patch("builtins.print"), \
                 patch.object(resume_mac.time, "sleep"), \
                 patch.object(resume_mac, "target", side_effect=[source, recheck]), \
                 patch.object(resume_mac.subprocess, "run") as run:
                resume_mac.main()
                if recheck == source:
                    run.assert_called_once_with(["gh", "run", "rerun", "-R", REPO, "--job", "42"],
                                                check=True, timeout=30)
                else:
                    run.assert_not_called()

    def test_only_ignore_proven_rehearsals_on_current_revision(self):
        self.mark_unassigned(2)
        run = dict(id=2, path=".github/workflows/maintenance.yml", event="workflow_dispatch",
                   display_title=REHEARSAL, head_repository={"full_name": REPO},
                   head_branch="main", head_sha="pinned")
        self.assertEqual(self.resume(newer=[run]), (42, "sign", "macos-26"))
        self.assertIsNone(cr.latest_release([run], "pinned"))
        self.assertIsNone(cr.latest_release([], "pinned"))
        for fields in (dict(display_title="Browser maintenance"), dict(head_sha="other"),
                       dict(head_repository=None), dict(head_repository={"full_name": "other/repo"}),
                       dict(event="schedule"), dict(path="other.yml"), dict(head_branch="dev")):
            self.assertIsNone(self.resume(newer=[run, dict(run, **fields)]))

    def test_resume_only_after_a_successful_build(self):
        self.assertIsNone(self.resume())
        for i in (2, 3, 4):
            self.mark_unassigned(i)
            self.assertEqual(self.resume(), (42, cr.STAGES[i - 1], "macos-26" if i==2 else "macos-15"))
            self.jobs[i]["labels"]=["macos-26"]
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
