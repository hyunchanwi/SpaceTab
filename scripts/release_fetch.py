"""Bounded HTTPS downloads. Never log URLs, headers, payloads or credentials."""
import email.utils
import math
from pathlib import Path
import subprocess
import sys
import tempfile
import time


def wait_for_retry(code, status, headers, attempt, now):
    if attempt >= 3:
        return None
    if status in (403, 429):
        if status == 403 and not (headers.get("x-ratelimit-remaining") == "0" or "retry-after" in headers):
            return None
        try:
            waits = []
            if "retry-after" in headers:
                value = headers["retry-after"]
                waits.append(int(value) if value.isdecimal() else email.utils.parsedate_to_datetime(value).timestamp() - now)
            if headers.get("x-ratelimit-remaining") == "0":
                waits.append(int(headers["x-ratelimit-reset"]) - now + 1)
            delay = max(1, math.ceil(max(waits))) if waits else 60 * 2**(attempt - 1)
        except (KeyError, TypeError, ValueError, OverflowError):
            return None
        return delay if delay <= 120 else None
    if status in (408, 500, 502, 503, 504) or code in (6, 7, 18, 28, 52, 55, 56, 92):
        return 2**attempt
    return None


def fetch(stage, url, dest, *, token="", runner=subprocess.run, sleep=time.sleep):
    assert stage in (1, 2, 3)
    dest = Path(dest)
    if token and (stage != 1 or url != "https://api.github.com/repositories/1432442426"
                  or not all(c.isalnum() or c in "-_." for c in token)):
        raise ValueError("Invalid repository request")
    timeout = 25 if stage == 1 else 600
    with tempfile.TemporaryDirectory(dir=dest.parent) as tmp:
        body, headers = (Path(tmp)/name for name in ("payload", "headers"))
        for attempt in range(1, 4):
            headers.write_bytes(b"")
            cmd = ["/usr/bin/curl", "-q", "--proto", "=https", "--proto-redir", "=https",
                   "--silent", "--fail", "--connect-timeout", "12", "--max-time", str(timeout),
                   "--max-filesize", "262144" if stage == 1 else "400000000",
                   "-D", str(headers), "-o", str(body), "-w", "%{http_code}"]
            if stage != 1:
                cmd.append("--location")
            if token:
                cmd.extend(["-H", "@-"])
            try:
                result = runner(cmd + [url], capture_output=True,
                                input=(f"Authorization: Bearer {token}\n".encode() if token else b""),
                                timeout=timeout + 5)
                status = int(result.stdout) if result.stdout.isdigit() else 0
                code = result.returncode
            except subprocess.TimeoutExpired:
                status, code = 0, 28
            if code == 0 and status == 200:
                body.replace(dest)
                return
            values = {}
            for line in headers.read_text(errors="replace").splitlines():
                if line.startswith("HTTP/"):
                    values = {}
                key, _, val = line.partition(":")
                values[key.lower()] = val.strip()
            delay = wait_for_retry(code, status, values, attempt, time.time())
            print(f"Fetch stage={stage} http={status} code={code} attempt={attempt} wait={delay or 0}",
                  file=sys.stderr, flush=True)
            if delay is None:
                raise RuntimeError("Download could not be verified")
            sleep(delay)


if __name__ == "__main__":
    fetch(int(sys.argv[1]), sys.argv[2], sys.argv[3])
