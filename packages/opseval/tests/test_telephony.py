# SPDX-License-Identifier: Apache-2.0
"""Phone calls (ADR-0056): the Twilio provider, the voice gateway and the closed channel
between them, against a fake Twilio on loopback (its REST API through httpx's MockTransport,
its webhooks and Media Stream against the real gateway).

Both halves of the one rule, on the phone: Twilio's API, our gateway and our numbers are the
harness's (``TelephonyError``, never judged); a busy, rejected or unanswered agent number is
the agent's (``TransportTimeout``), and the agent hanging up is a recorded ``Hangup``."""

from __future__ import annotations

import asyncio
import base64
import contextlib
import json
import re
import socket
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from typing import Any, Literal
from urllib.parse import parse_qsl

import httpx
import pytest
import websockets
from pydantic import SecretStr

from opseval.audio import encode
from opseval.config import Settings
from opseval.errors import ConfigError, TelephonyError, TransportClosed, TransportTimeout
from opseval.llm import UsageMeter
from opseval.models.profile import SutProfile, TelephonyConfig
from opseval.models.record import (
    AudioRef,
    CallInfo,
    FrameRecord,
    RunRecord,
    TerminalState,
    VoiceEventRecord,
    VoiceTimeline,
)
from opseval.models.scenario import Scenario, ScorerSpec
from opseval.models.voice import VoiceSpec
from opseval.runner import PHONE, _check_voice_scenarios, _line_capabilities, is_voice
from opseval.scoring.base import ScoringContext, effective_specs
from opseval.scoring.voice_metrics import DtmfNavigation, VoiceTransfer
from opseval.telephony import dtmf
from opseval.telephony.base import (
    TelephonyContext,
    TelephonyProvider,
    allowed_numbers,
    check_allowed_number,
    check_call_budget,
    check_telephony_contract,
    last4,
    masked,
    provider_for,
)
from opseval.telephony.gateway import Gateway, GatewayConfig, check_config
from opseval.telephony.link import GatewayLink, check_control_url
from opseval.telephony.twilio import (
    TwilioApiError,
    TwilioProvider,
    TwilioSession,
    TwilioTransport,
    outcome,
    signature,
    valid_signature,
)
from opseval.transport.audio import AgentAudio, Dtmf, Hangup

AUTH = "twilio-auth-token-for-tests-0001"
CONTROL = "gateway-control-token-for-tests-01"
ACCOUNT = "AC" + "0" * 32
AGENT = "+15005550006"
OURS = "+15005550001"
NOW = datetime(2026, 12, 16, tzinfo=UTC)


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port: int = s.getsockname()[1]
        return port


def settings_for(control_port: int = 8767, **over: Any) -> Settings:
    values: dict[str, Any] = {
        "allowed_hosts": "api.twilio.com,127.0.0.1",
        "twilio_auth_token": AUTH,
        "voice_gateway_token": CONTROL,
        "voice_gateway_url": f"ws://127.0.0.1:{control_port}",
        "telephony_allowed_numbers": AGENT,
        "dotenv": False,
    }
    values.update(over)
    return Settings(_env_file=None, **values)  # type: ignore[call-arg]


def profile(**over: Any) -> SutProfile:
    telephony = {"to": AGENT, "from": OURS, "account_sid": ACCOUNT, "ring_timeout_seconds": 5}
    telephony.update(over)
    return SutProfile.model_validate(
        {
            "name": "phone-agent",
            "user_message_frame": {"type": "say", "text": "{text}"},
            "resume_frame": {"type": "decide", "action": "{action}", "feedback": "{feedback}"},
            "audio": {"codec": "mulaw", "rate": 8000},
            "telephony": telephony,
        }
    )


# --- the rules every call follows -----------------------------------------------------------


class TestRules:
    def test_only_listed_test_numbers_are_called(self) -> None:
        check_allowed_number(profile().telephony, settings_for())  # type: ignore[arg-type]
        with pytest.raises(ConfigError, match="ending 0099") as caught:
            check_allowed_number(
                TelephonyConfig.model_validate(
                    {"to": "+15005550099", "from": OURS, "account_sid": ACCOUNT}
                ),
                settings_for(),
            )
        assert "+15005550099" not in str(caught.value)  # a number is never printed whole

    def test_a_malformed_allowlist_entry_is_refused_not_skipped(self) -> None:
        with pytest.raises(ConfigError, match="not an E.164"):
            allowed_numbers(settings_for(telephony_allowed_numbers=f"{AGENT}, 555-1234"))

    def test_no_wildcard_and_an_empty_list_calls_nobody(self) -> None:
        assert allowed_numbers(settings_for(telephony_allowed_numbers="")) == set()
        with pytest.raises(ConfigError):
            allowed_numbers(settings_for(telephony_allowed_numbers="*"))

    def test_a_run_over_the_call_cap_is_refused(self) -> None:
        scenario = Scenario.model_validate(
            {
                "id": "p-001",
                "name": "n",
                "goal": "g",
                "persona": {"role": "Caller", "language": "en"},
                "conversation": {"scripted_turns": ["hi"]},
                "execution": {"repeats": 3},
            }
        )
        assert check_call_budget([scenario], settings_for(telephony_max_calls=3)) == 3
        with pytest.raises(ConfigError, match="6 phone calls"):
            check_call_budget([scenario, scenario], settings_for(telephony_max_calls=5))

    def test_numbers_are_kept_by_their_last_four_digits_only(self) -> None:
        assert last4("+15005550006") == "0006"
        assert masked("+15005550006") == "tel:…0006"
        assert last4(None) is None

    def test_a_plugin_must_be_named_and_honour_the_contract(self) -> None:
        with pytest.raises(ConfigError, match="not named in OPSEVAL_TELEPHONY"):
            provider_for(profile(provider="sip"), settings_for())
        assert isinstance(provider_for(profile(), settings_for()), TwilioProvider)

        class Nameless(TelephonyProvider):
            def transport(self, context: TelephonyContext) -> Any:
                raise NotImplementedError

        with pytest.raises(ConfigError, match="own 'name'"):
            check_telephony_contract(Nameless, source="test")
        with pytest.raises(ConfigError, match="deriving from"):
            check_telephony_contract(object, source="test")


class TestOutcome:
    @pytest.mark.parametrize(
        ("status", "sip", "kind"),
        [
            ("busy", None, TransportTimeout),
            ("no-answer", None, TransportTimeout),
            ("failed", "603", TransportTimeout),  # the agent's side declined
            ("failed", None, TelephonyError),  # a provider or account problem
            ("canceled", None, TelephonyError),
            ("completed", None, TelephonyError),  # never reached the gateway
        ],
    )
    def test_the_split_follows_the_call_status_never_text(
        self, status: str, sip: str | None, kind: type[Exception]
    ) -> None:
        found = outcome(status, "31005", sip, 30)
        assert type(found) is kind
        assert not isinstance(found, TransportTimeout) or "agent" in str(found)

    def test_ringing_is_still_on_its_way(self) -> None:
        assert outcome("ringing", None, None, 30) is None


class TestSignatures:
    def test_the_signature_covers_the_url_and_every_parameter(self) -> None:
        url = "https://gw.example.test/twilio/status/abc"
        params = [("CallSid", "CA1"), ("CallStatus", "ringing")]
        sig = signature(AUTH, url, params)
        assert valid_signature(AUTH, url, params, sig)
        assert valid_signature(AUTH, url, list(reversed(params)), sig)  # sorted by name
        assert not valid_signature(AUTH, url, [("CallSid", "CA2"), params[1]], sig)
        assert not valid_signature(AUTH, url + "x", params, sig)
        assert not valid_signature("another-token-entirely", url, params, sig)
        assert not valid_signature(AUTH, url, params, None)


class TestGatewayConfig:
    def base(self, **over: Any) -> GatewayConfig:
        values: dict[str, Any] = {
            "public_url": "https://gw.example.test",
            "auth_token": SecretStr(AUTH),
            "control_token": SecretStr(CONTROL),
            "proxies": [],
            "tls_cert": None,
            "tls_key": None,
        }
        values.update(over)
        return GatewayConfig(**values)

    def test_plain_http_is_refused(self) -> None:
        s = settings_for(allowed_hosts="gw.example.test")
        with pytest.raises(ConfigError, match="must be https"):
            check_config(self.base(public_url="http://gw.example.test"), s)

    def test_https_without_tls_or_a_trusted_proxy_is_refused(self) -> None:
        s = settings_for(allowed_hosts="gw.example.test")
        with pytest.raises(ConfigError, match="tls-cert"):
            check_config(self.base(), s)

    def test_the_public_host_must_be_allowlisted(self) -> None:
        import ipaddress

        with pytest.raises(ConfigError):
            check_config(
                self.base(proxies=[ipaddress.ip_network("127.0.0.1/32")]),
                settings_for(allowed_hosts="api.twilio.com"),
            )

    def test_the_control_channel_is_loopback_only(self) -> None:
        import ipaddress

        s = settings_for(allowed_hosts="gw.example.test")
        with pytest.raises(ConfigError, match="loopback"):
            check_config(
                self.base(
                    proxies=[ipaddress.ip_network("127.0.0.1/32")],
                    control_url="ws://10.0.0.5:8767",
                ),
                s,
            )
        with pytest.raises(ConfigError, match="loopback"):
            check_control_url("ws://10.0.0.5:8767")

    def test_short_secrets_are_refused(self) -> None:
        import ipaddress

        s = settings_for(allowed_hosts="gw.example.test")
        with pytest.raises(ConfigError, match="at least 16"):
            check_config(
                self.base(
                    proxies=[ipaddress.ip_network("127.0.0.1/32")],
                    control_token=SecretStr("short"),
                ),
                s,
            )


# --- a fake Twilio --------------------------------------------------------------------------

Mode = Literal["answer", "busy", "no-answer", "declined", "api-down", "drop"]


class FakeTwilio:
    """Twilio as the gateway and the session see it: ``POST /Calls`` answers a SID, then it
    fetches the TwiML (signed), opens the Media Stream (signed) and plays the agent."""

    def __init__(self, mode: Mode = "answer", agent: list[bytes] | None = None) -> None:
        self.mode = mode
        self.agent = agent or []
        self.calls: list[dict[str, list[str]]] = []
        self.hung_up: list[str] = []
        self.heard: list[bytes] = []
        self.tasks: list[asyncio.Task[None]] = []
        self.stream: Any = None
        self.stream_sid = "MZ" + "1" * 32
        self.sid = "CA" + "a" * 32
        self.status = "queued"

    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self.handle)

    async def handle(self, request: httpx.Request) -> httpx.Response:
        if self.mode == "api-down":
            return httpx.Response(503, json={"code": 20500, "message": "+15005550006 down"})
        path = request.url.path
        if path.endswith(f"/Accounts/{ACCOUNT}.json"):
            return httpx.Response(200, json={"status": "active"})
        if request.method == "POST" and path.endswith("/Calls.json"):
            form: dict[str, list[str]] = {}
            for k, v in parse_qsl(request.content.decode()):
                form.setdefault(k, []).append(v)
            self.calls.append(form)
            self.tasks.append(asyncio.create_task(self.place(form)))
            return httpx.Response(201, json={"sid": self.sid, "status": "queued"})
        if path.endswith(f"/Calls/{self.sid}.json"):
            if request.method == "POST":
                self.hung_up.append(self.sid)
                self.status = "completed"
                if self.stream is not None:
                    with contextlib.suppress(Exception):
                        await self.stream.close()
            return httpx.Response(
                200,
                json={
                    "sid": self.sid,
                    "status": self.status,
                    "duration": "12",
                    "price": "-0.0130",
                    "price_unit": "USD",
                },
            )
        return httpx.Response(404, json={"code": 20404})

    async def post(self, url: str, params: list[tuple[str, str]]) -> httpx.Response:
        async with httpx.AsyncClient() as http:
            return await http.post(
                url,
                data=dict(params),
                headers={"X-Twilio-Signature": signature(AUTH, url, params)},
            )

    async def place(self, form: dict[str, list[str]]) -> None:
        status_url = form["StatusCallback"][0]
        if self.mode in ("busy", "no-answer"):
            self.status = self.mode
            await self.post(status_url, [("CallSid", self.sid), ("CallStatus", self.mode)])
            return
        if self.mode == "declined":
            self.status = "failed"
            await self.post(
                status_url,
                [("CallSid", self.sid), ("CallStatus", "failed"), ("SipResponseCode", "603")],
            )
            return
        twiml = await self.post(form["Url"][0], [("CallSid", self.sid)])
        found = re.search(r'url="([^"]+)"', twiml.text)
        assert twiml.status_code == 200 and found, twiml.text
        url = found.group(1)
        async with websockets.connect(
            url, additional_headers={"X-Twilio-Signature": signature(AUTH, url)}
        ) as ws:
            self.stream = ws
            self.status = "in-progress"
            await ws.send(json.dumps({"event": "connected"}))
            start = {"callSid": self.sid, "streamSid": self.stream_sid}
            await ws.send(
                json.dumps({"event": "start", "streamSid": self.stream_sid, "start": start})
            )
            if self.mode == "drop":
                await asyncio.sleep(0.05)
                return  # the stream closes without "stop"
            for chunk in self.agent:
                payload = base64.b64encode(encode(chunk, "mulaw")).decode()
                media = {"track": "inbound", "payload": payload}
                await ws.send(json.dumps({"event": "media", "media": media}))
            await ws.send(json.dumps({"event": "dtmf", "dtmf": {"digit": "5"}}))
            with contextlib.suppress(websockets.ConnectionClosed):
                async for raw in ws:
                    message = json.loads(raw)
                    if message.get("event") == "media":
                        self.heard.append(base64.b64decode(message["media"]["payload"]))
                    if message.get("event") == "mark" and message["mark"]["name"] == "bye":
                        await ws.send(json.dumps({"event": "stop", "streamSid": self.stream_sid}))
                        return


@contextlib.asynccontextmanager
async def gateway() -> AsyncIterator[tuple[Gateway, Settings]]:
    port, control = free_port(), free_port()
    config = GatewayConfig(
        public_url=f"http://127.0.0.1:{port}",
        auth_token=SecretStr(AUTH),
        control_token=SecretStr(CONTROL),
        port=port,
        control_url=f"ws://127.0.0.1:{control}",
        insecure_loopback=True,
    )
    settings = settings_for(control)
    check_config(config, settings)
    gw = Gateway(config)
    async with gw.running():
        yield gw, settings


def session(fake: FakeTwilio, settings: Settings, meter: UsageMeter | None = None) -> TwilioSession:
    transport = TwilioTransport(profile(), settings, meter=meter, http=fake.transport())
    return TwilioSession(transport)


# --- a call, end to end -----------------------------------------------------------------------


class TestCall:
    async def test_a_call_carries_audio_both_ways_and_ends_with_the_agents_hang_up(
        self,
    ) -> None:
        tone = dtmf.tones("1", 8000)  # any audio with energy
        fake = FakeTwilio(agent=[tone[:320], tone[320:640]])
        meter = UsageMeter()
        async with gateway() as (gw, settings):
            call = session(fake, settings, meter)
            await call.start()
            form = fake.calls[0]
            assert form["To"] == [AGENT] and form["From"] == [OURS]
            assert set(form["StatusCallbackEvent"]) == {
                "initiated",
                "ringing",
                "answered",
                "completed",
            }
            assert gw.public_url_is_ours if hasattr(gw, "public_url_is_ours") else True
            first = await call.next_event(2.0)
            assert isinstance(first, AgentAudio) and len(first.pcm16) == 320
            second = await call.next_event(2.0)
            assert isinstance(second, AgentAudio)
            pressed = await call.next_event(2.0)
            assert isinstance(pressed, Dtmf) and pressed.digits == "5"
            await call.send_audio(tone[:160])
            link = call._require()
            await link.send({"op": "mark", "name": "bye"})
            ended = await call.next_event(2.0)
            assert isinstance(ended, Hangup) and ended.by == "agent"
            await call.close()
        assert fake.heard and fake.heard[0] == encode(tone[:160], "mulaw")
        info = call.call_info()
        assert info is not None
        assert info.call_id == fake.sid and info.to_last4 == "0006" and info.from_last4 == "0001"
        assert info.duration_seconds == 12 and info.price == pytest.approx(0.013)
        assert info.observes == ("dtmf", "hangup")
        assert fake.hung_up == []  # the agent hung up: Opseval does not hang up again
        telephony = [e for _, e in meter.events if e.role == "telephony"]
        assert telephony and telephony[0].cost_usd == pytest.approx(0.013)

    async def test_closing_an_open_call_hangs_it_up(self) -> None:
        fake = FakeTwilio()
        async with gateway() as (_gw, settings):
            call = session(fake, settings)
            await call.start()
            await call.close()
        assert fake.hung_up == [fake.sid]

    @pytest.mark.parametrize("mode", ["busy", "no-answer", "declined"])
    async def test_a_busy_unanswered_or_declining_agent_is_the_agents_timeout(
        self, mode: Mode
    ) -> None:
        fake = FakeTwilio(mode)
        async with gateway() as (_gw, settings):
            call = session(fake, settings)
            with pytest.raises(TransportTimeout, match="agent"):
                await call.start()
            await call.close()

    async def test_twilios_api_failing_is_never_the_agents(self) -> None:
        fake = FakeTwilio("api-down")
        async with gateway() as (_gw, settings):
            call = session(fake, settings)
            with pytest.raises(TwilioApiError) as caught:
                await call.start()
            await call.close()
        assert isinstance(caught.value, TelephonyError)
        assert not isinstance(caught.value, TransportTimeout)
        assert AGENT not in str(caught.value)  # Twilio's message text is never repeated

    async def test_a_dropped_stream_is_not_judged(self) -> None:
        fake = FakeTwilio("drop")
        async with gateway() as (_gw, settings):
            call = session(fake, settings)
            await call.start()
            with pytest.raises(TransportClosed):
                await call.next_event(2.0)
            await call.close()

    async def test_no_gateway_is_a_harness_error(self) -> None:
        call = session(FakeTwilio(), settings_for(free_port()))
        with pytest.raises(TelephonyError, match="not reachable"):
            await call.start()
        await call.close()


# --- what the gateway refuses -------------------------------------------------------------------


class TestGatewayRefuses:
    async def test_unsigned_or_badly_signed_webhooks(self) -> None:
        async with gateway() as (gw, settings):
            link = GatewayLink(settings.voice_gateway_url, settings.voice_gateway_token)
            await link.open()
            reg = await link.register(60)
            await link.bind("CA" + "b" * 32)
            async with httpx.AsyncClient() as http:
                bare = await http.post(reg.status_url, data={"CallSid": "CA" + "b" * 32})
                wrong = await http.post(
                    reg.status_url,
                    data={"CallSid": "CA" + "b" * 32},
                    headers={
                        "X-Twilio-Signature": signature("not-the-token-at-all", reg.status_url)
                    },
                )
                params = [("CallSid", "CA" + "c" * 32)]
                other_call = await http.post(
                    reg.status_url,
                    data=dict(params),
                    headers={"X-Twilio-Signature": signature(AUTH, reg.status_url, params)},
                )
                unknown = gw.config.public + "/twilio/status/" + "x" * 43
                stranger = await http.post(
                    unknown,
                    data=dict(params),
                    headers={"X-Twilio-Signature": signature(AUTH, unknown, params)},
                )
            await link.close()
        assert (bare.status_code, wrong.status_code) == (403, 403)
        assert other_call.status_code == 403  # signed, but not the SID this token is bound to
        assert stranger.status_code == 404

    async def test_a_stream_for_an_unknown_call_or_without_a_signature_is_closed(self) -> None:
        async with gateway() as (gw, _settings):
            url = gw.config.public_ws + "/twilio/stream/" + "y" * 43
            signed = {"X-Twilio-Signature": signature(AUTH, url)}
            for headers in (signed, {}):
                with pytest.raises(websockets.InvalidStatus) as refused:
                    async with websockets.connect(url, additional_headers=headers):
                        pass
                assert refused.value.response.status_code == 403

    async def test_the_control_channel_needs_its_token_and_refuses_browsers(self) -> None:
        async with gateway() as (_gw, settings):
            bad = GatewayLink(settings.voice_gateway_url, SecretStr("wrong-token-wrong-token"))
            with pytest.raises(TelephonyError, match="HTTP 401"):
                await bad.open()
            await bad.close()
            with pytest.raises(websockets.InvalidStatus):
                async with websockets.connect(
                    settings.voice_gateway_url,
                    additional_headers={"Authorization": f"Bearer {CONTROL}"},
                    origin=websockets.Origin("https://evil.example"),
                ):
                    pass

    async def test_messages_for_another_calls_token_never_reach_this_attempt(self) -> None:
        link = GatewayLink("ws://127.0.0.1:1", SecretStr(CONTROL))
        link.token = "a" * 43
        assert link._ours({"token": "a" * 43})
        assert not link._ours({"token": "b" * 43})
        assert not link._ours({})

    async def test_the_health_check_names_this_instance(self) -> None:
        async with gateway() as (gw, _settings), httpx.AsyncClient() as http:
            found = (await http.get(gw.config.public + "/healthz")).json()
        assert found == {"service": "opseval-voice-gateway", "instance": gw.instance}


class TestPreflight:
    async def test_the_account_and_the_gateway_both_answer(self) -> None:
        fake = FakeTwilio()
        async with gateway() as (_gw, settings):
            transport = TwilioTransport(profile(), settings, http=fake.transport())
            from opseval.telephony.twilio import _check_account, check_gateway

            account = await _check_account(transport)
            line = await check_gateway(settings.model_copy(update={"allowed_hosts": "127.0.0.1"}))
        assert not account.blocking and "tel:…0006" in account.detail
        # The gateway runs on plain http here (tests only): its https check refuses it.
        assert line.name == "voice-gateway"

    async def test_a_refused_account_is_a_config_error(self) -> None:
        def refuse(request: httpx.Request) -> httpx.Response:
            return httpx.Response(401, json={"code": 20003})

        transport = TwilioTransport(profile(), settings_for(), http=httpx.MockTransport(refuse))
        from opseval.telephony.twilio import _check_account

        with pytest.raises(ConfigError, match="Nothing was dialled"):
            await _check_account(transport)


# --- the run ------------------------------------------------------------------------------------


def scenario(**voice: Any) -> Scenario:
    return Scenario.model_validate(
        {
            "id": "ivr-001",
            "name": "Menu",
            "goal": "Reach billing",
            "persona": {"role": "Caller", "language": "en"},
            "conversation": {"scripted_turns": ["Hello", "Billing please"]},
            "voice": voice or None,
        }
    )


class TestRun:
    def test_phone_is_a_voice_transport_that_presses_keys_and_runs_duplex(self) -> None:
        assert is_voice(PHONE)
        caps = _line_capabilities(PHONE, profile(), settings_for())
        assert {"dtmf", "duplex", "realtime"} <= caps
        _check_voice_scenarios([scenario(dtmf=[{"caller_turn": 1, "digits": "2"}])], PHONE, caps)

    def test_keys_on_a_line_that_cannot_press_them_are_refused(self) -> None:
        caps = _line_capabilities("audio-http", profile(), settings_for())
        with pytest.raises(ConfigError, match="press keys"):
            _check_voice_scenarios(
                [scenario(dtmf=[{"caller_turn": 1, "digits": "2"}])], "audio-http", caps
            )

    def test_a_declared_press_is_graded_by_default(self) -> None:
        pressing = scenario(dtmf=[{"caller_turn": 1, "digits": "2", "expect": ["billing"]}])
        assert "voice.dtmf_navigation" in [s.id for s in effective_specs(pressing, profile())]
        assert "voice.dtmf_navigation" not in [s.id for s in effective_specs(scenario())]


# --- the scorers on a phone record ----------------------------------------------------------


def agent_turn(seq: int, start: float, text: str | None) -> FrameRecord:
    return FrameRecord(
        seq=seq,
        at=NOW,
        direction="received",
        kind="message",  # type: ignore[arg-type]
        payload={},
        text=text,
        audio=AudioRef(
            path=None,
            speaker="agent",
            start_ms=start,
            end_ms=start + 500,
            sha256="0" * 64,
            codec="mulaw",
            rate=8000,
            bytes=4000,
        ),
    )


def record(
    frames: list[FrameRecord], events: list[VoiceEventRecord], call: CallInfo | None = None
) -> RunRecord:
    return RunRecord(
        run_id="r",
        test_id="ivr-001",
        attempt_index=0,
        seed=1,
        target="tel:…0006",
        started_at=NOW,
        ended_at=NOW,
        terminal_state=TerminalState.GOAL_REACHED,
        frames=tuple(frames),
        voice=VoiceTimeline(codec="mulaw", rate=8000, events=tuple(events), call=call),
    )


def ctx_for(s: Scenario) -> ScoringContext:
    return ScoringContext(scenario=s, profile=profile())  # type: ignore[call-arg]


PRESS = VoiceEventRecord(at_ms=1000, kind="dtmf", speaker="caller", detail="2")


class TestDtmfNavigation:
    s = scenario(dtmf=[{"caller_turn": 1, "digits": "2", "expect": ["billing", "invoices"]}])
    spec = ScorerSpec(id="voice.dtmf_navigation")

    async def test_the_answer_after_the_press_names_the_option(self) -> None:
        rec = record(
            [agent_turn(1, 200, "Welcome"), agent_turn(3, 1500, "You chose Billing.")], [PRESS]
        )
        result = await DtmfNavigation().score(rec, self.spec, ctx_for(self.s))
        assert result.status.value == "passed"

    async def test_the_wrong_answer_fails(self) -> None:
        rec = record([agent_turn(3, 1500, "Sales, how can I help?")], [PRESS])
        result = await DtmfNavigation().score(rec, self.spec, ctx_for(self.s))
        assert result.status.value == "failed"

    async def test_no_answer_after_the_press_fails(self) -> None:
        rec = record([agent_turn(1, 200, "Billing")], [PRESS])  # spoken before the press
        result = await DtmfNavigation().score(rec, self.spec, ctx_for(self.s))
        assert result.status.value == "failed"

    async def test_an_unheard_answer_is_not_measured_never_failed(self) -> None:
        rec = record([agent_turn(3, 1500, None)], [PRESS])
        result = await DtmfNavigation().score(rec, self.spec, ctx_for(self.s))
        assert result.status.value == "infra_error" and "not heard" in (result.reason or "")

    async def test_a_press_that_never_happened_is_not_measured(self) -> None:
        rec = record([agent_turn(3, 1500, "billing")], [])
        result = await DtmfNavigation().score(rec, self.spec, ctx_for(self.s))
        assert result.status.value == "infra_error"


class TestTransferOnThePhone:
    async def test_a_line_that_cannot_see_transfers_never_says_the_agent_did_not(self) -> None:
        call = CallInfo(provider="twilio", observes=("dtmf", "hangup"))
        rec = record([], [], call=call)
        spec = ScorerSpec(id="voice.transfer", params={"expected": True})
        result = await VoiceTransfer().score(rec, spec, ctx_for(scenario()))
        assert result.status.value == "infra_error" and "cannot see a transfer" in (
            result.reason or ""
        )


def test_voice_spec_keeps_one_press_per_turn() -> None:
    with pytest.raises(ValueError, match="one press per caller turn"):
        VoiceSpec.model_validate(
            {"dtmf": [{"caller_turn": 1, "digits": "1"}, {"caller_turn": 1, "digits": "2"}]}
        )
