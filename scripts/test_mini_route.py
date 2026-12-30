"""In-memory GitHub replies and inert app fixtures only."""
import contextlib
import hashlib
import io
import json
import os
from pathlib import Path
import plistlib
import tempfile
import unittest
from unittest.mock import patch
import urllib.error
import zipfile

import mini_route as mr
import publish


SHA = "c" * 40
PLAN = dict(changed=True, candidate="a" * 40, base="b" * 40, build="20261229090000", version="1.0.185")
REPO = dict(full_name=mr.REPO, private=True)


def zipped(files):
    result = io.BytesIO()
    with zipfile.ZipFile(result, "w") as archive:
        for name, contents in files.items():
            archive.writestr(name, contents)
    return result.getvalue()


class Worker:
    def __init__(self):
        self.run = dict(id=42, run_attempt=1, event="workflow_dispatch", path=mr.WORKFLOW,
                        head_branch="main", head_sha=SHA, repository=REPO, head_repository=REPO,
                        status="completed", conclusion="success")
        self.receipt, self.artifact, self.extra = {}, {}, {}
        self.steps = [{"name": mr.STEP, "conclusion": "success"}]
        self.assigned, self.missing, self.cancelled = True, False, False
        info = dict(CFBundleIdentifier=publish.CONFIG["bundleID"], CFBundleVersion=PLAN["build"],
                    CFBundleName="SpaceTab", CFBundleDisplayName="SpaceTab", CFBundleShortVersionString=PLAN["version"],
                    SUEnableAutomaticChecks=True, SUAutomaticallyUpdate=False, SUPublicEDKey=publish.CONFIG["publicKey"],
                    SUVerifyUpdateBeforeExtraction=True, SURequireSignedFeed=True,
                    SUFeedURL=f'https://github.com/{publish.CONFIG["distributionRepository"]}/releases/latest/download/appcast.xml')
        self.app = zipped({"SpaceTab.app/Contents/Info.plist": plistlib.dumps(info)})

    def call(self, path, body=None):
        if not path:
            return REPO
        if path == "/actions/workflows/build.yml/dispatches":
            self.inputs = body["inputs"]
            self.run["display_title"] = "SpaceTab " + self.inputs["request"]
            return {}
        if path.startswith("/actions/workflows/build.yml/runs?"):
            return {"workflow_runs": [{"display_title": "SpaceTab stale"}, self.run]}
        if path == "/actions/runs/42":
            return self.run
        if path == "/actions/runs/42/cancel":
            self.cancelled = True
            return {}
        if path == "/actions/runs/42/attempts/1/jobs":
            return {"jobs": [{"runner_id": int(self.assigned), "steps": self.steps}]}
        if path == "/actions/runs/42/artifacts":
            if self.missing:
                return {"total_count": 0, "artifacts": []}
            receipt = {**self.inputs, "sha256": hashlib.sha256(self.app).hexdigest(), **self.receipt}
            self.zip = zipped({mr.ARCHIVE: self.app, "receipt.json": json.dumps(receipt), **self.extra})
            item = dict(id=65, name="mini-" + self.inputs["request"], expired=False,
                        workflow_run=dict(id=42, head_sha=SHA, head_branch="main", repository_id=3, head_repository_id=3),
                        digest="sha256:" + hashlib.sha256(self.zip).hexdigest(), size_in_bytes=len(self.zip))
            return {"total_count": 1, "artifacts": [{**item, **self.artifact}]}
        raise AssertionError("Unexpected API endpoint")

    def download(self, artifact_id, dest, size):
        return mr.copy_digest(io.BytesIO(self.zip), dest, size)


class RouteTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.dist, self.worker = Path(temp.name)/"dist", Worker()

    def dispatch(self):
        return mr.route(self.worker, SHA, PLAN, self.dist)

    def test_verified(self):
        self.assertEqual(self.dispatch(), "mini")
        self.assertRegex(self.worker.inputs["request"], "^[0-9a-f]{32}$")
        self.assertEqual(list(self.dist.iterdir()), [self.dist/mr.ARCHIVE])
        self.assertEqual((self.dist/mr.ARCHIVE).read_bytes(), self.worker.app)

    def test_offline_even_if_workflow_started(self):
        self.worker.run.update(status="in_progress", conclusion=None)
        self.worker.assigned = False
        with patch.object(mr.time, "monotonic", side_effect=[0, 1, 101]), patch.object(mr.time, "sleep"):
            with self.assertRaises(mr.Unavailable):
                self.dispatch()
        self.assertTrue(self.worker.cancelled)

    def test_completion_while_cancelling_must_be_verified(self):
        for original in ("success", "failure", "cancelled", "wrong-sha"):
            worker = self.worker = Worker()
            worker.run.update(status="queued", conclusion=None)
            back = worker.call
            def call(path, *args):
                if path.endswith("/cancel"):
                    worker.run.update(status="completed", conclusion=original)
                    if original=="wrong-sha":
                        worker.run.update(conclusion="success", head_sha="f"*40)
                    raise mr.AlreadyFinished()
                return back(path, *args)
            with patch.object(worker, "call", side_effect=call), patch.object(mr.time, "monotonic", side_effect=[0, 1, 101]), patch.object(mr.time, "sleep"):
                if original=="success":
                    self.assertEqual(self.dispatch(), "mini")
                else:
                    with self.assertRaises(ValueError):
                        self.dispatch()

    def test_lost_assigned_worker_timeout(self):
        self.worker.run.update(status="in_progress", conclusion=None)
        with patch.object(mr.time, "monotonic", side_effect=[0, 1, 2, 1503]), patch.object(mr.time, "sleep"):
            with self.assertRaises(mr.Unavailable):
                self.dispatch()
        self.assertTrue(self.worker.cancelled)

    def test_faster_finish_poll_still_waits_for_completed_run(self):
        self.worker.run.update(status="in_progress", conclusion=None)
        def finish_on_third_poll(seconds):
            if seconds == 4:
                self.worker.run.update(status="completed", conclusion="success")
        with patch.object(mr.time, "monotonic", side_effect=[0, 1, 2, 112, 530, 535]), \
             patch.object(mr.time, "sleep", side_effect=finish_on_third_poll) as sleep:
            self.assertEqual(self.dispatch(), "mini")
        self.assertEqual([call.args[0] for call in sleep.call_args_list], [10, 10, 4])
        self.assertFalse(self.worker.cancelled)

    def test_only_intentionally_skipped_preflight_can_omit_output(self):
        self.worker.missing = True
        with self.assertRaises(ValueError):
            self.dispatch()
        self.worker.steps[0]["conclusion"] = "skipped"
        with self.assertRaises(mr.Unavailable):
            self.dispatch()

    def test_bad_run_never_falls_back(self):
        for k, v in dict(path="other", event="push", head_branch="fork", head_sha="d"*40, run_attempt=2,
                         head_repository=dict(REPO, private=False), conclusion="failure").items():
            self.worker = Worker()
            self.worker.run[k] = v
            with self.subTest(k=k), self.assertRaises(ValueError):
                self.dispatch()
        self.assertFalse(self.dist.exists())

    def test_bad_result_never_falls_back(self):
        for field, changes in [("artifact", {"name": "other", "id": "2", "expired": True, "digest": "sha256:"+"1"*64}),
                               ("receipt", dict(request="stale", candidate="wrong", base="wrong", build="other",
                                                version="other", sha256="0"*64)),
                               ("extra", {"../file": "", "receipt.json": "{}", mr.ARCHIVE: "wrong"})]:
            for k, v in changes.items():
                self.worker = Worker()
                getattr(self.worker, field)[k] = v
                with self.subTest(field=field, key=k), self.assertRaises(ValueError):
                    self.dispatch()
                self.assertFalse((self.dist/mr.ARCHIVE).exists())

    def test_only_explicit_abandonment_is_recoverable(self):
        job = {"conclusion": "abandoned", "labels": ["self-hosted"], "runner_id": 9, "steps": []}
        self.worker.run.update(conclusion="failure")
        back = self.worker.call

        def call(path, *args):
            if path.endswith("/attempts/1/jobs"):
                return {"jobs": [job]}
            return back(path, *args)

        with patch.object(self.worker, "call", side_effect=call):
            with self.assertRaises(mr.Unavailable):
                self.dispatch()
            job["steps"] = [{"name": mr.STEP, "conclusion": "failure"}]
            with self.assertRaises(ValueError):
                self.dispatch()
            job["steps"] = []
            job["conclusion"] = "failure"
            with self.assertRaises(ValueError):
                self.dispatch()

    def test_failed_run_with_unavailable_diagnostics_must_stop(self):
        self.worker.run.update(conclusion="failure")
        back = self.worker.call

        def call(path, *args):
            if path.endswith("/attempts/1/jobs"):
                raise mr.Unavailable("no diagnostics")
            return back(path, *args)

        with patch.object(self.worker, "call", side_effect=call), self.assertRaises(ValueError):
            self.dispatch()

    def test_jwt_issuer_lifetime_and_key_handling(self):
        paths = []

        def sign(cmd, **options):
            self.assertNotIn("key-sentinel", str(cmd) + str(options))
            self.assertIn("-sha256", cmd)
            path = Path(cmd[cmd.index("-sign") + 1])
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            self.assertEqual(path.read_text(), "key-sentinel")
            paths.append(path)
            return mr.subprocess.CompletedProcess(cmd, 0, b"signed")

        with patch.object(mr.time, "time", return_value=2000), patch.object(mr.subprocess, "run", side_effect=sign):
            token = mr.app_jwt("123", "key-sentinel")
        self.assertFalse(paths[0].exists())
        header, claims, signature = [mr.base64.urlsafe_b64decode(part + "===") for part in token.split(".")]
        self.assertEqual(json.loads(header), {"alg": "RS256", "typ": "JWT"})
        self.assertEqual(json.loads(claims), {"iat": 1940, "exp": 2540, "iss": "123"})
        self.assertEqual(signature, b"signed")

    def test_installation_identity_and_permissions(self):
        install = dict(id=78, app_id=123, account={"login": "hyunchanwi"}, repository_selection="selected")
        perms = {"actions": "write", "metadata": "read"}
        issued = dict(repositories=[REPO], repository_selection="selected", permissions=perms, token="test-token")
        with patch.object(mr, "app_jwt", return_value="test-jwt"):
            with patch.object(mr.GitHub, "call", side_effect=[install, issued]) as send:
                self.assertEqual(mr.application_client("123", "").token, "test-token")
                self.assertEqual(send.call_args_list[0].args, ("/installation",))
                self.assertEqual(send.call_args_list[1].args, ("/app/installations/78/access_tokens",
                                                              {"repositories": ["spacetab-builder"], "permissions": perms}))
            for changed in [dict(install, repository_selection="all"), dict(install, app_id=456)]:
                with patch.object(mr.GitHub, "call", return_value=changed), self.assertRaises(ValueError):
                    mr.application_client("123", "")
            for changed in [dict(issued, repository_selection="all"), dict(issued, repositories=[REPO, REPO]),
                            dict(issued, permissions=dict(perms, contents="write")),
                            dict(issued, repositories=[dict(REPO, private=False)])]:
                with patch.object(mr.GitHub, "call", side_effect=[install, changed]), self.assertRaises(ValueError):
                    mr.application_client("123", "")

    def test_secret_output(self):
        token = "secret-sentinel"
        output = self.dist.parent/"result"
        for result, expected in [(None, "route=github\n"), (ValueError(token), "")]:
            output.write_text("")
            log = io.StringIO()
            with patch.dict(os.environ, MINI_APP_ID="123", MINI_APP_KEY=token if result else "", MINI_WORKFLOW_SHA=SHA,
                            GITHUB_OUTPUT=str(output)), patch.object(Path, "read_text", return_value=json.dumps(PLAN)), \
                    patch.object(mr, "application_client", side_effect=result), contextlib.redirect_stdout(log), contextlib.redirect_stderr(log):
                self.assertEqual(mr.main(), int(result is not None))
            self.assertEqual(output.read_text(), expected)
            self.assertNotIn(token, log.getvalue())

    def test_no_bearer_forwarding(self):
        api = mr.GitHub("secret")
        url = "https://storage.blob.core.windows.net/build?temp=x"
        redirect = urllib.error.HTTPError("API", 302, "", {"Location": url}, io.BytesIO())
        with patch.object(api.http, "open", side_effect=[redirect, io.BytesIO(b"ok")]) as sent:
            self.assertEqual(api.open("/download", archive=True).read(), b"ok")
            self.assertEqual(sent.call_args_list[1].args, (url,))
        for code, exc in [(401, mr.Unavailable), (403, mr.Unavailable), (302, ValueError)]:
            err = urllib.error.HTTPError("API", code, "", {"Location": "https://example.invalid/"}, io.BytesIO())
            with patch.object(api.http, "open", side_effect=err) as sent, self.assertRaises(exc):
                api.open("/download", archive=True)
            self.assertEqual(sent.call_count, 1)


if __name__ == "__main__":
    unittest.main()
