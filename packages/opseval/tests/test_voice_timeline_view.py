# SPDX-License-Identifier: Apache-2.0
"""The voice timeline on the run page: the record's own spans, events and metrics, served as
recorded. A record with no spans is "not recorded", never an empty call; a metric with no
value keeps its reason and is never 0."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from opseval.cli import app as cli
from opseval.config import Settings
from opseval.models.record import (
    NoiseInfo,
    RunRecord,
    TerminalState,
    VoiceEventRecord,
    VoiceMetric,
    VoiceSpan,
    VoiceTimeline,
)
from opseval.server import create_app
from opseval.server.views import voice_timeline

NOW = datetime(2026, 12, 16, tzinfo=UTC)


def record(voice: VoiceTimeline | None) -> RunRecord:
    return RunRecord(
        run_id="run-1",
        test_id="v-001",
        attempt_index=0,
        seed=1,
        target="ws://127.0.0.1:1",
        started_at=NOW,
        ended_at=NOW,
        terminal_state=TerminalState.GOAL_REACHED,
        voice=voice,
    )


def test_a_text_attempt_has_no_timeline() -> None:
    assert voice_timeline(record(None)) is None


def test_an_old_record_without_spans_is_not_recorded_never_empty() -> None:
    out = voice_timeline(record(VoiceTimeline(codec="pcm16", rate=16000)))
    assert out is not None
    assert out.spans is None and out.metrics is None and out.duration_ms is None


def test_spans_events_and_metrics_are_the_records_own() -> None:
    voice = VoiceTimeline(
        codec="mulaw",
        rate=8000,
        mode="duplex",
        events=(
            VoiceEventRecord(at_ms=50, kind="speech_start", speaker="caller"),
            VoiceEventRecord(at_ms=900, kind="barge_in", speaker="agent", detail="(turn 1)"),
            VoiceEventRecord(at_ms=950, kind="agent_heard", speaker="agent", detail="hi there"),
            VoiceEventRecord(at_ms=2000, kind="hangup", speaker="agent"),
        ),
        spans=(
            VoiceSpan(kind="speech", speaker="caller", start_ms=0, end_ms=400, turn=1),
            VoiceSpan(kind="harness", start_ms=400, end_ms=500, detail="stt"),
            VoiceSpan(kind="speech", speaker="agent", start_ms=600, end_ms=1200, turn=1),
            VoiceSpan(
                kind="speech", speaker="caller", start_ms=900, end_ms=1500, turn=2, barge_in=True
            ),
        ),
        metrics=(
            VoiceMetric(name="voice.turn_latency_ms", turn=1, value=200, unit="ms"),
            VoiceMetric(
                name="voice.barge_in_yield_ms",
                value=None,
                unit="ms",
                reason="NOT_MEASURABLE: the agent had already stopped",
            ),
        ),
        noise=NoiseInfo(generator="opseval-noise/1", kind="pink", snr_db=10, seed=3),
    )
    out = voice_timeline(record(voice))
    assert out is not None
    assert out.mode == "duplex" and out.duration_ms == 1500
    assert out.spans is not None and [x.speaker for x in out.spans] == [
        "caller",
        None,
        "agent",
        "caller",
    ]
    assert out.spans[3].barge_in and out.spans[1].detail == "stt"
    # Only the moments worth marking; speech starts and the agent's transcripts are the spans
    # and the conversation already.
    assert [e.kind for e in out.events] == ["barge_in", "hangup"]
    assert out.metrics is not None
    unmeasured = out.metrics[1]
    assert unmeasured.value is None and unmeasured.reason and "already stopped" in unmeasured.reason
    assert out.noise == "pink noise at 10 dB SNR"


def test_the_duplex_demo_serves_its_timeline(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("OPSEVAL_TELEMETRY", "false")
    reports = tmp_path / "runs"
    monkeypatch.setenv("OPSEVAL_REPORTS_DIR", str(reports))
    res = CliRunner().invoke(cli, ["demo", "--voice", "--duplex", "--repeats", "1"])
    assert res.exit_code == 0, res.output
    settings = Settings(reports_dir=str(reports), dotenv=False, _env_file=None)  # type: ignore[call-arg]
    client = TestClient(
        create_app(settings=settings, token="t" * 32),
        base_url="http://127.0.0.1:8000",
        headers={"Authorization": f"Bearer {'t' * 32}"},
    )
    (run,) = client.get("/api/v1/runs").json()
    detail = client.get(f"/api/v1/runs/{run['id']}").json()
    test = detail["tests"][0]
    attempt = client.get(f"/api/v1/runs/{run['id']}/attempts/{test['id']}/0").json()
    voice = attempt["voice"]
    assert voice["mode"] == "duplex"
    assert any(x["speaker"] == "agent" for x in voice["spans"])
    assert any(x["speaker"] == "caller" for x in voice["spans"])
    assert voice["metrics"] and voice["durationMs"] > 0
