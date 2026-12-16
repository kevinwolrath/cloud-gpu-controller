"""Controller application: wires configuration, storage, policy, budget and service."""

from __future__ import annotations

import json
import sys
import time
import traceback
from pathlib import Path
from typing import Any

from cloud_gpu_controller.budget import BudgetService
from cloud_gpu_controller.config import ControllerConfig, load_config, resolve
from cloud_gpu_controller.credentials import ProviderCredential
from cloud_gpu_controller.db import Database, open_database
from cloud_gpu_controller.policy import PolicyStore
from cloud_gpu_controller.pricing import PriceBook
from cloud_gpu_controller.service import RunningServer
from cloud_gpu_controller.tokens import Principal, TokenStore


class ControllerApp:
    def __init__(self, config: ControllerConfig, base_dir: Path) -> None:
        self.config = config
        self.base_dir = base_dir
        self.db: Database = open_database(resolve(base_dir, config.database))
        self.policy_store = PolicyStore(resolve(base_dir, config.policy))
        self.tokens = TokenStore(self.db)
        rp = config.provider.runpod
        self.runpod_credential = ProviderCredential(resolve(base_dir, rp.api_key_file or "runpod-api-key.missing"))
        self.budget = BudgetService(self.db, policy=self.policy_store.load, prices=self.price_book, clock=self.now)
        self._provider: Any = None

    @classmethod
    def from_config_file(cls, path: str | Path) -> ControllerApp:
        config, base = load_config(path)
        return cls(config, base)

    def __repr__(self) -> str:
        return f"ControllerApp(install_id={self.config.install_id!r}, provider={self.config.provider.kind!r})"

    # ----------------------------------------------------------------- time and prices
    def now(self) -> int:
        provider = self._provider
        clock = getattr(provider, "clock", None)
        return int(clock.now()) if clock is not None else int(time.time())

    @property
    def provider(self) -> Any:
        if self._provider is None:
            from cloud_gpu_controller.providers.factory import build_provider

            self._provider = build_provider(self.config, self.base_dir, self.policy_store, role="controller")
        return self._provider

    def price_book(self) -> PriceBook:
        provider = self.provider
        return PriceBook(offers=provider.list_gpu_offers(), storage=provider.storage_rates())

    # ----------------------------------------------------------------- service
    def serve(self, host: str | None = None, port: int | None = None) -> RunningServer:
        import cloud_gpu_controller.routes  # noqa: F401  (registers routes)

        return RunningServer(self, host or self.config.service.host,
                             self.config.service.port if port is None else port).start()

    def run_forever(self) -> None:
        """Block the service process. Later issues run the scheduler loop here."""
        while True:
            time.sleep(3600)

    def redacted_config(self) -> dict[str, Any]:
        data = self.config.model_dump(mode="json")
        data["provider"]["runpod"]["api_key_configured"] = self.runpod_credential.configured
        return data

    def audit(self, principal: Principal | None, action: str, detail: dict[str, Any]) -> None:
        with self.db.transaction() as conn:
            conn.execute("INSERT INTO audit_log(actor, action, detail) VALUES (?, ?, ?)",
                         (principal.name if principal else "system", action, json.dumps(detail)))

    def log_exception(self, exc: BaseException) -> None:
        traceback.print_exception(type(exc), exc, exc.__traceback__, file=sys.stderr)

