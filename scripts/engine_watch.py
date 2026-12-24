"""Public metadata only. Never import or execute the upstream build recipe."""
import base64
import html
import math
import re

HISTORY = "https://versionhistory.googleapis.com/v1/chrome/platforms/mac/channels/{}/versions/all/releases?pageSize=50"
BULLETINS = "https://chromereleases.googleblog.com/feeds/posts/default?alt=json&max-results=50"
NUMBER = r"[0-9]{1,5}(?:\.[0-9]{1,6}){3}"


def upstream(get, repository_id):
    """Keep all release, commit and recipe reads on the pinned repository even if a slug is reused."""
    if type(repository_id) is not int or repository_id <= 0:
        raise ValueError("Invalid upstream repository ID")
    api = f"https://api.github.com/repositories/{repository_id}"
    info = get(api)
    slug = info.get("full_name") or ""
    if (type(info.get("id")) is not int or info["id"] != repository_id
            or any(info.get(key) is not False for key in ("fork", "private", "disabled", "archived"))
            or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9-]{0,38}/[a-zA-Z0-9._-]{1,100}", slug)
            or slug.split("/")[1] in (".", "..") or info.get("html_url") != "https://github.com/" + slug):
        raise ValueError("Cannot verify upstream repository identity")
    return api, slug


def numeric(v):
    if not isinstance(v, str) or not re.fullmatch(NUMBER, v):
        raise ValueError("Malformed Chrome version")
    return tuple(map(int, v.split(".")))


def serving(data):
    """Track limited rollouts separately. Never count zero-share or ended releases."""
    active = {}
    for row in data["releases"]:
        interval = row.get("serving", {})
        if not interval.get("startTime") or interval.get("endTime"):
            continue
        share = float(row["fraction"])
        if not math.isfinite(share) or not 0 <= share <= 1:
            raise ValueError("Invalid rollout share")
        if share:
            v = row["version"]
            numeric(v)
            active[v] = max(active.get(v, 0), share)
    wide = max((v for v in active if active[v] >= 0.10), key=numeric, default=None)
    if not wide:
        raise ValueError("No broad rollout confirmed")
    early = max((v for v in active if numeric(v) > numeric(wide)), key=numeric, default=None)
    return wide, early


def security_builds(feed):
    """Use only Mac builds in regular Desktop posts with actual security fixes."""
    builds = set()
    for post in feed["feed"]["entry"]:
        if post["title"]["$t"].strip().casefold() != "stable channel update for desktop":
            continue
        text = html.unescape(re.sub(r"<[^>]+>", "", post["content"]["$t"]))
        text = " ".join(text.split())
        if not re.search(r"\bCVE-\d{4}-\d{4,}\b", text, re.I):
            continue
        # Match versions in the Mac announcement, never versions in release notes or Linux-only clauses.
        intro = text[:550].split("Security Fixes")[0]
        for m in re.finditer(r"\b("+NUMBER+r")((?:\s*/\s*\.?\d{1,6})*)\s+for\s+(?:Windows\s*(?:,|and)\s*(?:and\s+)?)?Mac\b", intro, re.I):
            builds.add(m[1])
            for suffix in re.findall(r"\d+", m[2]):
                builds.add(m[1].rsplit(".", 1)[0] + "." + suffix)
    if not builds:
        raise ValueError("No Mac security bulletins parsed")
    return builds


def recipe_at(get, api, ref):
    sha = get(api + "/commits/" + ref)["sha"]
    if not re.fullmatch("[0-9a-f]{40}", sha):
        raise ValueError("Unexpected engine commit")
    item = get(api + "/contents/scripts/fetch-engine.sh?ref=" + sha)
    if item["encoding"] != "base64" or item["type"] != "file" or not 0 < item["size"] <= 65536:
        raise ValueError("Unexpected recipe format")
    raw = base64.b64decode("".join(item["content"].split()), validate=True)
    if len(raw) != item["size"]:
        raise ValueError("Incomplete recipe")
    return sha, raw.decode("utf-8")


def evaluate(get, api, current, previous, parse, pin):
    """Return the selected archive, immutable pin source, and non-secret diagnostics."""
    warnings = []
    def read(label, fn, fallback):
        try:
            return fn()
        except (OSError, ValueError, TypeError, KeyError, AttributeError, IndexError, OverflowError):
            warnings.append(label)
            return fallback

    stable, early = read("stable-history", lambda: serving(get(HISTORY.format("stable"))), (None, None))
    extended, _ = read("extended-history", lambda: serving(get(HISTORY.format("extended"))), (None, None))
    fixes = read("bulletins", lambda: security_builds(get(BULLETINS)), set())
    security = max(fixes, key=numeric, default=None)

    def release_recipe():
        release = get(api + "/releases/latest")
        tag = release["tag_name"]
        if release["draft"] or release["prerelease"] or not re.fullmatch(r"v\d+(?:\.\d+){1,3}", tag):
            raise ValueError("Unexpected stable release")
        return recipe_at(get, api, tag)

    def inspect(fetch):
        sha, text = fetch()
        number, revision = parse(text)
        return (numeric(number), revision), sha, text, number

    official = read("stable-pin", lambda: inspect(release_recipe), None)
    independent = read("main-pin", lambda: inspect(lambda: recipe_at(get, api, "main")), None)
    selected = current
    source = previous["engineSource"]
    origin = "retained"
    current_rank = (numeric(current["version"]), current["revision"])
    def lookup(tag):
        return get(api + "/releases/tags/" + tag)

    # Stable may trail a previously selected security build. Never roll back.
    # A newer independent revision of the same Chromium version needs manual review.
    for candidate, channel in ((official, "stable"), (independent, "security")):
        if candidate is None:
            continue
        rank, sha, recipe, number = candidate
        if rank < current_rank:
            continue
        if channel == "security" and (rank <= current_rank or number != security or
                                      numeric(number) <= current_rank[0] or not stable or not extended):
            continue
        checked = read(channel + "-asset", lambda: pin(recipe, selected, lookup), None)
        if checked is None:
            continue
        if rank > current_rank:
            selected, source, origin, current_rank = checked, sha, channel, rank

    behind = any(v and numeric(v) > current_rank[0] for v in (stable, extended, security))
    detail = {"latestStableChrome": stable, "latestExtendedStableChrome": extended,
              "earlyChrome": early, "securityChrome": security, "engineChannel": origin,
              "latestStableEngine": official[3] if official else None,
              "standaloneEngine": (independent[3] + "-" + str(independent[0][1])) if independent else None,
              "engineWarnings": ",".join(warnings), "engineBuildNeeded": bool(behind or warnings)}
    return selected, source, detail
