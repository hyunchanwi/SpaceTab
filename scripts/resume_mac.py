"""Resume only a proven allocation failure, on the original run and its own artifacts."""
import json
import os
import subprocess
import time

from capacity_retry import MAX_RETRIES, REQUIRED, failed_stage, latest_release, retryable

FORWARD_STEP = "Forward only the verified application archive"


def forwarded_app(job):
    return (job.get("conclusion") == "success" and
            [step.get("conclusion") for step in job.get("steps", [])
             if step.get("name") == FORWARD_STEP] == ["success"])


def attempt_jobs(api, run_id, attempt):
    jobs = api(f"actions/runs/{run_id}/attempts/{attempt}/jobs?per_page=100")["jobs"]
    # A targeted rerun may omit successful parents and the parallel sibling.
    # Fill only the missing successes for this run. Never reuse a failure or
    # infer that skipped downstream gates ran in the current attempt.
    missing = set(REQUIRED) - {job["name"] for job in jobs}
    if attempt > 1 and missing:
        latest = api(f"actions/runs/{run_id}/jobs?filter=latest&per_page=100")["jobs"]
        retained = [job for job in latest if job["name"] in missing]
        # The latest-jobs endpoint can relabel retained successes as attempt 2.
        if any(job.get("run_id") != run_id or job.get("run_attempt") not in (attempt - 1, attempt)
               or job.get("status") != "completed" or job.get("conclusion") != "success"
               for job in retained):
            return []
        jobs = jobs + retained
    return jobs


def target(api, repo, commit, run_id, attempt):
    if repo != "hyunchanwi/SpaceTab" or not 1 <= attempt <= MAX_RETRIES:
        return None
    run = api(f"actions/runs/{run_id}")
    required = dict(id=run_id, run_attempt=attempt, status="completed", conclusion="failure",
                    head_branch="main", head_sha=commit, path=".github/workflows/maintenance.yml")
    if (any(run.get(k) != v for k, v in required.items())
            or (run.get("head_repository") or {}).get("full_name") != repo
            or run.get("display_title") != "Browser maintenance"
            or run.get("event") not in ("schedule", "workflow_dispatch")):
        return None
    jobs = attempt_jobs(api, run_id, attempt)
    job = failed_stage(jobs)
    if not job or job.get("run_id") != run_id or job.get("run_attempt") != attempt:
        return None
    stage = job["name"]
    if stage == "build" and not forwarded_app(next(j for j in jobs if j["name"] == "select-builder")):
        return None
    labels = job.get("labels") or []
    if len(labels) != 1:
        return None
    # retryable checks the stage-specific label before reading any annotations.
    result = retryable(jobs, lambda i: api(f"check-runs/{i}/annotations"), labels[0], attempt - 1)
    if not result or result[0] != stage:
        return None
    if api("commits/main")["sha"] != commit:
        return None
    history = api("actions/workflows/maintenance.yml/runs?branch=main&per_page=100")["workflow_runs"]
    if latest_release(history, commit) != run_id:
        return None
    return int(job["id"]), stage, result[1]


def main():
    repo = os.environ["GITHUB_REPOSITORY"]
    args = (repo, os.environ["GITHUB_SHA"], int(os.environ["FAILED_RUN"]), int(os.environ["FAILED_ATTEMPT"]))

    def api(path):
        return json.loads(subprocess.check_output(["gh", "api", f"repos/{repo}/{path}"], timeout=25))

    selection = target(api, *args)
    if not selection:
        print("No eligible unassigned release job.")
        return
    time.sleep(60)
    if target(api, *args) != selection:
        print("Superseded while waiting.")
        return
    job_id, stage, runner = selection
    print(f"Resuming {stage} on {runner} with prior successful checks retained.")
    subprocess.run(["gh", "run", "rerun", "-R", repo, "--job", str(job_id)], check=True, timeout=30)


if __name__ == "__main__":
    main()
