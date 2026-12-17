"""Emit only known categories, phase and numeric status. Keep browser logs on the runner."""
import pathlib, re, sys
log = pathlib.Path(sys.argv[1]).read_text(errors='replace').lower()
for phase, code in re.findall(r"smoke: fail: launch ([123]) .*?starting status=([0-9]{1,3})", log):
    print("Launch phase and exit code:", int(phase), int(code))
for phase, code in re.findall(r"smoke: fail: launch ([123]) .*?exited with status ([0-9]{1,3})", log):
    print("Quit phase and exit code:", int(phase), int(code))
for phase in re.findall(r"smoke: fail: launch ([123]) ", log):
    print("Failed launch:", int(phase))
for code in re.findall(r"storage reference status (-?\d{1,6})\b", log):
    print("Keychain reference OSStatus:", int(code))
for marker in ('the app exited while starting', 'not ready after 60 s',
               'the app died before quitting', 'the window moved or resized', 'did not take the quit event',
               'the last resize was lost', 'fixture shutdown timed out',
               'library not loaded', 'symbol not found', 'dyld[', 'crash reports',
               'still running', 'keychain item failed', 'no browser window',
               'operation not permitted', 'error:', 'fatal error', 'precondition failed',
               'assertion failed', 'unexpectedly found nil', 'could not cast', 'abort trap',
               'segmentation fault', 'singleton', 'uncaught exception', 'is running',
               'application launch failed', 'trace/bpt trap', 'duplicate keys',
               'keychain', 'check failed:', 'profile appears to be in use'):
    if marker in log:
        print('Launch diagnostic:', marker)
