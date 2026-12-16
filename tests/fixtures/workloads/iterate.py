"""Deterministic iterative workload used by the offline RunPod tests.

usage: iterate.py STEPS SECONDS_PER_STEP

Reads ``$CGC_INPUTS/data/seed.txt``. The state starts as sha256(seed) and each step sets
state = sha256(state + step as 4 big-endian bytes). After every step it writes
``$CGC_OUTPUTS/ckpt/step-NNNN.json`` atomically. If ``$CGC_INPUTS/resume/ckpt.json``
exists, it resumes from that checkpoint. At the end it writes
``$CGC_OUTPUTS/result/result.json`` with the step count and final state, and copies the
seed to ``$CGC_OUTPUTS/result/seed-echo.txt`` for an exact byte round trip.
"""

import hashlib
import json
import os
import sys
import time

steps, pause = int(sys.argv[1]), float(sys.argv[2])
inputs, outputs = os.environ["CGC_INPUTS"], os.environ["CGC_OUTPUTS"]
with open(os.path.join(inputs, "data", "seed.txt"), "rb") as fh:
    seed = fh.read()
state, start = hashlib.sha256(seed).hexdigest(), 0
resume = os.path.join(inputs, "resume", "ckpt.json")
if os.path.exists(resume):
    with open(resume, encoding="utf-8") as fh:
        ckpt = json.load(fh)
    state, start = ckpt["state"], ckpt["step"] + 1
    print(f"resuming after step {ckpt['step']}")
os.makedirs(os.path.join(outputs, "ckpt"), exist_ok=True)
os.makedirs(os.path.join(outputs, "result"), exist_ok=True)
for step in range(start, steps):
    state = hashlib.sha256(bytes.fromhex(state) + step.to_bytes(4, "big")).hexdigest()
    tmp = os.path.join(outputs, f".step-{step}.tmp")
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump({"step": step, "state": state}, fh)
    os.replace(tmp, os.path.join(outputs, "ckpt", f"step-{step:04d}.json"))
    print(f"step {step}", flush=True)
    time.sleep(pause)
with open(os.path.join(outputs, "result", "seed-echo.txt"), "wb") as fh:
    fh.write(seed)
with open(os.path.join(outputs, "result", "result.json"), "w", encoding="utf-8") as fh:
    json.dump({"steps": steps, "state": state}, fh)
print("done", flush=True)
