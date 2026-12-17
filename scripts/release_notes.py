#!/usr/bin/env python3
"""Human-readable release notes, using only public release metadata."""
import json
from pathlib import Path
import sys

root = Path(__file__).resolve().parents[1]
plan = json.loads(Path(sys.argv[1]).read_text())
signing = json.loads((root / "signing.json").read_text())
print(f"## SpaceTab {plan['version']}\n")
print("A native macOS browser built around spaces, a quiet sidebar and shared favorites.\n")
print("### Install\n")
print("Download **SpaceTab.zip**, unzip it, and move **SpaceTab.app** to Applications. Apple silicon; macOS 14 or later.\n")
print("### In this release\n")
if plan.get("upstreamConflict"):
    print("- The engine was checked and built against the existing SpaceTab source. New Cra source changes need a separate merge review.")
if plan["engine"].get("kind") == "chromium":
    print(f"- Apple silicon framework revision {plan['engine']['revision']}. Selection is based on the stable release or a separately verified upstream security build.")
    print("- Checks the engine archive digest and the version in the packaged application.")
print("- Includes isolated launch, restore and media checks before publication.")
print("- Update framework: Sparkle 2.10.1.")
print(f"- Browser engine: `{plan['engine']['version']}`.")
if signing["mode"] == "persistent-personal":
    print("- Signed with a persistent personal certificate. This is **not Apple Developer ID signing or Apple notarization**.")
    print("- macOS may request Keychain access again after each update, even with the same certificate. Browser storage and the optional Safe Browsing key can prompt separately. Enter your Mac password only in a macOS dialog.")
else:
    print("- Signed with Developer ID and notarized by Apple.")
if plan.get("engineBuildNeeded"):
    stable = plan.get("latestStableChrome") or "unavailable"
    extended = plan.get("latestExtendedStableChrome") or "unavailable"
    print(f"- Engine freshness needs attention. Google reports macOS Chrome Stable `{stable}` and Extended Stable `{extended}`. The bundled Chromium version is listed above.")
print("\n### Update and recovery\n")
print("Installed copies check for signed updates. Installation requires your action by default. Before updating, the app saves the previous app and browsing profile locally; recovery is manual.\n")
print("[Getting started](https://github.com/hyunchanwi/SpaceTab#install) · [한국어 안내](https://github.com/hyunchanwi/SpaceTab/blob/main/README.ko.md) · [Report a bug](https://github.com/hyunchanwi/SpaceTab/issues/new/choose)\n")
print("An independent Cra-based project. Not affiliated with Arc, Dia or The Browser Company. Browser source is private; this public repository contains downloads and maintenance tooling.")
