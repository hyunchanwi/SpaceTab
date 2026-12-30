"""Ask the private builder to compile. Only infrastructure failures allow hosted fallback."""
import base64
import hashlib
import http.client
import json
import os
from pathlib import Path
import re
import secrets
import stat
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile

import publish

REPO = "hyunchanwi/spacetab-builder"
WORKFLOW = ".github/workflows/build.yml"
API = f"https://api.github.com/repos/{REPO}"
QUEUE_SECONDS = 100
BUILD_SECONDS = 25 * 60
FINISH_WINDOW_SECONDS = (150, 780)
MAX_BYTES = 512 * 1024**2
ARCHIVE = "Arc-Workshop.zip"
STEP = "Build application on external storage"


class AlreadyFinished(Exception):
    """The run may have finished while the scheduler was cancelling it."""


class Unavailable(Exception):
    """No usable worker or transport. Never trust a partial response."""


def require(condition):
    if not condition:
        raise ValueError("Unverified build result")


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


class GitHub:
    def __init__(self, token):
        self.token = token
        self.http = urllib.request.build_opener(NoRedirect())

    def open(self, path, payload=None, *, archive=False):
        data = None if payload is None else json.dumps(payload).encode()
        mint = re.fullmatch(r"/app/installations/[1-9][0-9]*/access_tokens", path)
        base = "https://api.github.com" if mint else API
        req = urllib.request.Request(base + path, data=data, headers={
            "User-Agent": "SpaceTab-maintenance", "Accept": "application/vnd.github+json",
            "Content-Type": "application/json", "X-GitHub-Api-Version": "2022-11-28"})
        req.add_unredirected_header("Authorization", f"Bearer {self.token}")
        try:
            return self.http.open(req, timeout=20)
        except urllib.error.HTTPError as error:
            with error:
                if error.code == 409 and path.endswith("/cancel"):
                    raise AlreadyFinished() from None
                if error.code in (401, 403, 404, 408, 429) or error.code >= 500 or (mint and error.code == 422):
                    raise Unavailable("private API unavailable") from None
                # Only the archive endpoint can hand off to short-lived signed storage.
                require(archive and error.code == 302)
                url = error.headers.get("Location", "")
                target = urllib.parse.urlsplit(url)
                require(target.scheme == "https" and not target.username and not target.password
                        and target.port in (None, 443) and target.hostname
                        and target.hostname.endswith((".blob.core.windows.net", ".githubusercontent.com")))
                return self.http.open(url, timeout=60)  # fresh, unauthenticated request

    def call(self, path, payload=None):
        with self.open(path, payload) as response:
            body = response.read(8 * 1024**2 + 1)
            require(len(body) <= 8 * 1024**2)
            return json.loads(body) if body else {}

    def download(self, artifact_id, dest, size):
        with self.open(f"/actions/artifacts/{artifact_id}/zip", archive=True) as response:
            return copy_digest(response, dest, size)


def app_jwt(app_id, pem):
    # GitHub App authentication uses the numeric App ID, not the installation ID.
    def b64(data):
        return base64.urlsafe_b64encode(data).rstrip(b"=")

    require(re.fullmatch(r"[1-9][0-9]{0,19}", app_id))
    now = int(time.time())
    claims = {"iat": now - 60, "exp": now + 540, "iss": app_id}
    data = b64(b'{"alg":"RS256","typ":"JWT"}') + b"." + b64(json.dumps(claims).encode())
    with tempfile.NamedTemporaryFile() as key:
        os.fchmod(key.fileno(), 0o600)
        key.write(pem.encode())
        key.flush()
        signed = subprocess.run(["/usr/bin/openssl", "dgst", "-sha256", "-binary", "-passin", "pass:",
                                 "-sign", key.name], input=data, capture_output=True,
                                timeout=10, env={"PATH": "/usr/bin:/bin"})
    require(signed.returncode == 0 and signed.stdout)
    return (data + b"." + b64(signed.stdout)).decode("ascii")


def application_client(app_id, pem):
    app = GitHub(app_jwt(app_id, pem))
    installation = app.call("/installation")
    number = installation["id"]
    require(type(number) is int and number > 0 and installation["app_id"] == int(app_id)
            and installation["account"]["login"] == REPO.split("/")[0]
            and installation["repository_selection"] == "selected")
    if installation.get("suspended_at"):
        raise Unavailable("builder installation suspended")
    permissions = {"actions": "write", "metadata": "read"}
    result = app.call(f"/app/installations/{number}/access_tokens",
                      {"repositories": [REPO.split("/")[1]], "permissions": permissions})
    repos = result["repositories"]
    require(result["repository_selection"] == "selected" and len(repos) == 1
            and repos[0]["full_name"] == REPO and repos[0]["private"] is True
            and result["permissions"] == permissions and re.fullmatch(r"[!-~]+", result["token"]))
    return GitHub(result["token"])


def interrupted(client, run_id):
    # Do not infer lost connectivity from ordinary build/test failures or manual cancellations.
    try:
        jobs = client.call(f"/actions/runs/{run_id}/attempts/1/jobs")["jobs"]
    except (Unavailable, urllib.error.URLError, TimeoutError, ConnectionError, http.client.HTTPException):
        # A failed build is already known. Losing the diagnostic API cannot clear it.
        return False
    return (len(jobs) == 1 and jobs[0].get("conclusion") == "abandoned"
            and bool(jobs[0].get("runner_id")) and "self-hosted" in jobs[0].get("labels", [])
            and not any(s.get("conclusion") == "failure" for s in jobs[0].get("steps", [])))


def copy_digest(stream, dest, size):
    require(type(size) is int and 0 < size <= MAX_BYTES)
    digest = hashlib.sha256()
    with dest.open("xb") as output:
        while chunk := stream.read(1024 * 1024):
            size -= len(chunk)
            require(size >= 0)
            digest.update(chunk)
            output.write(chunk)
    require(size == 0)
    return digest.hexdigest()


def request_inputs(plan):
    require(plan["changed"] is True)
    fields = {"candidate": r"[0-9a-f]{40}", "base": r"[0-9a-f]{40}",
              "version": r"1\.0\.[0-9]+", "build": r"[0-9]{14}"}
    for key, pattern in fields.items():
        require(re.fullmatch(pattern, plan[key]))
    return {**{k: plan[k] for k in fields}, "request": secrets.token_hex(16)}


def complete(client, run, run_id, title, pin):
    require(run["id"] == run_id and run["display_title"] == title and run["run_attempt"] == 1
            and run["event"] == "workflow_dispatch" and run["path"] == WORKFLOW
            and run["head_branch"] == "main" and run["head_sha"] == pin
            and all(run[key]["full_name"] == REPO and run[key]["private"] is True
                    for key in ("repository", "head_repository")))
    if run["status"] == "completed":
        if run["conclusion"] in ("failure", "abandoned") and interrupted(client, run_id):
            raise Unavailable("assigned builder abandoned")
        require(run["conclusion"] == "success")
        return True
    return False


def wait_for_run(client, inputs, pin):
    repo = client.call("")
    require(repo["full_name"] == REPO and repo["private"] is True)
    deadline = time.monotonic() + QUEUE_SECONDS
    reply = client.call("/actions/workflows/build.yml/dispatches", {"ref": "main", "inputs": inputs})
    run_id = reply.get("workflow_run_id")
    title = "SpaceTab " + inputs["request"]
    started = False
    while (now := time.monotonic()) < deadline:
        if run_id is None:
            # Older API versions return 204, so bind to the unique per-attempt title.
            listing = client.call("/actions/workflows/build.yml/runs?branch=main&event=workflow_dispatch&per_page=20")
            matches = [r for r in listing["workflow_runs"] if r["display_title"] == title]
            require(len(matches) <= 1)
            if not matches:
                time.sleep(5)
                continue
            run_id = matches[0]["id"]
        require(type(run_id) is int and run_id > 0)
        run = client.call(f"/actions/runs/{run_id}")
        if complete(client, run, run_id, title, pin):
            return run_id
        if not started and run["status"] == "in_progress":
            jobs = client.call(f"/actions/runs/{run_id}/attempts/1/jobs")["jobs"]
            if any(job.get("runner_id") and job.get("steps") for job in jobs):
                started = True
                deadline = time.monotonic() + BUILD_SECONDS
                print("Private application build started.", flush=True)
        # Poll more closely near the usual completion time. Never accept
        # an artifact until the pinned job finishes, including its cleanup.
        elapsed = BUILD_SECONDS - (deadline - now)
        near_finish = FINISH_WINDOW_SECONDS[0] <= elapsed <= FINISH_WINDOW_SECONDS[1]
        time.sleep((4 if near_finish else 10) if started else 5)
    if run_id is not None:
        try:
            client.call(f"/actions/runs/{run_id}/cancel", {})
        except AlreadyFinished:
            try:
                final = client.call(f"/actions/runs/{run_id}")
            except (Unavailable, urllib.error.URLError, TimeoutError, ConnectionError, http.client.HTTPException):
                raise ValueError("Unconfirmed final status") from None
            require(complete(client, final, run_id, title, pin))
            return run_id
    raise Unavailable("build deadline" if started else "no worker within queue deadline")


def receive(client, run_id, pin, inputs, plan, directory):
    base = f"/actions/runs/{run_id}"
    reply = client.call(base + "/artifacts")
    if reply["total_count"] == 0 and not reply["artifacts"]:
        jobs = client.call(base + "/attempts/1/jobs")["jobs"]
        steps = [s["conclusion"] for j in jobs for s in j.get("steps", []) if s["name"] == STEP]
        if steps == ["skipped"]:
            raise Unavailable("external build storage unavailable")
    require(reply["total_count"] == len(reply["artifacts"]) == 1)
    artifact = reply["artifacts"][0]
    origin = artifact["workflow_run"]
    require(artifact["name"] == "mini-" + inputs["request"] and artifact["expired"] is False
            and type(artifact["id"]) is int and artifact["id"] > 0
            and origin["id"] == run_id and origin["head_sha"] == pin and origin["head_branch"] == "main"
            and origin["repository_id"] == origin["head_repository_id"]
            and re.fullmatch(r"sha256:[0-9a-f]{64}", artifact["digest"]))
    require(not directory.is_symlink())
    directory.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=directory) as tmp:
        outer, app = Path(tmp)/"artifact.zip", Path(tmp)/ARCHIVE
        digest = client.download(artifact["id"], outer, artifact["size_in_bytes"])
        require("sha256:" + digest == artifact["digest"])
        with zipfile.ZipFile(outer) as archive:
            entries = archive.infolist()
            require(len(entries) == 2 and {e.orig_filename for e in entries} == {ARCHIVE, "receipt.json"})
            for entry in entries:
                require(entry.filename == entry.orig_filename and not entry.flag_bits & 1
                        and stat.S_IFMT(entry.external_attr >> 16) in (0, stat.S_IFREG)
                        and entry.compress_type in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED))
            require(0 < archive.getinfo("receipt.json").file_size <= 4096)
            receipt = json.loads(archive.read("receipt.json"))
            with archive.open(ARCHIVE) as src:
                sha = copy_digest(src, app, archive.getinfo(ARCHIVE).file_size)
            require(receipt == dict(inputs, sha256=sha))
        publish.validate(app, plan)
        app.rename(directory/ARCHIVE)


def route(client, pin, plan, directory):
    require(re.fullmatch(r"[0-9a-f]{40}", pin))
    inputs = request_inputs(plan)
    try:
        run_id = wait_for_run(client, inputs, pin)
        receive(client, run_id, pin, inputs, plan, directory)
    except (urllib.error.URLError, TimeoutError, ConnectionError, http.client.HTTPException):
        raise Unavailable("private transport unavailable") from None
    return "mini"


def main():
    try:
        app_id = os.environ.get("MINI_APP_ID", "")
        pem = os.environ.pop("MINI_APP_KEY", "")
        pin = os.environ.get("MINI_WORKFLOW_SHA", "")
        if not app_id or not pem or not pin:
            raise Unavailable("private route not configured")
        plan = json.loads(Path("plan.json").read_text())
        try:
            client = application_client(app_id, pem)
        except (urllib.error.URLError, TimeoutError, ConnectionError, http.client.HTTPException):
            raise Unavailable("private API unavailable") from None
        selected = route(client, pin, plan, Path("dist"))
    except Unavailable as exc:
        selected = "github"
        print(f"Using the hosted build ({exc}).")
    except Exception:
        # Never surface API payloads, signed URLs, private run details or secrets.
        print("Private build or provenance verification failed. Publication stopped.", file=sys.stderr)
        return 1
    with open(os.environ["GITHUB_OUTPUT"], "a") as output:
        print(f"route={selected}", file=output)
    print(f"Selected application build route: {selected}.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
