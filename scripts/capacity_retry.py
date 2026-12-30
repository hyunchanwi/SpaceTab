"""Only retry an unassigned GitHub-hosted Mac job with a runner acquisition error."""
import json
import os
import subprocess
import sys

from recover_schedule import is_rehearsal

MACS = ("xcode-27", "macos-26", "macos-15")
SIGN_MACS = ("macos-26-intel", "macos-26", "macos-15")
STAGES = ("build", "sign", "verify-signed", "publish")
REQUIRED = ("plan", "select-builder", "source-tests", *STAGES)
NO_HOST = "The job was not acquired by Runner of type hosted even after multiple attempts"
CAPACITY = "Due to capacity constraints, jobs targeting macOS arm64 runners"
MAX_RETRIES = 2


def latest_release(runs, commit):
    for run in runs:
        if commit and run.get("head_sha") == commit and is_rehearsal(run):
            continue
        return run["id"]
    return None


def failed_stage(jobs):
    """Identify one failed Mac job with successful prerequisites and skipped dependents."""
    stages = {job["name"]: job for job in jobs}
    if len(stages) != len(jobs) or not all(name in stages for name in REQUIRED):
        return None
    if any(stages[name].get("conclusion") != "success" for name in ("plan", "select-builder")):
        return None
    # The two parents of sign run independently. A failed sibling, even another
    # unassigned Mac, cannot be repaired by rerunning a single job and its children.
    if stages["source-tests"].get("conclusion") == "success":
        path = STAGES
    elif stages["build"].get("conclusion") == "success":
        path = ("source-tests", *STAGES[1:])
    else:
        return None
    for index, name in enumerate(path):
        job = stages[name]
        if job.get("conclusion") == "success":
            continue
        if job.get("conclusion") not in ("cancelled", "failure", "abandoned"):
            return None
        if any(stages[s].get("conclusion") != "skipped" for s in path[index + 1:]):
            return None
        return job
    return None


def retryable(jobs, annotations, runner, retries):
    if not 0 <= retries < MAX_RETRIES:
        return None
    job = failed_stage(jobs)
    if (not job or job.get("runner_id") != 0 or job.get("runner_name")
            or job.get("steps") != [] or job.get("labels") != [runner]):
        return None
    if job["name"] == "sign":
        if runner != SIGN_MACS[retries]:
            return None
        next_mac = SIGN_MACS[retries + 1]
    elif runner in MACS:
        next_mac = MACS[(MACS.index(runner) + 1) % len(MACS)]
    else:
        return None
    notes = annotations(int(job["id"]))
    errors = [a["message"] for a in notes if a.get("annotation_level") == "failure"]
    # GitHub sometimes omits the separate capacity notice (run 120).
    # Only the explicit acquisition failure plus zero execution is sufficient.
    if errors != [NO_HOST]:
        return None
    return job["name"], next_mac


def main():
    repo = os.environ["GITHUB_REPOSITORY"]
    run = int(os.environ["GITHUB_RUN_ID"])
    attempt = int(os.environ["GITHUB_RUN_ATTEMPT"])
    retries = int(os.getenv("RETRIES") or 0)
    if attempt != 1 or retries >= MAX_RETRIES:
        print("No automatic retry for a manual rerun or exhausted budget.")
        return

    def api(path):
        return json.loads(subprocess.check_output(["gh", "api", f"repos/{repo}/{path}"]))

    jobs = api(f"actions/runs/{run}/attempts/{attempt}/jobs?per_page=100")["jobs"]
    result = retryable(jobs, lambda job: api(f"check-runs/{job}/annotations"),
                       os.environ["MAC_RUNNER"], retries)
    # Only the hosted fallback build can request a new run. Other jobs are
    # resumed by ID to preserve the successful build and its checked archive.
    if not result or result[0] != "build":
        print("No confirmed macOS allocation failure. Automatic retry skipped.")
        return
    name, runner = result
    with open(os.environ["GITHUB_OUTPUT"], "a") as output:
        print(f"runner={runner}\nretry={retries + 1}", file=output)
    with open(os.environ["GITHUB_STEP_SUMMARY"], "a") as summary:
        print(f"GitHub could not assign a Mac for {name}. Retry {retries + 1} of "
              f"{MAX_RETRIES} will request {runner} after 2 minutes if still current.", file=summary)


if __name__ == "__main__":
    if sys.argv[1:] == ["--latest-release"]:
        print(latest_release(json.load(sys.stdin)["workflow_runs"], os.environ["GITHUB_SHA"]) or "")
    else:
        main()
