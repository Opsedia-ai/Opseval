# SPDX-License-Identifier: Apache-2.0
"""How to reach the agent under test: the catalogue's ``agent.yaml`` (ADR-0067).

The SUT profile says what the agent's frames look like; this file says where the agent is and
which protocol carries them, so a run started from the console (or ``opseval run`` without
``--target``) reaches the same agent the console was connected to. Credentials are **never**
in it: the agent's token is ``OPSEVAL_STATIC_TOKEN`` (or a provider plugin), like every
other secret.
"""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

CONNECTION_SCHEMA: Literal["opseval/v1"] = "opseval/v1"
CONNECTION_FILE = "agent.yaml"
"""The file name, beside ``profile.yaml`` at the catalogue's root."""

TransportName = Literal["openai-chat", "http-json", "sse", "websocket", "audio-ws", "audio-http"]
"""The transports a connection may name: every built-in one but ``python``, which is a
callable inside a test process, not an address."""

TEXT_TRANSPORT_NAMES: tuple[str, ...] = ("openai-chat", "http-json", "sse", "websocket")
VOICE_TRANSPORT_NAMES: tuple[str, ...] = ("audio-ws", "audio-http")


class AgentConnection(BaseModel):
    """Where the agent is and how to talk to it. No secret ever goes here."""

    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    schema_: Literal["opseval/v1"] = Field(default=CONNECTION_SCHEMA, alias="schema")
    transport: TransportName
    target: Annotated[str, Field(min_length=1, max_length=2000)]
    """The agent's URL (``https://…``, ``wss://…``; plain schemes only on loopback)."""

    @field_validator("target")
    @classmethod
    def _no_credentials_in_the_url(cls, value: str) -> str:
        from urllib.parse import urlsplit

        parts = urlsplit(value)
        if parts.scheme not in ("http", "https", "ws", "wss"):
            raise ValueError("the target must be an http(s):// or ws(s):// URL")
        if not parts.hostname:
            raise ValueError("the target has no host")
        if parts.username or parts.password:
            # A file meant to be committed must not carry a credential: the token is
            # OPSEVAL_STATIC_TOKEN, set in Settings.
            raise ValueError(
                "the target must not carry a user name or password; set the agent's token "
                "as OPSEVAL_STATIC_TOKEN instead"
            )
        return value

    @model_validator(mode="after")
    def _scheme_fits_the_transport(self) -> AgentConnection:
        scheme = self.target.split(":", 1)[0].lower()
        wants_ws = self.transport in ("websocket", "audio-ws")
        if wants_ws and scheme not in ("ws", "wss"):
            raise ValueError(f"the {self.transport} transport needs a ws:// or wss:// URL")
        if not wants_ws and scheme not in ("http", "https"):
            raise ValueError(f"the {self.transport} transport needs an http:// or https:// URL")
        return self


__all__ = [
    "CONNECTION_FILE",
    "CONNECTION_SCHEMA",
    "TEXT_TRANSPORT_NAMES",
    "VOICE_TRANSPORT_NAMES",
    "AgentConnection",
    "TransportName",
]
