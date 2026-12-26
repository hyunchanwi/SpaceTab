import subprocess
import unittest
from pathlib import Path
import tempfile
from contextlib import redirect_stderr
from io import StringIO
from release_fetch import fetch, wait_for_retry


class Tests(unittest.TestCase):
    def test_wait(self):
        self.assertEqual(wait_for_retry(22,429,{"retry-after":"10"},1,1),10)
        self.assertEqual(wait_for_retry(22,403,{"x-ratelimit-remaining":"0","x-ratelimit-reset":"59"},1,12),48)
        self.assertIsNone(wait_for_retry(22,403,{},1,1))
        self.assertIsNone(wait_for_retry(22,404,{},1,1))
        self.assertIsNone(wait_for_retry(22,429,{"retry-after":"500"},1,1))
        self.assertIsNone(wait_for_retry(22,500,{},3,1))
        self.assertEqual(wait_for_retry(28,0,{},1,1),2)

    def test_once(self):
        attempts = []
        def runner(cmd, **kwargs):
            attempts.append(cmd)
            self.assertNotIn("--location",cmd)
            self.assertNotIn("TEST_TOKEN",str(cmd))
            Path(cmd[cmd.index("-D")+1]).write_text("HTTP/2 502\nprivate: REDACT\n")
            Path(cmd[cmd.index("-o")+1]).write_bytes(b"good")
            return subprocess.CompletedProcess(cmd, 22 if len(attempts)==1 else 0,
                                               b"502" if len(attempts)==1 else b"200")
        logs=StringIO()
        with tempfile.TemporaryDirectory() as d, redirect_stderr(logs):
            dest=Path(d)/"payload"
            fetch(1,"https://api.github.com/repositories/1432442426",dest,token="TEST_TOKEN",runner=runner,sleep=lambda _:None)
            self.assertEqual(dest.read_bytes(),b"good")
            self.assertEqual(len(attempts),2)
            self.assertEqual(logs.getvalue().strip(),"Fetch stage=1 http=502 code=22 attempt=1 wait=2")
            with self.assertRaises(ValueError):
                fetch(2,"https://example.test",dest,token="TEST_TOKEN",runner=runner)
            self.assertEqual(len(attempts),2)

    def test_no_stale_overwrite(self):
        with tempfile.TemporaryDirectory() as d, redirect_stderr(StringIO()):
            dest=Path(d)/"file"
            dest.write_text("known")
            waits=[]
            with self.assertRaises(RuntimeError):
                fetch(2,"https://example.test/download",dest,
                      runner=lambda *a,**kw:subprocess.CompletedProcess([],22,b"503"),sleep=waits.append)
            self.assertEqual(waits,[2,4])
            self.assertEqual(dest.read_text(),"known")

if __name__ == "__main__":
    unittest.main()
