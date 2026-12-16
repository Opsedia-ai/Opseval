# SPDX-License-Identifier: Apache-2.0
"""The scheduler (ADR-0064, flexibility level L5): runs suites on a schedule and raises the two
kinds of alert.

It knows nothing of HTTP or threads: :class:`Scheduler` is handed how to start a run and how to
read one, and :meth:`Scheduler.tick` decides. ``opseval serve`` ticks it from one thread
(``server.schedules``). Its rules:

- **A missed slot runs once,** not once per slot missed: after an outage only the latest slot
  since the last one is due.
- **An overlapping slot is said, not dropped:** a slot whose previous run is still going is
  recorded as ``skipped_previous_running``.
- **Never the irreversible step:** a schedule has no ``allow_commit``, so the commit guard holds.
- **Two kinds of alert, never mixed.** An *agent regression* is a scenario that passed in the
  schedule's previous judged run and fails now, both judged. A *monitoring gap* is no fully
  judged run for longer than ``gap_hours``: a run that exited 2 or 3, a scenario not measured, a
  slot skipped or refused. A harness outage is therefore never a regression, and a harness that
  keeps failing never lets monitoring stop in silence.
- **Nothing rolls back.** An alert carries the evidence; what to do is the team's call.
"""

from __future__ import annotations

import logging
import os
import tempfile
from collections.abc import Callable
from datetime import datetime, timedelta
from pathlib import Path
from typing import Literal

import yaml
from pydantic import ValidationError

from opseval import cron
from opseval.errors import ConfigError
from opseval.models.results import SuiteResult, VerdictStatus
from opseval.models.schedule import (
    HISTORY_KEPT,
    Alert,
    Schedule,
    ScheduleEvent,
    ScheduleFile,
    ScheduleState,
)

log = logging.getLogger(__name__)

SCHEDULES_FILE = "schedules.yaml"
STATE_DIR = ".opseval"
STATE_FILE = "schedule-state.json"
LOCK_FILE = "scheduler.lock"

RunStatus = Literal["running", "finished", "failed", "lost"]
"""``finished``: it has a result. ``failed``: it recorded a harness error. ``lost``: it never
finished and never will (its process is gone)."""

JUDGED = frozenset({VerdictStatus.PASSED, VerdictStatus.FAILED})


# --- files ----------------------------------------------------------------------------------


def _atomic(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def load_schedules(root: Path) -> ScheduleFile:
    """The catalogue's ``schedules.yaml``; none is no schedule. A broken file is refused,
    never read as "no schedules": that would stop monitoring in silence."""
    path = root / SCHEDULES_FILE
    if not path.is_file():
        return ScheduleFile()
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        return ScheduleFile.model_validate(data)
    except (yaml.YAMLError, ValidationError, OSError) as exc:
        raise ConfigError(f"{SCHEDULES_FILE}: {exc}") from exc


def render_schedules(schedules: ScheduleFile) -> str:
    data = schedules.model_dump(mode="json", exclude_defaults=False)
    for entry in data["schedules"]:
        if entry.get("repeats") is None:
            entry.pop("repeats", None)
    head = "# Scheduled runs (ADR-0064). Edited from the console's Schedules page.\n"
    return head + yaml.safe_dump(data, sort_keys=False, allow_unicode=True)


def save_schedules(root: Path, schedules: ScheduleFile) -> None:
    _atomic(root / SCHEDULES_FILE, render_schedules(schedules))


def state_dir(root: Path) -> Path:
    folder = root / STATE_DIR
    if not folder.is_dir():
        folder.mkdir(parents=True, exist_ok=True)
        # The scheduler's own state, never part of the catalogue a team versions.
        (folder / ".gitignore").write_text("*\n", encoding="utf-8")
    return folder


def load_state(root: Path) -> ScheduleState:
    path = root / STATE_DIR / STATE_FILE
    if not path.is_file():
        return ScheduleState()
    try:
        return ScheduleState.model_validate_json(path.read_text(encoding="utf-8"))
    except (ValidationError, OSError, ValueError) as exc:
        # Starting over would back-fill nothing and lose only the history: said, not hidden.
        log.error("scheduler state unreadable, starting a new one: %s", type(exc).__name__)
        return ScheduleState()


def save_state(root: Path, state: ScheduleState) -> None:
    state.events = state.events[-HISTORY_KEPT:]
    state.alerts = state.alerts[-HISTORY_KEPT:]
    _atomic(state_dir(root) / STATE_FILE, state.model_dump_json(indent=1))


def next_run(schedule: Schedule, now: datetime) -> datetime | None:
    return cron.next_after(cron.parse(schedule.cron), now, schedule.timezone)


# --- deciding -------------------------------------------------------------------------------


def fully_judged(result: SuiteResult) -> bool:
    """A run monitoring can lean on: exit 0 or 1 and every scenario judged."""
    return result.exit_code in (0, 1) and all(t.status in JUDGED for t in result.tests)


def regressions(baseline: SuiteResult, current: SuiteResult) -> tuple[list[str], int]:
    """Scenarios that passed in ``baseline`` and fail in ``current``, and how many were judged
    in both (what the alert is based on)."""
    before = {t.test_id: t.status for t in baseline.tests}
    both = [t for t in current.tests if t.status in JUDGED and before.get(t.test_id) in JUDGED]
    worse = [
        t.test_id
        for t in both
        if before[t.test_id] is VerdictStatus.PASSED and t.status is VerdictStatus.FAILED
    ]
    return worse, len(both)


class Scheduler:
    def __init__(
        self,
        root: Path,
        *,
        start: Callable[[Schedule], str],
        status: Callable[[str], RunStatus],
        result: Callable[[str], SuiteResult | None],
    ) -> None:
        self.root = root
        self._start = start
        self._status = status
        self._result = result

    def tick(self, now: datetime) -> ScheduleState:
        schedules = load_schedules(self.root)
        if not schedules.schedules and not (self.root / STATE_DIR / STATE_FILE).is_file():
            return ScheduleState()  # nothing scheduled, ever: nothing is written
        state = load_state(self.root)
        gap = timedelta(hours=schedules.gap_hours)
        for schedule in schedules.schedules:
            sid = schedule.id
            self._follow(schedule, state, now)
            if not schedule.enabled:
                # Paused: nothing is owed and no gap grows; resuming starts from now.
                state.first_seen[sid] = now
                state.last_slot[sid] = now
                continue
            seen = state.first_seen.setdefault(sid, now)
            after = state.last_slot.get(sid, seen)
            slot = cron.latest_between(cron.parse(schedule.cron), after, now, schedule.timezone)
            if slot is not None:
                state.last_slot[sid] = slot
                self._fire(schedule, slot, state, now)
            self._gap(schedule, state, now, gap)
        save_state(self.root, state)
        return state

    def _fire(
        self, schedule: Schedule, slot: datetime, state: ScheduleState, now: datetime
    ) -> None:
        sid = schedule.id
        if sid in state.running:
            state.events.append(
                ScheduleEvent(
                    at=now,
                    schedule=sid,
                    kind="skipped_previous_running",
                    slot=slot,
                    run_id=state.running[sid],
                    detail="the previous scheduled run is still going",
                )
            )
            return
        try:
            run_id = self._start(schedule)
        except Exception as exc:  # noqa: BLE001 - a refused start is history and a gap, never lost
            state.events.append(
                ScheduleEvent(
                    at=now,
                    schedule=sid,
                    kind="refused",
                    slot=slot,
                    detail=(str(exc) or type(exc).__name__)[:500],
                )
            )
            return
        state.running[sid] = run_id
        state.started_at[sid] = now
        state.events.append(
            ScheduleEvent(at=now, schedule=sid, kind="started", slot=slot, run_id=run_id)
        )

    def _follow(self, schedule: Schedule, state: ScheduleState, now: datetime) -> None:
        """Pick up the schedule's run once it has ended, and compare it with the baseline."""
        sid = schedule.id
        run_id = state.running.get(sid)
        if run_id is None:
            return
        status = self._status(run_id)
        if status == "running":
            return
        del state.running[sid]
        state.started_at.pop(sid, None)
        result = self._result(run_id) if status == "finished" else None
        if result is None:
            state.events.append(
                ScheduleEvent(
                    at=now,
                    schedule=sid,
                    kind="lost" if status == "lost" else "finished",
                    run_id=run_id,
                    exit_code=3,
                    detail="the run ended with a harness error"
                    if status == "failed"
                    else "the run never finished",
                )
            )
            return
        state.events.append(
            ScheduleEvent(
                at=now, schedule=sid, kind="finished", run_id=run_id, exit_code=result.exit_code
            )
        )
        if result.exit_code not in (0, 1):
            return
        baseline_id = state.last_judged.get(sid)
        baseline = self._result(baseline_id) if baseline_id else None
        if baseline is not None:
            worse, both = regressions(baseline, result)
            if worse:
                state.alerts.append(
                    Alert(
                        at=now,
                        schedule=sid,
                        kind="agent_regression",
                        message=(
                            f"{len(worse)} of {both} scenarios judged in both runs passed "
                            f"before and fail now"
                        ),
                        run_id=run_id,
                        baseline_run_id=baseline_id,
                        count=len(worse),
                        of=both,
                        scenarios=sorted(worse),
                    )
                )
        state.last_judged[sid] = run_id
        if fully_judged(result):
            state.last_judged_at[sid] = now
            state.gap_alerted[sid] = False

    def _gap(self, schedule: Schedule, state: ScheduleState, now: datetime, gap: timedelta) -> None:
        sid = schedule.id
        since = max(state.first_seen[sid], state.last_judged_at.get(sid, state.first_seen[sid]))
        if now - since <= gap or state.gap_alerted.get(sid):
            return
        recent = [e for e in state.events if e.schedule == sid and e.at > since]
        problems = [
            e for e in recent if e.kind != "started" and (e.exit_code not in (0, 1) or e.detail)
        ]
        hours = int((now - since).total_seconds() // 3600)
        what = (
            f"; {len(problems)} problem(s) since, the last: {problems[-1].kind}"
            + (f" ({problems[-1].detail})" if problems[-1].detail else "")
            if problems
            else "; no run was due or none finished"
        )
        state.alerts.append(
            Alert(
                at=now,
                schedule=sid,
                kind="monitoring_gap",
                message=f"no fully judged scheduled run for {hours} h{what}",
                run_id=next((e.run_id for e in reversed(recent) if e.run_id), None),
                baseline_run_id=state.last_judged.get(sid),
            )
        )
        state.gap_alerted[sid] = True


__all__ = [
    "LOCK_FILE",
    "SCHEDULES_FILE",
    "STATE_DIR",
    "RunStatus",
    "Scheduler",
    "fully_judged",
    "load_schedules",
    "load_state",
    "next_run",
    "regressions",
    "render_schedules",
    "save_schedules",
    "save_state",
]
