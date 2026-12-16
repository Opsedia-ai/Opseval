# SPDX-License-Identifier: Apache-2.0
"""Schedules from the console (ADR-0064, L5): the routes, and the thread that ticks the
scheduler inside ``opseval serve``.

One process per catalogue schedules: the thread holds an exclusive lock on
``.opseval/scheduler.lock`` (released by the operating system when the process dies), so two
``serve`` processes never start the same slot twice. A scheduled run is an ordinary run started
the way the console starts one (``actions.start_run``), never with ``allow_commit``.
"""

from __future__ import annotations

import logging
import threading
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from opseval import scheduling
from opseval.errors import ConfigError
from opseval.models.results import SuiteResult
from opseval.models.schedule import Schedule, ScheduleEvent, ScheduleFile, ScheduleState
from opseval.server import actions
from opseval.server import schemas as s
from opseval.storage import process_gone

log = logging.getLogger(__name__)

TICK_SECONDS = 30.0


def _iso(value: datetime | None) -> str | None:
    return None if value is None else value.isoformat()


def _event(e: ScheduleEvent) -> s.ScheduleEventOut:
    return s.ScheduleEventOut(
        at=e.at.isoformat(),
        schedule=e.schedule,
        kind=e.kind,
        slot=_iso(e.slot),
        run_id=e.run_id,
        exit_code=e.exit_code,
        detail=e.detail,
    )


def suites(root: Path) -> list[str]:
    folder = root / "suites"
    if not folder.is_dir():
        return []
    return sorted(p.stem for p in folder.glob("*.yaml") if p.is_file())


class SchedulerThread:
    """Ticks :class:`scheduling.Scheduler` every ``TICK_SECONDS`` while ``serve`` runs."""

    def __init__(self, ctx: actions.ServerContext, *, tick_seconds: float = TICK_SECONDS) -> None:
        self.ctx = ctx
        self.tick_seconds = tick_seconds
        self.state = "off"
        self.detail: str | None = None
        self.last_tick: datetime | None = None
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._lock_handle: Any = None

    # --- reading runs -----------------------------------------------------------------------

    def status(self, run_id: str) -> scheduling.RunStatus:
        store = self.ctx.store
        if store.has_result(run_id):
            return "finished"
        if store.has_error(run_id) or run_id in self.ctx.unrecorded():
            return "failed"
        if not store.exists(run_id):
            return "running"  # its thread has not written the manifest yet
        try:
            manifest = store.load_manifest(run_id)
        except Exception:  # noqa: BLE001 - unreadable: still looked at on the next tick
            return "running"
        return "lost" if process_gone(manifest) else "running"

    def result(self, run_id: str) -> SuiteResult | None:
        try:
            return self.ctx.store.load_result(run_id)
        except Exception:  # noqa: BLE001 - an unreadable baseline is no baseline
            return None

    def start_run(self, schedule: Schedule) -> str:
        if not (
            self.ctx.catalogue
            and (self.ctx.catalogue / "suites" / f"{schedule.suite}.yaml").is_file()
        ):
            raise ConfigError(f"suite {schedule.suite!r} is not in the catalogue")
        out = actions.start_run(
            self.ctx, s.LaunchIn(suite=schedule.suite, repeats=schedule.repeats)
        )
        return out.run_id

    # --- the thread -------------------------------------------------------------------------

    def tick(self, now: datetime | None = None) -> ScheduleState:
        root = self.ctx.catalogue
        if root is None:
            return ScheduleState()
        if self._lock_handle is None and (root / scheduling.SCHEDULES_FILE).is_file():
            # Taken only once something is scheduled, so an unscheduled catalogue gets no
            # state folder; held until the process ends.
            if not self._acquire(root):
                self.state = "elsewhere"
                self.detail = "another opseval serve on this catalogue runs the schedules"
                return ScheduleState()
            self.state, self.detail = "running", None
        state = scheduling.Scheduler(
            root, start=self.start_run, status=self.status, result=self.result
        ).tick(now or datetime.now(UTC))
        self.last_tick = now or datetime.now(UTC)
        return state

    def _acquire(self, root: Path) -> bool:
        try:
            import fcntl
        except ImportError:  # Windows: no advisory lock here; one process is assumed
            self._lock_handle = True
            return True
        handle = open(scheduling.state_dir(root) / scheduling.LOCK_FILE, "a")  # noqa: SIM115
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            handle.close()
            return False
        self._lock_handle = handle
        return True

    def start(self) -> None:
        ctx = self.ctx
        if ctx.catalogue is None:
            self.state = "no_catalogue"
            return
        if ctx.read_only:
            self.state, self.detail = "read_only", "the built-in demo catalogue is not scheduled"
            return
        if not ctx.settings.scheduler:
            self.state, self.detail = "off", "OPSEVAL_SCHEDULER is false"
            return
        self.state = "running"
        self._thread = threading.Thread(target=self._loop, name="opseval-scheduler", daemon=True)
        self._thread.start()

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                self.tick()
                if self.state != "elsewhere":
                    self.state, self.detail = "running", None
            except Exception as exc:
                log.exception("scheduler tick failed")
                self.state, self.detail = "failing", str(exc)[:500] or type(exc).__name__
            self._stop.wait(self.tick_seconds)

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=5)
        if self._lock_handle is not None:
            self._lock_handle.close()
            self._lock_handle = None


# --- routes ---------------------------------------------------------------------------------


def _out(ctx: actions.ServerContext, thread: SchedulerThread) -> s.SchedulesOut:
    root = ctx.catalogue
    sched_out = s.SchedulerOut(
        state=thread.state, detail=thread.detail, last_tick_at=_iso(thread.last_tick)
    )
    if root is None:
        return s.SchedulesOut(scheduler=sched_out, gap_hours=24, schedules=[], suites=[])
    try:
        file = scheduling.load_schedules(root)
    except ConfigError as exc:
        raise actions.ApiError(409, "SCHEDULES_INVALID", str(exc)) from exc
    state = scheduling.load_state(root)
    now = datetime.now(UTC)
    rows = []
    for sch in file.schedules:
        last = next((e for e in reversed(state.events) if e.schedule == sch.id), None)
        rows.append(
            s.ScheduleOut(
                id=sch.id,
                cron=sch.cron,
                suite=sch.suite,
                timezone=sch.timezone,
                repeats=sch.repeats,
                enabled=sch.enabled,
                next_run_at=_iso(scheduling.next_run(sch, now)) if sch.enabled else None,
                running=state.running.get(sch.id),
                last=_event(last) if last else None,
            )
        )
    return s.SchedulesOut(
        scheduler=sched_out, gap_hours=file.gap_hours, schedules=rows, suites=suites(root)
    )


def get(ctx: actions.ServerContext, thread: SchedulerThread) -> s.SchedulesOut:
    return _out(ctx, thread)


def put(ctx: actions.ServerContext, thread: SchedulerThread, body: s.SchedulesIn) -> s.SchedulesOut:
    root, _ = ctx.need_writable()
    try:
        file = ScheduleFile.model_validate(
            {
                "gap_hours": body.gap_hours,
                "schedules": [x.model_dump() for x in body.schedules],
            }
        )
    except ValidationError as exc:
        problems = "; ".join(
            f"{'.'.join(str(p) for p in e['loc'])}: {e['msg']}" for e in exc.errors()
        )
        raise actions.ApiError(422, "SCHEDULE_INVALID", problems) from exc
    known = set(suites(root))
    missing = sorted({x.suite for x in file.schedules} - known)
    if missing:
        raise actions.ApiError(
            422, "UNKNOWN_SUITE", f"no such suite in the catalogue: {', '.join(missing)}"
        )
    scheduling.save_schedules(root, file)
    return _out(ctx, thread)


def history(ctx: actions.ServerContext) -> s.ScheduleHistoryOut:
    root = ctx.catalogue
    if root is None:
        return s.ScheduleHistoryOut(events=[], alerts=[])
    state = scheduling.load_state(root)
    return s.ScheduleHistoryOut(
        events=[_event(e) for e in reversed(state.events)],
        alerts=[
            s.AlertOut(
                at=a.at.isoformat(),
                schedule=a.schedule,
                kind=a.kind,
                message=a.message,
                run_id=a.run_id,
                baseline_run_id=a.baseline_run_id,
                count=a.count,
                of=a.of,
                scenarios=a.scenarios,
            )
            for a in reversed(state.alerts)
        ],
    )


def started_by(ctx: actions.ServerContext) -> dict[str, str]:
    """Run id → the schedule that started it, for the runs list."""
    root = ctx.catalogue
    if root is None or not (root / scheduling.STATE_DIR).is_dir():
        return {}
    return {
        e.run_id: e.schedule
        for e in scheduling.load_state(root).events
        if e.kind == "started" and e.run_id
    }


__all__ = ["SchedulerThread", "get", "history", "put", "started_by", "suites"]
