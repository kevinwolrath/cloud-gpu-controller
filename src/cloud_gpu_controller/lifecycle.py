"""Job lifecycle contract.

A job moves through a fixed set of durable states. Each transition is persisted before
the next provider call, so a crash at any point can be recovered by re-reading the job
and continuing from its state. A budget reservation is held from RESERVED until the job
is RECONCILED (termination *and* billing confirmed).
"""

from __future__ import annotations

from enum import StrEnum


class JobState(StrEnum):
    SUBMITTED = "SUBMITTED"        # accepted, spec validated, nothing reserved yet
    RESERVED = "RESERVED"          # budget reserved; deadline fixed
    PROVISIONING = "PROVISIONING"  # create intent recorded; provider create may be in flight
    RUNNING = "RUNNING"            # instance confirmed and owned
    COLLECTING = "COLLECTING"      # retrieving outputs/checkpoints (bounded by the deadline)
    TERMINATING = "TERMINATING"    # termination requested; waiting for provider confirmation
    TERMINATED = "TERMINATED"      # provider confirms no job-owned resource remains
    RECONCILED = "RECONCILED"      # final charges known; reservation settled/released
    REJECTED = "REJECTED"          # refused before any resource or reservation existed


class Outcome(StrEnum):
    PENDING = "pending"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELLED = "cancelled"
    DEADLINE = "deadline"
    EMERGENCY_STOP = "emergency_stop"
    REJECTED = "rejected"


FINAL_STATES = frozenset({JobState.RECONCILED, JobState.REJECTED})

# Allowed transitions. Anything not listed is a contract violation.
TRANSITIONS: dict[JobState, frozenset[JobState]] = {
    JobState.SUBMITTED: frozenset({JobState.RESERVED, JobState.REJECTED}),
    JobState.RESERVED: frozenset({JobState.PROVISIONING, JobState.TERMINATED}),
    JobState.PROVISIONING: frozenset({JobState.RUNNING, JobState.TERMINATING}),
    JobState.RUNNING: frozenset({JobState.COLLECTING, JobState.TERMINATING}),
    JobState.COLLECTING: frozenset({JobState.TERMINATING}),
    JobState.TERMINATING: frozenset({JobState.TERMINATED}),
    JobState.TERMINATED: frozenset({JobState.RECONCILED}),
    JobState.RECONCILED: frozenset(),
    JobState.REJECTED: frozenset(),
}

# States in which the job may own billable provider resources.
RESOURCE_STATES = frozenset({JobState.PROVISIONING, JobState.RUNNING, JobState.COLLECTING, JobState.TERMINATING})


class TransitionError(RuntimeError):
    pass


def check_transition(current: JobState, target: JobState) -> None:
    if target not in TRANSITIONS[current]:
        raise TransitionError(f"illegal job transition {current} -> {target}")
