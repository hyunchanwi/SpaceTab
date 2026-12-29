"""Request a normal SpaceTab check when GitHub misses a maintenance interval."""
import argparse
import datetime as dt
import json
import os
import subprocess
import sys

REPO = "hyunchanwi/SpaceTab"
WORKFLOW = "maintenance.yml"
API = f"repos/{REPO}/actions/workflows/{WORKFLOW}"
UTC = dt.timezone.utc
REHEARSAL = "SpaceTab verification only"


def is_rehearsal(run):
    # This title is set by the workflow itself, never by a free-form input.
    return (run.get("event") == "workflow_dispatch" and run.get("head_branch") == "main"
            and run.get("display_title") == REHEARSAL
            and run.get("path") == ".github/workflows/" + WORKFLOW
            and (run.get("head_repository") or {}).get("full_name") == REPO)


def decision(runs, now, grace):
    eligible = [r for r in runs if r["head_branch"] == "main"
                and r["event"] in ("workflow_dispatch", "schedule") and not is_rehearsal(r)]
    if not eligible:
        return False, "No baseline. Check the workflow history manually."
    if any(r["status"] != "completed" for r in eligible):
        return False, "Maintenance is already pending or running."
    last = max(dt.datetime.fromisoformat(r["created_at"].replace("Z", "+00:00"))
               for r in eligible)
    if now - last < dt.timedelta(hours=6, minutes=grace):
        return False, "A recent check already covers this interval."
    return True, "Maintenance interval missed."


def recover(call, clock, grace, apply):
    def history():
        return json.loads(call("api", API + "/runs?branch=main&per_page=100"))["workflow_runs"]

    due, reason = decision(history(), clock(), grace)
    if not due or not apply:
        return reason
    workflow = json.loads(call("api", API))
    if workflow["state"] != "active" or workflow["path"] != ".github/workflows/" + WORKFLOW:
        raise RuntimeError("Maintenance workflow is disabled or moved.")
    # Recheck after the metadata lookup. Native cron and a second watchdog may race.
    due, reason = decision(history(), clock(), grace)
    if not due:
        return reason
    call("workflow", "run", WORKFLOW, "--repo", REPO, "--ref", "main",
         "-f", "force=false", "-f", "retries=0")
    return "Requested one ordinary maintenance check on main."


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--local", action="store_true")
    args = parser.parse_args()
    if not args.local and (os.getenv("GITHUB_REPOSITORY") != REPO
                           or os.getenv("GITHUB_REF") != "refs/heads/main"):
        raise RuntimeError("Unexpected workflow context")
    gh = "/opt/homebrew/bin/gh" if args.local else "gh"

    def call(*argv):
        return subprocess.check_output([gh, *argv], text=True, timeout=40,
                                       stdin=subprocess.DEVNULL)

    print(recover(call, lambda: dt.datetime.now(UTC), 90 if args.local else 30, args.apply))


if __name__ == "__main__":
    try:
        main()
    except (ValueError, KeyError, TypeError, OSError, RuntimeError, subprocess.SubprocessError) as exc:
        print(f"Could not check schedule ({type(exc).__name__}).", file=sys.stderr)
        sys.exit(1)
