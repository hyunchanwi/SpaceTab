import base64
import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import engine_watch as watch
import maintenance as m

OLD = "159.0.8154.108"
NEW = "160.0.8195.45"
ID = m.CONFIG["upstreamRepositoryID"]
API = f"https://api.github.com/repositories/{ID}"


def identity(name):
    return dict(id=ID, full_name=name, html_url="https://github.com/"+name,
                private=False, fork=False, archived=False, disabled=False)


def recipe(version, revision):
    text = ('ENGINE_VERSION="${ENGINE_VERSION:-' + version +
            '}"\nENGINE_RELEASE="${ENGINE_RELEASE:-engine-${ENGINE_VERSION}-' + str(revision) + '}"\n')
    return dict(type="file", encoding="base64", size=len(text), content=base64.b64encode(text.encode()).decode())


def archive(version, revision):
    tag = f"engine-{version}-{revision}"
    name = "cra_framework_arm64.tar.xz"
    url = f"https://github.com/crabrowser/cra/releases/download/{tag}/{name}"
    return dict(tag_name=tag, draft=False, prerelease=True,
                assets=[dict(name=name, browser_download_url=url, digest="sha256:"+"a"*64)])


def notice(build):
    return {"title": {"$t": "Stable Channel Update for Desktop"},
            "content": {"$t": f"<p>The Stable channel has been updated to {build} for Windows, Mac and 161.0.1.2 for Linux.</p> CVE-2026-12345"}}


def rollout(v, share, ended=False):
    return {"version": v, "fraction": share, "serving": {"startTime": "t", "endTime": "u" if ended else None}}


class EngineWatchTest(unittest.TestCase):
    def setUp(self):
        self.current = m.chromium_pin(base64.b64decode(recipe(OLD, 1)["content"]).decode(),
                                     {"version": OLD, "revision": 0, "url": ""}, lambda _: archive(OLD, 1))
        self.previous = dict(engineSource="c"*40, engine=self.current, upstream="d"*40, version="1.0.116")
        self.main = API + "/contents/scripts/fetch-engine.sh?ref=" + "b"*40
        self.candidate = API + "/releases/tags/engine-" + NEW + "-1"
        self.rows = {
            API: identity("crabrowser/cra"),
            watch.HISTORY.format("stable"): {"releases": [rollout(OLD, .99), rollout(NEW, .01),
                rollout("161.0.0.1", 0), rollout("162.0.0.1", 1, True)]},
            watch.HISTORY.format("extended"): {"releases": [rollout(OLD, 1)]},
            watch.BULLETINS: {"feed": {"entry": [notice(OLD), notice("160.0.8195.44/.45")]}},
            API + "/releases/latest": dict(tag_name="v1.0.1", draft=False, prerelease=False),
            API + "/commits/v1.0.1": dict(sha="a"*40),
            API + "/commits/main": dict(sha="b"*40),
            API + "/contents/scripts/fetch-engine.sh?ref="+"a"*40: recipe(OLD, 1),
            self.main: recipe(NEW, 1),
            API + "/releases/tags/engine-" + OLD + "-1": archive(OLD, 1),
            self.candidate: archive(NEW, 1)
        }

    def evaluate(self):
        return watch.evaluate(self.rows.__getitem__, API, self.current, self.previous,
                              m.parse_pin, m.chromium_pin)

    def test_security_precedes_app_release(self):
        engine, source, info = self.evaluate()
        self.assertEqual((engine["version"], source, info["engineChannel"]), (NEW, "b"*40, "security"))
        self.assertFalse(info["engineBuildNeeded"])
        self.assertEqual(info["latestStableEngine"], OLD)

    def test_moves_use_numeric_identity_only(self):
        self.assertEqual(ID, 1432442426)
        for repo in ("crabrowser/cra", "next-owner/browser.new", "another-owner/cra-renamed"):
            with self.subTest(repo=repo):
                # There is no response for the former owner, even if that name is reused.
                self.assertEqual(watch.upstream({API:identity(repo)}.__getitem__, ID), (API, repo))
        for bad in ("old/name?redirect=1", "owner/..", "foo/", "owner/a/b", "u@host/name",
                    "foo/.", "/name", "foo/%2e", "foo/bar\n"):
            with self.assertRaises(ValueError):
                watch.upstream({API:identity(bad)}.__getitem__, ID)
        for bad in (dict(id=1), dict(id=str(ID)), dict(html_url="https://example.org/next/cra"),
                    dict(fork=True), dict(disabled=True), dict(archived=True), dict(private=True)):
            with self.assertRaises(ValueError):
                watch.upstream({API:dict(identity("next/cra"), **bad)}.__getitem__, ID)

    def test_renamed_asset_still_requires_exact_tag_url_and_original_hash(self):
        repo = "new-owner/renamed"
        old = self.current
        item = archive(OLD, 1)
        asset = item["assets"][0]
        def read():
            return m.chromium_asset(OLD, 1, old, lambda _: item, repo)
        with self.assertRaises(ValueError): read()
        asset["browser_download_url"] = old["url"].replace("crabrowser/cra", repo)
        self.assertEqual(read(), dict(old, url=asset["browser_download_url"]))
        for change in (dict(digest="sha256:"+"b"*64), dict(digest=None),
                       dict(browser_download_url=asset["browser_download_url"]+"?redirect=1")):
            with patch.dict(asset, change), self.assertRaises(ValueError): read()

    def test_no_rollback_or_repeated_rebuild(self):
        self.current, self.previous["engineSource"], _ = self.evaluate()
        engine, source, status = self.evaluate()
        self.assertEqual((engine, source, status["engineChannel"]), (self.current, "b"*40, "retained"))

    def test_limited_rollout_alone_does_not_trigger(self):
        self.rows[watch.BULLETINS]["feed"]["entry"][1]["title"]["$t"] = "Early Stable Update for Desktop"
        engine, _, info = self.evaluate()
        self.assertEqual((engine, info["earlyChrome"], info["securityChrome"]), (self.current, NEW, OLD))
        self.assertFalse(info["engineBuildNeeded"])
        self.rows[watch.HISTORY.format("stable")]["releases"][1]["fraction"] = .5
        self.assertTrue(self.evaluate()[2]["engineBuildNeeded"])

    def test_no_revision_only_jump_and_signal_when_pending(self):
        self.rows[self.main] = recipe(OLD, 6)
        engine, _, info = self.evaluate()
        self.assertEqual(engine, self.current)
        self.assertTrue(info["engineBuildNeeded"])

    def test_invalid_or_unverified_input(self):
        for url, value in [(self.candidate, dict(archive(NEW, 1), draft=True)),
                           (self.candidate, dict(archive(NEW, 1), assets=[])),
                           (watch.BULLETINS, {}), (watch.HISTORY.format("stable"), {"releases":[]}),
                           (self.main, recipe("bad", 1))]:
            with self.subTest(url=url), patch.dict(self.rows, {url:value}):
                engine, _, info = self.evaluate()
                self.assertTrue(info["engineWarnings"])
                self.assertEqual(engine, self.current)
        for key in ["browser_download_url", "digest", "name"]:
            with self.subTest(field=key), patch.dict(self.rows[self.candidate]["assets"][0], {key:"unexpected"}):
                self.assertEqual(self.evaluate()[0], self.current)

    def test_plan_records_security_candidate_without_publishing(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            remote = root/"test.git"
            subprocess.run(["git", "init", "--bare", "-q", remote], check=True)
            src = root/"source"
            subprocess.run(["git", "init", "-q", src], check=True)
            m.git(src, "remote", "add", "origin", str(remote))
            m.git(src, "config", "user.name", "Test")
            m.git(src, "config", "user.email", "test@example.org")
            folder = src/"workshop"
            folder.mkdir()
            (folder/"engine.json").write_text(json.dumps(self.current, indent=2)+"\n")
            (folder/"last-release.json").write_text(json.dumps(self.previous))
            m.git(src, "add", "workshop")
            m.git(src, "commit", "-qm", "test")
            dist = "https://api.github.com/repos/" + m.CONFIG["distributionRepository"] + "/releases/latest"
            self.rows[dist] = dict(tag_name="v1.0.116")
            with patch.object(m, "get_json", side_effect=self.rows.__getitem__):
                first = m.prepare(src, "117", False)
                self.assertEqual(first["engine"]["version"], NEW)
                self.assertEqual(first["engineSource"], "b"*40)
                self.assertEqual(first["upstream"], self.previous["upstream"])
                self.assertEqual(m.git(remote, "rev-parse", first["branch"]).stdout.strip(), first["candidate"])
                self.rows[dist] = dict(tag_name="v1.0.117")
                self.assertFalse(m.prepare(src, "118", False)["changed"])
                # Move the repository while the security candidate is ahead of stable.
                for i, repo in enumerate(("first-move/new", "second-move/cra"), 119):
                    self.rows[API] = identity(repo)
                    for path in (API+"/releases/tags/engine-"+OLD+"-1", self.candidate):
                        asset = self.rows[path]["assets"][0]
                        asset["browser_download_url"] = ("https://github.com/"+repo+"/releases/download/"+
                                                        asset["browser_download_url"].split("/releases/download/")[1])
                    result = m.prepare(src, str(i), False)
                    self.assertTrue(result["changed"])
                    self.assertEqual(result["engine"]["url"], self.rows[self.candidate]["assets"][0]["browser_download_url"])
                    self.assertEqual(result["engine"]["sha256"], first["engine"]["sha256"])
                    self.assertEqual(result["engineWarnings"], "")
                    self.rows[dist] = dict(tag_name="v1.0."+str(i))
                    self.assertFalse(m.prepare(src, str(i+10), False)["changed"])


if __name__ == "__main__":
    unittest.main()
