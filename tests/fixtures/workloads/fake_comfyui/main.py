"""Stand-in for ComfyUI's ``main.py`` used offline: the same HTTP surface the generic
runner uses (``GET /system_stats``, ``POST /prompt``, ``GET /history/<id>``) and the same
output layout (``<output-directory>/<prefix>_00001_.png``). It "renders" by writing a
deterministic PNG-signature file whose bytes depend on the workflow."""

import argparse
import hashlib
import json
import os
import threading
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

parser = argparse.ArgumentParser()
parser.add_argument("--listen", default="127.0.0.1")
parser.add_argument("--port", type=int, default=8188)
parser.add_argument("--output-directory", required=True)
parser.add_argument("--disable-auto-launch", action="store_true")
args, _ = parser.parse_known_args()
history: dict = {}


def render(prompt_id: str, workflow: dict) -> None:
    node = next(n for n in workflow.values() if n.get("class_type") == "SaveImage")
    prefix = node["inputs"].get("filename_prefix", "ComfyUI")
    name = f"{prefix}_00001_.png"
    data = b"\x89PNG\r\n\x1a\n" + hashlib.sha256(json.dumps(workflow, sort_keys=True).encode()).digest() * 64
    os.makedirs(args.output_directory, exist_ok=True)
    with open(os.path.join(args.output_directory, name), "wb") as fh:
        fh.write(data)
    history[prompt_id] = {"status": {"completed": True, "status_str": "success"},
                          "outputs": {"9": {"images": [{"filename": name, "subfolder": "", "type": "output"}]}}}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        return

    def _send(self, code, payload):
        body = json.dumps(payload).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path == "/system_stats":
            self._send(200, {"system": {"os": "fake"}, "devices": []})
        elif self.path.startswith("/history/"):
            pid = self.path.rsplit("/", 1)[1]
            self._send(200, {pid: history[pid]} if pid in history else {})
        else:
            self._send(404, {})

    def do_POST(self):
        if self.path != "/prompt":
            self._send(404, {})
            return
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        pid = str(uuid.uuid4())
        threading.Timer(0.3, render, args=(pid, body["prompt"])).start()
        self._send(200, {"prompt_id": pid, "number": 0, "node_errors": {}})


ThreadingHTTPServer((args.listen, args.port), Handler).serve_forever()
