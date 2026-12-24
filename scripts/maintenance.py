#!/usr/bin/env python3
"""Trusted controller: integrates upstream without executing private source code."""
import argparse
import engine_watch
import datetime
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import urllib.error
import urllib.request

ROOT = Path(__file__).resolve().parents[1]
CONFIG = json.loads((ROOT / "config.json").read_text())


class UpstreamMergeConflict(RuntimeError):
    pass


def get_json(url):
    headers = {"User-Agent": "SpaceTab-Maintenance", "Accept": "application/json"}
    if url.startswith("https://api.github.com/") and os.environ.get("GH_TOKEN"):
        headers["Authorization"] = "Bearer " + os.environ["GH_TOKEN"]
    with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=90) as response:
        return json.load(response)


def version(value):
    if "+chromium-" in value:
        cef, chromium = value.split("+chromium-", 1)
        return tuple(map(int, chromium.split("."))) + tuple(map(int, cef.split("+", 1)[0].split(".")))
    return tuple(map(int, value.split(".")))


def latest_chrome_version(response):
    candidates = [row.get("version", "") for row in response.get("versions", [])
                  if isinstance(row, dict) and re.fullmatch(r"[0-9]+(?:\.[0-9]+){3}", row.get("version", ""))]
    return max(candidates, key=version) if candidates else None


def engine_freshness(engine, latest_cef, chrome_response):
    """CEF can lag Chrome even when our patched CEF is the latest available binary."""
    latest_chrome = latest_chrome_version(chrome_response)
    chromium = engine.split("+chromium-", 1)[1]
    waiting = version(latest_cef) > version(engine) or latest_chrome is None or version(latest_chrome) > version(chromium)
    return latest_chrome, waiting


def mac_chrome_versions(channel):
    try:
        return get_json(f"https://versionhistory.googleapis.com/v1/chrome/platforms/mac/channels/{channel}/versions?pageSize=3")
    except (urllib.error.URLError, TimeoutError, ValueError):
        # Report the unavailable comparison without blocking an otherwise tested fix.
        return {}


def git(root, *args, allow_failure=False):
    command = ["git", "-c", "core.hooksPath=/dev/null", "-C", str(root), *args]
    result = subprocess.run(command, text=True, capture_output=True)
    if result.returncode and not allow_failure:
        # Compiler/merge output may contain private source text. Never copy it to public logs.
        raise RuntimeError("Source integration failed at git " + args[0] + "; no release will be published")
    return result


def choose_engine(current, desired, releases, *, repository=None):
    """Only official codec-enabled, checksummed arm64 binaries may be shipped."""
    options = [current]
    stable_bases = {candidate.split("+", 1)[0] for candidate in desired}
    full_version = r"[0-9]+\.[0-9]+\.[0-9]+\+g[0-9a-f]+\+chromium-[0-9]+\.[0-9]+\.[0-9]+\.[0-9]+"
    archive_name = "cef_binary_macosarm64_minimal.tar.bz2"
    for release in releases:
        tag = release.get("tag_name") or ""
        tag_match = re.fullmatch(r"cef-([0-9]+\.[0-9]+\.[0-9]+)-codecs[0-9]+", tag)
        if release.get("draft") or not tag_match or tag_match[1] not in stable_bases:
            continue
        # A patched build can bundle a newer Chromium patch than the stock CEF
        # index. Its full version determines the archive root and the release record.
        published = set(re.findall(full_version, release.get("body") or ""))
        if len(published) != 1:
            continue
        actual = published.pop()
        if actual.split("+", 1)[0] != tag_match[1] or version(actual) < version(current["version"]):
            continue
        expected_url = f'https://github.com/{repository or CONFIG["upstreamRepository"]}/releases/download/{tag}/{archive_name}'
        for asset in release.get("assets", []):
            digest = asset.get("digest") or ""
            url = asset.get("browser_download_url", "")
            if asset.get("name") == archive_name and re.fullmatch(r"sha256:[a-f0-9]{64}", digest) and url == expected_url:
                options.append({"version": actual, "url": url, "sha256": digest[7:]})
    def rank(engine):
        codec = re.search(r"-codecs([0-9]+)/", engine["url"])
        return version(engine["version"]), int(codec[1]) if codec else 0
    return max(options, key=rank)


def integrate(root, upstream_sha):
    if not re.fullmatch(r"[a-f0-9]{40}", upstream_sha):
        raise ValueError("Invalid upstream commit")
    if git(root, "merge-base", "--is-ancestor", upstream_sha, "HEAD", allow_failure=True).returncode == 0:
        return False
    result = git(root, "merge", "--no-commit", "--no-ff", upstream_sha, allow_failure=True)
    if result.returncode:
        if not git(root, "ls-files", "--unmerged").stdout:
            raise RuntimeError("Upstream merge failed before resolving source changes")
        git(root, "merge", "--abort")
        if git(root, "status", "--porcelain").stdout:
            raise RuntimeError("Aborted upstream merge left source changes")
        raise UpstreamMergeConflict("Upstream conflicts with personal changes")
    return True


def source_fingerprint(root, *, published_probes=False):
    # The release record cannot hash itself. Docs and disabled private CI don't change the app.
    rows = git(root, "ls-files", "-s", "-z").stdout.split("\0")
    if published_probes:
        # Reconstruct the old index entries for isolated Python checks only.
        # App sources, build inputs, modes and everything else must still hash
        # exactly to the previous published fingerprint.
        last = git(root, "log", "-1", "--format=%H", "--", "workshop/last-release.json").stdout.strip()
        if not re.fullmatch("[0-9a-f]{40}", last):
            return None
        def is_probe(path):
            return path.startswith("Tests/") and path.endswith(".py")
        rows = [row for row in rows if row and not is_probe(row.split("\t", 1)[1])]
        for entry in git(root, "ls-tree", "-rz", last, "--", "Tests").stdout.split("\0"):
            if not entry:
                continue
            meta, path = entry.split("\t", 1)
            mode, kind, sha = meta.split()
            if kind == "blob" and is_probe(path):
                rows.append(f"{mode} {sha} 0\t{path}")
    code = []
    for row in rows:
        if not row:
            continue
        _, path = row.split("\t", 1)
        if path == "workshop/last-release.json" or path.endswith(".md") or path.startswith(("docs/", ".github/")):
            continue
        code.append(row)
    return hashlib.sha256("\0".join(sorted(code)).encode()).hexdigest()


def parse_pin(recipe):
    numbers = re.findall(r'^ENGINE_VERSION="\$\{ENGINE_VERSION:-([0-9]+(?:[.][0-9]+){3})\}"$', recipe, re.M)
    builds = re.findall(r'^ENGINE_RELEASE="\$\{ENGINE_RELEASE:-engine-\$\{ENGINE_VERSION\}-([1-9][0-9]*)\}"$', recipe, re.M)
    if len(numbers) != 1 or len(builds) != 1:
        raise ValueError("Unexpected framework pin")
    number, rev = numbers[0], int(builds[0])
    return number, rev


def chromium_pin(recipe, current, release_lookup, *, repository=None):
    number, rev = parse_pin(recipe)
    return chromium_asset(number, rev, current, release_lookup, repository or CONFIG["upstreamRepository"])


def chromium_asset(number, rev, current, release_lookup, repository):
    engine_watch.numeric(number)
    if type(rev) is not int or rev <= 0:
        raise ValueError("Unexpected framework revision")
    if (version(number), rev) < (version(current["version"]), current["revision"]):
        raise ValueError("Framework downgrade blocked")
    tag = f"engine-{number}-{rev}"
    release = release_lookup(tag)
    if release.get("draft") or release.get("tag_name") != tag:
        raise ValueError("Unexpected framework release")
    name = "cra_framework_arm64.tar.xz"
    url = f'https://github.com/{repository}/releases/download/{tag}/{name}'
    assets = [x for x in release["assets"] if x["name"] == name]
    if len(assets) != 1 or assets[0]["browser_download_url"] != url:
        raise ValueError("Missing or ambiguous arm64 framework")
    digest = assets[0].get("digest") or ""
    if not re.fullmatch("sha256:[0-9a-f]{64}", digest):
        raise ValueError("Expected GitHub SHA-256 digest")
    pin = dict(kind="chromium", version=number, revision=rev, url=url, sha256=digest[7:])
    same_revision = (number, rev) == (current["version"], current["revision"])
    if (same_revision and current["sha256"] != pin["sha256"]) or (current["url"] == url and current != pin):
        raise ValueError("Published framework changed without a new revision")
    return pin


def prepare(root, run, force):
    if not re.fullmatch(r"[0-9]+", run):
        raise ValueError("Invalid run number")
    base = git(root, "rev-parse", "HEAD").stdout.strip()
    git(root, "config", "user.name", "SpaceTab Maintenance")
    git(root, "config", "user.email", "maintenance@users.noreply.github.com")
    api, repo = engine_watch.upstream(get_json, CONFIG["upstreamRepositoryID"])
    if repo != CONFIG["upstreamRepository"]:
        print(f"Verified upstream repository {CONFIG['upstreamRepositoryID']} now resolves to {repo}.")
    current = json.loads((root / "workshop/engine.json").read_text())
    if current.get("kind") == "chromium":
        previous = json.loads((root / "workshop/last-release.json").read_text())
        def pin(recipe, selected, lookup):
            return chromium_pin(recipe, selected, lookup, repository=repo)
        engine, upstream, status = engine_watch.evaluate(
            get_json, api, current, previous, parse_pin, pin)
        # An already-pinned security build may be ahead of the stable tag. Rebind
        # the original asset only after verifying the same tag and digest by ID.
        if engine == current and not engine["url"].startswith(f"https://github.com/{repo}/releases/download/"):
            engine = chromium_asset(current["version"], current["revision"], current,
                                    lambda tag: get_json(f"{api}/releases/tags/{tag}"), repo)
        latest = status["latestStableEngine"]
        latest_chrome = status["latestStableChrome"]
        extended_chrome = status["latestExtendedStableChrome"]
        waiting = status["engineBuildNeeded"]
        upstream_conflict = merged = False
    else:
        release = get_json(f"{api}/releases/latest")
        tag = release["tag_name"]
        if not re.fullmatch(r"v[0-9]+(?:\.[0-9]+){1,3}", tag):
            raise ValueError("Unexpected upstream release tag")
        git(root, "fetch", f"https://github.com/{repo}.git", f"refs/tags/{tag}")
        upstream = git(root, "rev-parse", "FETCH_HEAD^{commit}").stdout.strip()
        upstream_conflict = False
        try:
            merged = integrate(root, upstream)
        except UpstreamMergeConflict:
            # A compatible engine can still be tested against the current SpaceTab source.
            # Keep the attempted upstream commit separate from the source actually shipped.
            upstream_conflict = True
            merged = False
            previous_record = json.loads((root / "workshop/last-release.json").read_text())
            upstream, attempted_upstream = previous_record["upstream"], upstream
            if not re.fullmatch(r"[a-f0-9]{40}", upstream) or git(
                root, "merge-base", "--is-ancestor", upstream, base, allow_failure=True
            ).returncode:
                raise RuntimeError("Last integrated upstream commit could not be verified")
            print("Upstream source conflicts; continuing with the engine check on the current source.")
        current = json.loads((root / "workshop/engine.json").read_text())
        script = (root / "scripts/fetch-cef.sh").read_text()
        match = re.search(r'^CEF_VERSION="\$\{CEF_VERSION:-([^}]+)\}"', script, re.M)
        if not match:
            raise ValueError("Upstream engine recipe changed; manual integration required")
        stable = [v["cef_version"] for v in get_json("https://cef-builds.spotifycdn.com/index.json")["macosarm64"]["versions"] if v["channel"] == "stable"]
        latest = max(stable, key=version)
        releases = get_json(f"{api}/releases?per_page=100")
        engine = choose_engine(current, [match[1], *stable], releases, repository=repo)
        latest_chrome, waiting = engine_freshness(engine["version"], latest, mac_chrome_versions("stable"))
        extended_chrome = latest_chrome_version(mac_chrome_versions("extended"))
        engine_chromium = engine["version"].split("+chromium-", 1)[1]
        waiting = waiting or extended_chrome is None or version(extended_chrome) > version(engine_chromium)
    (root / "workshop/engine.json").write_text(json.dumps(engine, indent=2) + "\n")
    git(root, "add", "workshop/engine.json")
    fingerprint = source_fingerprint(root)
    try:
        published = get_json(f'https://api.github.com/repos/{CONFIG["distributionRepository"]}/releases/latest')["tag_name"]
    except urllib.error.HTTPError as error:
        if error.code != 404:
            raise
        published = ""
    previous_file = root / "workshop/last-release.json"
    previous = json.loads(previous_file.read_text()) if previous_file.exists() else {}
    signing_policy = hashlib.sha256((ROOT / "signing.json").read_bytes()
                                    + (ROOT / "scripts/codesign_app.py").read_bytes()).hexdigest()
    unpublished = not published or published != "v" + previous.get("version", "")
    previous_hash = previous.get("sourceFingerprint")
    source_changed = fingerprint != previous_hash
    if source_changed and previous_hash and source_fingerprint(root, published_probes=True) == previous_hash:
        print("Only diagnostic probes changed. No replacement app is needed.")
        source_changed = False
    changed = merged or engine != current or unpublished or source_changed or signing_policy != previous.get("signingPolicy")
    plan = {"changed": changed or force, "base": base, "upstream": upstream, "upstreamConflict": upstream_conflict,
            "engine": engine, "latestStableEngine": latest, "engineBuildNeeded": waiting,
            "latestStableChrome": latest_chrome, "latestExtendedStableChrome": extended_chrome,
            "sourceFingerprint": fingerprint,
            "signingPolicy": signing_policy,
            "version": "1.0." + run, "build": datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%d%H%M%S"),
            "branch": "maintenance/candidate-" + run}
    if engine.get("kind") == "chromium":
        # Keep the engine source separate from the last integrated source commit.
        plan.update(status)
        plan["engineSource"] = upstream
        plan["upstream"] = previous["upstream"]
    if upstream_conflict:
        plan["attemptedUpstream"] = attempted_upstream
    if plan["changed"]:
        (root / "workshop/engine.json").write_text(json.dumps(engine, indent=2) + "\n")
        state = {k: plan[k] for k in ["upstream", "engine", "version", "build", "sourceFingerprint", "signingPolicy"]}
        if "engineSource" in plan:
            state["engineSource"] = plan["engineSource"]
        (root / "workshop/last-release.json").write_text(json.dumps(state, indent=2) + "\n")
        git(root, "add", "workshop")
        git(root, "commit", "--allow-empty", "-m", "Prepare SpaceTab " + plan["version"])
        plan["candidate"] = git(root, "rev-parse", "HEAD").stdout.strip()
        git(root, "push", "origin", "HEAD:refs/heads/" + plan["branch"])
    return plan


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("source", type=Path)
    parser.add_argument("--run", required=True)
    parser.add_argument("--force", action="store_true")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    plan = prepare(args.source, args.run, args.force)
    args.output.write_text(json.dumps(plan, indent=2) + "\n")
    if os.environ.get("GITHUB_OUTPUT"):
        with open(os.environ["GITHUB_OUTPUT"], "a") as stream:
            for key in ["changed", "base", "candidate", "branch", "version", "build", "engineBuildNeeded", "upstreamConflict"]:
                stream.write(f"{key}={str(plan.get(key, '')).lower() if isinstance(plan.get(key), bool) else plan.get(key, '')}\n")
            stream.write(f"engineVersion={plan['engine']['version']}\n")
            for key in ["latestStableChrome", "latestExtendedStableChrome", "earlyChrome", "securityChrome",
                        "engineChannel", "standaloneEngine", "engineWarnings"]:
                stream.write(f"{key}={plan.get(key) or ''}\n")
    print("Maintenance plan prepared; source content remains private.")


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        detail = str(error) if isinstance(error, (RuntimeError, ValueError, urllib.error.HTTPError)) else "maintenance stopped before publication"
        print(type(error).__name__ + ": " + detail, file=sys.stderr)
        sys.exit(1)
