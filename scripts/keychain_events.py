"""Count SpaceTab prompt records in a bounded test window. Never emit log text."""
import datetime
import json
import re
import subprocess
import sys


def counts(lines, digest, pid=None):
    prompts, mismatches = set(), set()
    for row in lines:
        try:
            event = json.loads(row)
        except ValueError:
            continue
        if not isinstance(event, dict):
            continue
        message = event.get("eventMessage") or ""
        token = (event.get("timestamp"), event.get("threadID"))
        if event.get("category") == "kcacl" and "displaying keychain prompt" in message.lower():
            match = re.search(r"/SpaceTab\.app(?:/Contents/MacOS/[^()]+)?\((\d+)\)", message)
            if match and (pid is None or int(match[1]) == pid):
                prompts.add(token)
        if "partition mismatch" in message.lower() and digest in message.lower():
            mismatches.add(token)
    return len(prompts), len(mismatches)


def report(app, start, pid=None):
    parsed = datetime.datetime.strptime(start, "%Y-%m-%d %H:%M:%S")
    end = min(parsed + datetime.timedelta(minutes=5), datetime.datetime.now())
    if end <= parsed:
        raise ValueError("Invalid test interval")
    info = subprocess.run(["/usr/bin/codesign", "-dv", "--verbose=4", app],
                          capture_output=True, text=True, check=True, timeout=8)
    digest = re.search(r"^CDHash=([0-9a-f]{40})$", info.stderr, re.M)[1]
    predicate = ('process == "securityd" AND ((category == "kcacl" AND '
                 'eventMessage CONTAINS[c] "displaying keychain prompt" AND '
                 'eventMessage CONTAINS "/SpaceTab.app") OR '
                 f'(eventMessage CONTAINS[c] "partition mismatch" AND eventMessage CONTAINS[c] "{digest}"))')
    logs = subprocess.run(["/usr/bin/log", "show", "--info", "--style", "ndjson",
                           "--start", start, "--end", end.strftime("%Y-%m-%d %H:%M:%S"),
                           "--predicate", predicate], capture_output=True, check=True, text=True, timeout=25)
    prompts, mismatches = counts(logs.stdout.splitlines(), digest, pid)
    print(f"SpaceTab Keychain prompt records: {prompts}. Candidate hash mismatch records: {mismatches}.")
    if not prompts:
        print("No matching prompt records observed. Redacted or unavailable logs cannot prove unattended access.")


if __name__ == "__main__":
    try:
        report(sys.argv[1], sys.argv[2], int(sys.argv[3]) if len(sys.argv) > 3 else None)
    except Exception:
        print("Keychain event summary unavailable.")
        sys.exit(1)
