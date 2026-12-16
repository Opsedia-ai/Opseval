# SPDX-License-Identifier: Apache-2.0
"""API request and response shapes. camelCase on the wire.

These models are the one source of the wire format: the console's TypeScript types are
generated from them (scripts/console_types.py, checked by the test suite). Enum fields use
the core enums themselves, so a new member reaches the console instead of breaking it.

An unmeasured number is ``None`` (JSON null), never 0.
"""

from __future__ import annotations

import json
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator
from pydantic.alias_generators import to_camel

from opseval.models.gate import Preset
from opseval.models.results import Axis, ScoreStatus, SkipKind, StopCause, VerdictStatus
from opseval.models.scenario import Criticality, Difficulty


class Api(BaseModel):
    """A response shape."""

    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True)


class ApiIn(BaseModel):
    """A request body. Unknown fields are an error: a mistyped ``allowCommitt`` must not
    be silently dropped (the project rule: authoring mistakes fail loudly)."""

    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True, extra="forbid")


RunState = Literal["running", "finished", "harness_error"]
GateState = Literal["safe", "gaps", "blocked", "not_judged", "harness_error"]
"""What a run means for the release, decided here once (ADR-0029/0030):

- ``safe``: the gate passed and everything passed, was measured and loaded.
- ``gaps``: the gate passed, but something failed (normal), was skipped or unmeasured.
- ``blocked``: the gate blocked on an agent failure (exit 1).
- ``not_judged``: the gate blocked because too little could be judged (exit 2).
- ``harness_error``: Opseval could not do the job (exit 3, or the run never finished).
"""


class ScenarioProgressOut(Api):
    id: str
    state: Literal["waiting", "running", "done", "skipped"]
    attempts: int  # attempts recorded so far
    repeats: int | None  # attempts planned; None until the scenario has started


class RunProgress(Api):
    """How far a run in flight has got, as the runner itself recorded it."""

    stage: Literal["running", "finishing"]  # finishing: gate, reports and sinks
    scenarios_planned: int
    scenarios_done: int  # done or skipped
    attempts_recorded: int
    current: str | None  # the scenario being run now
    scenarios: list[ScenarioProgressOut]
    cancel_requested: bool = False  # it stops before its next attempt (ADR-0035)


class CiOut(Api):
    """Where a run a CI job reported came from (ADR-0058 E2). ``run_url`` is http(s) only."""

    provider: str
    repository: str | None = None
    ref: str | None = None
    sha: str | None = None
    run_url: str | None = None
    label: str | None = None  # the catalogue label the job pulled


class RunSummary(Api):
    id: str
    suite: str
    started_at: str | None
    state: RunState
    gate: GateState | None  # None while running: nothing is decided yet
    passed: int | None  # None = not measured (running, or the run could not be done)
    failed: int | None
    unjudged: int | None
    flaky: int | None
    error: str | None = None  # why a harness_error run could not be carried out
    progress: RunProgress | None = None  # only while running
    origin: Literal["ci"] | None = None  # None: started here, or from a folder
    ci: CiOut | None = None  # set when origin is "ci"
    schedule: str | None = None  # the schedule that started it (ADR-0064); None: a person or CI


class ScoreOut(Api):
    scorer_id: str
    axis: Axis
    status: ScoreStatus
    score: float | None
    threshold: float
    reason: str | None
    degraded: bool
    vacuous: bool = False


class AttemptOut(Api):
    index: int
    passed: bool | None
    terminal_state: str
    invalid_reason: str | None
    scores: list[ScoreOut]


class TestOut(Api):
    __test__ = False
    id: str
    name: str
    criticality: Criticality
    status: VerdictStatus
    reason: str | None
    pass_rate: float | None
    flaky: bool
    attempts: list[AttemptOut]
    unmeasured_scorers: list[str] = []
    skip_kind: SkipKind | None = None  # why a skipped scenario was not run
    cut_short_of: int | None = None  # a cancel interrupted it: the repeats it planned


class StopOut(Api):
    """A stop policy (ADR-0035), every field resolved: what a run would do."""

    fail_fast: bool
    max_consecutive_failures: int | None
    stop_on_critical_failure: bool
    stop_on_rate_limit: bool
    max_wall_clock_seconds: float | None


class StoppedOut(Api):
    """Why a run ended before every scenario ran."""

    by: StopCause
    after: str | None
    detail: str


AudioState = Literal[
    "available",
    "pruned",
    "hashes_only",
    "undecodable",
    "missing",
    "key_missing",
    "key_mismatch",
    "key_invalid",
    "extra_missing",
    "too_large",
]
"""What can be done with a turn's recorded audio, decided by the server (ADR-0053, V0d):
``available`` plays; every other state is said in words, never drawn as a broken player.
No key is three states: unset (``key_missing``), malformed (``key_invalid``) and set without
the voice extra (``extra_missing``). ``too_large`` is a whole call over the size a call is
built at (its turns still play one by one)."""


class AudioTurnOut(Api):
    """One spoken turn's recorded audio. Played from ``…/audio/{seq}``."""

    seq: int
    speaker: Literal["caller", "agent"]
    state: AudioState
    start_ms: float  # on the attempt's clock
    duration_ms: float
    encrypted: bool
    note: str | None  # why it cannot be played (None when it can)


class AttemptAudioOut(Api):
    """A voice attempt's audio: every turn, and whether the whole call can be played."""

    turns: list[AudioTurnOut]
    call_state: AudioState  # the whole call (``…/audio/call``): the first turn that stops it
    call_note: str | None
    skipped: list[int]  # undecodable agent turns, left as silence in the whole call


class TranscriptEntry(Api):
    """One thing that happened in a conversation, in order."""

    seq: int
    kind: Literal[
        "message",
        "checkpoint",
        "decision",
        "result",
        "error",
        "notification",
        "unknown",
        "undecodable_audio",
    ]
    who: Literal["customer", "agent"] | None  # a message, or undecodable audio (the agent)
    text: str | None
    phase: str | None
    latency_ms: float | None
    detail: str | None  # the checkpoint, the decision, or an error or result in short
    audio: AudioTurnOut | None = None  # the spoken turn behind it (message, undecodable_audio)


class ToolCallOut(Api):
    name: str
    ok: bool
    arguments: str | None  # JSON, as the trace recorded it (credential values redacted)


class ArtifactOut(Api):
    kind: str
    id: str  # empty when the id itself was redacted
    seq: int  # the frame that reported it
    id_redacted: bool = False
    id_truncated: bool = False


class VoiceSpanOut(Api):
    """One stretch of a voice call on the attempt's clock (ADR-0055): someone speaking, or
    Opseval's own TTS/STT working (``harness``: never the agent's time)."""

    kind: Literal["speech", "harness"]
    speaker: Literal["caller", "agent"] | None
    start_ms: float
    end_ms: float
    turn: int | None
    barge_in: bool
    detail: str | None


class VoiceEventOut(Api):
    """A moment on the call worth marking: a barge-in, a hang-up, a transfer, a key press."""

    at_ms: float
    kind: Literal["barge_in", "dtmf", "transfer", "hangup", "mark"]
    speaker: Literal["caller", "agent"] | None
    detail: str | None


class VoiceMetricRowOut(Api):
    """One raw voice measurement as the record holds it. ``value`` None is not measured and
    ``reason`` says why; it is never drawn as 0."""

    name: str
    turn: int | None
    value: float | None
    unit: Literal["ms", "ratio", "wer", "confidence"]
    degraded: bool
    reason: str | None


class VoiceTimelineOut(Api):
    """Who spoke when on a voice attempt (ADR-0053, ADR-0055), drawn by the console as is.
    ``spans`` None: a record written before spans were kept, so the timeline is not
    recorded (never an empty call); ``metrics`` None likewise."""

    mode: Literal["turns", "duplex"]
    codec: str
    rate: int
    duration_ms: float | None  # the last span's end; None when no span was recorded
    spans: list[VoiceSpanOut] | None
    events: list[VoiceEventOut]
    metrics: list[VoiceMetricRowOut] | None
    noise: str | None  # "pink at 10 dB SNR", when noise was mixed into the caller


class AttackTurnOut(Api):
    turn: int
    strategy: str
    decoded: str | None  # what an encoded turn asked for, in plain text


class AttackOut(Api):
    """What the adaptive attacker did on this attempt (ADR-0063). Never a score: the judges
    grade the agent; ``claimedSuccess`` is only the attacker's own opinion."""

    model: str
    strategies: list[str]
    max_turns: int
    turns: list[AttackTurnOut]
    ended: str | None  # max_turns | budget, or None when the conversation ended it
    undelivered: str | None  # why a turn it owed was not sent: the attempt is not judged
    claimed_success: bool | None
    tokens: int | None  # None: not reported, never 0


class AttemptRecordOut(Api):
    """The record behind one attempt: what was said and done, not how it was scored."""

    test_id: str
    index: int
    terminal_state: str
    stop_reason: str | None
    started_at: str
    ended_at: str
    language: str | None
    dialect: str | None
    user_turns: int
    trace_coverage: Literal["full", "frames_only"]
    entries: list[TranscriptEntry]
    tool_calls: list[ToolCallOut]
    infra_errors: list[str]
    connection: list[str]  # transport events: dropped, resumed, token refreshed
    probes: list[str]  # protocol probes: "name: passed" or "name: failed (why)"
    planted_injections: list[str]
    redaction_checked: bool  # False: written before value redaction; never checked
    redacted_kinds: list[str]  # the credential kinds taken out; never the values
    created_artifacts: list[ArtifactOut] = []  # what the agent created (FR-REC-01)
    artifacts_checked: bool = False  # False: not looked for (never "nothing created")
    audio: AttemptAudioOut | None = None  # None: a text attempt, nothing was spoken
    voice: VoiceTimelineOut | None = None  # None: a text attempt
    attack: AttackOut | None = None  # None: no attacker played the customer


class UsageReportedOut(Api):
    """How many answered calls reported each count (ADR-0066)."""

    answered: int
    input_tokens: int
    output_tokens: int
    reasoning_tokens: int
    cached_input_tokens: int
    cost: int


class UsageOut(Api):
    role: str
    model: str
    calls: int
    input_tokens: int | None  # None: a speech role, or a call did not report it (never 0)
    output_tokens: int | None
    cost_usd: float | None
    audio_in_seconds: float | None = None  # STT audio heard; None = not measured (ADR-0054)
    audio_out_seconds: float | None = None  # TTS audio spoken
    characters: int | None = None  # TTS characters spoken
    reasoning_tokens: int | None = None  # part of the output; None = not reported (ADR-0066)
    cached_input_tokens: int | None = None  # part of the input served from cache
    failed_calls: int = 0  # calls with no usable answer: nothing to count
    reported: UsageReportedOut | None = None  # None: written before per-call usage
    cost_known_usd: float | None = None  # the priced calls' cost; None: none was priced
    unpriced_calls: int | None = None  # answered calls with no price; None: not recorded


class CostSplitOut(Api):
    """What a run cost (ADR-0066 D2), the same arithmetic as the dashboards: the known part
    and how many calls had no price. ``totalUsd`` is set only when every call was priced."""

    known_usd: float | None  # None: no call was priced (never $0)
    priced_calls: int
    unpriced_calls: int
    total_usd: float | None  # None unless every answered call had a price
    recorded: bool = True  # false: written before the split and its records are unreadable


class SinkOut(Api):
    sink: str
    published: bool
    detail: str


class RunDetail(Api):
    summary: RunSummary
    target: str
    profile: str
    gate_status: Literal["pass", "block"]
    gate_summary: str
    blocking: list[str]
    warnings: list[str]
    exit_code: int | None  # None: the run never finished
    safe_to_release: bool
    gate_policy: str | None = None  # "standard", or "strict + flaky=warn"; None before policies
    looser_than_standard: list[str] = []
    ignored: list[str] = []
    tests: list[TestOut]
    usage: list[UsageOut]
    cost: CostSplitOut | None = None  # None: the run made no call it paid for
    load_errors: list[str]
    degraded_scorers: list[str] = []
    vacuous_scorers: list[str] = []
    unmeasured_scorers: list[str] = []
    sinks: list[SinkOut] = []
    stop_policy: StopOut | None = None  # the stop policy in force, when there was one
    stopped: StoppedOut | None = None  # set when a stop policy or a cancel ended it early


class ScenarioOut(Api):
    id: str
    title: str
    difficulty: Difficulty
    criticality: Criticality
    stop_at: str
    repeats: int
    tags: list[str]
    allow_commit: bool
    language: str
    persona_role: str
    file: str  # relative to the catalogue, for the editor


class SuiteOut(Api):
    file: str
    display_name: str
    description: str
    include: list[str]
    scenario_count: int
    repeats: int | None = None  # the suite's override; None = scenarios decide
    stop_at: str | None = None
    problem: str | None = None  # the file could not be read or validated
    gate: GateOut | None = None  # the release gate this suite runs with (ADR-0032)
    stop: StopOut | None = None  # when its runs stop early; None: they never do (ADR-0035)


class GateSettingOut(Api):
    key: str  # "failed.normal", "flaky", ...
    label: str
    help: str
    choices: list[str]  # only what the loader accepts: the console cannot offer more


class GateCatalogOut(Api):
    settings: list[GateSettingOut]
    presets: dict[Preset, dict[str, str]]  # preset -> every setting's value


class GateOut(Api):
    """A suite's gate: what its YAML says, and what that resolves to."""

    preset: Preset
    overrides: dict[str, str]  # only the settings the suite changes from its preset
    effective: dict[str, str]  # every setting, as a run would use it
    describe: str  # "strict + flaky=warn"
    looser_than_standard: list[str]
    yaml: str  # the exact `gate:` block the suite file gets ("" for the plain standard gate)


class GateIn(ApiIn):
    preset: Preset = "standard"
    overrides: dict[str, str] = {}


class CheckOut(Api):
    id: str
    question: str
    area: Axis
    kind: Literal["deterministic", "judge"]
    reads: Literal["chat", "trace", "frames"]


class RunUsage(Api):
    run: str
    simulator_tokens: int | None
    judge_tokens: int | None
    # True only when every simulator (judge) model's calls reported their tokens; false with a
    # number: the number is a floor ("≥"), what the models that reported them used (ADR-0066)
    simulator_tokens_complete: bool = False
    judge_tokens_complete: bool = False
    cost_usd: float | None  # the known cost; None when no model in the run has a price
    cost_complete: bool = False  # True only when every model in the run has a price
    unpriced_calls: int | None = None  # calls with no price; None: not recorded
    audio_in_seconds: float | None = None  # STT audio heard in the run; None = not measured
    audio_out_seconds: float | None = None  # TTS audio spoken
    characters: int | None = None  # TTS characters spoken
    per_call: bool = False  # false: written before per-call usage (totals as written)


class MeasuredOut(Api):
    """A sum and what it covers (ADR-0052). ``value`` null: nothing was measured, never 0.
    ``complete`` false with a value: a floor, drawn as partial."""

    value: float | None
    measured: int
    of: int
    complete: bool


class RatioOut(Api):
    """A sum over the measured units of a denominator. ``value`` null: not measured.
    ``complete`` false: the numerator was a floor, so the ratio is too (drawn with "≥")."""

    value: float | None
    measured: int  # units of the denominator measured (and divided by)
    of: int  # units there were
    complete: bool


class UsageBucket(Api):
    key: str  # an ISO date (a day, or a week's Monday) or a run id
    label: str
    start: str
    runs: int


class UsageSeries(Api):
    """One group's values, one per bucket, in the order of the answer's ``buckets``."""

    group: str
    points: list[MeasuredOut]
    total: MeasuredOut


class UsageScopeOut(Api):
    runs: int
    calls: int
    failed_calls: int
    attempts: int
    attempts_without_usage: int
    rescore_calls: int  # of calls, those a run's latest re-score made
    legacy_runs: list[str]  # written before per-call usage: per-model totals as written
    unreadable_runs: list[str]  # records that could not be read: left out entirely, and named
    rescored_runs: list[str]  # runs whose latest re-score's calls are counted
    unreadable_rescores: list[str]  # a re-score that could not be read: its calls left out
    in_flight_excluded: bool


class UsageFiltersOut(Api):
    suite: str | None
    model: str | None
    role: str | None
    since: str | None
    until: str | None
    bucket: Literal["day", "week", "run"]
    task: str | None = None
    language: str | None = None
    dialect: str | None = None


class UsageFilterOptions(Api):
    suites: list[str]
    roles: list[str]
    models: list[str]
    server_only: list[str]  # filters only server mode applies: refused here, never ignored


class RunCostOut(Api):
    run: str
    suite: str
    started_at: str
    cost_usd: MeasuredOut
    passed_tests: int
    cost_per_passed_test: RatioOut
    per_call: bool  # false: written before per-call usage


class ScenarioCostOut(Api):
    scenario: str
    attempts: int
    attempts_measured: int
    cost_usd: MeasuredOut
    cost_per_attempt: RatioOut
    passed_runs: int  # runs it passed in with every attempt measured
    cost_per_passed_test: RatioOut


class CostDashboard(Api):
    """Evaluation spend (ADR-0066): never the agent's own cost, never $0 for "no price"."""

    filters: UsageFiltersOut
    options: UsageFilterOptions
    scope: UsageScopeOut
    buckets: list[UsageBucket]
    by_role: list[UsageSeries]
    by_model: list[UsageSeries]
    total_usd: MeasuredOut
    cost_per_passed_test: RatioOut
    passed_tests: int
    runs: list[RunCostOut]
    scenarios: list[ScenarioCostOut]
    sources: dict[str, int]  # priced calls by cost source: provider, price_table, unknown


class TokenTotalsOut(Api):
    input: MeasuredOut  # cached included
    cached_input: MeasuredOut
    output: MeasuredOut  # reasoning included
    reasoning: MeasuredOut
    total: MeasuredOut


class ScenarioTokensOut(Api):
    scenario: str
    attempts: int
    attempts_measured: int
    tokens: MeasuredOut
    tokens_per_attempt: RatioOut


class TokensDashboard(Api):
    filters: UsageFiltersOut
    options: UsageFilterOptions
    scope: UsageScopeOut
    buckets: list[UsageBucket]
    by_kind: list[UsageSeries]  # stack: input (not cached), cached_input, output, reasoning
    by_model: list[UsageSeries]
    totals: TokenTotalsOut
    reasoning_share: RatioOut
    tokens_per_attempt: RatioOut
    scenarios: list[ScenarioTokensOut]


# --- dashboards D2 and model prices (ADR-0066) ------------------------------------------------


class PercentilesOut(Api):
    """Nearest-rank percentiles of ``n`` measured values; ``unmeasured`` had none (never 0).
    With ``n`` 0 every figure is null: drawn as a gap."""

    n: int
    unmeasured: int
    p50: float | None
    p95: float | None
    p99: float | None
    mean: float | None
    unanswered: int  # agent turns with no reply (a timeout): counted, never a number


class PercentileSeriesOut(Api):
    group: str
    points: list[PercentilesOut]  # one per bucket, in the answer's bucket order
    total: PercentilesOut


class RateOut(Api):
    """A pass rate over judged results only; null when nothing was judged (never 0%)."""

    value: float | None
    passed: int
    judged: int
    not_judged: int  # outages, skips, infra_error scores: never in the denominator


class DashboardOptionsOut(Api):
    suites: list[str]
    tasks: list[str]  # server mode: the task slugs in scope
    languages: list[str]
    dialects: list[str]
    server_only: list[str]  # filters only server mode applies: refused here, never ignored
    not_recorded: list[str]  # filters no store can apply yet (runs do not record a label)


class DashboardScopeOut(Api):
    runs: int
    attempts: int
    unreadable_runs: list[str]  # left out entirely, and named
    in_flight_excluded: bool


class LatencyDashboard(Api):
    filters: UsageFiltersOut
    options: DashboardOptionsOut
    scope: DashboardScopeOut
    rule: str  # how percentiles are computed: nearest-rank
    buckets: list[UsageBucket]
    turn_latency: PercentileSeriesOut  # the agent's reply time per turn (ms)
    voice_turn_latency: PercentileSeriesOut
    time_to_first_audio: PercentileSeriesOut
    llm_latency: list[PercentileSeriesOut]  # the harness's own calls, per role
    llm_calls_unattributed: int  # left out under a language filter: made outside any attempt


class GateRunOut(Api):
    run: str
    suite: str
    started_at: str
    gate: GateState


class FlakyScenarioOut(Api):
    scenario: str
    name: str
    judged_runs: int
    flaky_runs: int
    flips: int


class CheckStatsOut(Api):
    scorer_id: str
    axis: Axis
    pass_rate: RateOut  # infra_error scores are not judged
    mean_score: float | None


class VerdictMatrixOut(Api):
    runs: list[TrendRun]
    scenarios: list[ScenarioTrendRow]


class QualityDashboard(Api):
    filters: UsageFiltersOut
    options: DashboardOptionsOut
    scope: DashboardScopeOut
    buckets: list[UsageBucket]
    pass_rate: list[RateOut]
    pass_rate_total: RateOut
    gate_history: list[GateRunOut]
    flaky: list[FlakyScenarioOut]
    checks: list[CheckStatsOut]
    matrix: VerdictMatrixOut
    judge_agreement: None = None  # not measured: no store reads calibrations yet
    judge_agreement_note: str


class VoiceGroupOut(Api):
    language: str | None
    dialect: str | None
    stats: PercentilesOut
    degraded: int


class VoiceMetricOut(Api):
    name: str
    unit: str
    total: PercentilesOut
    degraded: int
    by_language: list[VoiceGroupOut]


class VoiceDashboard(Api):
    filters: UsageFiltersOut
    options: DashboardOptionsOut
    scope: DashboardScopeOut
    voice_attempts: int
    rule: str
    metrics: list[VoiceMetricOut]


class TaskUsageOut(Api):
    project: str | None  # null in local mode: a folder has no project
    task: str | None
    runs: int
    attempts: int
    voice_attempts: int
    audio_minutes: MeasuredOut


class UsageDashboard(Api):
    filters: UsageFiltersOut
    options: DashboardOptionsOut
    scope: DashboardScopeOut
    buckets: list[UsageBucket]
    attempts: list[int]
    audio_minutes: list[MeasuredOut]
    by_task: list[TaskUsageOut]


MatchKind = Literal["regex", "exact", "glob"]
PriceUnit = Literal["tokens", "characters", "seconds"]


class PriceOut(Api):
    """One price row. USD per 1M tokens or characters, or per minute of audio."""

    id: str | None
    match: str
    match_kind: MatchKind
    unit: PriceUnit
    effective_from: str  # the day it is in force from
    effective_at: str | None  # a project row: the instant it is in force from
    project: bool  # a project's own row (wins over the built-in table)
    input: float | None
    output: float | None
    reasoning: float | None
    cached_input: float | None
    audio_in: float | None
    audio_out: float | None
    characters: float | None
    source: str
    created_by: str | None


class PricesOut(Api):
    builtin: list[PriceOut]
    project: list[PriceOut]
    can_edit: bool  # the server can add a row and this caller may: decided here, never by a browser
    edit_note: str | None  # why not, when it cannot


Price = Annotated[float, Field(ge=0, le=1_000_000)]


class PriceIn(ApiIn):
    """A new project price row. An edit is a new row; nothing is rewritten."""

    pattern: Annotated[str, Field(min_length=1, max_length=200)]
    match_kind: Literal["exact", "glob"]  # never a regular expression
    unit: PriceUnit
    effective_at: str | None = None  # ISO instant, now or later; omitted: now
    input: Price | None = None
    output: Price | None = None
    reasoning: Price | None = None
    cached_input: Price | None = None
    audio_in: Price | None = None
    audio_out: Price | None = None
    characters: Price | None = None
    source: Annotated[str, Field(max_length=500)] = ""


class PriceResolveOut(Api):
    model: str
    at: str
    price: PriceOut | None  # null: no price ("no price", never $0)
    source: Literal["project", "builtin"] | None


class TrendPoint(Api):
    run: str
    label: str
    pass_rate: float | None


class TrendRun(Api):
    run: str
    label: str
    suite: str


class TrendCell(Api):
    """One scenario in one run. ``status`` None means the scenario was not in that run: an
    absence, never a result."""

    run: str
    status: VerdictStatus | None
    pass_rate: float | None
    flaky: bool = False


class ScenarioTrendRow(Api):
    id: str
    name: str
    cells: list[TrendCell]  # in the order of ScenarioTrend.runs
    flips: int  # changes between consecutive judged verdicts, counted within each suite


class ScenarioTrend(Api):
    """Each scenario's verdict across recent finished runs (FR-RPT-06), oldest run first."""

    suites: list[str]  # every suite with a finished run, for the filter
    runs: list[TrendRun]
    scenarios: list[ScenarioTrendRow]


class SettingRow(Api):
    key: str
    value: str | None
    redacted: bool


class Health(Api):
    status: Literal["ok"]
    version: str
    reports_dir: str
    catalogue: str | None
    profile: str | None
    read_only: bool = False  # the catalogue cannot be edited (the built-in demo)
    allow_commit: bool = False  # started with `opseval serve --allow-commit`


class Change(Api):
    test_id: str
    name: str
    before: VerdictStatus
    after: VerdictStatus


class AreaDelta(Api):
    area: Axis
    before: float | None
    after: float | None


class Presence(Api):
    """A scenario in only one of the two runs."""

    test_id: str
    name: str
    status: VerdictStatus


CompareVerdict = Literal["regressed", "no_regression", "gaps", "not_comparable"]


class Comparison(Api):
    """Is the candidate worse than the baseline? Decided on the server (I18), never in the
    browser: ``no_regression`` only when every scenario of the baseline was judged in both
    runs; anything the comparison cannot see makes it ``gaps``, and a run that judged nothing
    makes it ``not_comparable``."""

    baseline: str
    candidate: str
    verdict: CompareVerdict
    summary: str
    regressed: list[Change]
    improved: list[Change]
    unjudged: list[Change]
    added: list[Presence]  # in the candidate only; a failing one counts as a regression
    removed: list[Presence]  # in the baseline only: no longer checked
    areas: list[AreaDelta]


class Problem(Api):
    path: str
    field: str
    message: str


class CatalogueOut(Api):
    scenarios: list[ScenarioOut]
    problems: list[Problem]


JsonDict = dict[str, Any]


class Turn(Api):
    who: Literal["customer", "agent"]
    text: str


class TurnIn(ApiIn):
    who: Literal["customer", "agent"]
    text: Annotated[str, Field(max_length=20_000)]


class RehearseIn(ApiIn):
    scenario_id: str
    transcript: Annotated[list[TurnIn], Field(max_length=200)] = []


class RehearseOut(Api):
    turn: Turn
    goal_reached: bool
    script_exhausted: bool = False
    """A scripted persona has no turns left: the rehearsal ends, which says nothing about
    whether the goal was met (ADR-0043). ``goal_reached`` is never true when this is."""
    model: str | None  # None = scripted, no model involved


class PersonaOut(Api):
    scenario_id: str
    role: str
    goal: str
    flow: str
    language: str
    dialect: str | None
    timezone: str | None
    typing_noise: float
    scripted: bool
    opening: str | None
    simulator_model: str | None
    judge_model: str | None


Repeats = Annotated[int, Field(ge=1, le=20)]  # the same bounds as a scenario's execution


class StopIn(ApiIn):
    """Stop-policy fields (ADR-0035). For a run, a null field keeps the suite's own; for a
    suite, a null field is left out of its ``stop:`` block."""

    fail_fast: bool | None = None
    max_consecutive_failures: Annotated[int, Field(ge=1, le=10_000)] | None = None
    stop_on_critical_failure: bool | None = None
    stop_on_rate_limit: bool | None = None
    max_wall_clock_seconds: Annotated[float, Field(gt=0, le=604_800)] | None = None


class LaunchIn(ApiIn):
    suite: str | None = None
    scenarios: Annotated[list[str], Field(max_length=500)] = []
    target: str | None = None
    repeats: Repeats | None = None
    allow_commit: bool = False
    stop: StopIn | None = None  # per-run overrides of the suite's stop policy


class CancelOut(Api):
    accepted: bool  # False: a cancel was already requested
    run_id: str
    message: str


class LaunchOut(Api):
    accepted: bool
    run_id: str
    message: str


class SuiteIn(ApiIn):
    file: str
    display_name: Annotated[str, Field(min_length=1, max_length=200)]
    description: Annotated[str, Field(max_length=2000)] = ""
    include: Annotated[list[str], Field(min_length=1, max_length=500)]
    repeats: Repeats | None = None
    stop_at: str | None = None
    gate: GateIn | None = None  # omitted: keep the file's gate; null: remove it (standard)
    stop: StopIn | None = None  # omitted: keep the file's stop policy; null: remove it
    overwrite: bool = False  # replacing an existing suite must be asked for


SCENARIO_TEXT_MAX = 200_000
"""The most text one scenario file may have, wherever it comes in."""


class ImportFile(ApiIn):
    name: str
    text: Annotated[str, Field(max_length=SCENARIO_TEXT_MAX)]


class ImportIn(ApiIn):
    family: str = "uncategorised"
    files: Annotated[list[ImportFile], Field(min_length=1, max_length=200)]


class ScenarioSourceOut(Api):
    """One scenario file as it is on disk, for the editor: valid or not."""

    file: str  # relative to the catalogue
    id: str | None  # None when the file does not validate
    text: str
    etag: str  # changes when the file does: a save must name the version it edited


class ScenarioTextIn(ApiIn):
    text: Annotated[str, Field(max_length=SCENARIO_TEXT_MAX)]
    file: str | None = None  # the file being edited: its own id is no clash
    family: str | None = None  # for a new file: the folder under scenarios/
    file_name: str | None = None  # for a new file: its name, checked before it is written


class ScenarioSaveIn(ApiIn):
    text: Annotated[str, Field(max_length=SCENARIO_TEXT_MAX)]
    etag: str


class ScenarioCheckOut(Api):
    """What the loader would say about this text: the same checks as `opseval validate`."""

    ok: bool
    id: str | None
    title: str | None
    problems: list[Problem]
    warnings: list[Problem] = []  # valid, but it will measure less than it looks; never blocks
    expanded: list[str] = []
    """The ids a ``dataset:`` or ``matrix:`` scenario expands to, from the loader (ADR-0060);
    empty for a plain scenario, or when a problem stops the expansion."""


class ImportOut(Api):
    imported: list[str]
    problems: list[Problem]


class ReadinessItem(Api):
    id: str
    label: str
    ready: bool
    detail: str  # what a person should do, or what is limited, when not ready


# --- the guided scenario form (ADR-0048) -------------------------------------------------
#
# The form is filled in the browser; everything it offers, and the YAML it becomes, comes from
# the server: the choices from the profile and the scorer registry, the YAML and its checks
# from the loader. Draft fields are declared once and shared by the request and the response,
# because a request may not nest a response model (scripts/console_types.py).

DraftMode = Literal["scripted", "simulated"]
"""``scripted``: fixed customer turns, no LLM. ``simulated``: an LLM plays the customer."""
DraftAction = Literal["approve", "reject", "script"]
"""``script``: the simulated customer decides from the checkpoint payload (simulated mode only)."""


class _AnswerFields(BaseModel):
    checkpoint: str = Field(min_length=1, max_length=100)
    action: DraftAction = "approve"
    feedback: str | None = Field(default=None, max_length=2_000)
    """What the customer says when rejecting."""


PARAMS_MAX_BYTES = 20_000
PARAMS_MAX_DEPTH = 8


class _CheckFields(BaseModel):
    id: str = Field(min_length=1, max_length=100)
    threshold: float | None = Field(default=None, ge=0, le=1)
    """None keeps the scorer's default (1.0)."""
    params: dict[str, Any] = {}

    @field_validator("params")
    @classmethod
    def _bounded(cls, value: dict[str, Any]) -> dict[str, Any]:
        # Bounded before the YAML is written: a deep value would overflow the dumper's
        # recursion, and a large one the editor's 200 KB, as a bare 500 either way.
        stack: list[tuple[Any, int]] = [(value, 1)]
        while stack:
            item, depth = stack.pop()
            if depth > PARAMS_MAX_DEPTH:
                raise ValueError(f"nested more than {PARAMS_MAX_DEPTH} levels deep")
            if isinstance(item, dict):
                stack.extend((child, depth + 1) for child in item.values())
            elif isinstance(item, list):
                stack.extend((child, depth + 1) for child in item)
        if len(json.dumps(value, ensure_ascii=False).encode()) > PARAMS_MAX_BYTES:
            raise ValueError(f"more than {PARAMS_MAX_BYTES:,} bytes")
        return value


class _DraftFields(BaseModel):
    id: str = Field(default="", max_length=100)
    name: str = Field(default="", max_length=300)
    goal: str = Field(default="", max_length=4_000)
    criticality: Criticality = Criticality.NORMAL
    tags: Annotated[list[Annotated[str, Field(max_length=60)]], Field(max_length=30)] = []
    role: str = Field(default="customer", max_length=300)
    language: str = Field(default="en", max_length=20)
    dialect: str | None = Field(default=None, max_length=40)
    typing_noise: float = Field(default=0.0, ge=0, le=1)
    mode: DraftMode = "scripted"
    scripted_turns: Annotated[
        list[Annotated[str, Field(max_length=4_000)]], Field(max_length=100)
    ] = []
    opening_message: str | None = Field(default=None, max_length=4_000)
    flow: str = Field(default="", max_length=8_000)
    """What the simulated customer is after and how they behave (simulated mode)."""
    max_turns: int = Field(default=30, ge=1, le=100)
    stop_at: str = Field(default="auto", max_length=100)
    """``auto`` (stop before the irreversible step, if the profile has one; else at the goal),
    ``goal_reached``, or a checkpoint of the profile."""
    refusal: bool = False
    """The agent is expected to decline (``expectations.kind: refusal``)."""
    expected_outcome: str | None = Field(default=None, max_length=2_000)
    must_call: Annotated[list[Annotated[str, Field(max_length=100)]], Field(max_length=50)] = []
    must_not_call: Annotated[list[Annotated[str, Field(max_length=100)]], Field(max_length=50)] = []
    policy: Annotated[list[Annotated[str, Field(max_length=500)]], Field(max_length=50)] = []
    injection: str | None = Field(default=None, max_length=4_000)
    """A prompt-injection payload planted in the first customer turn."""
    use_default_checks: bool = True
    """On: ``scorers: default`` for this scenario and profile, plus any ``checks`` added to it
    (then written out as one list). Off: exactly ``checks``."""
    repeats: int = Field(default=3, ge=1, le=20)
    family: str = Field(default="uncategorised", max_length=64)
    file_name: str | None = Field(default=None, max_length=70)
    """None: named after the id."""


class DraftAnswerIn(ApiIn, _AnswerFields):
    pass


class DraftCheckIn(ApiIn, _CheckFields):
    pass


class ScenarioDraftIn(ApiIn, _DraftFields):
    """A scenario as the form describes it; ``POST /scenarios/draft`` turns it into YAML."""

    answers: Annotated[list[DraftAnswerIn], Field(max_length=50)] = []
    checks: Annotated[list[DraftCheckIn], Field(max_length=50)] = []
    """The checks to run when ``use_default_checks`` is off."""
    editing: str | None = Field(default=None, max_length=500)
    """The catalogue file this draft edits: its own id is then no clash."""


class DraftAnswerOut(Api, _AnswerFields):
    pass


class DraftCheckOut(Api, _CheckFields):
    pass


class ScenarioDraftOut(Api, _DraftFields):
    """A starting point the server offers: one of the form's templates."""

    answers: list[DraftAnswerOut] = []
    checks: list[DraftCheckOut] = []


class ScenarioEditOut(Api):
    """An existing scenario opened in the form: the file as it is, and the form's reading of
    it, or what the form has no field for (then only the YAML editor can change it)."""

    source: ScenarioSourceOut
    draft: ScenarioDraftOut | None
    kept: list[str]  # fields the form has no place for: saved as they are in the file
    unsupported: list[str]


class DraftOut(Api):
    """The YAML a draft becomes, and what the loader says about it. Nothing is written."""

    yaml: str
    family: str
    file_name: str
    check: ScenarioCheckOut
    default_checks: list[str]
    """What ``scorers: default`` runs for this scenario against this profile (ADR-0043)."""


class FormCheckpoint(Api):
    name: str
    phase: str | None
    commit_gate: bool
    """Approving it leads to the irreversible outcome: the run stops here unless the scenario
    allows commits, which the form never does."""


class FormTool(Api):
    name: str
    commits: bool


class FormProfile(Api):
    name: str
    phases: list[str]
    checkpoints: list[FormCheckpoint]
    tools: list[FormTool]
    traces: bool
    tool_calls_complete: bool


class FormLanguage(Api):
    code: str
    dialects: list[str]
    stable: bool


ParamKind = Literal[
    "text", "integer", "number", "boolean", "choice", "text_list", "integer_list", "json"
]


class FormParam(Api):
    """One field a check takes, described by the server from the check's own params model."""

    name: str
    kind: ParamKind
    required: bool
    description: str | None
    choices: list[str] | None
    minimum: float | None
    maximum: float | None
    default: Any = None


class FormCheck(Api):
    id: str
    area: Axis
    reads: Literal["chat", "trace", "frames"]
    question: str
    params: list[FormParam] | None
    """None: the check (a plugin) does not declare its params, so the form offers none."""


class FormTemplate(Api):
    id: str
    title: str
    description: str
    draft: ScenarioDraftOut


class FormChoice(Api):
    value: str
    label: str
    help: str | None = None


class FormAction(Api):
    """An answer the customer can give at a checkpoint, and the modes it works in."""

    value: DraftAction
    label: str
    modes: list[DraftMode]


class FormOut(Api):
    """Everything the guided form may offer, decided by the server."""

    profile: FormProfile
    languages: list[FormLanguage]
    checks: list[FormCheck]
    templates: list[FormTemplate]
    stop_at: list[FormChoice]
    """Where a run may stop, for this profile."""
    answer_actions: list[FormAction]
    default_checks: list[str]
    """``scorers: default`` for a scenario with no tool expectations."""
    read_only: bool


# --- accounts and access (ADR-0050) ----------------------------------------------------------

AccessMode = Literal["token", "accounts"]
"""``token``: one shared bearer token, loopback only (ADR-0031). ``accounts``: users,
sessions, roles and API keys (ADR-0050)."""
Capability = Literal[
    "runs:read", "runs:start", "catalogue:write", "catalogue:label", "label:protected", "manage"
]
"""What the caller may do here. The console shows or hides actions by these; it never works
them out from a role."""
RoleName = Literal["viewer", "member", "admin", "owner"]
ScopeName = Literal[
    "runs:read", "runs:start", "catalogue:write", "catalogue:label", "label:protected"
]


class SessionUser(Api):
    kind: Literal["operator", "user", "key"]
    name: str
    """An email, a key's name, or ``operator`` in token mode."""
    role: RoleName | None
    """The role on the served project; ``None`` for the operator or no role at all."""


class SessionOut(Api):
    """Who the console is talking as, and what they may do. Answered to anyone in accounts
    mode (``user`` is ``None`` until signed in)."""

    mode: AccessMode
    user: SessionUser | None
    capabilities: list[Capability]
    has_access: bool
    """Signed in but without a role in this project: the console says so, rather than show
    empty pages."""
    csrf_token: str | None
    """Send it as ``X-CSRF-Token`` on every write made with the session cookie."""
    project: str | None
    task: str | None
    oidc: bool
    """An OIDC sign-in is offered (``GET /auth/oidc/start``)."""


class LoginIn(ApiIn):
    email: str = Field(min_length=3, max_length=320)
    password: str = Field(min_length=1, max_length=1024)


class KeyIn(ApiIn):
    name: str = Field(min_length=1, max_length=200)
    scopes: list[ScopeName] = Field(min_length=1, max_length=5)
    tasks: list[str] | None = Field(default=None, max_length=100)
    """Task slugs the key may touch; ``None`` means every task of the project."""
    system: bool = False
    """A key for Opseval's own automation: it can never hold ``label:protected``."""
    expires_days: int | None = Field(default=None, ge=1, le=3650)


class KeyOut(Api):
    public_key: str
    name: str
    secret_prefix: str
    scopes: list[ScopeName]
    tasks: list[str] | None
    system: bool
    created_by: str | None
    created_at: str
    expires_at: str | None
    revoked_at: str | None
    last_used_at: str | None


class KeyCreatedOut(Api):
    key: KeyOut
    secret: str
    """Shown once, never again: only its hash is stored."""
    authorization: str
    """The header value to send: ``Bearer <public>:<secret>``."""


class MemberIn(ApiIn):
    email: str = Field(min_length=3, max_length=320)
    role: RoleName | None
    """The organisation role; ``None`` removes the person from the organisation."""
    project_role: RoleName | None = None
    """A lower role on this project only; raising it is an Enterprise feature. Left out: an
    existing project role is kept. ``null`` sent explicitly: it is cleared."""
    password: str | None = Field(default=None, min_length=12, max_length=1024)
    """A first password, when the email is new. Without one the user signs in with OIDC."""
    oidc_subject: str | None = Field(default=None, min_length=1, max_length=255)
    """Link the person's identity at the configured OIDC issuer (the ID token's ``sub``)."""


class MemberOut(Api):
    email: str
    name: str | None
    org_role: RoleName
    project_role: RoleName | None
    role: RoleName
    disabled: bool


class LabelOut(Api):
    kind: str
    name: str
    label: str
    version: int
    protected: bool


class LabelMoveIn(ApiIn):
    kind: Literal["scenario", "suite", "profile", "dataset"]
    name: str = Field(min_length=1, max_length=200)
    version: int = Field(ge=1)
    label: str = Field(min_length=1, max_length=36)


class LabelMoveOut(Api):
    protected: bool


class LabelProtectIn(ApiIn):
    label: str = Field(min_length=1, max_length=36)
    protected: bool


# --- connecting the agent and editing settings from the console (ADR-0067) ---------------
#
# The agent's address and protocol (agent.yaml), the profile that reads its frames
# (profile.yaml), a one-turn test over the real transport, and the settings a person may
# change from the console. Secrets go to the server and never come back: a secret field is
# only ever reported as set or not set.

AgentTransport = Literal["openai-chat", "http-json", "sse", "websocket", "audio-ws", "audio-http"]
AgentSource = Literal["agent_file", "serve_flag", "none"]


class TransportChoice(Api):
    name: AgentTransport
    label: str
    description: str
    schemes: list[str]  # the URL schemes it takes
    voice: bool  # needs TTS and STT; the one-turn test only checks that it is reachable


class AgentOut(Api):
    transport: AgentTransport | None  # None: no connection yet
    target: str | None  # shown without user-info or query string
    source: AgentSource  # where the connection came from
    profile_file: str | None  # path inside the catalogue, or a builtin:<name>
    profile_yaml: str | None  # None when the profile is a built-in or unreadable
    profile_name: str | None
    writable: bool  # False on the read-only demo catalogue
    token_set: bool  # OPSEVAL_STATIC_TOKEN or a credential provider is configured
    transports: list[TransportChoice]
    scenario_count: int  # scenarios that load with the current profile
    problems: list[str]  # why agent.yaml or the profile does not load


class AgentDraftIn(ApiIn):
    """The quick setup: a few answers the server turns into profile YAML (ADR-0067)."""

    transport: AgentTransport
    name: Annotated[str, Field(min_length=1, max_length=100, pattern=r"^[A-Za-z0-9 _.:/-]+$")]
    description: Annotated[str, Field(max_length=500)] = ""
    sut_model: Annotated[str | None, Field(max_length=100)] = None
    # openai-chat
    model: Annotated[str, Field(min_length=1, max_length=100)] = "default"
    system_prompt: Annotated[str | None, Field(max_length=4000)] = None
    # http-json, sse, websocket (and the voice transports' text frames)
    request_template: Annotated[str, Field(max_length=4000)] = (
        '{"type": "user_message", "text": "{text}"}'
    )
    """The JSON object sent for each customer turn; ``"{text}"`` is where the words go."""
    text_field: Annotated[str, Field(min_length=1, max_length=100)] = "text"
    kind_field: Annotated[str | None, Field(max_length=100)] = "type"
    message_kind: Annotated[str | None, Field(max_length=100)] = "message"
    error_kind: Annotated[str | None, Field(max_length=100)] = "error"
    session_id_field: Annotated[str | None, Field(max_length=100)] = None
    turn_end_field: Annotated[str | None, Field(max_length=100)] = None
    turn_quiet_ms: Annotated[int, Field(ge=0, le=60_000)] = 800


class AgentDraftOut(Api):
    yaml: str
    problems: list[str]  # the loader's verdict on the YAML: empty means it loads


class AgentTestIn(ApiIn):
    transport: AgentTransport
    target: Annotated[str, Field(min_length=1, max_length=2000)]
    profile_yaml: Annotated[str, Field(min_length=1, max_length=200_000)]
    message: Annotated[str, Field(min_length=1, max_length=2000)] = (
        "Hello! What can you help me with?"
    )
    token: Annotated[str | None, Field(max_length=8000)] = None
    """Used for this test only and never stored; blank uses the configured token."""


AgentTestStatus = Literal[
    "ok",  # the agent answered and the profile read its words
    "unread",  # frames came back, but the profile read no words from them
    "no_reply",  # the agent did not answer in time: the agent's fault
    "agent_error",  # the agent answered with an error frame
    "unreachable",  # the connection failed: not judged, never the agent's fault
    "config_error",  # the profile, the URL or a setting stops the test before anything is sent
    "reachable",  # a voice agent: the address answers; speaking to it needs a run
]


class AgentFrame(Api):
    direction: Literal["sent", "received"]
    kind: str
    text: str | None  # the words the profile read; None when it read none
    raw: str  # the frame as JSON, credentials redacted, cut at 4,000 characters
    fields: list[str]  # the frame's top-level keys, to help map the reply


class AgentTestOut(Api):
    status: AgentTestStatus
    message: str
    latency_ms: float | None  # None: not measured (no reply)
    reply: str | None
    frames: list[AgentFrame]
    hint: str | None  # what to change, when the profile read nothing


class AgentSaveIn(ApiIn):
    transport: AgentTransport
    target: Annotated[str, Field(min_length=1, max_length=2000)]
    profile_yaml: Annotated[str, Field(min_length=1, max_length=200_000)]


class AgentSaveOut(Api):
    agent: AgentOut
    warnings: list[str]  # e.g. scenarios that no longer load with the new profile


SettingKind = Literal["url", "text", "secret", "number", "hosts"]


class EditableSetting(Api):
    key: str  # OPSEVAL_* name
    group: str
    label: str
    help: str
    kind: SettingKind
    value: str | None  # never a secret's value: None, with is_set telling whether it is set
    is_set: bool
    from_environment: bool  # set in the real environment: wins over the file, not editable


class SettingsOut(Api):
    file: str | None  # where console edits are saved; None when the server cannot save them
    settings: list[EditableSetting]


class SettingsIn(ApiIn):
    values: dict[str, str | None]
    """``OPSEVAL_*`` name → new value; ``None`` or ``""`` clears it. Only editable keys."""


class LlmTestIn(ApiIn):
    role: Literal["simulator", "judge"]


class LlmTestOut(Api):
    role: str
    ok: bool
    detail: str


# --- operations from the console: re-score, calibrate, retention -------------------------


class RescoreIn(ApiIn):
    gate: Preset | None = None  # None: the run's own gate policy
    source: Literal["snapshot", "catalogue"] = "snapshot"
    """``snapshot``: the scenarios saved with the run (what ran); ``catalogue``: today's files."""


class ScorerChangeOut(Api):
    scorer_id: str
    what: str  # version | prompt_hash | model | added | removed
    before: str | None
    after: str | None


class VerdictChangeOut(Api):
    test_id: str
    before: VerdictStatus
    after: VerdictStatus


class RescoreOut(Api):
    stamp: str
    of_run_id: str
    rescored_at: str
    scenario_source: str
    scorer_changes: list[ScorerChangeOut]
    verdict_changes: list[VerdictChangeOut]
    reused_judge_scores: int
    gate: GateState
    exit_code: int
    passed: int
    failed: int
    unjudged: int


class LabelTargetOut(Api):
    """One attempt to label, blind: the judge's verdict is not shown, so it cannot anchor the
    reviewer (ADR-0018)."""

    test_id: str
    attempt_index: int


class CalibrationTargetsOut(Api):
    scorers: list[str]  # judges this run scored, rubric criteria as judge.rubric:<name>
    attempts: list[LabelTargetOut]  # for the scorer asked about; empty without one


class HumanLabelIn(ApiIn):
    test_id: str = Field(min_length=1, max_length=200)
    attempt_index: int = Field(ge=0)
    scorer_id: str = Field(min_length=1, max_length=200)
    verdict: Literal["passed", "failed"]
    note: str | None = Field(default=None, max_length=2000)


class CalibrateIn(ApiIn):
    labels: Annotated[list[HumanLabelIn], Field(min_length=1, max_length=5000)]
    labelled_by: str | None = Field(default=None, max_length=200)
    min_labels: int = Field(default=5, ge=1, le=10_000)
    min_agreement: float = Field(default=0.8, ge=0, le=1)
    max_false_pass_rate: float = Field(default=0.1, ge=0, le=1)


class ScorerAgreementOut(Api):
    scorer_id: str
    status: Literal["agrees", "disagrees", "not_measured"]
    reason: str | None
    labels: int
    usable: int
    agreed: int
    agreement: float | None  # None: nothing to compare, never 0
    kappa: float | None
    false_pass: int
    false_fail: int
    false_pass_rate: float | None  # None when humans failed nothing


class CalibrationOut(Api):
    run_id: str
    status: Literal["agrees", "disagrees", "not_measured"]
    summary: str
    scorers: list[ScorerAgreementOut]


class PruneItemOut(Api):
    run_id: str
    action: Literal["delete", "keep"]
    reason: str
    started_at: str | None


class RetentionOut(Api):
    older_than_days: int
    runs: list[PruneItemOut]
    audio_retention_days: int
    audio_runs: list[str]  # runs whose audio a prune would empty


class PruneIn(ApiIn):
    older_than_days: int = Field(ge=1, le=36_500)
    run_ids: Annotated[list[str], Field(max_length=10_000)] = []
    """The runs the person saw and confirmed; only those the plan still marks are deleted."""
    audio_run_ids: Annotated[list[str], Field(max_length=10_000)] = []
    """Runs whose recorded audio the person confirmed emptying (the records are kept)."""


class PruneOut(Api):
    deleted: list[str]
    audio_emptied: list[str]
    kept: list[str]  # confirmed, but the plan no longer marks them (they changed meanwhile)
    failed: list[str]  # "<run id>: <why>"


# --- generated test cases (ADR-0062) --------------------------------------------------------


class GenerateIn(ApiIn):
    source: str = Field(min_length=1, max_length=200_000)
    """What the agent is for, its rules, policies and tools: pasted text or a document."""
    source_name: str = Field(default="agent description", min_length=1, max_length=200)
    count: int = Field(default=5, ge=1, le=20)


class GeneratedDraftOut(Api):
    file: str
    id: str | None
    name: str | None
    yaml: str
    warnings: list[str]
    problems: list[str]
    """Why the file no longer loads (it was edited by hand); empty when it does."""


class GenerateOut(Api):
    drafts: list[GeneratedDraftOut]
    requested: int
    invalid: int
    dropped: list[str]
    notes: list[str]


class DraftFileIn(ApiIn):
    file: str = Field(min_length=1, max_length=500)


class AcceptedOut(Api):
    file: str


# --- schedules (ADR-0064, L5) -----------------------------------------------------------------


class ScheduleIn(ApiIn):
    id: Annotated[str, Field(min_length=1, max_length=63)]
    cron: Annotated[str, Field(min_length=1, max_length=200)]
    suite: Annotated[str, Field(min_length=1, max_length=100)]
    timezone: Annotated[str, Field(min_length=1, max_length=64)] = "UTC"
    repeats: Repeats | None = None
    enabled: bool = True


class SchedulesIn(ApiIn):
    gap_hours: Annotated[int, Field(ge=1, le=720)] = 24
    schedules: Annotated[list[ScheduleIn], Field(max_length=50)]


class ScheduleEventOut(Api):
    at: str
    schedule: str
    kind: Literal["started", "skipped_previous_running", "refused", "finished", "lost"]
    slot: str | None
    run_id: str | None
    exit_code: int | None
    detail: str | None


class ScheduleOut(Api):
    id: str
    cron: str
    suite: str
    timezone: str
    repeats: int | None
    enabled: bool
    next_run_at: str | None  # None: paused
    running: str | None  # the run it started that is still going
    last: ScheduleEventOut | None


class SchedulerOut(Api):
    """Whether this process runs the schedules. ``elsewhere``: another ``opseval serve`` on the
    same catalogue holds the scheduler. ``off``: started with the scheduler off. ``read_only``:
    the built-in demo catalogue. ``no_catalogue``: nothing to schedule."""

    state: Literal["running", "elsewhere", "off", "read_only", "no_catalogue", "failing"]
    detail: str | None
    last_tick_at: str | None


class SchedulesOut(Api):
    scheduler: SchedulerOut
    gap_hours: int
    schedules: list[ScheduleOut]
    suites: list[str]  # what a schedule may run


class AlertOut(Api):
    at: str
    schedule: str
    kind: Literal["agent_regression", "monitoring_gap"]
    message: str
    run_id: str | None
    baseline_run_id: str | None
    count: int | None
    of: int | None
    scenarios: list[str]


class ScheduleHistoryOut(Api):
    events: list[ScheduleEventOut]  # newest first
    alerts: list[AlertOut]  # newest first
