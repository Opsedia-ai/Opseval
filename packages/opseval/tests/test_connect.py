# SPDX-License-Identifier: Apache-2.0
"""Connecting the agent and editing settings from the console (ADR-0067).

The one-turn test runs the real driver over the real transport against a real agent, and keeps
the core rule: no reply in time is the agent's, a refused host or a lost connection never is.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

import httpx
import pytest
import yaml
from fastapi import FastAPI

from opseval.config import Settings
from opseval.demo import catalogue_dir
from opseval.demo.loopback import Request, Response, serve_http
from opseval.demo.refund_agent import run_agent
from opseval.scaffold import scaffold
from opseval.server import create_app

from .test_server import AUTH, BASE, TOKEN, connect

AGENT = "/api/v1/agent"
DEMO_PROFILE = (catalogue_dir() / "profile.yaml").read_text(encoding="utf-8")


def _settings(tmp_path: Path, **kw: Any) -> Settings:
    kw.setdefault("allowed_hosts", "127.0.0.1")
    return Settings(_env_file=tmp_path / ".env", reports_dir=str(tmp_path / "r"), **kw)


def _app(tmp_path: Path, settings: Settings | None = None, **kw: Any) -> tuple[FastAPI, Path]:
    cat = tmp_path / "cat"
    if not cat.exists():
        shutil.copytree(catalogue_dir(), cat)
    app = create_app(
        settings=settings or _settings(tmp_path),
        catalogue=cat,
        profile=cat / "profile.yaml",
        token=TOKEN,
        **kw,
    )
    return app, cat


def _client(app: FastAPI) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=BASE, headers=AUTH)


def _test_body(target: str, transport: str = "websocket", **kw: Any) -> dict[str, Any]:
    return {"transport": transport, "target": target, "profileYaml": DEMO_PROFILE, **kw}


# --- what the console is connected to ------------------------------------------------------


def test_no_connection_yet_says_so(tmp_path: Path) -> None:
    app, _ = _app(tmp_path)
    out = connect(app).get(AGENT).json()
    assert out["transport"] is None and out["target"] is None and out["source"] == "none"
    assert out["writable"] is True and out["profileFile"] == "profile.yaml"
    assert out["profileYaml"] == DEMO_PROFILE and out["scenarioCount"] > 0
    assert {t["name"] for t in out["transports"]} >= {"openai-chat", "http-json", "websocket"}


def test_a_serve_target_is_named_as_the_source_and_never_shows_credentials(
    tmp_path: Path,
) -> None:
    app, _ = _app(tmp_path, target="wss://u:pw@agent.example.com/ws?key=abc")
    out = connect(app).get(AGENT).json()
    assert out["source"] == "serve_flag" and out["transport"] == "websocket"
    assert out["target"] == "wss://agent.example.com/ws"


def test_an_agent_file_is_read_at_start(tmp_path: Path) -> None:
    cat = tmp_path / "cat"
    shutil.copytree(catalogue_dir(), cat)
    (cat / "agent.yaml").write_text(
        "transport: http-json\ntarget: https://agent.example.com/chat\n", "utf-8"
    )
    app, _ = _app(tmp_path)
    out = connect(app).get(AGENT).json()
    assert (out["source"], out["transport"]) == ("agent_file", "http-json")


def test_a_broken_agent_file_is_named_not_used(tmp_path: Path) -> None:
    cat = tmp_path / "cat"
    shutil.copytree(catalogue_dir(), cat)
    (cat / "agent.yaml").write_text("transport: websocket\ntarget: https://x.test/\n", "utf-8")
    app, _ = _app(tmp_path)
    out = connect(app).get(AGENT).json()
    assert out["target"] is None and "ws://" in out["problems"][0]


# --- the quick setup -----------------------------------------------------------------------


def test_the_openai_chat_draft_loads_and_carries_the_model(tmp_path: Path) -> None:
    app, _ = _app(tmp_path)
    out = (
        connect(app)
        .post(
            f"{AGENT}/draft",
            json={"transport": "openai-chat", "name": "support-bot", "model": "gpt-x"},
        )
        .json()
    )
    assert out["problems"] == []
    doc = yaml.safe_load(out["yaml"])
    assert doc["name"] == "support-bot" and doc["transport_options"] == {"model": "gpt-x"}


def test_an_http_draft_maps_the_reply_fields(tmp_path: Path) -> None:
    app, _ = _app(tmp_path)
    out = (
        connect(app)
        .post(
            f"{AGENT}/draft",
            json={
                "transport": "http-json",
                "name": "bot",
                "requestTemplate": '{"message": "{text}", "channel": "web"}',
                "textField": "answer",
                "kindField": "",
                "sessionIdField": "conversation_id",
            },
        )
        .json()
    )
    assert out["problems"] == []
    doc = yaml.safe_load(out["yaml"])
    assert doc["user_message_frame"] == {"message": "{text}", "channel": "web"}
    assert doc["text_field"] == "answer" and doc["session_id_field"] == "conversation_id"
    assert doc["kinds"] == {}


@pytest.mark.parametrize("template", ['{"message": "hi"}', "not json", '["{text}"]'])
def test_a_request_template_without_the_words_is_refused(tmp_path: Path, template: str) -> None:
    app, _ = _app(tmp_path)
    r = connect(app).post(
        f"{AGENT}/draft",
        json={"transport": "http-json", "name": "bot", "requestTemplate": template},
    )
    assert r.status_code == 422 and r.json()["code"] == "INVALID_REQUEST_TEMPLATE"


# --- the one-turn test, against real agents ------------------------------------------------


async def test_the_reference_agent_answers_and_its_words_are_read(tmp_path: Path) -> None:
    app, _ = _app(tmp_path)
    async with run_agent() as url, _client(app) as client:
        out = (await client.post(f"{AGENT}/test", json=_test_body(url))).json()
    assert out["status"] == "ok", out
    assert out["reply"] and out["latencyMs"] is not None
    assert any(f["direction"] == "sent" for f in out["frames"])


async def _http_agent(request: Request) -> Response:
    body = json.loads(request.body)
    reply = {"answer": f"You said: {body['message']}", "conversation_id": "c-1"}
    return Response(status=200, body=json.dumps(reply).encode(), content_type="application/json")


async def test_a_reply_the_profile_cannot_read_gets_a_hint(tmp_path: Path) -> None:
    app, _ = _app(tmp_path)
    profile = "name: bot\nuser_message_frame: {message: '{text}'}\ntext_field: text\n"
    async with serve_http(_http_agent) as url, _client(app) as client:
        out = (
            await client.post(
                f"{AGENT}/test",
                json={"transport": "http-json", "target": url, "profileYaml": profile},
            )
        ).json()
    assert out["status"] == "unread", out
    assert "'text'" in out["hint"] and "answer" in out["hint"]
    assert out["frames"][-1]["fields"] == ["answer", "conversation_id"]


async def test_the_fixed_profile_reads_the_same_reply(tmp_path: Path) -> None:
    app, _ = _app(tmp_path)
    profile = "name: bot\nuser_message_frame: {message: '{text}'}\ntext_field: answer\n"
    async with serve_http(_http_agent) as url, _client(app) as client:
        out = (
            await client.post(
                f"{AGENT}/test",
                json={
                    "transport": "http-json",
                    "target": url,
                    "profileYaml": profile,
                    "message": "ping",
                },
            )
        ).json()
    assert out["status"] == "ok" and out["reply"] == "You said: ping"


async def test_a_host_not_allowed_is_a_config_error_and_nothing_is_sent(tmp_path: Path) -> None:
    app, _ = _app(tmp_path, settings=_settings(tmp_path, allowed_hosts=""))
    async with _client(app) as client:
        out = (await client.post(f"{AGENT}/test", json=_test_body("ws://127.0.0.1:9"))).json()
    assert out["status"] == "config_error" and out["frames"] == []
    assert "Allowed hosts" in out["hint"]


async def test_a_refused_connection_is_unreachable_never_the_agents_fault(
    tmp_path: Path,
) -> None:
    app, _ = _app(tmp_path)
    async with _client(app) as client:
        out = (await client.post(f"{AGENT}/test", json=_test_body("ws://127.0.0.1:9"))).json()
    assert out["status"] == "unreachable" and "not judged" in out["message"]


async def test_an_agent_that_never_answers_is_no_reply(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from opseval.server import connect as connect_mod

    monkeypatch.setattr(connect_mod, "TEST_TURN_SECONDS", 0.5)

    async def silent(_: Request) -> Response:
        return Response(status=200, body=b"[]", content_type="application/json")

    profile = "name: bot\nuser_message_frame: {message: '{text}'}\n"
    app, _ = _app(tmp_path)
    async with serve_http(silent) as url, _client(app) as client:
        out = (
            await client.post(
                f"{AGENT}/test",
                json={"transport": "http-json", "target": url, "profileYaml": profile},
            )
        ).json()
    assert out["status"] == "no_reply" and out["latencyMs"] is None


async def test_an_error_frame_is_the_agents_error(tmp_path: Path) -> None:
    async def failing(_: Request) -> Response:
        body = json.dumps({"type": "error", "text": "boom"}).encode()
        return Response(status=200, body=body, content_type="application/json")

    profile = (
        "name: bot\nuser_message_frame: {message: '{text}'}\n"
        "kinds: {error: error, message: message}\n"
    )
    app, _ = _app(tmp_path)
    async with serve_http(failing) as url, _client(app) as client:
        out = (
            await client.post(
                f"{AGENT}/test",
                json={"transport": "http-json", "target": url, "profileYaml": profile},
            )
        ).json()
    assert out["status"] == "agent_error"


async def test_a_profile_that_does_not_load_is_a_config_error(tmp_path: Path) -> None:
    app, _ = _app(tmp_path)
    async with _client(app) as client:
        out = (
            await client.post(
                f"{AGENT}/test",
                json=_test_body("ws://127.0.0.1:9", profileYaml="name: x\nnot_a_field: 1\n"),
            )
        ).json()
    assert out["status"] == "config_error" and "not_a_field" in out["message"]


def test_a_mismatched_scheme_is_refused(tmp_path: Path) -> None:
    app, _ = _app(tmp_path)
    r = connect(app).post(f"{AGENT}/test", json=_test_body("https://x.test/", "websocket"))
    assert r.status_code == 422 and r.json()["code"] == "INVALID_CONNECTION"


# --- saving --------------------------------------------------------------------------------


async def test_saving_writes_both_files_and_runs_use_them(tmp_path: Path) -> None:
    app, cat = _app(tmp_path)
    async with run_agent() as url, _client(app) as client:
        r = await client.put(AGENT, json=_test_body(url))
        assert r.status_code == 200, r.text
        out = r.json()
        assert out["agent"]["source"] == "agent_file" and out["warnings"] == []
        saved = yaml.safe_load((cat / "agent.yaml").read_text("utf-8"))
        assert saved == {"schema": "opseval/v1", "transport": "websocket", "target": url}
        # A run started with no target goes to the saved agent.
        started = await client.post("/api/v1/runs", json={"suite": "smoke", "repeats": 1})
        assert started.status_code == 202, started.text
        assert url in started.json()["message"]


def test_a_profile_that_drops_a_checkpoint_warns_that_scenarios_break(tmp_path: Path) -> None:
    app, cat = _app(tmp_path)
    profile = "name: bot\nuser_message_frame: {type: user_message, text: '{text}'}\n"
    out = (
        connect(app)
        .put(
            AGENT,
            json={
                "transport": "http-json",
                "target": "http://127.0.0.1:9/",
                "profileYaml": profile,
            },
        )
        .json()
    )
    assert "no longer load" in out["warnings"][0]
    assert (cat / "profile.yaml").read_text("utf-8") == profile


def test_an_invalid_profile_is_never_written(tmp_path: Path) -> None:
    app, cat = _app(tmp_path)
    r = connect(app).put(AGENT, json=_test_body("ws://127.0.0.1:9", profileYaml="name: [x"))
    assert r.status_code == 422
    assert (cat / "profile.yaml").read_text("utf-8") == DEMO_PROFILE
    assert not (cat / "agent.yaml").exists()


def test_the_demo_catalogue_cannot_be_reconnected(tmp_path: Path) -> None:
    app = create_app(
        settings=_settings(tmp_path),
        catalogue=catalogue_dir(),
        profile=catalogue_dir() / "profile.yaml",
        token=TOKEN,
        read_only=True,
    )
    r = connect(app).put(AGENT, json=_test_body("ws://127.0.0.1:9"))
    assert r.status_code == 409 and r.json()["code"] == "READ_ONLY_CATALOGUE"


def test_an_init_catalogue_connects_an_openai_agent(tmp_path: Path) -> None:
    cat = tmp_path / "mine"
    scaffold(cat)
    app = create_app(
        settings=_settings(tmp_path), catalogue=cat, profile=cat / "profile.yaml", token=TOKEN
    )
    client = connect(app)
    draft = client.post(
        f"{AGENT}/draft", json={"transport": "openai-chat", "name": "my-agent"}
    ).json()
    out = client.put(
        AGENT,
        json={
            "transport": "openai-chat",
            "target": "https://agent.example.com/v1",
            "profileYaml": draft["yaml"],
        },
    ).json()
    assert out["agent"]["transport"] == "openai-chat" and out["warnings"] == []


# --- settings ------------------------------------------------------------------------------


def test_settings_never_return_a_secret(tmp_path: Path) -> None:
    app, _ = _app(tmp_path, settings=_settings(tmp_path, judge_api_key="sk-very-secret"))
    out = connect(app).get("/api/v1/settings").json()
    rows = {r["key"]: r for r in out["settings"]}
    assert rows["OPSEVAL_JUDGE_API_KEY"] == {**rows["OPSEVAL_JUDGE_API_KEY"], "value": None}
    assert rows["OPSEVAL_JUDGE_API_KEY"]["isSet"] is True
    assert "sk-very-secret" not in json.dumps(out)
    assert out["file"] == str((tmp_path / ".env").resolve())


def test_saving_settings_writes_the_env_file_and_applies_them(tmp_path: Path) -> None:
    (tmp_path / ".env").write_text("# mine\nOPSEVAL_JUDGE_MODEL=old\nOTHER=1\n", "utf-8")
    settings = _settings(tmp_path)
    app, _ = _app(tmp_path, settings=settings)
    r = connect(app).put(
        "/api/v1/settings",
        json={
            "values": {
                "OPSEVAL_JUDGE_MODEL": "judge-2",
                "OPSEVAL_JUDGE_API_KEY": 'sk-"quoted"',
                "OPSEVAL_ALLOWED_HOSTS": "127.0.0.1,api.example.com",
            }
        },
    )
    assert r.status_code == 200, r.text
    text = (tmp_path / ".env").read_text("utf-8")
    assert text.startswith("# mine\n") and "OTHER=1" in text and "old" not in text
    assert oct((tmp_path / ".env").stat().st_mode & 0o777) == "0o600"
    assert settings.judge_model == "judge-2"
    assert settings.judge_api_key is not None
    assert settings.judge_api_key.get_secret_value() == 'sk-"quoted"'
    assert "api.example.com" in settings.allowlist()
    # The file reads back to the same values at the next start.
    again = Settings(_env_file=tmp_path / ".env")
    assert again.judge_api_key is not None
    assert again.judge_api_key.get_secret_value() == 'sk-"quoted"'


def test_clearing_a_setting_removes_it(tmp_path: Path) -> None:
    (tmp_path / ".env").write_text("OPSEVAL_JUDGE_MODEL=old\n", "utf-8")
    settings = _settings(tmp_path)
    app, _ = _app(tmp_path, settings=settings)
    connect(app).put("/api/v1/settings", json={"values": {"OPSEVAL_JUDGE_MODEL": ""}})
    assert "JUDGE_MODEL" not in (tmp_path / ".env").read_text("utf-8")
    assert settings.judge_model is None


@pytest.mark.parametrize(
    ("key", "value", "code"),
    [
        ("OPSEVAL_SERVE_TOKEN", "x", "SETTING_NOT_EDITABLE"),
        ("OPSEVAL_JUDGE_MODEL", "a\nOPSEVAL_ALLOWED_HOSTS=evil.test", "INVALID_SETTING"),
    ],
)
def test_settings_outside_the_list_or_with_new_lines_are_refused(
    tmp_path: Path, key: str, value: str, code: str
) -> None:
    app, _ = _app(tmp_path)
    r = connect(app).put("/api/v1/settings", json={"values": {key: value}})
    assert r.status_code == 422 and r.json()["code"] == code
    assert not (tmp_path / ".env").exists()


def test_a_setting_from_the_environment_is_not_saved_and_ignored(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("OPSEVAL_JUDGE_MODEL", "from-env")
    app, _ = _app(tmp_path)
    client = connect(app)
    rows = {r["key"]: r for r in client.get("/api/v1/settings").json()["settings"]}
    assert rows["OPSEVAL_JUDGE_MODEL"]["fromEnvironment"] is True
    r = client.put("/api/v1/settings", json={"values": {"OPSEVAL_JUDGE_MODEL": "x"}})
    assert r.status_code == 409 and r.json()["code"] == "SET_IN_ENVIRONMENT"


def test_no_env_file_means_settings_cannot_be_saved(tmp_path: Path) -> None:
    settings = Settings(_env_file=None, reports_dir=str(tmp_path / "r"))
    app, _ = _app(tmp_path, settings=settings)
    r = connect(app).put("/api/v1/settings", json={"values": {"OPSEVAL_JUDGE_MODEL": "x"}})
    assert r.status_code == 409 and r.json()["code"] == "SETTINGS_READ_ONLY"


async def test_an_llm_test_without_settings_says_what_to_set(tmp_path: Path) -> None:
    app, _ = _app(tmp_path)
    async with _client(app) as client:
        out = (await client.post("/api/v1/settings/test-llm", json={"role": "judge"})).json()
    assert out["ok"] is False and "OPSEVAL_JUDGE_BASE_URL" in out["detail"]


# --- opseval run reads agent.yaml ----------------------------------------------------------


def test_run_without_a_target_uses_the_agent_file(tmp_path: Path) -> None:
    from typer.testing import CliRunner

    from opseval.cli import app as cli

    cat = tmp_path / "cat"
    shutil.copytree(catalogue_dir(), cat)
    result = CliRunner().invoke(cli, ["run", str(cat / "suites" / "smoke.yaml")])
    assert result.exit_code == 3 and "agent.yaml" in result.output
    (cat / "agent.yaml").write_text("transport: websocket\ntarget: ws://127.0.0.1:9\n", "utf-8")
    result = CliRunner().invoke(
        cli, ["run", str(cat / "suites" / "smoke.yaml"), "--transport", "http-json"]
    )
    assert result.exit_code == 3 and "agent.yaml says websocket" in result.output
