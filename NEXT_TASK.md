# Next task

Implement issue #6 (Container workloads, artifacts and checkpoints), including the storage
requirements REQ-33 to REQ-36 from the issue comment. Freeze the acceptance tests first.

Starting points:
- `providers/factory.py` already imports `cloud_gpu_controller.runtime.DockerRuntime` when
  `provider.simulator.runtime` is `"docker"`. That module does not exist yet.
- The simulator calls `runtime(workspace, spec, image) -> (exit_code, log)`; the workspace
  holds `inputs/` and `outputs/`.
- The scheduler's `collect()`/`_download()` read whole outputs in chunks and verify hashes.
  REQ-22 needs resumable, bounded transfers (`.part` files with offsets) and path-traversal
  rejection. REQ-23 needs collection bounded by the deadline.
- Docker is available locally (start `dockerd` if needed). CI pre-pulls the pinned busybox digest on Linux.

**Stop boundary:** do not start issue #7. It needs explicit owner approval for live spending.
