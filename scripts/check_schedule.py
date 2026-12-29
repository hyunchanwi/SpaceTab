"""Report delayed maintenance without depending on a macOS runner or signing keys."""
import datetime as dt
import json
import sys
from recover_schedule import is_rehearsal


def check(runs, now):
    def age(run):
        return now - dt.datetime.fromisoformat(run["created_at"].replace("Z", "+00:00"))

    recent = [r for r in runs if r["head_branch"] == "main" and
              r["event"] in ("schedule", "workflow_dispatch") and not is_rehearsal(r)]
    problems = []
    if not any(r["event"] == "schedule" and age(r) <= dt.timedelta(hours=12) for r in recent):
        problems.append("No scheduled check started in the last 12 hours.")
    for r in recent:
        if r["status"] != "completed" and age(r) > dt.timedelta(hours=2):
            problems.append(f"Run {int(r['id'])} has waited or run for more than two hours.")
    return problems


if __name__ == "__main__":
    issues = check(json.load(sys.stdin)["workflow_runs"], dt.datetime.now(dt.timezone.utc))
    if issues:
        print("\n".join(issues))
