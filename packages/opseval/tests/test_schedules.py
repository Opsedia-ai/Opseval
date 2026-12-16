# SPDX-License-Identifier: Apache-2.0
"""Scheduled evaluation (ADR-0064, L5): cron, the scheduler's rules and the console routes.

The one rule, applied to monitoring: a harness outage is a monitoring gap, never an agent
regression, and a scheduler that keeps failing never lets monitoring stop in silence.
"""

from __future__ import annotations

import asyncio
import shutil
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest
from pydantic import ValidationError

from opseval import cron
from opseval.config import Settings
from opseval.demo import catalogue_dir
from opseval.demo.refund_agent import run_agent
from opseval.models.results import SuiteResult, TestVerdict, VerdictStatus
from opseval.models.schedule import Schedule, ScheduleFile
from opseval.scheduling import (
    STATE_DIR,
    RunStatus,
    Scheduler,
    load_state,
    regressions,
    save_schedules,
)
from opseval.server import create_app
from opseval.server.actions import ServerContext
from opseval.server.schedules import SchedulerThread
from opseval.storage import FileStore

from .test_server import AUTH, BASE, TOKEN

T0 = datetime(2026, 12, 16, 7, 30, tzinfo=UTC)
P, F, S = VerdictStatus.PASSED, VerdictStatus.FAILED, VerdictStatus.SKIPPED_PRECONDITION


# --- cron ------------------------------------------------------------------------------------


class TestCron:
    def test_every_six_hours(self) -> None:
        c = cron.parse("0 */6 * * *")
        assert cron.next_after(c, T0, "UTC") == datetime(2026, 12, 16, 12, tzinfo=UTC)
        assert cron.latest_between(c, T0 - timedelta(days=3), T0, "UTC") == datetime(
            2026, 12, 16, 6, tzinfo=UTC
        )

    def test_time_zone(self) -> None:
        c = cron.parse("30 9 * * 1-5")  # 09:30 on weekdays in Cairo (UTC+2)
        assert cron.next_after(c, T0, "Africa/Cairo") == datetime(2026, 12, 17, 7, 30, tzinfo=UTC)

    def test_day_fields_either_match_when_both_restricted(self) -> None:
        c = cron.parse("0 0 1 * 0")  # the 1st, or any Sunday
        nxt = cron.next_after(c, datetime(2026, 12, 16, tzinfo=UTC), "UTC")
        assert nxt == datetime(2026, 12, 20, tzinfo=UTC)  # a Sunday before the 1st

    @pytest.mark.parametrize(
        "bad", ["* * *", "60 * * * *", "MON * * * *", "0 0 30 2 *", "*/0 * * * *", "5-1 * * * *"]
    )
    def test_refused(self, bad: str) -> None:
        with pytest.raises(cron.CronError):
            cron.parse(bad)

    def test_nothing_between(self) -> None:
        c = cron.parse("0 0 * * *")
        assert cron.latest_between(c, T0, T0 + timedelta(minutes=5), "UTC") is None


class TestModel:
    def test_no_allow_commit_ever(self) -> None:
        with pytest.raises(ValidationError):
            Schedule.model_validate(
                {"id": "a", "cron": "0 * * * *", "suite": "smoke", "allow_commit": True}
            )

    @pytest.mark.parametrize(
        "change",
        [{"id": "Bad Id"}, {"cron": "nope"}, {"suite": "../x"}, {"timezone": "Mars/Base"}],
    )
    def test_refused(self, change: dict[str, str]) -> None:
        with pytest.raises(ValidationError):
            Schedule.model_validate({"id": "a", "cron": "0 * * * *", "suite": "smoke", **change})

    def test_ids_are_unique(self) -> None:
        one = {"id": "a", "cron": "0 * * * *", "suite": "smoke"}
        with pytest.raises(ValidationError):
            ScheduleFile.model_validate({"schedules": [one, one]})


# --- the scheduler's rules -------------------------------------------------------------------


def result(exit_code: int, **tests: VerdictStatus) -> SuiteResult:
    return SuiteResult.model_construct(
        exit_code=exit_code,
        tests=[TestVerdict.model_construct(test_id=k, status=v) for k, v in tests.items()],
    )


class Fake:
    def __init__(self, root: Path) -> None:
        self.root = root
        self.started: list[str] = []
        self.status_of: dict[str, RunStatus] = {}
        self.results: dict[str, SuiteResult] = {}
        self.refuse: str | None = None

    def start(self, schedule: Schedule) -> str:
        if self.refuse:
            raise RuntimeError(self.refuse)
        run_id = f"run-{len(self.started) + 1}"
        self.started.append(run_id)
        self.status_of[run_id] = "running"
        return run_id

    def finish(self, run_id: str, res: SuiteResult | None, status: RunStatus = "finished") -> None:
        self.status_of[run_id] = status
        if res is not None:
            self.results[run_id] = res

    def scheduler(self) -> Scheduler:
        return Scheduler(
            self.root,
            start=self.start,
            status=lambda r: self.status_of[r],
            result=lambda r: self.results.get(r),
        )


def schedule(root: Path, *, enabled: bool = True, gap_hours: int = 24) -> None:
    save_schedules(
        root,
        ScheduleFile(
            gap_hours=gap_hours,
            schedules=[Schedule(id="smoke", cron="0 * * * *", suite="smoke", enabled=enabled)],
        ),
    )


class TestScheduler:
    def test_nothing_scheduled_writes_nothing(self, tmp_path: Path) -> None:
        Fake(tmp_path).scheduler().tick(T0)
        assert not (tmp_path / STATE_DIR).exists()

    def test_no_back_fill_then_one_run_per_slot(self, tmp_path: Path) -> None:
        schedule(tmp_path)
        fake = Fake(tmp_path)
        fake.scheduler().tick(T0)  # first sight: nothing is owed for the past
        assert fake.started == []
        fake.scheduler().tick(T0 + timedelta(minutes=31))  # 08:00 slot
        assert fake.started == ["run-1"]
        assert (tmp_path / STATE_DIR / ".gitignore").read_text() == "*\n"

    def test_missed_slots_run_once(self, tmp_path: Path) -> None:
        schedule(tmp_path)
        fake = Fake(tmp_path)
        fake.scheduler().tick(T0)
        fake.scheduler().tick(T0 + timedelta(hours=10))  # ten slots missed
        assert fake.started == ["run-1"]

    def test_overlap_is_said_not_dropped(self, tmp_path: Path) -> None:
        schedule(tmp_path)
        fake = Fake(tmp_path)
        fake.scheduler().tick(T0)
        fake.scheduler().tick(T0 + timedelta(hours=1))
        state = fake.scheduler().tick(T0 + timedelta(hours=2))
        assert fake.started == ["run-1"]
        assert state.events[-1].kind == "skipped_previous_running"
        assert state.events[-1].run_id == "run-1"

    def test_a_regression_is_judged_against_judged(self, tmp_path: Path) -> None:
        schedule(tmp_path)
        fake = Fake(tmp_path)
        fake.scheduler().tick(T0)
        fake.scheduler().tick(T0 + timedelta(hours=1))
        fake.finish("run-1", result(0, a=P, b=P, c=S))
        fake.scheduler().tick(T0 + timedelta(hours=2))
        fake.finish("run-2", result(1, a=F, b=P, c=F))
        state = fake.scheduler().tick(T0 + timedelta(hours=2, minutes=5))
        [alert] = state.alerts
        assert alert.kind == "agent_regression"
        assert (alert.count, alert.of, alert.scenarios) == (1, 2, ["a"])  # c was never judged
        assert (alert.run_id, alert.baseline_run_id) == ("run-2", "run-1")

    def test_a_harness_outage_is_a_gap_never_a_regression(self, tmp_path: Path) -> None:
        schedule(tmp_path, gap_hours=3)
        fake = Fake(tmp_path)
        fake.scheduler().tick(T0)
        fake.scheduler().tick(T0 + timedelta(hours=1))
        fake.finish("run-1", result(0, a=P))
        fake.scheduler().tick(T0 + timedelta(hours=2))
        fake.finish("run-2", result(3, a=S))  # the harness broke
        state = fake.scheduler().tick(T0 + timedelta(hours=3))
        assert not state.alerts
        fake.finish("run-3", None, status="failed")
        for h in (4, 5, 6):
            state = fake.scheduler().tick(T0 + timedelta(hours=h))
            for r in fake.started:
                if fake.status_of[r] == "running":
                    fake.finish(r, None, status="failed")
        [alert] = state.alerts  # once, not once per tick
        assert alert.kind == "monitoring_gap"
        assert "no fully judged scheduled run" in alert.message

    def test_a_refused_start_is_history_and_becomes_a_gap(self, tmp_path: Path) -> None:
        schedule(tmp_path, gap_hours=2)
        fake = Fake(tmp_path)
        fake.refuse = "no target"
        fake.scheduler().tick(T0)
        state = fake.scheduler().tick(T0 + timedelta(hours=1))
        assert state.events[-1].kind == "refused" and state.events[-1].detail == "no target"
        state = fake.scheduler().tick(T0 + timedelta(hours=3))
        assert [a.kind for a in state.alerts] == ["monitoring_gap"]
        assert "refused (no target)" in state.alerts[0].message

    def test_paused_owes_nothing(self, tmp_path: Path) -> None:
        schedule(tmp_path, enabled=False, gap_hours=1)
        fake = Fake(tmp_path)
        fake.scheduler().tick(T0)
        state = fake.scheduler().tick(T0 + timedelta(hours=5))
        assert fake.started == [] and state.alerts == []
        schedule(tmp_path, gap_hours=1)  # resumed: from now, not from five hours ago
        fake.scheduler().tick(T0 + timedelta(hours=5, minutes=10))
        assert fake.started == []

    def test_a_lost_run_is_said(self, tmp_path: Path) -> None:
        schedule(tmp_path)
        fake = Fake(tmp_path)
        fake.scheduler().tick(T0)
        fake.scheduler().tick(T0 + timedelta(hours=1))
        fake.finish("run-1", None, status="lost")
        state = fake.scheduler().tick(T0 + timedelta(hours=1, minutes=1))
        assert state.events[-1].kind == "lost" and state.events[-1].exit_code == 3

    def test_unreadable_state_starts_over(self, tmp_path: Path) -> None:
        schedule(tmp_path)
        (tmp_path / STATE_DIR).mkdir()
        (tmp_path / STATE_DIR / "schedule-state.json").write_text("{")
        assert load_state(tmp_path).events == []

    def test_regressions_count_only_both_judged(self) -> None:
        worse, both = regressions(result(0, a=P, b=S), result(1, a=F, b=F, c=F))
        assert (worse, both) == (["a"], 1)


# --- the console -----------------------------------------------------------------------------


@pytest.fixture
def writable(tmp_path: Path) -> Path:
    cat = tmp_path / "cat"
    shutil.copytree(catalogue_dir(), cat)
    return cat


def _app(cat: Path, tmp_path: Path, **kw: object) -> httpx.AsyncClient:
    settings = Settings(_env_file=None, reports_dir=str(tmp_path / "r"), allowed_hosts="127.0.0.1")
    app = create_app(
        settings=settings, catalogue=cat, profile=cat / "profile.yaml", token=TOKEN, **kw
    )  # type: ignore[arg-type]
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=BASE, headers=AUTH)


class TestRoutes:
    async def test_save_and_read_back(self, writable: Path, tmp_path: Path) -> None:
        async with _app(writable, tmp_path) as client:
            r = await client.put(
                "/api/v1/schedules",
                json={
                    "gapHours": 12,
                    "schedules": [{"id": "nightly", "cron": "0  2 * * *", "suite": "smoke"}],
                },
            )
            assert r.status_code == 200, r.text
            out = r.json()
            assert out["gapHours"] == 12
            [row] = out["schedules"]
            assert row["cron"] == "0 2 * * *" and row["nextRunAt"] and row["enabled"]
            assert "smoke" in out["suites"]
            history = (await client.get("/api/v1/schedules/history")).json()
        assert history == {"events": [], "alerts": []}
        assert "nightly" in (writable / "schedules.yaml").read_text()

    @pytest.mark.parametrize(
        ("entry", "code"),
        [
            ({"id": "x", "cron": "0 2 * *", "suite": "smoke"}, "SCHEDULE_INVALID"),
            ({"id": "x", "cron": "0 2 * * *", "suite": "nope"}, "UNKNOWN_SUITE"),
        ],
    )
    async def test_refused(
        self, writable: Path, tmp_path: Path, entry: dict[str, str], code: str
    ) -> None:
        async with _app(writable, tmp_path) as client:
            r = await client.put("/api/v1/schedules", json={"schedules": [entry]})
        assert r.status_code == 422 and r.json()["code"] == code
        assert not (writable / "schedules.yaml").exists()

    async def test_allow_commit_is_not_a_field(self, writable: Path, tmp_path: Path) -> None:
        entry = {"id": "x", "cron": "0 2 * * *", "suite": "smoke", "allowCommit": True}
        async with _app(writable, tmp_path) as client:
            r = await client.put("/api/v1/schedules", json={"schedules": [entry]})
        assert r.status_code == 422

    async def test_the_demo_is_read_only(self, tmp_path: Path) -> None:
        async with _app(catalogue_dir(), tmp_path, read_only=True) as client:
            entry = {"id": "x", "cron": "0 2 * * *", "suite": "smoke"}
            r = await client.put("/api/v1/schedules", json={"schedules": [entry]})
            assert r.status_code == 409
            got = (await client.get("/api/v1/schedules")).json()
        assert got["schedules"] == []


async def test_a_scheduled_run_runs_and_is_listed(writable: Path, tmp_path: Path) -> None:
    """End to end: a slot comes due, the demo agent is run through the console's own start,
    the run finishes and is listed as started by its schedule."""
    settings = Settings(_env_file=None, reports_dir=str(tmp_path / "r"), allowed_hosts="127.0.0.1")
    schedule(writable)
    async with run_agent() as url:
        ctx = ServerContext(
            settings=settings,
            store=FileStore(settings.reports_dir),
            catalogue=writable,
            profile=None,
            profile_path=writable / "profile.yaml",
            target=url,
        )
        from opseval.catalogue import load_profile

        ctx.profile = load_profile(writable / "profile.yaml")
        thread = SchedulerThread(ctx)
        thread.tick(T0)
        state = thread.tick(T0 + timedelta(hours=1))
        [run_id] = state.running.values()
        for _ in range(200):
            if thread.status(run_id) != "running":
                break
            await asyncio.sleep(0.1)
        state = thread.tick(T0 + timedelta(hours=1, minutes=1))
    assert [e.kind for e in state.events] == ["started", "finished"]
    assert state.events[-1].exit_code == 0
    assert state.last_judged["smoke"] == run_id
    thread.stop()
    async with _app(writable, tmp_path) as client:
        runs = (await client.get("/api/v1/runs")).json()
    assert [r["schedule"] for r in runs if r["id"] == run_id] == ["smoke"]


def test_one_process_schedules_a_catalogue(writable: Path, tmp_path: Path) -> None:
    settings = Settings(_env_file=None, reports_dir=str(tmp_path / "r"))
    schedule(writable)

    def thread() -> SchedulerThread:
        return SchedulerThread(
            ServerContext(
                settings=settings, store=FileStore(settings.reports_dir), catalogue=writable
            )
        )

    first, second = thread(), thread()
    first.tick(T0)
    second.tick(T0)
    assert second.state == "elsewhere"
    first.stop()
    second.tick(T0)  # the lock is free again: this one takes over
    assert second.state == "running"
    second.stop()


def test_scheduler_states_without_a_catalogue_or_on_the_demo(tmp_path: Path) -> None:
    settings = Settings(_env_file=None, reports_dir=str(tmp_path / "r"))
    store = FileStore(settings.reports_dir)
    none = SchedulerThread(ServerContext(settings=settings, store=store))
    none.start()
    assert none.state == "no_catalogue"
    demo = SchedulerThread(
        ServerContext(settings=settings, store=store, catalogue=catalogue_dir(), read_only=True)
    )
    demo.start()
    assert demo.state == "read_only"
    off = Settings(_env_file=None, reports_dir=str(tmp_path / "r"), scheduler=False)
    stopped = SchedulerThread(ServerContext(settings=off, store=store, catalogue=tmp_path))
    stopped.start()
    assert stopped.state == "off"
