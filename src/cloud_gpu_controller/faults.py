"""Fault injection hooks for crash-recovery tests.

The scheduler calls :meth:`CrashPlan.check` at named points. A plan that contains the
point raises :class:`InjectedCrash` once, simulating the controller process dying at
exactly that moment. ``InjectedCrash`` derives from ``BaseException`` so ordinary error
handling cannot swallow it, just as it cannot swallow a real process death.
"""

from __future__ import annotations

CRASH_POINTS: tuple[str, ...] = (
    "RESERVED:before_commit",
    "PROVISIONING:before_provider_call",
    "PROVISIONING:after_provider_call",
    "PROVISIONING:before_commit",
    "RUNNING:after_provider_call",
    "RUNNING:before_commit",
    "COLLECTING:after_provider_call",
    "COLLECTING:before_commit",
    "TERMINATING:before_provider_call",
    "TERMINATING:after_provider_call",
    "TERMINATING:before_commit",
    "TERMINATED:after_provider_call",
    "TERMINATED:before_commit",
)


class InjectedCrash(BaseException):  # noqa: N818 - mirrors a process death, not an error
    pass


class CrashPlan:
    def __init__(self, points: set[str] | None = None) -> None:
        unknown = set(points or ()) - set(CRASH_POINTS)
        if unknown:
            raise ValueError(f"unknown crash points: {sorted(unknown)}")
        self.pending = set(points or ())
        self.fired: list[str] = []

    def check(self, point: str) -> None:
        if point in self.pending:
            self.pending.discard(point)
            self.fired.append(point)
            raise InjectedCrash(point)


NO_CRASHES = CrashPlan()
