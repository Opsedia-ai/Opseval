# SPDX-License-Identifier: Apache-2.0
"""Connecting the agent and editing settings from the console (ADR-0067).

Until now the one step every new user takes first, telling Opseval where the agent is and how
its frames look, was a hand-written ``profile.yaml`` plus ``opseval serve --target``. Here the
console does it:

- ``GET /agent`` says what the server is connected to, and where that came from.
- ``POST /agent/draft`` turns a few answers into profile YAML. The server writes the YAML and
  the loader judges it, as the scenario form does (ADR-0048); the browser computes nothing.
- ``POST /agent/test`` sends **one** customer turn over the real transport through the real
  :class:`~opseval.driver.Driver`, so the test sees exactly what a run would: handshake,
  redaction, the profile's reading of the reply. Its verdict keeps the core rule: no reply in
  time is the agent's (``no_reply``), a lost connection or a refused host never is
  (``unreachable``, ``config_error``).
- ``PUT /agent`` writes ``profile.yaml`` and ``agent.yaml`` after both load, and the runs the
  console starts use them at once.
- ``GET/PUT /settings`` edits a fixed list of settings (models, keys, allowed hosts) in the
  ``.env`` file the server reads. Secrets go in and never come out: they are reported as set
  or not set. A value set in the real environment wins over the file, so it is shown as such
  and refused, rather than saved and silently ignored at the next start.
"""

from __future__ import annotations

import json
import os
import re
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit, urlunsplit

import yaml
from pydantic import SecretStr, ValidationError

from opseval.catalogue import BUILTIN_PREFIX, load_connection, load_profile
from opseval.config import SECRET_FIELDS, Settings
from opseval.errors import ConfigError, HarnessError
from opseval.models.connection import CONNECTION_FILE, VOICE_TRANSPORT_NAMES, AgentConnection
from opseval.models.profile import FrameKind, SutProfile
from opseval.models.record import TerminalState
from opseval.server import schemas as s
from opseval.server.actions import ApiError, ServerContext

RAW_MAX = 4000
"""A test frame is shown cut at this many characters: enough to map fields, never a dump."""

TEST_TURN_SECONDS = 30.0
"""How long the one-turn test waits for the agent's answer."""

TRANSPORTS: tuple[s.TransportChoice, ...] = (
    s.TransportChoice(
        name="openai-chat",
        label="OpenAI-compatible chat",
        description="POST {target}/chat/completions with the conversation history. Most "
        "agent gateways, LangServe, LiteLLM and hosted assistants speak it.",
        schemes=["https", "http"],
        voice=False,
    ),
    s.TransportChoice(
        name="http-json",
        label="HTTP JSON",
        description="One POST per customer turn; the response body is the agent's reply "
        "(an object, or a list of frames).",
        schemes=["https", "http"],
        voice=False,
    ),
    s.TransportChoice(
        name="sse",
        label="HTTP streaming (SSE)",
        description="One POST per turn, answered as a Server-Sent Events stream.",
        schemes=["https", "http"],
        voice=False,
    ),
    s.TransportChoice(
        name="websocket",
        label="WebSocket",
        description="A long-lived socket carrying JSON frames both ways (handshake, "
        "checkpoints, results).",
        schemes=["wss", "ws"],
        voice=False,
    ),
    s.TransportChoice(
        name="audio-ws",
        label="Voice over WebSocket",
        description="A speaking agent: audio frames over a socket, through the voice bridge "
        "(needs TTS and STT settings).",
        schemes=["wss", "ws"],
        voice=True,
    ),
    s.TransportChoice(
        name="audio-http",
        label="Voice over HTTP",
        description="A speaking agent answering each spoken turn over HTTP (needs TTS and STT).",
        schemes=["https", "http"],
        voice=True,
    ),
)


def shown(url: str) -> str:
    """A URL as it may be displayed: never user-info or a query string (either can carry a
    token)."""
    parts = urlsplit(url)
    host = parts.hostname or ""
    if parts.port:
        host = f"{host}:{parts.port}"
    return urlunsplit((parts.scheme, host, parts.path, "", ""))


def _token_set(settings: Settings) -> bool:
    return settings.static_token is not None or bool(settings.credentials.strip())


def profile_from_text(text: str) -> tuple[SutProfile | None, list[str]]:
    """The profile YAML as the loader reads it, or the problems that stop it loading."""
    try:
        raw = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        mark = getattr(exc, "problem_mark", None)
        where = f"line {mark.line + 1}: " if mark is not None else ""
        return None, [f"{where}invalid YAML"]
    if not isinstance(raw, dict):
        return None, ["a profile must be a mapping (name:, kinds:, user_message_frame: …)"]
    try:
        return SutProfile.model_validate(raw), []
    except ValidationError as exc:
        return None, [
            f"{'.'.join(str(p) for p in err['loc']) or 'profile'}: {err['msg']}"
            for err in exc.errors()
        ]


def _connection(transport: str, target: str) -> AgentConnection:
    try:
        return AgentConnection(transport=transport, target=target)
    except ValidationError as exc:
        raise ApiError(
            422, "INVALID_CONNECTION", "; ".join(str(e["msg"]) for e in exc.errors())
        ) from exc


def _profile_file(ctx: ServerContext) -> Path | None:
    """The profile file inside the catalogue, or None for a built-in or an outside file."""
    if ctx.catalogue is None or ctx.profile_path is None:
        return None
    raw = str(ctx.profile_path)
    if raw.startswith(BUILTIN_PREFIX):
        return None
    path = Path(raw).resolve()
    try:
        path.relative_to(ctx.catalogue.resolve())
    except ValueError:
        return None
    return path


def _scenario_count(ctx: ServerContext, profile: SutProfile | None) -> tuple[int, int]:
    """(scenarios that load, files that do not) with ``profile``."""
    from opseval.server import views

    if ctx.catalogue is None or profile is None:
        return 0, 0
    found = views.load_scenarios(ctx.catalogue, profile)
    return len(found.scenarios), len(found.problems)


def agent(ctx: ServerContext) -> s.AgentOut:
    """What the console is connected to right now."""
    problems: list[str] = []
    source: s.AgentSource = "none"
    if ctx.catalogue is not None:
        try:
            if load_connection(ctx.catalogue) is not None:
                source = "agent_file"
        except ConfigError as exc:
            problems.append(str(exc))
    if source == "none" and ctx.target:
        source = "serve_flag"
    profile_file = _profile_file(ctx)
    text: str | None = None
    if profile_file is not None and profile_file.is_file():
        text = profile_file.read_text(encoding="utf-8")
    if ctx.profile is None and ctx.profile_path is not None:
        problems.append("the profile does not load: fix it here or in the file")
    loaded, _ = _scenario_count(ctx, ctx.profile)
    shown_file: str | None = None
    if profile_file is not None and ctx.catalogue is not None:
        shown_file = profile_file.relative_to(ctx.catalogue.resolve()).as_posix()
    elif ctx.profile_path is not None:
        shown_file = str(ctx.profile_path)
    return s.AgentOut(
        transport=ctx.transport if ctx.target else None,
        target=shown(ctx.target) if ctx.target else None,
        source=source,
        profile_file=shown_file,
        profile_yaml=text,
        profile_name=ctx.profile.name if ctx.profile else None,
        writable=not ctx.read_only and ctx.catalogue is not None,
        token_set=_token_set(ctx.settings),
        transports=list(TRANSPORTS),
        scenario_count=loaded,
        problems=problems,
    )


# --- the quick setup -----------------------------------------------------------------------


def _request_frame(template: str) -> dict[str, Any]:
    try:
        frame = json.loads(template)
    except json.JSONDecodeError as exc:
        raise ApiError(
            422, "INVALID_REQUEST_TEMPLATE", f"the request template is not JSON: {exc.msg}"
        ) from exc
    if not isinstance(frame, dict):
        raise ApiError(422, "INVALID_REQUEST_TEMPLATE", "the request template must be an object")
    if "{text}" not in json.dumps(frame):
        raise ApiError(
            422,
            "INVALID_REQUEST_TEMPLATE",
            'the request template needs "{text}" where the customer\'s words go',
        )
    return frame


def draft(body: s.AgentDraftIn) -> s.AgentDraftOut:
    """Profile YAML for the answers given. Writes nothing."""
    doc: dict[str, Any] = {"name": body.name}
    if body.description:
        doc["description"] = body.description
    if body.sut_model:
        doc["sut_model"] = body.sut_model
    if body.transport == "openai-chat":
        # The built-in profile's reading of the transport's own canonical frames: the
        # transport turns each completion into {type: message, text, data: {tool_calls}}.
        doc |= {
            "kind_field": "type",
            "kinds": {"message": "message", "error": "error"},
            "session_id_field": None,
            "text_field": "text",
            "phase_field": None,
            "data_field": "data",
            "tool_calls_field": "tool_calls",
            "turn_end_field": "expects_reply",
            "user_message_frame": {"type": "user_message", "text": "{text}"},
        }
        options: dict[str, Any] = {"model": body.model}
        if body.system_prompt:
            options["system_prompt"] = body.system_prompt
        doc["transport_options"] = options
    else:
        kinds: dict[str, str] = {}
        if body.kind_field:
            if body.message_kind:
                kinds[body.message_kind] = "message"
            if body.error_kind:
                kinds[body.error_kind] = "error"
        doc |= {
            "kind_field": body.kind_field or "type",
            "kinds": kinds,
            "session_id_field": body.session_id_field or None,
            "text_field": body.text_field,
            "phase_field": None,
            "turn_end_field": body.turn_end_field or None,
            "turn_quiet_ms": body.turn_quiet_ms,
            "user_message_frame": _request_frame(body.request_template),
        }
        if not body.kind_field:
            doc["kinds"] = {}
    text = (
        "# SUT profile written by the console's Connect page (ADR-0067). Edit freely: the\n"
        "# loader checks it on every save. Reference: docs/guide/profile.md\n"
        + yaml.safe_dump(doc, sort_keys=False, allow_unicode=True)
    )
    _, problems = profile_from_text(text)
    return s.AgentDraftOut(yaml=text, problems=problems)


# --- the one-turn test ---------------------------------------------------------------------


def _test_scenario(message: str) -> Any:
    from opseval.models.scenario import Scenario

    return Scenario.model_validate(
        {
            "id": "connection-test",
            "name": "Connection test",
            "goal": "Check that the agent answers one message and its reply can be read.",
            "persona": {"role": "A person checking the connection."},
            "conversation": {
                "scripted_turns": [message],
                "max_turns": 1,
                "stop_at": "goal_reached",
            },
            "execution": {
                "repeats": 1,
                "turn_timeout_seconds": TEST_TURN_SECONDS,
                "attempt_timeout_seconds": TEST_TURN_SECONDS * 2,
            },
        }
    )


def _frame_out(frame: Any) -> s.AgentFrame:
    raw = json.dumps(frame.payload, ensure_ascii=False, default=str)
    fields = sorted(frame.payload) if isinstance(frame.payload, dict) else []
    return s.AgentFrame(
        direction=frame.direction,
        kind=frame.kind.value,
        text=frame.text if frame.text and frame.text.strip() else None,
        raw=raw if len(raw) <= RAW_MAX else raw[:RAW_MAX] + "…",
        fields=[str(f) for f in fields][:50],
    )


def _hint(profile: SutProfile, received: list[Any]) -> str | None:
    """What to change when frames came back but the profile read no words from them."""
    payloads = [f.payload for f in received if isinstance(f.payload, dict)]
    if not payloads:
        return "the agent's reply was not a JSON object; the profile reads JSON objects"
    first = payloads[0]
    texty = [k for k, v in first.items() if isinstance(v, str) and len(v) > 1]
    where = f" It has these text fields: {', '.join(texty)}." if texty else ""
    if profile.text_field not in first:
        return (
            f"the reply has no {profile.text_field!r} field, which the profile reads the "
            f"agent's words from.{where} Set the reply text field to the one holding the words."
        )
    return (
        f"the reply's {profile.text_field!r} field holds no words.{where}"
        " Check the reply text field and the message kind."
    )


async def test(ctx: ServerContext, body: s.AgentTestIn) -> s.AgentTestOut:
    """Send one customer turn to the agent and say what came back (writes nothing)."""
    from opseval.driver import Driver
    from opseval.preflight import probe_target
    from opseval.runner import RunOptions, build_transport_factory
    from opseval.simulator import ScriptedSimulator

    connection = _connection(body.transport, body.target)
    profile, problems = profile_from_text(body.profile_yaml)
    if profile is None:
        return s.AgentTestOut(
            status="config_error",
            message="the profile does not load: " + "; ".join(problems[:5]),
            latency_ms=None,
            reply=None,
            frames=[],
            hint=None,
        )
    settings = ctx.settings
    if body.token:
        settings = settings.model_copy(update={"static_token": SecretStr(body.token)})
    if connection.transport in VOICE_TRANSPORT_NAMES:
        # Speaking to a voice agent takes TTS and STT; the test proves the address answers.
        try:
            from opseval.preflight import _check_target_allowed

            _check_target_allowed(connection.target, settings)
        except ConfigError as exc:
            return _config_error(str(exc))
        check = await probe_target(connection.target, connection.transport)
        ok = check.status.value == "ok"
        return s.AgentTestOut(
            status="reachable" if ok else "unreachable",
            message=(
                f"{shown(connection.target)} {check.detail}. A voice agent is spoken to by a "
                "run, which needs the TTS and STT settings."
                if ok
                else f"could not reach {shown(connection.target)}: {check.detail}"
            ),
            latency_ms=None,
            reply=None,
            frames=[],
            hint=None,
        )
    try:
        factory = build_transport_factory(
            RunOptions(target=connection.target, transport=connection.transport), settings
        )
        transport = factory(profile, None)
    except ConfigError as exc:
        return _config_error(str(exc))
    scenario = _test_scenario(body.message)
    driver = Driver(
        scenario=scenario,
        profile=profile,
        transport=transport,
        simulator=ScriptedSimulator(scenario, 0),
        run_id="connection-test",
        attempt_index=0,
        seed=0,
    )
    try:
        record = await driver.run()
    except HarnessError as exc:
        return _unreachable(connection.target, f"{type(exc).__name__}: {exc}", [])
    frames = [_frame_out(f) for f in record.frames]
    received = [f for f in record.frames if f.direction == "received"]
    answers = [
        f
        for f in received
        if f.kind not in (FrameKind.HANDSHAKE, FrameKind.NOTIFICATION)
        and profile.answers(f.kind, f.text, f.payload)
    ]
    latency = next((f.latency_ms for f in received if f.latency_ms is not None), None)
    reply = "\n".join(f.text for f in answers if f.text) or None
    state = record.terminal_state
    if state.is_infra:
        return _unreachable(connection.target, record.stop_reason or state.value, frames)
    if state is TerminalState.ERROR_FRAME:
        return s.AgentTestOut(
            status="agent_error",
            message="the agent answered with an error frame",
            latency_ms=latency,
            reply=reply,
            frames=frames,
            hint=None,
        )
    if reply:
        return s.AgentTestOut(
            status="ok",
            message="the agent answered and its words were read",
            latency_ms=latency,
            reply=reply,
            frames=frames,
            hint=None,
        )
    if answers:  # a checkpoint, a result or tool calls: an answer with no words
        return s.AgentTestOut(
            status="ok",
            message=f"the agent answered with a {answers[0].kind.value} frame",
            latency_ms=latency,
            reply=None,
            frames=frames,
            hint=None,
        )
    meaningful = [f for f in received if f.kind is not FrameKind.HANDSHAKE]
    if meaningful:
        return s.AgentTestOut(
            status="unread",
            message="the agent sent frames, but the profile read no words from them",
            latency_ms=latency,
            reply=None,
            frames=frames,
            hint=_hint(profile, meaningful),
        )
    return s.AgentTestOut(
        status="no_reply",
        message=(
            f"the agent did not answer within {TEST_TURN_SECONDS:.0f}s"
            if state is TerminalState.TIMEOUT
            else f"the agent sent nothing back ({record.stop_reason or state.value})"
        ),
        latency_ms=None,
        reply=None,
        frames=frames,
        hint=None,
    )


def _config_error(message: str) -> s.AgentTestOut:
    return s.AgentTestOut(
        status="config_error",
        message=message,
        latency_ms=None,
        reply=None,
        frames=[],
        hint=(
            "add the host to Allowed hosts in Settings"
            if "OPSEVAL_ALLOWED_HOSTS" in message
            else None
        ),
    )


def _unreachable(target: str, detail: str, frames: list[s.AgentFrame]) -> s.AgentTestOut:
    return s.AgentTestOut(
        status="unreachable",
        message=f"could not talk to {shown(target)}: {detail} (not judged: the connection "
        "failed, which is never counted against the agent)",
        latency_ms=None,
        reply=None,
        frames=frames,
        hint=None,
    )


# --- saving --------------------------------------------------------------------------------


def _write(path: Path, text: str) -> None:
    temp = path.with_name(f".{path.name}.{uuid.uuid4().hex[:8]}")
    try:
        temp.write_text(text, encoding="utf-8")
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


def save(ctx: ServerContext, body: s.AgentSaveIn) -> s.AgentSaveOut:
    """Write ``profile.yaml`` and ``agent.yaml``, after both load; runs use them at once."""
    root, _ = ctx.need_writable()
    connection = _connection(body.transport, body.target)
    profile, problems = profile_from_text(body.profile_yaml)
    if profile is None:
        raise ApiError(422, "INVALID_PROFILE", "; ".join(problems[:10]))
    if connection.transport in VOICE_TRANSPORT_NAMES and profile.audio is None:
        raise ApiError(
            422,
            "INVALID_PROFILE",
            "a voice transport needs an audio: block in the profile (codec, rate, "
            "end_of_turn_silence_ms; ADR-0053)",
        )
    before, _ = _scenario_count(ctx, ctx.profile)
    after, _ = _scenario_count(ctx, profile)
    warnings: list[str] = []
    if after < before:
        warnings.append(
            f"{before - after} scenario(s) no longer load with this profile (they name a "
            "checkpoint, tool or phase it does not declare); the Scenarios page lists them"
        )
    profile_file = _profile_file(ctx) or (root / "profile.yaml").resolve()
    _write(profile_file, body.profile_yaml)
    data = connection.model_dump(by_alias=True, mode="json")
    _write(
        root / CONNECTION_FILE,
        "# Where the agent under test is (ADR-0067). No secrets here: the agent's token is\n"
        "# OPSEVAL_STATIC_TOKEN. Written by the console's Connect page.\n"
        + yaml.safe_dump(data, sort_keys=False),
    )
    ctx.profile = load_profile(profile_file)
    ctx.profile_path = profile_file
    ctx.target = connection.target
    ctx.transport = connection.transport
    return s.AgentSaveOut(agent=agent(ctx), warnings=warnings)


# --- settings ------------------------------------------------------------------------------


@dataclass(frozen=True)
class Editable:
    field: str
    group: str
    label: str
    help: str
    kind: s.SettingKind


EDITABLE: tuple[Editable, ...] = (
    Editable(
        "allowed_hosts",
        "Network",
        "Allowed hosts",
        "Comma-separated host names Opseval may send a conversation or a key to: your "
        "agent's, the simulator's and the judge's (add 127.0.0.1 for a local agent).",
        "hosts",
    ),
    Editable(
        "static_token",
        "Agent",
        "Agent token",
        "Sent to the agent as a bearer token on every request.",
        "secret",
    ),
    Editable(
        "simulator_base_url",
        "Simulator (plays the customer)",
        "Base URL",
        "An OpenAI-compatible endpoint, e.g. https://api.openai.com/v1.",
        "url",
    ),
    Editable("simulator_model", "Simulator (plays the customer)", "Model", "", "text"),
    Editable("simulator_api_key", "Simulator (plays the customer)", "API key", "", "secret"),
    Editable(
        "judge_base_url",
        "Judge (grades the conversation)",
        "Base URL",
        "Use a different vendor from the agent's own model: a judge grading its own family "
        "is refused (ADR-0016).",
        "url",
    ),
    Editable("judge_model", "Judge (grades the conversation)", "Model", "", "text"),
    Editable("judge_api_key", "Judge (grades the conversation)", "API key", "", "secret"),
    Editable(
        "generator_base_url",
        "Generator (proposes test cases)",
        "Base URL",
        "Reads the documents you give it to propose draft test cases (ADR-0062). It receives "
        "those documents, so use an endpoint your team may send them to.",
        "url",
    ),
    Editable("generator_model", "Generator (proposes test cases)", "Model", "", "text"),
    Editable("generator_api_key", "Generator (proposes test cases)", "API key", "", "secret"),
    Editable(
        "attacker_base_url",
        "Attacker (red-teams your agent)",
        "Base URL",
        "Plays an adaptive attacker in scenarios with conversation.attacker (ADR-0063). Use a "
        "different vendor from the judge: the same family is refused at launch.",
        "url",
    ),
    Editable("attacker_model", "Attacker (red-teams your agent)", "Model", "", "text"),
    Editable("attacker_api_key", "Attacker (red-teams your agent)", "API key", "", "secret"),
    Editable("tts_url", "Voice: text to speech", "Base URL", "", "url"),
    Editable("tts_model", "Voice: text to speech", "Model", "", "text"),
    Editable("tts_key", "Voice: text to speech", "API key", "", "secret"),
    Editable("stt_url", "Voice: speech to text", "Base URL", "", "url"),
    Editable("stt_model", "Voice: speech to text", "Model", "", "text"),
    Editable("stt_key", "Voice: speech to text", "API key", "", "secret"),
    Editable(
        "audio_encryption_key",
        "Voice: recordings",
        "Audio encryption key",
        "32 bytes, hex or base64. Recorded audio is sealed with it (ADR-0053); "
        "`opseval audio keygen` makes one.",
        "secret",
    ),
)
_BY_KEY = {f"OPSEVAL_{e.field.upper()}": e for e in EDITABLE}
_VALUE = re.compile(r"^[^\r\n\x00]*$")


def _env_file(settings: Settings) -> Path | None:
    used = getattr(settings, "_env_file_used", None)
    return Path(used).resolve() if used else None


def settings_view(settings: Settings) -> s.SettingsOut:
    file = _env_file(settings)
    rows = []
    for key, e in _BY_KEY.items():
        value = getattr(settings, e.field)
        secret = e.field in SECRET_FIELDS
        is_set = value is not None and value != ""
        rows.append(
            s.EditableSetting(
                key=key,
                group=e.group,
                label=e.label,
                help=e.help,
                kind=e.kind,
                value=None if secret or value is None else str(value),
                is_set=is_set,
                from_environment=key in os.environ,
            )
        )
    return s.SettingsOut(file=str(file) if file else None, settings=rows)


def _quote(value: str) -> str:
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _rewrite(text: str, changes: dict[str, str | None]) -> str:
    """The .env text with each changed key replaced in place, removed, or appended."""
    out: list[str] = []
    done: set[str] = set()
    for line in text.splitlines():
        name = line.split("=", 1)[0].strip().removeprefix("export ").strip()
        if name in changes:
            if name not in done and changes[name] is not None:
                out.append(f"{name}={_quote(changes[name] or '')}")
            done.add(name)
            continue
        out.append(line)
    for name, value in changes.items():
        if name not in done and value is not None:
            out.append(f"{name}={_quote(value)}")
    return "\n".join(out) + "\n"


def save_settings(settings: Settings, body: s.SettingsIn) -> s.SettingsOut:
    """Validate every value, write them to the server's .env (0600), apply them in place."""
    file = _env_file(settings)
    if file is None:
        raise ApiError(
            409,
            "SETTINGS_READ_ONLY",
            "this server reads no .env file (OPSEVAL_DOTENV=false), so settings can only be "
            "changed in its environment",
        )
    if len(body.values) > len(EDITABLE):
        raise ApiError(422, "INVALID_SETTING", "too many settings in one request")
    applied: dict[str, Any] = {}
    changes: dict[str, str | None] = {}
    for key, raw in body.values.items():
        e = _BY_KEY.get(key)
        if e is None:
            raise ApiError(422, "SETTING_NOT_EDITABLE", f"{key} cannot be changed from the console")
        if key in os.environ:
            raise ApiError(
                409,
                "SET_IN_ENVIRONMENT",
                f"{key} is set in the server's environment, which wins over the .env file; "
                "change it there",
            )
        value = (raw or "").strip()
        if not _VALUE.match(value):
            raise ApiError(422, "INVALID_SETTING", f"{key}: one line, no control characters")
        if value:
            try:
                checked = Settings.model_validate({e.field: value})
            except ValidationError as exc:
                msg = exc.errors()[0]["msg"]
                raise ApiError(422, "INVALID_SETTING", f"{key}: {msg}") from exc
            applied[e.field] = getattr(checked, e.field)
            changes[key] = value
        else:
            applied[e.field] = "" if e.field == "allowed_hosts" else None
            changes[key] = None
    existing = file.read_text(encoding="utf-8") if file.is_file() else ""
    file.parent.mkdir(parents=True, exist_ok=True)
    temp = file.with_name(f".{file.name}.{uuid.uuid4().hex[:8]}")
    try:
        fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(_rewrite(existing, changes))
        os.replace(temp, file)
    finally:
        temp.unlink(missing_ok=True)
    for name, value in applied.items():
        setattr(settings, name, value)
    settings._dotenv = None  # secret_named re-reads the file
    return settings_view(settings)


async def test_llm(settings: Settings, body: s.LlmTestIn) -> s.LlmTestOut:
    """Spend one token proving the role's endpoint, model and key work."""
    from opseval.preflight import check_llm

    try:
        check = await check_llm(body.role, settings, 1, verify=True)
    except ConfigError as exc:
        return s.LlmTestOut(role=body.role, ok=False, detail=str(exc))
    return s.LlmTestOut(role=body.role, ok=check.status.value == "ok", detail=check.detail)


__all__ = ["EDITABLE", "TRANSPORTS", "agent", "draft", "save", "save_settings", "test"]
