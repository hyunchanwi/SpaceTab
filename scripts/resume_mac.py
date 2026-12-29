"""Resume only a proven allocation failure, on the original run and its own artifacts."""
import json
import os
import subprocess
import time

from capacity_retry import MACS, MAX_RETRIES, STAGES, latest_release, retryable

FORWARD_STEP = "Forward only the verified application archive"


def forwarded_app(job):
    return (job.get("conclusion") == "success" and
            [step.get("conclusion") for step in job.get("steps", [])
             if step.get("name") == FORWARD_STEP] == ["success"])


def target(api, repo, commit, run_id, attempt):
    if repo != "hyunchanwi/SpaceTab" or not 1 <= attempt <= MAX_RETRIES:
        return None
    run = api(f"actions/runs/{run_id}")
    required = dict(id=run_id, run_attempt=attempt, status="completed", conclusion="failure",
                    head_branch="main", head_sha=commit, path=".github/workflows/maintenance.yml")
    if (any(run.get(k) != v for k, v in required.items())
            or run.get("head_repository", {}).get("full_name") != repo
            or run.get("display_title") != "Browser maintenance"
            or run.get("event") not in ("schedule", "workflow_dispatch")):
        return None
    jobs = api(f"actions/runs/{run_id}/attempts/{attempt}/jobs?per_page=100")["jobs"]
    stages = {job["name"]: job for job in jobs}
    if len(stages) != len(jobs) or not all(s in stages for s in STAGES):
        return None
    stage = next((s for s in STAGES if stages[s]["conclusion"] != "success"), None)
    if stage is None:
        return None
    if stage == "build" and not forwarded_app(stages.get("select-builder", {})):
        return None
    job = stages[stage]
    labels = job.get("labels") or []
    if len(labels) != 1 or labels[0] not in MACS:
        return None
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
