"""Frozen acceptance tests for issue #2 (REQ-05..REQ-09, plus REQ-33/34/35 storage rules
that apply to budgeting). Do not weaken."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import textwrap
import threading
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
NOW = 1_800_000_000
GPU = "NVIDIA RTX A4000"
FAKE_KEY = "rpa_" + "TESTONLY9Q8W7E6R5T4Y3U2I1O0P9A8S7D6F5G"


def example_spec(**changes: object) -> dict:
    data = json.loads((ROOT / "examples" / "job.example.json").read_text(encoding="utf-8"))
    for dotted, value in changes.items():
        target = data
        keys = dotted.split("__")
        for key in keys[:-1]:
            target = target[key]
        target[keys[-1]] = value
    return data


def example_policy(**changes: object) -> dict:
    data = json.loads((ROOT / "examples" / "policy.example.json").read_text(encoding="utf-8"))
    for dotted, value in changes.items():
        target = data
        keys = dotted.split("__")
        for key in keys[:-1]:
            target = target[key]
        target[keys[-1]] = value
    return data


def price_book(rate_micros: int = 400_000, quoted_at: int = NOW - 60, storage_quoted_at: int = NOW - 3600,
               gpu_type: str = GPU, gpu_count: int = 1):
    from cloud_gpu_controller.pricing import PriceBook
    from cloud_gpu_controller.providers.base import GpuOffer, StorageRates

    return PriceBook(
        offers=[GpuOffer(gpu_type=gpu_type, gpu_count=gpu_count, hourly_rate_micros=rate_micros,
                         quoted_at=quoted_at, source="test")],
        storage=StorageRates(container_disk_micros_per_gb_hour=137, volume_micros_per_gb_hour=96,
                             quoted_at=storage_quoted_at, source="test"),
    )


def make_budget(tmp_path: Path, policy: dict | None = None, prices=None, now: list[int] | None = None):
    from cloud_gpu_controller.budget import BudgetService
    from cloud_gpu_controller.db import open_database
    from cloud_gpu_controller.policy import Policy

    db = open_database(tmp_path / "controller.db")
    pol = Policy.model_validate(policy or example_policy())
    clock = now if now is not None else [NOW]
    book = prices or price_book()
    return BudgetService(db, policy=lambda: pol, prices=lambda: book, clock=lambda: clock[0]), db, clock


# ---------------------------------------------------------------- REQ-05
LEDGER_WORKER = textwrap.dedent(
    """
    import sys, time
    from cloud_gpu_controller.db import Database
    from cloud_gpu_controller.ledger import Ledger, BudgetExceededError
    db = Database(sys.argv[1])
    start = float(sys.argv[3])
    while time.time() < start:
        time.sleep(0.001)
    try:
        Ledger(db).reserve(job_id=sys.argv[2], project="examples", lines={"compute": 1_000_000},
                           global_limit_micros=1_500_000, project_limit_micros=1_500_000)
        print("OK")
    except BudgetExceededError:
        print("REFUSED")
    """
)


@pytest.mark.req("REQ-05")
@pytest.mark.parametrize("round_", range(5))
def test_req05_concurrent_reservations_in_separate_processes(tmp_path: Path, round_: int) -> None:
    from cloud_gpu_controller.db import open_database
    from cloud_gpu_controller.ledger import Ledger

    db_path = tmp_path / "ledger.db"
    open_database(db_path).close()
    start = time.time() + 1.5
    procs = [
        subprocess.Popen([sys.executable, "-c", LEDGER_WORKER, str(db_path), f"job-{i}", str(start)],
                         stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        for i in range(2)
    ]
    outputs = [p.communicate(timeout=60) for p in procs]
    results = sorted(o[0].strip() for o in outputs)
    assert results == ["OK", "REFUSED"], outputs
    assert Ledger(open_database(db_path)).exposure() == 1_000_000


@pytest.mark.req("REQ-05")
def test_req05_many_threads_never_exceed_limit(tmp_path: Path) -> None:
    from cloud_gpu_controller.db import open_database
    from cloud_gpu_controller.ledger import BudgetExceededError, Ledger

    path = tmp_path / "ledger.db"
    open_database(path).close()
    ok: list[str] = []
    barrier = threading.Barrier(20)

    def worker(i: int) -> None:
        from cloud_gpu_controller.db import Database

        ledger = Ledger(Database(path))
        barrier.wait()
        try:
            ledger.reserve(job_id=f"t{i}", project="examples", lines={"compute": 100_000},
                           global_limit_micros=1_500_000, project_limit_micros=10_000_000)
            ok.append(f"t{i}")
        except BudgetExceededError:
            pass

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(20)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(60)
    assert len(ok) == 15
    assert Ledger(open_database(path)).exposure() == 1_500_000


@pytest.mark.req("REQ-05")
def test_req05_project_and_global_limits_are_cumulative(tmp_path: Path) -> None:
    from cloud_gpu_controller.db import open_database
    from cloud_gpu_controller.ledger import BudgetExceededError, Ledger

    ledger = Ledger(open_database(tmp_path / "l.db"))
    ledger.reserve(job_id="a", project="p1", lines={"compute": 600_000}, global_limit_micros=2_000_000,
                   project_limit_micros=1_000_000)
    with pytest.raises(BudgetExceededError):
        ledger.reserve(job_id="b", project="p1", lines={"compute": 500_000}, global_limit_micros=2_000_000,
                       project_limit_micros=1_000_000)
    ledger.reserve(job_id="c", project="p2", lines={"compute": 900_000}, global_limit_micros=2_000_000,
                   project_limit_micros=1_000_000)
    with pytest.raises(BudgetExceededError):
        ledger.reserve(job_id="d", project="p3", lines={"compute": 600_000}, global_limit_micros=2_000_000,
                       project_limit_micros=1_000_000)
    assert ledger.exposure() == 1_500_000
    assert ledger.exposure(project="p1") == 600_000


# ---------------------------------------------------------------- REQ-06
@pytest.mark.req("REQ-06")
def test_req06_rate_above_policy_rejected(tmp_path: Path) -> None:
    from cloud_gpu_controller.budget import PolicyViolationError

    budget, _, _ = make_budget(tmp_path, prices=price_book(rate_micros=760_000))
    with pytest.raises(PolicyViolationError, match="rate"):
        budget.authorize(example_spec(limits__max_hourly_rate_usd="5.00", limits__max_total_usd="4.00"), "k1")


@pytest.mark.req("REQ-06")
def test_req06_runtime_above_policy_rejected(tmp_path: Path) -> None:
    from cloud_gpu_controller.budget import PolicyViolationError

    budget, _, _ = make_budget(tmp_path)
    with pytest.raises(PolicyViolationError, match="runtime"):
        budget.authorize(example_spec(limits__max_runtime_minutes=121, limits__max_total_usd="4.00"), "k2")


@pytest.mark.req("REQ-06")
def test_req06_more_than_one_gpu_rejected(tmp_path: Path) -> None:
    from cloud_gpu_controller.budget import PolicyViolationError

    budget, _, _ = make_budget(tmp_path, prices=price_book(rate_micros=600_000, gpu_count=2))
    with pytest.raises(PolicyViolationError, match="GPU"):
        budget.authorize(example_spec(resources__gpu_count=2, limits__max_total_usd="4.00",
                                      limits__max_hourly_rate_usd="0.75"), "k3")


@pytest.mark.req("REQ-06")
def test_req06_within_policy_is_accepted_and_reserved(tmp_path: Path) -> None:
    from cloud_gpu_controller.ledger import Ledger

    budget, db, _ = make_budget(tmp_path, prices=price_book(rate_micros=750_000))
    auth = budget.authorize(example_spec(limits__max_runtime_minutes=120, limits__max_total_usd="4.00"), "k4")
    assert auth.total_micros > 0
    assert Ledger(db).exposure() == auth.total_micros
    assert set(auth.lines) == {"compute", "overhead", "storage"}


@pytest.mark.req("REQ-06")
def test_req06_job_cap_and_project_budget_enforced(tmp_path: Path) -> None:
    from cloud_gpu_controller.budget import PolicyViolationError
    from cloud_gpu_controller.ledger import BudgetExceededError

    budget, _, _ = make_budget(tmp_path)
    with pytest.raises(PolicyViolationError, match="max_total"):
        budget.authorize(example_spec(limits__max_total_usd="0.01"), "cap")
    tight, _, _ = make_budget(tmp_path / "t", policy=example_policy(budgets__projects={"examples": "0.30"}))
    with pytest.raises(BudgetExceededError):
        tight.authorize(example_spec(), "tight")


# ---------------------------------------------------------------- REQ-07
@pytest.mark.req("REQ-07")
def test_req07_retry_shares_deadline_and_reservation(tmp_path: Path) -> None:
    from cloud_gpu_controller.ledger import Ledger

    budget, db, clock = make_budget(tmp_path)
    first = budget.authorize(example_spec(), "same-key")
    clock[0] += 1800
    second = budget.authorize(example_spec(), "same-key")
    assert second.job_id == first.job_id
    assert second.deadline_at == first.deadline_at == NOW + 30 * 60 + 10 * 60
    assert Ledger(db).exposure() == first.total_micros
    assert len(Ledger(db).reservations()) == 1


@pytest.mark.req("REQ-07")
def test_req07_same_key_different_spec_is_refused(tmp_path: Path) -> None:
    from cloud_gpu_controller.budget import IdempotencyConflictError

    budget, _, _ = make_budget(tmp_path)
    budget.authorize(example_spec(), "key")
    with pytest.raises(IdempotencyConflictError):
        budget.authorize(example_spec(limits__max_runtime_minutes=60), "key")


@pytest.mark.req("REQ-07")
def test_req07_restart_preserves_ledger(tmp_path: Path) -> None:
    from cloud_gpu_controller.db import open_database
    from cloud_gpu_controller.ledger import Ledger

    budget, db, _ = make_budget(tmp_path)
    auth = budget.authorize(example_spec(), "persist")
    db.close()
    code = textwrap.dedent(
        f"""
        from cloud_gpu_controller.db import open_database
        from cloud_gpu_controller.ledger import Ledger
        led = Ledger(open_database({str(tmp_path / 'controller.db')!r}))
        print(led.exposure(), led.reservation({auth.job_id!r}).total_micros)
        """
    )
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=60, check=True)
    assert out.stdout.split() == [str(auth.total_micros), str(auth.total_micros)]
    budget2, _, _ = make_budget(tmp_path)
    again = budget2.authorize(example_spec(), "persist")
    assert again.job_id == auth.job_id and again.deadline_at == auth.deadline_at
    assert Ledger(open_database(tmp_path / "controller.db")).exposure() == auth.total_micros


@pytest.mark.req("REQ-07")
def test_req07_reservation_released_only_after_final_charges(tmp_path: Path) -> None:
    from cloud_gpu_controller.ledger import Ledger, LedgerError

    budget, db, _ = make_budget(tmp_path)
    auth = budget.authorize(example_spec(), "settle")
    ledger = Ledger(db)
    ledger.record_charge(auth.job_id, 120_000, final=False, source="test")
    with pytest.raises(LedgerError):
        ledger.settle(auth.job_id)
    assert ledger.exposure() == auth.total_micros
    ledger.record_charge(auth.job_id, 150_000, final=True, source="test")
    ledger.settle(auth.job_id)
    assert ledger.exposure() == 150_000


# ---------------------------------------------------------------- REQ-08
@pytest.mark.req("REQ-08")
def test_req08_stale_gpu_price_fails_closed(tmp_path: Path) -> None:
    from cloud_gpu_controller.ledger import Ledger
    from cloud_gpu_controller.providers.base import PricingError

    budget, db, _ = make_budget(tmp_path, prices=price_book(quoted_at=NOW - 901))
    with pytest.raises(PricingError):
        budget.authorize(example_spec(), "stale")
    assert Ledger(db).exposure() == 0


@pytest.mark.req("REQ-08")
def test_req08_stale_storage_rates_fail_closed(tmp_path: Path) -> None:
    from cloud_gpu_controller.providers.base import PricingError

    budget, _, _ = make_budget(tmp_path, prices=price_book(storage_quoted_at=NOW - 7_776_001))
    with pytest.raises(PricingError):
        budget.authorize(example_spec(), "stale-storage")


@pytest.mark.req("REQ-08")
@pytest.mark.parametrize("variant", ["unknown_gpu", "zero_rate", "no_storage_rates", "future_quote"])
def test_req08_unknown_costs_fail_closed(tmp_path: Path, variant: str) -> None:
    from cloud_gpu_controller.ledger import Ledger
    from cloud_gpu_controller.pricing import PriceBook
    from cloud_gpu_controller.providers.base import PricingError

    if variant == "unknown_gpu":
        prices = price_book(gpu_type="Some Other GPU")
    elif variant == "zero_rate":
        prices = price_book(rate_micros=0)
    elif variant == "no_storage_rates":
        prices = PriceBook(offers=price_book().offers, storage=None)
    else:
        prices = price_book(quoted_at=NOW + 3600)
    budget, db, _ = make_budget(tmp_path, prices=prices)
    with pytest.raises(PricingError):
        budget.authorize(example_spec(), f"unknown-{variant}")
    assert Ledger(db).exposure() == 0


# ---------------------------------------------------------------- REQ-09
def _controller(tmp_path: Path):
    from cloud_gpu_controller.app import ControllerApp

    admin_dir = tmp_path / "admin"
    admin_dir.mkdir()
    (admin_dir / "policy.json").write_text(json.dumps(example_policy()), encoding="utf-8")
    key_file = admin_dir / "runpod.key"
    key_file.write_text(FAKE_KEY + "\n", encoding="utf-8")
    if os.name == "posix":
        for p in (admin_dir / "policy.json", key_file):
            p.chmod(0o600)
    config = {
        "schema_version": 1,
        "install_id": "test01ab",
        "database": "controller.db",
        "policy": "policy.json",
        "provider": {"kind": "simulator", "simulator": {"state": "sim.db", "seed": 7},
                     "runpod": {"api_key_file": "runpod.key", "live_enabled": False}},
        "service": {"host": "127.0.0.1", "port": 0},
    }
    (admin_dir / "admin-config.json").write_text(json.dumps(config), encoding="utf-8")
    return ControllerApp.from_config_file(admin_dir / "admin-config.json"), admin_dir


@pytest.mark.req("REQ-09")
def test_req09_agent_cannot_alter_policy_or_approve_exceptions(tmp_path: Path) -> None:
    from cloud_gpu_controller.client import ServiceClient

    app, admin_dir = _controller(tmp_path)
    server = app.serve()
    try:
        agent = ServiceClient(server.url, app.tokens.create("agent-1", role="agent", projects=["examples"]))
        admin = ServiceClient(server.url, app.tokens.create("root", role="admin", projects=["*"]))
        anon = ServiceClient(server.url, None)
        before = (admin_dir / "policy.json").read_bytes()
        raised = example_policy(limits__max_hourly_rate_usd="99.00")
        assert agent.request("PUT", "/v1/admin/policy", raised)[0] == 403
        assert anon.request("PUT", "/v1/admin/policy", raised)[0] == 401
        assert agent.request("GET", "/v1/admin/policy")[0] == 403
        approval = {"project": "examples", "kind": "persistent_storage", "expires_at": NOW + 3600}
        assert agent.request("POST", "/v1/admin/approvals", approval)[0] == 403
        assert agent.request("POST", "/v1/admin/tokens", {"name": "x", "role": "admin"})[0] == 403
        assert (admin_dir / "policy.json").read_bytes() == before
        status, body = admin.request("GET", "/v1/admin/policy")
        assert status == 200 and body["limits"]["max_hourly_rate_usd"] == "0.75"
        assert agent.request("GET", "/v1/budget")[0] == 200
        assert agent.request("GET", "/v1/budget?project=other")[0] == 403
    finally:
        server.shutdown()


@pytest.mark.req("REQ-09")
def test_req09_no_response_exposes_provider_credentials(tmp_path: Path) -> None:
    from cloud_gpu_controller.client import ServiceClient

    app, _ = _controller(tmp_path)
    assert FAKE_KEY not in repr(app) and FAKE_KEY not in repr(app.config)
    server = app.serve()
    try:
        agent = ServiceClient(server.url, app.tokens.create("agent-1", role="agent", projects=["examples"]))
        admin = ServiceClient(server.url, app.tokens.create("root", role="admin", projects=["*"]))
        seen = []
        for client in (agent, admin):
            for path in ("/v1/health", "/v1/whoami", "/v1/budget", "/v1/admin/policy", "/v1/admin/config",
                         "/v1/admin/approvals", "/v1/admin/credentials"):
                status, body = client.request("GET", path)
                seen.append((path, status))
                assert FAKE_KEY not in json.dumps(body)
                assert FAKE_KEY[:12] not in json.dumps(body)
        assert ("/v1/admin/config", 200) in seen
    finally:
        server.shutdown()


@pytest.mark.req("REQ-09")
def test_req09_agent_cli_needs_no_credentials_and_is_refused_admin(tmp_path: Path) -> None:
    app, _ = _controller(tmp_path)
    server = app.serve()
    try:
        token = app.tokens.create("agent-cli", role="agent", projects=["examples"])
        env = {k: v for k, v in os.environ.items() if not k.startswith(("CGC_", "RUNPOD"))}
        env.update({"CGC_SERVER": server.url, "CGC_TOKEN": token})
        ok = subprocess.run([sys.executable, "-m", "cloud_gpu_controller", "budget"], env=env,
                            capture_output=True, text=True, timeout=60, check=False, cwd=tmp_path)
        assert ok.returncode == 0, ok.stdout + ok.stderr
        policy_file = tmp_path / "evil-policy.json"
        policy_file.write_text(json.dumps(example_policy(limits__max_gpus_per_job=8)), encoding="utf-8")
        bad = subprocess.run([sys.executable, "-m", "cloud_gpu_controller", "admin", "policy-set", str(policy_file)],
                             env=env, capture_output=True, text=True, timeout=60, check=False, cwd=tmp_path)
        assert bad.returncode != 0
        assert "403" in bad.stdout + bad.stderr
        assert FAKE_KEY not in ok.stdout + ok.stderr + bad.stdout + bad.stderr
    finally:
        server.shutdown()


@pytest.mark.req("REQ-09")
@pytest.mark.skipif(os.name != "posix", reason="POSIX file modes")
def test_req09_policy_and_credential_files_must_be_admin_only(tmp_path: Path) -> None:
    from cloud_gpu_controller.policy import PolicyError, PolicyStore

    path = tmp_path / "policy.json"
    path.write_text(json.dumps(example_policy()), encoding="utf-8")
    path.chmod(0o666)
    with pytest.raises(PolicyError):
        PolicyStore(path).load()
    path.chmod(0o600)
    assert PolicyStore(path).load().limits.max_gpus_per_job == 1


@pytest.mark.req("REQ-09")
def test_req09_policy_rejects_unknown_fields_and_nonpositive_limits() -> None:
    from pydantic import ValidationError

    from cloud_gpu_controller.policy import Policy

    with pytest.raises(ValidationError):
        Policy.model_validate(example_policy(limits__override_for_agent=True))
    with pytest.raises(ValidationError):
        Policy.model_validate(example_policy(limits__max_runtime_minutes=0))
    assert Policy.model_validate(example_policy()).live_mode_enabled is False


# ---------------------------------------------------------------- REQ-33 / REQ-34 / REQ-35 (budget side)
@pytest.mark.req("REQ-33")
@pytest.mark.parametrize("field", ["storage__persistent", "model_cache__persistent"])
def test_req33_persistent_storage_and_cache_disabled_by_default(tmp_path: Path, field: str) -> None:
    from cloud_gpu_controller.budget import PolicyViolationError
    from cloud_gpu_controller.ledger import Ledger

    budget, db, _ = make_budget(tmp_path)
    with pytest.raises(PolicyViolationError, match="persistent"):
        budget.authorize(example_spec(**{field: True}), "persist-" + field)
    assert Ledger(db).exposure() == 0


@pytest.mark.req("REQ-33")
def test_req33_admin_approval_enables_exception_until_expiry(tmp_path: Path) -> None:
    from cloud_gpu_controller.budget import PolicyViolationError

    budget, _, clock = make_budget(tmp_path)
    budget.approve_exception(project="examples", kind="persistent_storage", approved_by="admin",
                             expires_at=NOW + 600)
    auth = budget.authorize(example_spec(storage__persistent=True), "approved")
    assert auth.job_id
    clock[0] = NOW + 601
    with pytest.raises(PolicyViolationError):
        budget.authorize(example_spec(storage__persistent=True, name="later"), "expired")
    with pytest.raises(PolicyViolationError):
        budget.authorize(example_spec(model_cache__persistent=True, name="cache"), "cache-not-approved")


@pytest.mark.req("REQ-34")
def test_req34_estimate_includes_model_download_and_temporary_storage(tmp_path: Path) -> None:
    from cloud_gpu_controller.estimate import estimate_job
    from cloud_gpu_controller.policy import Policy
    from cloud_gpu_controller.schema import JobSpec

    policy = Policy.model_validate(example_policy())
    base = estimate_job(JobSpec.model_validate(example_spec()), policy, price_book(), NOW)
    big = estimate_job(JobSpec.model_validate(example_spec(model_cache__download_gb="50",
                                                           resources__container_disk_gb=60,
                                                           resources__temp_volume_gb=20)),
                       policy, price_book(), NOW)
    assert base.model_download_seconds == 0
    assert big.model_download_seconds == 1000  # 50 GB at 400 Mbit/s
    assert big.billable_seconds == base.billable_seconds + 1000
    assert big.storage_micros > base.storage_micros
    assert big.total_micros == big.compute_micros + big.overhead_micros + big.storage_micros
    assert big.lines() == {"compute": big.compute_micros, "overhead": big.overhead_micros,
                           "storage": big.storage_micros}


@pytest.mark.req("REQ-34")
def test_req34_download_must_fit_temporary_storage(tmp_path: Path) -> None:
    from cloud_gpu_controller.budget import PolicyViolationError

    budget, _, _ = make_budget(tmp_path)
    with pytest.raises(PolicyViolationError, match="storage"):
        budget.authorize(example_spec(model_cache__download_gb="50", resources__container_disk_gb=10), "fit")


@pytest.mark.req("REQ-35")
def test_req35_unresolved_charges_keep_reservation(tmp_path: Path) -> None:
    from cloud_gpu_controller.ledger import Ledger, LedgerError

    budget, db, _ = make_budget(tmp_path)
    auth = budget.authorize(example_spec(), "unresolved")
    ledger = Ledger(db)
    with pytest.raises(LedgerError):
        ledger.settle(auth.job_id)
    assert ledger.reservation(auth.job_id).status == "held"
    assert ledger.exposure(project="examples") == auth.total_micros
