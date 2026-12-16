# SPDX-License-Identifier: Apache-2.0
"""Schedules, their history and their alerts (ADR-0064, flexibility level L5).

``schedules.yaml`` at the catalogue root holds the schedules. A schedule runs a suite of the
catalogue against the connected agent at the times a cron expression names. It has no
``allow_commit``: scheduled runs keep the commit guard on (ADR-0008), and ``extra="forbid"``
refuses the field.
"""

from __future__ import annotations

import re
from datetime import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from opseval import cron

SCHEDULE_ID = re.compile(r"^[a-z0-9][a-z0-9-]{0,62}$")
SUITE_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,99}$")
MAX_SCHEDULES = 50
HISTORY_KEPT = 500


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Schedule(_Strict):
    id: str
    """A slug: lower-case letters, digits and hyphens."""
    cron: str
    """Five fields: minute hour day-of-month month day-of-week."""
    suite: str
    """A suite of the catalogue, by its file name without ``.yaml`` (``suites/<suite>.yaml``)."""
    timezone: str = "UTC"
    """The time zone the cron expression is read in (IANA name)."""
    repeats: Annotated[int, Field(ge=1, le=20)] | None = None
    """Attempts per scenario; ``None`` keeps the suite's."""
    enabled: bool = True

    @field_validator("id")
    @classmethod
    def _id(cls, value: str) -> str:
        if not SCHEDULE_ID.match(value):
            raise ValueError("use lower-case letters, digits and hyphens (at most 63)")
        return value

    @field_validator("suite")
    @classmethod
    def _suite(cls, value: str) -> str:
        if not SUITE_NAME.match(value):
            raise ValueError("name a suite by its file name, without a folder or .yaml")
        return value

    @model_validator(mode="after")
    def _cron(self) -> Schedule:
        try:
            cron.zone(self.timezone)
            self.cron = cron.parse(self.cron).expression
        except cron.CronError as exc:
            raise ValueError(str(exc)) from exc
        return self


class ScheduleFile(_Strict):
    gap_hours: Annotated[int, Field(ge=1, le=720)] = 24
    """A monitoring gap (no fully judged scheduled run) lasting longer than this is alerted."""
    schedules: Annotated[list[Schedule], Field(max_length=MAX_SCHEDULES)] = []

    @model_validator(mode="after")
    def _unique(self) -> ScheduleFile:
        ids = [s.id for s in self.schedules]
        if len(set(ids)) != len(ids):
            raise ValueError("two schedules share an id")
        return self


EventKind = Literal["started", "skipped_previous_running", "refused", "finished", "lost"]


class ScheduleEvent(_Strict):
    """One thing the scheduler did or saw, in the history."""

    at: datetime
    schedule: str
    kind: EventKind
    slot: datetime | None = None
    run_id: str | None = None
    exit_code: int | None = None
    detail: str | None = None


AlertKind = Literal["agent_regression", "monitoring_gap"]


class Alert(_Strict):
    """Two kinds, never mixed (ADR-0064): judged verdicts got worse, or monitoring has not
    produced a judged run for longer than the task allows. A harness outage is a gap, never a
    regression."""

    at: datetime
    schedule: str
    kind: AlertKind
    message: str
    run_id: str | None = None
    baseline_run_id: str | None = None
    count: int | None = None
    """How many scenarios it is about (``count`` of ``of``)."""
    of: int | None = None
    scenarios: list[str] = []


class ScheduleState(_Strict):
    """What the scheduler remembers between ticks and restarts."""

    first_seen: dict[str, datetime] = {}
    last_slot: dict[str, datetime] = {}
    running: dict[str, str] = {}
    """Schedule id → the run it started that has not finished."""
    started_at: dict[str, datetime] = {}
    last_judged: dict[str, str] = {}
    """Schedule id → its last finished run that judged every scenario (the baseline)."""
    last_judged_at: dict[str, datetime] = {}
    gap_alerted: dict[str, bool] = {}
    events: list[ScheduleEvent] = []
    alerts: list[Alert] = []


__all__ = [
    "Alert",
    "AlertKind",
    "EventKind",
    "HISTORY_KEPT",
    "MAX_SCHEDULES",
    "Schedule",
    "ScheduleEvent",
    "ScheduleFile",
    "ScheduleState",
]
