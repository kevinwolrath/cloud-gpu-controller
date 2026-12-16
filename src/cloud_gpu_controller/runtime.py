"""Local container runtime for workloads (used by the simulator's ``runtime: docker``).

Isolation is by construction (see :meth:`DockerRuntime.build_args`):

* the image must be pinned by digest and is never pulled (``--pull never``): an image
  that is not already present fails the job instead of reaching a registry;
* no network at all (``--network none``), so the workload cannot reach the controller's
  API, admin endpoints, the provider API or anything else;
* read-only root filesystem, all capabilities dropped, ``no-new-privileges``, an
  unprivileged user (``65534:65534``), memory/CPU/PID limits and a wall-clock timeout;
* exactly two mounts: the job's inputs (read-only) and its outputs directory. No Docker
  socket, controller configuration, database or credential file is ever mounted;
* the environment is exactly the job spec's ``env`` (``-e KEY=VALUE`` with explicit
  values, so nothing is inherited from the controller's own environment).
"""

from __future__ import annotations

import hashlib
import os
import re
import shutil
import subprocess
from pathlib import Path

from cloud_gpu_controller.paths import safe_join
from cloud_gpu_controller.providers.base import WorkloadSpec

PINNED_IMAGE = re.compile(r"^[a-z0-9][a-z0-9._/:-]*@sha256:[0-9a-f]{64}$")
NOBODY = "65534:65534"
LOG_LIMIT = 64 * 1024


def require_pinned(image: str) -> str:
    if not PINNED_IMAGE.match(image):
        raise ValueError(f"image must be pinned by sha256 digest (name@sha256:<64 hex>), got {image!r}")
    return image


def docker_available(image: str | None = None, docker: str = "docker") -> bool:
    """True if the Docker CLI reaches a daemon that can run Linux images (and has ``image``)."""
    if shutil.which(docker) is None:
        return False
    try:
        info = subprocess.run([docker, "info", "--format", "{{.OSType}}"], capture_output=True, text=True,
                              timeout=30)
        if info.returncode != 0 or info.stdout.strip() != "linux":
            return False
        if image is not None:
            found = subprocess.run([docker, "image", "inspect", image], capture_output=True, text=True, timeout=30)
            return found.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False
    return True


class DockerRuntime:
    def __init__(self, *, docker: str = "docker", memory: str = "1g", cpus: str = "1", pids_limit: int = 256,
                 timeout_seconds: int = 3600, tmpfs_size: str = "64m") -> None:
        self.docker = docker
        self.memory = memory
        self.cpus = cpus
        self.pids_limit = pids_limit
        self.timeout_seconds = timeout_seconds
        self.tmpfs_size = tmpfs_size

    def __repr__(self) -> str:
        return f"DockerRuntime(memory={self.memory!r}, cpus={self.cpus!r}, timeout={self.timeout_seconds}s)"

    @staticmethod
    def container_name(workspace: Path) -> str:
        return "cgc-run-" + hashlib.sha256(str(workspace.resolve()).encode()).hexdigest()[:16]

    def build_args(self, workspace: Path, spec: WorkloadSpec, image: str) -> list[str]:
        require_pinned(image)
        inputs = (workspace / "inputs").resolve()
        outputs = (workspace / "outputs").resolve()
        args = [
            self.docker, "run", "--rm", "--name", self.container_name(workspace),
            "--pull", "never",
            "--network", "none",
            "--read-only",
            "--cap-drop", "ALL",
            "--security-opt", "no-new-privileges",
            "--user", NOBODY,
            "--memory", self.memory, "--cpus", self.cpus, "--pids-limit", str(self.pids_limit),
            "--tmpfs", f"/tmp:rw,noexec,nosuid,size={self.tmpfs_size}",  # noqa: S108 - /tmp inside the container
            "--workdir", "/job",
            "-v", f"{inputs}:/job/inputs:ro",
            "-v", f"{outputs}:/job/outputs:rw",
        ]
        for key, value in spec.env:
            args += ["-e", f"{key}={value}"]
        return [*args, image, *spec.command]

    def _prepare(self, workspace: Path, spec: WorkloadSpec) -> None:
        inputs = workspace / "inputs"
        outputs = workspace / "outputs"
        inputs.mkdir(parents=True, exist_ok=True)
        outputs.mkdir(parents=True, exist_ok=True)
        dirs = {outputs}
        wanted = list(spec.outputs) + ([f"{spec.checkpoint_dir}/x"] if spec.checkpoint_dir else [])
        for rel in wanted:
            target = safe_join(outputs, rel).parent
            target.mkdir(parents=True, exist_ok=True)
            while target != outputs and target not in dirs:
                dirs.add(target)
                target = target.parent
        if os.name == "posix":
            # The container runs as 65534, so it needs read access to inputs and write access to
            # the output directories. The job workspace itself is 0700, so no other host user can
            # reach these (a bind mount does not need access to its parent directories).
            os.chmod(workspace, 0o700)
            for root, _subdirs, files in os.walk(inputs):
                os.chmod(root, 0o755)  # noqa: S103 - see above
                for name in files:
                    os.chmod(os.path.join(root, name), 0o644)
            for d in dirs:
                os.chmod(d, 0o777)  # noqa: S103 - see above

    def __call__(self, workspace: Path, spec: WorkloadSpec, image: str) -> tuple[int, str]:
        args = self.build_args(workspace, spec, image)
        self._prepare(workspace, spec)
        name = self.container_name(workspace)
        env = {k: v for k, v in os.environ.items() if k in ("PATH", "SYSTEMROOT", "HOME", "DOCKER_HOST",
                                                             "DOCKER_CONFIG", "TMP", "TEMP")}
        try:
            done = subprocess.run(args, capture_output=True, timeout=self.timeout_seconds, env=env)
        except subprocess.TimeoutExpired:
            subprocess.run([self.docker, "rm", "-f", name], capture_output=True, timeout=60, env=env)
            return 124, f"workload exceeded {self.timeout_seconds}s and was killed\n"
        except OSError as exc:
            return 127, f"container runtime unavailable: {exc}\n"
        log = (done.stdout + done.stderr).decode("utf-8", errors="replace")
        if len(log) > LOG_LIMIT:
            log = log[:LOG_LIMIT // 2] + "\n...[truncated]...\n" + log[-LOG_LIMIT // 2:]
        return done.returncode, log
