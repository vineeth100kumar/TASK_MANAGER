#!/usr/bin/env python3
"""A stand-in for llama.cpp's llama-server, for tests: same flags, /health and /completion.
FAKE_LLAMA_LOG: a file each request is appended to (JSON lines). The file FAKE_LLAMA_LOG + ".ctl"
(JSON, read per request) sets answer, prob and sleep."""
import json
import os
import sys
import time
from http.server import BaseHTTPRequestHandler, HTTPServer

args = sys.argv[1:]
opt = lambda k: args[args.index(k) + 1]  # noqa: E731
port, key = int(opt("--port")), os.environ.get("LLAMA_API_KEY", "")   # like llama-server: the key comes from the environment


class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def reply(self, code, obj):
        data = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        self.reply(200, {"status": "ok"})

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        with open(os.environ["FAKE_LLAMA_LOG"], "a") as f:
            f.write(json.dumps({"auth": self.headers.get("Authorization"), "argv": args, "env_key": key, "body": body}) + "\n")
        if self.headers.get("Authorization") != f"Bearer {key}":
            return self.reply(401, {})
        ctl = {}
        if os.path.exists(os.environ["FAKE_LLAMA_LOG"] + ".ctl"):
            ctl = json.load(open(os.environ["FAKE_LLAMA_LOG"] + ".ctl"))
        time.sleep(float(ctl.get("sleep", 0)))
        self.reply(200, {"content": ctl.get("answer", "yes"),
                         "completion_probabilities": [{"token": t, "logprob": __import__("math").log(float(p))}
                                                      for t, p in ctl.get("tokens", [["x", ctl.get("prob", 0.95)]])],
                         "timings": {"predicted_per_second": 12.5}})


HTTPServer(("127.0.0.1", port), H).serve_forever()
