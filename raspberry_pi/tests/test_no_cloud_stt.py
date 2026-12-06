"""Privacy rule: speech to text happens on the Pi only. Fails if any tracked source file
contains the cloud speech-to-text endpoint, so it cannot come back silently."""
import os
import subprocess
import unittest

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
ENDPOINT = "audio/transcriptions"


class NoCloudSttTests(unittest.TestCase):
    def test_no_cloud_stt_endpoint_in_source(self):
        files = subprocess.run(["git", "-C", ROOT, "ls-files", "*.py", "*.ts", "*.tsx"],
                               capture_output=True, text=True, check=True).stdout.split()
        here = os.path.abspath(__file__)
        bad = []
        for f in files:
            path = os.path.join(ROOT, f)
            if f.startswith("node_modules/") or "/tests/" in "/" + f or path == here or not os.path.isfile(path):
                continue
            with open(path, encoding="utf-8", errors="ignore") as fh:
                if ENDPOINT in fh.read():
                    bad.append(f)
        self.assertEqual(bad, [], "cloud speech-to-text is banned; speech is transcribed on the Pi only")


if __name__ == "__main__":
    unittest.main()
