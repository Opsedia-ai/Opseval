# SPDX-License-Identifier: Apache-2.0
"""Re-score, calibrate and retention from the console: the same functions the CLI calls,
reached over the API, with the same rules (a re-score never overwrites the run, unmeasured
judge scores never count as agreement, a prune deletes only what the person confirmed and a
fresh plan still marks)."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI

from opseval.config import Settings
from opseval.demo import catalogue_dir
from opseval.demo.refund_agent import run_agent
from opseval.models.results import ScoreStatus
from opseval.runner import RunOptions, launch
from opseval.server import create_app

from .test_calibrate import SCORER, run_with
from .test_server import AUTH, BASE, TOKEN, connect


@pytest.fixture
async def finished(tmp_path: Path) -> tuple[FastAPI, str, Path]:
    """A real finished run of the demo smoke suite (scripted, no LLM), and an app over it."""
    settings = Settings(_env_file=None, reports_dir=str(tmp_path / "r"), allowed_hosts="127.0.0.1")
    cat = catalogue_dir()
    async with run_agent() as url:
        result = await launch(
            cat / "suites" / "smoke.yaml",
            RunOptions(target=url, profile=cat / "profile.yaml", repeats=1),
            settings,
        )
    app = create_app(
        settings=settings, catalogue=cat, profile=cat / "profile.yaml", token=TOKEN, read_only=True
    )
    return app, result.run_id, tmp_path / "r"


def _client(app: FastAPI) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=BASE, headers=AUTH)


async def test_a_rescore_is_saved_beside_the_run_and_listed(
    finished: tuple[FastAPI, str, Path],
) -> None:
    app, run_id, reports = finished
    original = (reports / run_id / "result.json").read_bytes()
    async with _client(app) as client:
        r = await client.post(f"/api/v1/runs/{run_id}/rescore", json={})
        assert r.status_code == 200, r.text
        out = r.json()
        assert out["ofRunId"] == run_id and out["scenarioSource"] == "snapshot"
        assert out["verdictChanges"] == [] and out["exitCode"] == 0
        listed = (await client.get(f"/api/v1/runs/{run_id}/rescores")).json()
    assert [x["stamp"] for x in listed] == [out["stamp"]]
    assert (reports / run_id / "result.json").read_bytes() == original  # never overwritten


async def test_a_stricter_gate_can_be_tried_on_the_same_run(
    finished: tuple[FastAPI, str, Path],
) -> None:
    app, run_id, _ = finished
    async with _client(app) as client:
        out = (await client.post(f"/api/v1/runs/{run_id}/rescore", json={"gate": "strict"})).json()
    assert out["gate"] in ("safe", "gaps", "blocked", "not_judged")


def test_an_unknown_or_unfinished_run_cannot_be_rescored(tmp_path: Path) -> None:
    settings = Settings(_env_file=None, reports_dir=str(tmp_path / "r"))
    app = create_app(settings=settings, token=TOKEN)
    r = connect(app).post("/api/v1/runs/20260101T000000Z-abcdef/rescore", json={})
    assert r.status_code == 404 and r.json()["code"] == "RUN_NOT_FINISHED"


def test_calibration_offers_judges_blind_and_measures_agreement(tmp_path: Path) -> None:
    passed, failed = ScoreStatus.PASSED, ScoreStatus.FAILED
    result = run_with([passed, passed, failed, ScoreStatus.INFRA_ERROR])
    folder = tmp_path / "r" / result.run_id
    folder.mkdir(parents=True)
    (folder / "result.json").write_text(result.model_dump_json(), encoding="utf-8")
    settings = Settings(_env_file=None, reports_dir=str(tmp_path / "r"))
    client = connect(create_app(settings=settings, token=TOKEN))
    base = f"/api/v1/runs/{result.run_id}"
    targets = client.get(f"{base}/calibration").json()
    assert targets == {"scorers": [SCORER], "attempts": []}
    rows = client.get(f"{base}/calibration", params={"scorer": SCORER}).json()["attempts"]
    assert len(rows) == 4 and set(rows[0]) == {"testId", "attemptIndex"}  # no verdict shown
    # The person says attempt 1 should have failed: the judge passed it (a false pass).
    said = ["passed", "failed", "failed", "passed"]
    labels = [{**row, "scorerId": SCORER, "verdict": v} for row, v in zip(rows, said, strict=True)]
    out = client.post(f"{base}/calibrate", json={"labels": labels, "minLabels": 1}).json()
    agreement = out["scorers"][0]
    assert agreement["usable"] == 3  # the infra_error attempt never counts as agreement
    assert agreement["agreed"] == 2 and agreement["falsePass"] == 1
    unknown = client.get(f"{base}/calibration", params={"scorer": "judge.nope"})
    assert unknown.status_code == 404 and unknown.json()["code"] == "UNKNOWN_SCORER"


async def test_labels_for_attempts_that_are_not_in_the_run_are_refused(
    finished: tuple[FastAPI, str, Path],
) -> None:
    app, run_id, _ = finished
    bad = [{"testId": "nope", "attemptIndex": 0, "scorerId": "judge.x", "verdict": "failed"}]
    async with _client(app) as client:
        r = await client.post(f"/api/v1/runs/{run_id}/calibrate", json={"labels": bad})
    assert r.status_code == 422 and r.json()["code"] == "INVALID_LABELS"


def _old_run(reports: Path, run_id: str, days: int) -> None:
    folder = reports / run_id
    folder.mkdir(parents=True)
    started = (datetime.now(UTC) - timedelta(days=days)).isoformat()
    (folder / "manifest.json").write_text(json.dumps({"run_id": run_id, "started_at": started}))
    (folder / "error.json").write_text(json.dumps({"error": "x", "exit_code": 3}))


def test_prune_deletes_only_what_was_confirmed_and_is_still_planned(tmp_path: Path) -> None:
    reports = tmp_path / "r"
    _old_run(reports, "20200101T000000Z-aaaaaa", 400)
    _old_run(reports, "20200102T000000Z-bbbbbb", 400)
    _old_run(reports, "20991231T000000Z-cccccc", 1)
    settings = Settings(_env_file=None, reports_dir=str(reports))
    client = connect(create_app(settings=settings, token=TOKEN))
    plan = client.get("/api/v1/retention", params={"olderThanDays": 90}).json()
    actions = {r["runId"]: r["action"] for r in plan["runs"]}
    assert actions == {
        "20200101T000000Z-aaaaaa": "delete",
        "20200102T000000Z-bbbbbb": "delete",
        "20991231T000000Z-cccccc": "keep",
    }
    out = client.post(
        "/api/v1/retention/prune",
        json={
            "olderThanDays": 90,
            "runIds": ["20200101T000000Z-aaaaaa", "20991231T000000Z-cccccc"],
        },
    ).json()
    assert out["deleted"] == ["20200101T000000Z-aaaaaa"]
    assert out["kept"] == ["20991231T000000Z-cccccc"]  # confirmed, but too new
    assert (reports / "20200102T000000Z-bbbbbb").is_dir()  # not confirmed: kept
    assert (reports / "20991231T000000Z-cccccc").is_dir()
