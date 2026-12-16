"""Run one ComfyUI workflow headless and collect its images (generic; no project logic).

usage: comfyui_run.py [--workflow workflow.json] [--images-dir images] [--timeout 1500]

* ``--workflow`` is an API-format workflow (ComfyUI "Save (API)"), resolved against
  ``$CGC_INPUTS`` when relative.
* ComfyUI is started from ``$COMFYUI_MAIN`` (default ``/ComfyUI/main.py``) with
  ``$COMFYUI_PYTHON`` (default ``python3``), listening on loopback only, with its output
  directory in ``$CGC_WORK``.
* The workflow is queued through ComfyUI's HTTP API (``POST /prompt``) and polled through
  ``GET /history/<id>`` until it completes, fails or the timeout passes.
* Every image the workflow produced is copied to ``$CGC_OUTPUTS/<images-dir>/<filename>``,
  and ``$CGC_OUTPUTS/comfyui-result.json`` lists them with their sha256.

Declare the files you expect as job outputs (for example ``images/out_00001_.png``); only
declared outputs are downloaded. Models are expected in the image or downloaded by the
workflow's own nodes; budget the download with ``model_cache.download_gb``.
"""

import argparse
import hashlib
import json
import os
import shutil
import socket
import subprocess
import sys
import time
import urllib.request


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def call(port, method, path, body=None):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", data=data, method=method,
                                 headers={"Content-Type": "application/json"})
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(req, timeout=30) as resp:
        return json.loads(resp.read() or b"{}")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--workflow", default="workflow.json")
    parser.add_argument("--images-dir", default="images")
    parser.add_argument("--timeout", type=float, default=1500)
    args = parser.parse_args()
    inputs = os.environ.get("CGC_INPUTS", ".")
    outputs = os.environ.get("CGC_OUTPUTS", "outputs")
    work = os.environ.get("CGC_WORK", ".")
    workflow_path = args.workflow if os.path.isabs(args.workflow) else os.path.join(inputs, args.workflow)
    with open(workflow_path, encoding="utf-8") as fh:
        workflow = json.load(fh)

    port = free_port()
    render_dir = os.path.join(work, "comfyui-output")
    os.makedirs(render_dir, exist_ok=True)
    main_py = os.path.abspath(os.environ.get("COMFYUI_MAIN", "/ComfyUI/main.py"))
    server = subprocess.Popen([os.environ.get("COMFYUI_PYTHON", "python3"), main_py, "--listen", "127.0.0.1",
                               "--port", str(port), "--output-directory", render_dir, "--disable-auto-launch"],
                              cwd=os.path.dirname(main_py))
    deadline = time.monotonic() + args.timeout
    try:
        while True:
            if server.poll() is not None:
                sys.exit(f"ComfyUI exited early with status {server.returncode}")
            try:
                call(port, "GET", "/system_stats")
                break
            except OSError:
                if time.monotonic() > deadline:
                    sys.exit("ComfyUI did not start in time")
                time.sleep(0.5)
        queued = call(port, "POST", "/prompt", {"prompt": workflow})
        if queued.get("node_errors"):
            sys.exit(f"workflow rejected: {json.dumps(queued['node_errors'])[:2000]}")
        prompt_id = queued["prompt_id"]
        print(f"queued prompt {prompt_id}", flush=True)
        while True:
            entry = call(port, "GET", f"/history/{prompt_id}").get(prompt_id)
            status = (entry or {}).get("status") or {}
            if status.get("completed"):
                break
            if status.get("status_str") == "error":
                sys.exit(f"workflow failed: {json.dumps(status)[:2000]}")
            if time.monotonic() > deadline:
                sys.exit("workflow did not finish in time")
            time.sleep(0.5)
        dest = os.path.join(outputs, args.images_dir)
        os.makedirs(dest, exist_ok=True)
        produced = []
        for node in entry.get("outputs", {}).values():
            for image in node.get("images", []):
                if image.get("type") != "output":
                    continue
                name = os.path.basename(image["filename"])
                src = os.path.join(render_dir, image.get("subfolder", ""), name)
                shutil.copyfile(src, os.path.join(dest, name))
                with open(os.path.join(dest, name), "rb") as fh:
                    digest = hashlib.sha256(fh.read()).hexdigest()
                produced.append({"path": f"{args.images_dir}/{name}", "sha256": digest})
        if not produced:
            sys.exit("the workflow produced no output images")
        with open(os.path.join(outputs, "comfyui-result.json"), "w", encoding="utf-8") as fh:
            json.dump({"prompt_id": prompt_id, "images": produced}, fh, indent=2)
        print(json.dumps(produced), flush=True)
    finally:
        server.terminate()
        try:
            server.wait(20)
        except subprocess.TimeoutExpired:
            server.kill()


if __name__ == "__main__":
    main()
