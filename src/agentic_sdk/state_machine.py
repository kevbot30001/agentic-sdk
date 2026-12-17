from __future__ import annotations

from collections.abc import Mapping

from .contracts.run import RunState

TERMINAL_RUN_STATES: frozenset[RunState] = frozenset(
    {RunState.SUCCEEDED, RunState.FAILED, RunState.CANCELLED, RunState.TIMED_OUT}
)

ALLOWED_TRANSITIONS: Mapping[RunState, frozenset[RunState]] = {
    RunState.QUEUED: frozenset({RunState.RUNNING, RunState.CANCELLED, RunState.FAILED}),
    RunState.RUNNING: frozenset(
        {
            RunState.RETRYING,
            RunState.SUCCEEDED,
            RunState.FAILED,
            RunState.CANCELLED,
            RunState.TIMED_OUT,
            # A stalled attempt can be superseded by a new attempt while the run
            # remains in the running state. The attempt token changes, fencing the old one.
            RunState.RUNNING,
        }
    ),
    RunState.RETRYING: frozenset(
        {RunState.RUNNING, RunState.FAILED, RunState.CANCELLED, RunState.TIMED_OUT}
    ),
    RunState.SUCCEEDED: frozenset(),
    RunState.FAILED: frozenset(),
    RunState.CANCELLED: frozenset(),
    RunState.TIMED_OUT: frozenset(),
}


class InvalidRunTransition(ValueError):
    pass


def ensure_transition(current: RunState, target: RunState) -> None:
    if target not in ALLOWED_TRANSITIONS[current]:
        raise InvalidRunTransition(f"illegal run transition: {current.value} -> {target.value}")


def is_terminal(state: RunState) -> bool:
    return state in TERMINAL_RUN_STATES
