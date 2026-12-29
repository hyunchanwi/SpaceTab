import unittest
from pathlib import Path
from recover_schedule import REHEARSAL
from resume_mac import FORWARD_STEP

class Routes(unittest.TestCase):
    def test_exclusive_capacity_handlers_and_run_marker(self):
        text=(Path(__file__).resolve().parents[1]/'.github/workflows/maintenance.yml').read_text()
        self.assertIn(f"inputs.check_only && '{REHEARSAL}' || 'Browser maintenance'", text)
        self.assertEqual(text.count("- name: " + FORWARD_STEP), 1)
        retry=text.split('\n  capacity-retry:\n')[1].split('\n  attention:\n')[0]
        self.assertIn("needs.select-builder.outputs.route == 'github'",retry)
        self.assertIn("scripts/capacity_retry.py --latest-release",retry)

    def test_rehearsal_cannot_publish_or_spawn_a_release(self):
        text=(Path(__file__).resolve().parents[1]/'.github/workflows/maintenance.yml').read_text()
        for stage in ('sign','publish','capacity-retry','attention'):
            job=text.split('\n  '+stage+':\n')[1].split('    runs-on:')[0]
            self.assertIn('!inputs.check_only',job)

    def test_all_mac_jobs_rotate_on_rerun(self):
        text=(Path(__file__).resolve().parents[1]/'.github/workflows/maintenance.yml').read_text()
        for stage in ('build','sign','verify-signed','publish'):
            job=text.split('\n  '+stage+':\n')[1].split('    steps:')[0]
            self.assertIn("github.run_attempt == '2' && needs.plan.outputs.secondMac",job)
            self.assertIn("github.run_attempt == '3' && needs.plan.outputs.thirdMac",job)

    def test_release_gates_preserved(self):
        text=(Path(__file__).resolve().parents[1]/'.github/workflows/maintenance.yml').read_text()
        for gate in ('needs: [plan, select-builder]', 'needs: [plan, build]', 'needs: [plan, sign]', 'needs: [plan, verify-signed]'):
            self.assertIn(gate,text)
        self.assertEqual(text.count('secrets.MINI_APP_KEY'),1)
        self.assertNotIn('runs-on: self-hosted',text)
        script=Path(__file__).with_name('build.sh').read_text()
        self.assertIn('bash scripts/fetch-sparkle.sh', script.split('  mini)')[1].split('  github)')[0])
        for gate in ('codesign --verify','Tests/smoke-launch.sh','scripts/test.sh','Tests/workshop-storage-name-tests.py','Tests/update-signature-security.py'):
            self.assertGreater(script.index(gate),script.index('\nesac\n'))

if __name__=='__main__':
    unittest.main()
