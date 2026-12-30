#!/bin/bash
# Runs on a fresh runner with no app/update signing credentials or publishing permission.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
SOURCE="$1"
STAGE="$(mktemp -d "${RUNNER_TEMP:-/tmp}/workshop-final-check.XXXXXX")"
LOG="$STAGE/check.log"
trap 'rm -rf "$STAGE"' EXIT
cd "$ROOT"
python3 - "$STAGE/app-root" <<'PY'
import hashlib, json, os, pathlib, sys, zipfile
sys.path.insert(0, 'scripts')
import publish
allow_legacy = os.environ.get('WORKSHOP_ALLOW_LEGACY_APP_NAME') == '1'
archive = pathlib.Path('dist/Arc-Workshop.zip')
publish.validate(archive, json.load(open('plan.json')), allow_legacy_app_name=allow_legacy)
with zipfile.ZipFile(archive) as bundle:
    pathlib.Path(sys.argv[1]).write_text(publish.application_root(bundle, allow_legacy))
policy = json.load(open('signing.json'))
certificate = pathlib.Path('signing/app-signing.cer').read_bytes()
assert hashlib.sha256(certificate).hexdigest() == policy['certificateSHA256']
status = json.load(open('dist/signing-status.json'))
assert status == {'mode': policy['mode'], 'certificateSHA256': policy['certificateSHA256'], 'notarized': policy['mode'] == 'developer-id'}
PY
ditto -x -k dist/Arc-Workshop.zip "$STAGE"
APP="$STAGE/$(cat "$STAGE/app-root")"
codesign --verify --deep --strict "$APP"
CERT_SHA1=$(openssl x509 -inform DER -in signing/app-signing.cer -noout -fingerprint -sha1 | cut -d= -f2 | tr -d ':')
codesign --verify -R "=certificate leaf = H\"$CERT_SHA1\"" "$APP"
if [ "${WORKSHOP_ALLOW_LEGACY_APP_NAME:-0}" != 1 ]; then
  # The app's architecture must not change when the signer runs on Intel.
  test "$(lipo -archs "$APP/Contents/MacOS/Cra")" = arm64
  echo 'Verified arm64-only SpaceTab executable on Apple silicon.'
  if ! xcrun swift "$SOURCE/Tests/VerifySpaceTabNames.swift" "$APP" > "$LOG" 2>&1; then
    echo 'Signed app display name check failed.'
    exit 1
  fi
  echo 'Signed app, localized notification helpers and Dock display names verified.'
fi
if [ "${WORKSHOP_VERIFY_ARC_WORKFLOWS:-0}" = 1 ]; then
  [ "${GITHUB_ACTIONS:-}" = true ]
  scenario_status=0
  for scenario in easel boosts peek-per-tab little-window-route arc-parity-actions link-option-click-split; do
    if (cd "$SOURCE" && GITHUB_STEP_SUMMARY= CRA_APP="$APP" CRA_BUDGETS=report bash scripts/scenario.sh "$scenario") > "$LOG" 2>&1 \
      && grep -Fxq "$scenario: passed" "$LOG"; then
      echo "Arc workflow: $scenario passed"
    else
      echo "Arc workflow: $scenario failed"
      # The scenario's logs can include private source text. Report a stable identifier only.
      python3 - "$LOG" <<'PY'
import hashlib, pathlib, sys
for line in pathlib.Path(sys.argv[1]).read_text(errors='replace').splitlines():
    if line.startswith('  ✗ '):
        print('Arc workflow failure fingerprint:', hashlib.sha256(line.encode()).hexdigest()[:12])
        break
PY
      scenario_status=1
    fi
  done
  exit "$scenario_status"
fi
if [[ "${WORKSHOP_ALLOW_LEGACY_APP_NAME:-0}" != 1 || "${SPACETAB_KEYCHAIN_TEST:-}" != "" ]]; then
  # A personal signature can require interactive authorization after code changes.
  # Maintain a separate, strict cross-version test for unattended eligibility.
  check="${SPACETAB_KEYCHAIN_TEST:-release}"
  if [[ "$check" == release ]]; then
    check=upgrade
    if [[ "$(python3 -c 'import json; print(json.load(open("signing.json"))["mode"])')" == persistent-personal ]]; then
      check=restart
    fi
  fi
  case "$check" in
    restart) args=("$APP" --same-build) ;;
    upgrade) args=("$APP") ;;
    *) exit 2 ;;
  esac
  # The baseline stays pinned inside the fixture. Only the candidate may use
  # the reviewed current certificate, already verified against signing.json.
  if [[ "$check" == upgrade ]]; then
    args+=(--candidate-cert "$CERT_SHA1")
  fi
  echo "Signed Keychain test: $check"
  keychain_started=$(date '+%Y-%m-%d %H:%M:%S')
  if ! (cd "$SOURCE" && python3 Tests/keychain-upgrade.py "${args[@]}") > "$LOG" 2>&1; then
    echo "Signed app failed Keychain $check verification."
    python3 - "$LOG" <<'PY'
import pathlib, re, sys
log = pathlib.Path(sys.argv[1]).read_text(errors="replace")
for code in re.findall(r"^Keychain fixture exit status=(-?[0-9]{1,3})$", log, re.M):
    print("Keychain fixture exit status:", int(code))
for line in log.splitlines():
    if re.fullmatch(r"Keychain fixture (?:seed|restart|relaunch|upgrade) fixture shutdown timed out "
                    r"processes=\d{1,4} lock=[01] roles=(?:crashpad|alerts|notification|sparkle|updater|"
                    r"renderer|gpu|plugin|helper|xpc|cra|other|none)(?:,(?:crashpad|alerts|notification|"
                    r"sparkle|updater|renderer|gpu|plugin|helper|xpc|cra|other)){0,11}", line):
        print(line)
    if re.fullmatch(r"Keychain fixture startup exit (?:seed|restart|relaunch|upgrade) (?:status=-?\d{1,3}|timeout) "
                    r"elapsed_ms=\d{1,7} wait=[a-zA-Z0-9_,.-]{1,480} markers=[a-z,-]{1,300} "
                    r"cef=(?:unreported|-?\d{1,4}) engine=[a-z0-9_,.]{1,490}", line):
        print(line)
for marker in ("unattended seed", "unattended upgrade", "unattended restart", "unattended relaunch",
               "Automatic installation must be disabled", "at startup (", "at cookie probe (", "at key check (",
               "(timeout)", "(exit)", "fixture shutdown timed out",
               "Browser crash reports found", "Saved cookie did not survive", "Baseline did not prepare", "Unexpected baseline",
               "Requires a disposable hosted runner", "CalledProcessError", "TimeoutExpired",
               "FileNotFoundError", "did not exit cleanly", "curl:"):
    if marker in log:
        print("Upgrade diagnostic:", marker)
PY
    if [[ "${RUNNER_ENVIRONMENT:-}" == github-hosted ]]; then
      python3 scripts/keychain_events.py "$APP" "$keychain_started" || true
    fi
    exit 1
  fi
  if grep -q '^Keychain fixture: Chromium pipe unavailable before' "$LOG"; then
    echo '::warning::Chromium rejected its private pipe before startup. The signed Keychain probe recovered on one fresh launch.'
  fi
  if grep -Eq '^Fixture quiet with [0-9]+ independent crash reporters and no owner$' "$LOG"; then
    echo 'Signed Keychain check observed independent crash reporters with no running browser or profile owner.'
  fi
  echo "Signed $check passed. A local cookie and Safe Browsing test key survived two launches."
  if [[ "$check" == restart ]]; then
    echo '::notice::Manual installation by default. This does not certify unattended upgrades.'
  fi
fi
if ! (cd "$SOURCE" && bash Tests/smoke-launch.sh "$APP") > "$LOG" 2>&1; then
  echo 'Final signed app launch/restore check failed; no update will be published.'
  python3 scripts/launch_diagnostics.py "$LOG"
  exit 1
fi
if grep -q '^Smoke: Chromium pipe unavailable before' "$LOG"; then
  echo '::warning::Recovered from Chromium private pipe rejection before launch in the signed restore test.'
fi
echo 'Final signed app launched, quit and restored state on an isolated profile.'
status=0
if ! (cd "$SOURCE" && python3 Tests/security-runtime.py "$APP") > "$LOG" 2>&1; then
  echo 'Final browser runtime security checks failed; no update will be published.'
  # Only this fixed-format summary is public; browser logs and private source stay on the runner.
  status=1
fi
sed -n '/^Runtime security:/p' "$LOG"
if ! (cd "$SOURCE" && python3 Tests/presentation-runtime.py "$APP") > "$LOG" 2>&1; then
  echo 'Final native presentation checks failed; no update will be published.'
  status=1
fi
sed -n '/^Presentation runtime:/p' "$LOG"
if ! (cd "$SOURCE" && python3 Tests/media-workspace-runtime.py "$APP") > "$LOG" 2>&1; then
  echo 'Final combined media/workspace checks failed; no update will be published.'
  status=1
fi
sed -n '/^Media\/workspace runtime:/p' "$LOG"
if ! (cd "$SOURCE" && python3 Tests/app-icons-runtime.py "$APP") > "$LOG" 2>&1; then
  echo 'Final app icon checks failed; no update will be published.'
  status=1
fi
sed -n '/^App icon runtime:/p' "$LOG"
if [ "$(/usr/libexec/PlistBuddy -c 'Print :SpaceTabBackgroundInspectionVersion' "$APP/Contents/Info.plist" 2>/dev/null || true)" = 1 ]; then
  if ! (cd "$SOURCE" && python3 Tests/background-inspection-runtime.py "$APP") > "$LOG" 2>&1; then
    echo 'Final background inspection checks failed; no update will be published.'
    status=1
  fi
  sed -n '/^Background inspection:/p' "$LOG"
fi
exit "$status"
