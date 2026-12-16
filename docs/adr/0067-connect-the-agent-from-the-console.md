# ADR-0067: Connect the agent and edit settings from the console

- **Status:** Accepted
- **Date:** 2026-12-16
- **Deciders:** Opseval maintainers (owner request 2026-12-16: "everything from the UI")

## Context

The first thing every new user does is tell Opseval where their agent is and what its frames
look like. Until now that was only possible outside the console: a hand-written
`profile.yaml`, `opseval serve --target`, and `OPSEVAL_*` variables for the simulator, the
judge, the agent's token and the allowed hosts. The console's Settings page was read-only, and
`POST /runs` always used the WebSocket transport, so an OpenAI-compatible or HTTP agent could not
be run from the console at all.

## Decision

1. **`agent.yaml`** (`models/connection.py`, `AgentConnection`, `extra="forbid"`) at the
   catalogue's root holds the agent's `transport` and `target`. Never a secret: a URL with
   user-info is a load error, and the token stays `OPSEVAL_STATIC_TOKEN`. The scheme must fit
   the transport (`ws(s)` for `websocket`/`audio-ws`, `http(s)` otherwise).
   `catalogue.load_connection` reads it; a file that exists but does not load is a
   `ConfigError`.
2. **Who reads it.** `opseval serve` without `--target` (and `--transport`, new) takes the
   file's; a broken file is not used and the Connect page names why. `opseval run` without
   `--target` takes it from the catalogue folder (`dataset_root`), with the `profile.yaml`
   beside it unless `--profile` is given; `--transport` that contradicts the file is exit 3.
   So the agent connected in the console is the agent CI reaches. `ServerContext.transport`
   now reaches `RunOptions`, so console runs use the right transport.
3. **API** (`server/connect.py`, every route in `ROUTE_NEEDS`):
   - `GET /agent` (read): transport, target (shown without user-info or query), where it came
     from (`agent_file | serve_flag | none`), the profile YAML, whether a token is set.
   - `POST /agent/draft` (read; writes nothing): a quick setup (transport, request template
     with `"{text}"`, reply text field, frame type field and kinds, session id field) becomes
     profile YAML written by the server and judged by the loader, as the scenario form does
     (ADR-0048).
   - `POST /agent/test` (`runs:start`): **one** scripted customer turn through the real
     `Driver` and the real transport (allowlist, credentials, handshake, redaction as in a
     run). Verdicts keep the core rule: `ok`; `unread` (frames came, the profile read no words,
     with a hint naming the reply's text fields); `no_reply` and `agent_error` (the agent's);
     `unreachable` (a lost or refused connection: not judged); `config_error` (a host not
     allowed, a profile that does not load: nothing sent); `reachable` (a voice agent: its
     address answers; speaking needs a run with TTS/STT). An optional token is used for this
     test only and never stored.
   - `PUT /agent` (`manage`): writes `profile.yaml` and `agent.yaml` atomically after both
     load, warns when scenarios no longer load with the new profile, and updates the running
     server (no restart). Refused on the read-only demo catalogue.
   - `GET/PUT /settings`, `POST /settings/test-llm` (`manage`): a fixed list of settings
     (allowed hosts, agent token, simulator, judge, TTS, STT, audio key) written to the `.env`
     file the server reads (0600, other lines kept), validated by `Settings`, applied in place.
     Secrets go in and never come out (`isSet` only). A value set in the real environment
     wins over the file, so it is shown as such and refused (409 `SET_IN_ENVIRONMENT`) rather
     than saved and ignored; no `.env` (`OPSEVAL_DOTENV=false`) is 409 `SETTINGS_READ_ONLY`.
     New lines are refused, so one value cannot add another setting.
4. **Console**: a "Set up" section with **Connect agent** (protocol, URL, quick setup, profile
   editor, test message with the frames that came back, save) and **Models & keys**; the
   Runs page's empty state is a four-step **Get started** list driven by `GET /readiness`
   (which gains an `agent` item); New run shows the connected agent.

## Consequences

- A person can go from an empty console to a first run without a terminal, except starting
  `opseval serve` itself.
- The `.env` file now changes at run time; secrets in it are readable by the server's user
  only, as before.
- Not yet: creating a catalogue from the console (`opseval init`), tenants and credential
  providers in the UI, a voice test that speaks.
