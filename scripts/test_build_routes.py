import os
import re
import subprocess
import tempfile
import unittest
from pathlib import Path
from recover_schedule import REHEARSAL
from resume_mac import FORWARD_STEP
from capacity_retry import MACS, SIGN_MACS

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = (ROOT / '.github/workflows/maintenance.yml').read_text()


def job_text(name):
    return re.split(r'^  [a-z][a-z-]*:$', WORKFLOW.split('\n  '+name+':\n')[1],
                    maxsplit=1, flags=re.M)[0]


class Routes(unittest.TestCase):
    def test_exclusive_capacity_handlers_and_run_marker(self):
        text=(Path(__file__).resolve().parents[1]/'.github/workflows/maintenance.yml').read_text()
        self.assertIn(f"(inputs.check_only || inputs.signed_rehearsal) && '{REHEARSAL}' || 'Browser maintenance'", text)
        self.assertIn("(inputs.check_only || inputs.signed_rehearsal) && 'workshop-app-rehearsal'",text)
        self.assertEqual(text.count("- name: " + FORWARD_STEP), 1)
        retry=text.split('\n  capacity-retry:\n')[1].split('\n  attention:\n')[0]
        self.assertIn("needs.select-builder.outputs.route == 'github'",retry)
        self.assertIn("needs.source-tests.result == 'success'",retry)
        self.assertIn("scripts/capacity_retry.py --latest-release",retry)

    def test_rehearsal_cannot_publish_or_spawn_a_release(self):
        text=(Path(__file__).resolve().parents[1]/'.github/workflows/maintenance.yml').read_text()
        for stage in ('sign','publish','capacity-retry','attention'):
            job=text.split('\n  '+stage+':\n')[1].split('    runs-on:')[0]
            self.assertIn('!inputs.check_only',job)
            if stage != 'sign':
                self.assertIn('!inputs.signed_rehearsal',job)
        self.assertIn('inputs.force || inputs.check_only || inputs.signed_rehearsal',job_text('plan'))
        for step in ('gh release create', 'gh release edit', 'scripts/source.sh promote', 'scripts/notify_release.py', 'secrets.SPARKLE_PRIVATE_KEY'):
            self.assertEqual(WORKFLOW.count(step), 1)
            self.assertIn(step,job_text('publish'))

    def test_all_mac_jobs_rotate_on_rerun(self):
        text=(Path(__file__).resolve().parents[1]/'.github/workflows/maintenance.yml').read_text()
        for stage in ('source-tests','build','verify-signed','publish'):
            job=text.split('\n  '+stage+':\n')[1].split('    steps:')[0]
            self.assertIn("github.run_attempt == '2' && needs.plan.outputs.secondMac",job)
            self.assertIn("github.run_attempt == '3' && needs.plan.outputs.thirdMac",job)
            self.assertNotIn('intel',job)
        self.assertEqual(SIGN_MACS, ('macos-26-intel','macos-26','macos-15'))
        self.assertNotIn(SIGN_MACS[0], MACS)
        self.assertIn("runs-on: ${{ github.run_attempt == '1' && '%s' || github.run_attempt == '2' && '%s' || '%s' }}" % SIGN_MACS,
                      job_text('sign'))

    def test_signing_host_never_runs_app_and_verification_stays_native(self):
        self.assertEqual(WORKFLOW.count('macos-26-intel'),1)
        sign=job_text('sign')
        self.assertLess(sign.index('test "$RUNNER_ENVIRONMENT" = github-hosted'), sign.index('secrets.APP_SIGNING_P12'))
        self.assertIn('python3 scripts/codesign_app.py dist/Arc-Workshop.zip plan.json',sign)
        for action in ('secrets.SOURCE_DEPLOY_KEY','secrets.SPARKLE_PRIVATE_KEY','scripts/verify-signed.sh',
                       'scripts/build.sh', 'contents: write', 'continue-on-error'):
            self.assertNotIn(action,sign)
        verify=job_text('verify-signed')
        self.assertIn('test "$RUNNER_ENVIRONMENT" = github-hosted',verify)
        self.assertIn('test "$(uname -m)" = arm64',verify)
        for forbidden in ('APP_SIGNING','SPARKLE_PRIVATE_KEY','contents: write','continue-on-error'):
            self.assertNotIn(forbidden,verify)
        script=(ROOT/'scripts/verify-signed.sh').read_text()
        self.assertLess(script.index('lipo -archs'), script.index('Tests/smoke-launch.sh'))
        self.assertIn('codesign --verify --deep --strict',script)

    def test_release_gates_preserved(self):
        text=(Path(__file__).resolve().parents[1]/'.github/workflows/maintenance.yml').read_text()
        for stage,needs in {'source-tests':'plan','select-builder':'plan',
                            'build':'[plan, select-builder]', 'sign':'[plan, build, source-tests]',
                            'verify-signed':'[plan, sign]', 'publish':'[plan, verify-signed]'}.items():
            self.assertIn('    needs: '+needs+'\n', job_text(stage))
        self.assertIn("if: success() && !inputs.check_only && needs.build.result == 'success' && needs.source-tests.result == 'success'", job_text('sign'))
        for stage,mode in [('source-tests','source-tests'), ('build','app')]:
            job=job_text(stage)
            self.assertIn("needs.plan.outputs.changed == 'true'",job)
            self.assertIn("CANDIDATE: ${{ needs.plan.outputs.candidate }}",job)
            self.assertIn('run: bash scripts/select-xcode.sh',job)
            self.assertIn('bash scripts/build.sh "$RUNNER_TEMP/source" '+mode+'\n',job)
            self.assertNotIn("continue-on-error",job)
            self.assertNotIn("contents: write",job)
            self.assertEqual(re.findall(r'secrets\.(\w+)',job),['SOURCE_DEPLOY_KEY'])
        self.assertIn('WORKSHOP_SIGNING_INTEGRATION',job_text('build'))
        self.assertIn('python3 scripts/test_signing.py',job_text('build'))
        self.assertIn('bash scripts/verify-signed.sh',job_text('verify-signed'))
        self.assertEqual(text.count('secrets.MINI_APP_KEY'),1)
        self.assertNotIn('runs-on: self-hosted',text)
        script=Path(__file__).with_name('build.sh').read_text()
        self.assertIn('publish.validate(',script.split('  mini)')[1].split('  github)')[0])
        for gate in ('codesign --verify','Tests/smoke-launch.sh'):
            self.assertGreater(script.index(gate),script.rindex('\nesac\n'))
        self.assertIn('bash scripts/fetch-sparkle.sh',script.split('source_checks() {')[1].split('\n}')[0])

    def test_source_checks_require_no_app_and_stop_at_each_failure(self):
        with tempfile.TemporaryDirectory() as name:
            root=Path(name)
            calls=root/'calls'
            targets=['scripts/fetch-sparkle.sh','scripts/test.sh','Tests/workshop-storage-name-tests.py',
                     'Tests/update-signature-security.py']
            for path in targets:
                f=root/path
                f.parent.mkdir(exist_ok=True)
                if path.endswith('.sh'):
                    expected = '-whole-module-optimization -Onone' if path == 'scripts/test.sh' else ''
                    f.write_text('echo "$0" >> calls\necho PRIVATE-TEST-OUTPUT\n'
                                 f'[ "${{CRA_TEST_SWIFTC_FLAGS-}}" = "{expected}" ] || exit 2\n'
                                 'echo "==> PRIVATE-TEST-OUTPUT"\n[ "$FAIL" != "$0" ]\n')
                else:
                    f.write_text("import os,sys\nassert not os.environ.get('CRA_TEST_SWIFTC_FLAGS')\n"
                                 "with open('calls','a') as f: print(sys.argv[0],file=f)\n"
                                 "print('PRIVATE-TEST-OUTPUT')\nsys.exit(os.environ['FAIL']==sys.argv[0])\n")
            for fail in targets+['']:
                with self.subTest(fail=fail):
                    calls.write_text('')
                    r=subprocess.run(['bash',str(ROOT/'scripts/build.sh'),name,'source-tests'],
                                     env=dict(os.environ, RUNNER_TEMP=name, FAIL=fail, CRA_TEST_SWIFTC_FLAGS=''),
                                     capture_output=True, text=True)
                    self.assertEqual(r.returncode == 0, not fail, r.stdout+r.stderr)
                    self.assertEqual(calls.read_text().splitlines(),targets[:targets.index(fail)+1] if fail else targets)
                    self.assertNotIn('PRIVATE-TEST-OUTPUT', r.stdout+r.stderr)
                    if not fail:
                        self.assertIn('groups=1', r.stdout)
                    self.assertFalse((root/'workshop-build.log').exists())
                    self.assertFalse((root/'build').exists())

if __name__=='__main__':
    unittest.main()
