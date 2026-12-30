#!/bin/bash
# This runs without publishing/signing credentials. Private compiler output stays on the runner.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
SOURCE="$1"
PART="${2:-all}"
cd "$SOURCE"
LOG="${RUNNER_TEMP:-/tmp}/workshop-build.log"
trap 'rm -f "$LOG"' EXIT
report_locations() {
  # Only numeric group IDs and one-way location fingerprints leave this private log.
  python3 - "$LOG" <<'PY'
import hashlib, pathlib, re, sys
lines = pathlib.Path(sys.argv[1]).read_text(errors='replace').splitlines()
groups = [line[4:] for line in lines if line.startswith('==> ')][:99]
for number, name in enumerate(groups, 1):
    if 'Failed: ' + name in lines:
        print('Browser check group failed:', number)
# No private compiler messages, identifiers or source paths go into Actions.
text = '\n'.join(lines).lower()
for marker in ('unable to type-check', 'invalid manifest', 'no such file', 'not found',
               'permission denied', 'no space left', 'curl:', 'checksum did not match',
               'invalid redeclaration', 'ambiguous', 'cannot convert', 'cannot infer',
               'no such module', 'unavailable', 'unrecognized', 'undefined symbols',
               'unknown argument', 'invalid argument', 'no member', 'is only available',
               'missing required', 'unsupported', 'requires a minimum', 'fatal error:',
               'could not find', 'cannot find', 'error: emit-module', 'not a valid',
               'does not exist', 'not supported', 'invalid version', 'not permitted',
               'no matching', 'unexpectedly', 'not a member', 'linker command failed',
               'could not build', 'returned error', 'operation timed out', 'signal 9',
               'sparkle ready', 'building for production', 'build complete'):
    if marker in text:
        print('Build diagnostic:', marker)
for line in lines:
    if re.fullmatch(r'Fetch stage=[123] http=\d{1,3} code=-?\d{1,3} attempt=[123] wait=\d{1,3}', line):
        print(line)
    m = re.fullmatch(r'Stage failure ([a-z0-9.-]+\.sh):(\d{1,4}) code=(\d{1,3})', line)
    if m:
        print('Build step:', hashlib.sha256(m[1].encode()).hexdigest()[:12], int(m[2]), int(m[3]))
seen = set()
for line in lines:
    match = re.search(r'([A-Za-z0-9_+.-]+\.(?:swift|mm|m|h|sh|py)):(\d+):', line)
    if match and any(word in line for word in ['error:', 'Expectation failed', 'recorded an issue']):
        seen.add((hashlib.sha256(match[1].encode()).hexdigest()[:12], int(match[2])))
for fingerprint, number in sorted(seen)[:20]:
    print('Browser failure location fingerprint:', fingerprint, 'line:', number)
PY
}
# Only the source job needs the signature tool on the external build route.
# The regular standalone invocation still runs both sets of checks.
source_checks() {
  local start=$SECONDS
  if ! bash scripts/fetch-sparkle.sh > "$LOG" 2>&1; then
    echo 'Verified Sparkle test tooling unavailable.'
    report_locations
    exit 1
  fi
  echo 'Running browser model, native harness and migration checks.'
  # Only the standalone Swift harnesses read this variable. Build the
  # same test executables with fewer compiler launches, one suite at a time.
  local suite_start=$SECONDS
  if ! CRA_TEST_SWIFTC_FLAGS='-whole-module-optimization -Onone' bash scripts/test.sh > "$LOG" 2>&1; then
    echo 'Browser tests failed. No source text or diagnostic archive is published.'
    report_locations
    exit 1
  fi
  local suite_end=$SECONDS
  printf 'Source checks: tooling=%ds suites=%ds groups=%d\n' \
    "$((suite_start-start))" "$((suite_end-suite_start))" "$(grep -c '^==> ' "$LOG" || true)"
  python3 Tests/workshop-storage-name-tests.py > "$LOG" 2>&1
  echo 'Checking signed-update tampering with disposable keys.'
  if ! python3 Tests/update-signature-security.py > "$LOG" 2>&1; then
    echo 'Update signature security checks failed. No update will be published.'; exit 1
  fi
  echo 'Source, migration, storage and update signature checks passed.'
  printf 'Storage and update signature checks: %ds\n' "$((SECONDS-suite_end))"
}

case "$PART" in
  source-tests) source_checks; exit 0 ;;
  app|all) ;;
  *) echo 'Unknown build stage.'; exit 1 ;;
esac
case "${APP_BUILD_ROUTE:-github}" in
  mini)
    echo 'Verifying the external application before any execution.'
    python3 -B - "$ROOT" <<'PY'
import json, pathlib, sys
root = pathlib.Path(sys.argv[1])
sys.path.insert(0, str(root / 'scripts'))
import publish
publish.validate(root / 'prebuilt/Arc-Workshop.zip', json.loads((root / 'plan.json').read_text()))
PY
    test ! -e build
    mkdir build
    ditto -x -k "$ROOT/prebuilt/Arc-Workshop.zip" build
    ;;
  github)
    echo 'Building on the hosted Mac before the full test suite.'
    if ! CRA_WORKSHOP_RELEASE=1 CRA_VERSION="$VERSION" CRA_BUILD="$BUILD" bash scripts/build-workshop.sh release > "$LOG" 2>&1; then
      echo 'Release build failed. No update will be published.'
      report_locations
      exit 1
    fi
    ;;
  *) echo 'Unknown build route.'; exit 1 ;;
esac
codesign --verify --deep --strict 'build/SpaceTab.app'
echo 'Checking launch, clean quit and restored state on an isolated profile.'
if ! bash Tests/smoke-launch.sh 'build/SpaceTab.app' > "$LOG" 2>&1; then
  echo 'Isolated launch/restore check failed. No update will be published.'
  python3 "$ROOT/scripts/launch_diagnostics.py" "$LOG"
  exit 1
fi
if grep -q '^Smoke: Chromium pipe unavailable before' "$LOG"; then
  echo '::warning::Recovered from Chromium private pipe rejection before launch in the restore test.'
fi
if [[ "$PART" == all ]]; then
  source_checks
fi
mkdir -p "$ROOT/dist"
if [[ "${APP_BUILD_ROUTE:-github}" == mini ]]; then
  cp "$ROOT/prebuilt/Arc-Workshop.zip" "$ROOT/dist/Arc-Workshop.zip"
else
  ditto -c -k --keepParent 'build/SpaceTab.app' "$ROOT/dist/Arc-Workshop.zip"
fi
echo 'Release archive built and code-sign structure verified.'
