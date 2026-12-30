#!/bin/bash
# Both jobs compile Swift against the same toolchain selection policy.
set -euo pipefail
XCODE=$(find /Applications -maxdepth 1 -name 'Xcode_27*.app' | sort | tail -1)
if [[ -z "$XCODE" && -d /Applications/Xcode_26.3.app ]]; then XCODE=/Applications/Xcode_26.3.app; fi
if [ -n "$XCODE" ]; then sudo xcode-select -s "$XCODE/Contents/Developer"; fi
xcodebuild -version
