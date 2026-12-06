"""Privacy rule: speech to text happens on the Pi only. Fails if any tracked source file
mentions a cloud speech-to-text endpoint or SDK, so it cannot come back silently."""
import os
import re
import subprocess
import unittest

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
PATTERN = re.compile(r"audio/(transcriptions|translations)|SpeechRecognition|deepgram|assemblyai|speech\.googleapis",
                     re.IGNORECASE)
EXTS = (".py", ".ts", ".tsx", ".js", ".html", ".sh")


class NoCloudSttTests(unittest.TestCase):
    def test_no_cloud_stt_in_source(self):
        try:
            out = subprocess.run(["git", "-C", ROOT, "ls-files"], capture_output=True, text=True, check=True).stdout
        except (OSError, subprocess.CalledProcessError):
            self.skipTest("git is not available, cannot list tracked files")
        here = os.path.abspath(__file__)
        bad = []
        for f in out.splitlines():
            path = os.path.join(ROOT, f)
            if not f.endswith(EXTS) or path == here or not os.path.isfile(path):
                continue
            parts = f.split("/")
            if "node_modules" in parts or ("tests" in parts[:-1] and parts[-1].startswith("test")):
                continue
            with open(path, encoding="utf-8", errors="ignore") as fh:
                if PATTERN.search(fh.read()):
                    bad.append(f)
        self.assertEqual(bad, [], "cloud speech-to-text is banned; speech is transcribed on the Pi only")


if __name__ == "__main__":
    unittest.main()
