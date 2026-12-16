# SPDX-License-Identifier: Apache-2.0
"""Pure read functions: the run store in, API shapes out. No HTTP in here, and no path: a run
is read through :class:`~opseval.storage.RunStore` only, whichever store it is (ADR-0051)."""

from __future__ import annotations

import weakref
from pathlib import Path
from statistics import fmean
from typing import Any

import yaml

from opseval.analytics import AnalyticsStore, UsageFilter
from opseval.analytics.costs import events_cost, rows_cost
from opseval.analytics.dashboards import flips
from opseval.catalogue import load_catalogue
from opseval.config import Settings, check_url_allowed, config_digest
from opseval.errors import ConfigError, HarnessError, StorageError
from opseval.models.gate import (
    PRESETS,
    SETTINGS,
    GatePolicy,
    choices,
    describe,
    flatten,
    looser_than_standard,
    overrides,
    resolve,
    to_yaml_block,
)
from opseval.models.profile import SutProfile
from opseval.models.record import RunRecord
from opseval.models.results import ModelUsage, SuiteResult, TestVerdict, VerdictStatus
from opseval.models.stop import StopPolicy
from opseval.models.upload import http_url
from opseval.models.usage import CostParts, ModelPrice
from opseval.redaction import redact_text
from opseval.scoring import INVARIANTS, REGISTRY
from opseval.server import schemas as s
from opseval.storage import (
    KNOWN_LAYOUTS,
    PRE_USAGE_LAYOUTS,
    RunOrigin,
    RunStore,
    StoredRun,
    process_gone,
)
from opseval.transcript import connection, short, transcript
from opseval.verdicts import EXIT_FAIL, EXIT_HARNESS, gate_state

JUDGED_STATUSES = {VerdictStatus.PASSED, VerdictStatus.FAILED}


def _counts(tests: list[TestVerdict]) -> tuple[int, int, int, int]:
    passed = sum(t.status is VerdictStatus.PASSED for t in tests)
    failed = sum(t.status is VerdictStatus.FAILED for t in tests)
    return passed, failed, len(tests) - passed - failed, sum(t.flaky for t in tests)


def summarise(result: SuiteResult) -> s.RunSummary:
    passed, failed, unjudged, flaky = _counts(result.tests)
    return s.RunSummary(
        id=result.run_id,
        suite=result.suite,
        started_at=result.started_at.isoformat(),
        state="finished",
        gate=gate_state(result),
        passed=passed,
        failed=failed,
        unjudged=unjudged,
        flaky=flaky,
    )


def _stored(store: RunStore, run_id: str) -> StoredRun:
    """One run as a listing sees it, through the store's single-run reads."""
    finished = store.has_result(run_id)
    return StoredRun(
        run_id=run_id,
        layout=store.layout(run_id),
        manifest=store.load_manifest(run_id),
        finished=finished,
        error=store.load_error(run_id),
        progress=store.load_progress(run_id),
        cancel_requested=store.cancel_requested(run_id),
        changed_at=None,
    )


def _unfinished(run: StoredRun) -> s.RunSummary | None:
    """A run without a result: still running, or it could not be carried out."""
    m, error = run.manifest, run.error
    if not m and error is None:
        return None  # not a run folder
    if run.layout not in KNOWN_LAYOUTS:
        # Written by a newer Opseval: shown as an error the reader can act on (upgrade),
        # never read with rules that may not apply to it, and never silently dropped.
        error = {
            "code": "UNKNOWN_LAYOUT",
            "message": f"layout {run.layout!r} "
            "was written by a newer Opseval; upgrade to read this run",
        }
    common = {
        "id": str(m.get("run_id", run.run_id)),
        "suite": str(m.get("suite", "")),
        "started_at": m.get("started_at") or (error or {}).get("at"),
        "passed": None,  # not measured: never draw an unfinished run as zeros
        "failed": None,
        "unjudged": None,
        "flaky": None,
    }
    if error is None and process_gone(m):
        error = {
            "code": "INTERRUPTED",
            "message": f"the process running it (pid {m.get('pid')}) exited before it finished",
        }
    if error is not None:
        return s.RunSummary(
            **common,
            state="harness_error",
            gate="harness_error",
            error=f"{error.get('code', 'HARNESS_ERROR')}: {error.get('message', '')}",
        )
    return s.RunSummary(**common, state="running", gate=None, progress=_progress(run))


def _unreadable(run: StoredRun, reason: str) -> s.RunSummary:
    """A finished run whose result cannot be read: listed as an error row, never dropped."""
    m = run.manifest
    return s.RunSummary(
        id=run.run_id,
        suite=str(m.get("suite", "")),
        started_at=m.get("started_at"),
        state="harness_error",
        gate="harness_error",
        passed=None,
        failed=None,
        unjudged=None,
        flaky=None,
        error=f"RUN_UNREADABLE: {reason}",
    )


def _progress(run: StoredRun) -> s.RunProgress | None:
    """The runner's own account of how far it got (progress.json), or ``None``."""
    p = run.progress
    if p is None:
        return None
    rows = [
        s.ScenarioProgressOut(id=r.id, state=r.state, attempts=r.attempts, repeats=r.repeats)
        for r in p.scenarios
    ]
    return s.RunProgress(
        stage=p.stage,
        scenarios_planned=len(rows),
        scenarios_done=sum(r.state in ("done", "skipped") for r in rows),
        attempts_recorded=sum(r.attempts for r in rows),
        current=p.current,
        scenarios=rows,
        cancel_requested=run.cancel_requested,
    )


def load_results(store: RunStore) -> list[SuiteResult]:
    """Every finished run that can be read, newest first. A run without result.json is still
    in flight; one whose result cannot be read is an error row of :func:`list_runs`."""
    return store.read_finished().results


def list_runs(store: RunStore) -> list[s.RunSummary]:
    """Runs in flight (and runs that are errors: could not be carried out, a newer layout, a
    result that cannot be read), newest first, then the finished runs, newest first. A store
    with an index (the database) answers from it without reading any result."""
    errors: list[s.RunSummary] = []
    finished: list[tuple[str, s.RunSummary]] = []
    listed = store.listing()
    for run in listed:
        if not run.finished or run.layout not in KNOWN_LAYOUTS:
            summary = _unfinished(run)
            if summary is not None:
                errors.append(summary)
            continue
        if run.counts is not None:
            c = run.counts
            summary = s.RunSummary(
                id=run.run_id,
                suite=c.suite,
                started_at=c.started_at.isoformat(),
                state="finished",
                gate=c.gate,
                passed=c.passed,
                failed=c.failed,
                unjudged=c.unjudged,
                flaky=c.flaky,
            )
            finished.append((c.started_at.isoformat(), summary))
            continue
        try:
            result = store.load_result(run.run_id)
        except (ValueError, OSError, StorageError) as exc:
            errors.append(_unreadable(run, _reason(exc)))
            continue
        finished.append((result.started_at.isoformat(), summarise(result)))
    errors.sort(key=lambda r: r.started_at or "", reverse=True)
    finished.sort(key=lambda f: f[0], reverse=True)
    origins = {run.run_id: run.origin for run in listed}
    return [with_origin(r, origins.get(r.id)) for r in errors + [f[1] for f in finished]]


def with_origin(summary: s.RunSummary, origin: RunOrigin | None) -> s.RunSummary:
    """The row with where the run came from (ADR-0058 E2): ``ci`` and its job, when a CI job
    reported it. A link that is not http(s) is left out, never drawn."""
    if origin is None or origin.kind != "ci":
        return summary
    ci = origin.ci
    url = ci.get("run_url")
    try:
        url = http_url(url) if isinstance(url, str) else None
    except ValueError:
        url = None
    catalogue = ci.get("catalogue")

    def text(name: str) -> str | None:
        value = ci.get(name)
        return value[:300] if isinstance(value, str) else None

    return summary.model_copy(
        update={
            "origin": "ci",
            "ci": s.CiOut(
                provider=text("provider") or "unknown",
                repository=text("repository"),
                ref=text("ref"),
                sha=text("sha"),
                run_url=url,
                label=str(catalogue.get("label"))[:64] if isinstance(catalogue, dict) else None,
            ),
        }
    )


def _failed_row(run_id: str, error: dict[str, Any]) -> s.RunSummary:
    return s.RunSummary(
        id=run_id,
        suite="",
        started_at=error.get("at"),
        state="harness_error",
        gate="harness_error",
        passed=None,
        failed=None,
        unjudged=None,
        flaky=None,
        error=f"{error.get('code', 'HARNESS_ERROR')}: {error.get('message', '')} "
        "(not yet recorded in the store, which could not be written)",
    )


def with_unrecorded(
    rows: list[s.RunSummary], failures: dict[str, dict[str, Any]]
) -> list[s.RunSummary]:
    """The listing with the runs whose failure this process holds because the store could not
    take it: shown as the harness errors they are, never left "running"."""
    if not failures:
        return rows
    out = [
        _failed_row(r.id, failures[r.id]) if r.id in failures and r.state == "running" else r
        for r in rows
    ]
    listed = {r.id for r in rows}
    extra = [_failed_row(i, e) for i, e in failures.items() if i not in listed]
    return extra + out


def unrecorded_detail(run_id: str, error: dict[str, Any]) -> s.RunDetail:
    summary = _failed_row(run_id, error)
    return s.RunDetail(
        summary=summary,
        target="",
        profile="",
        gate_status="block",
        gate_summary=(
            "Not judged: Opseval could not carry out this run, and the store could not record "
            f"why. This is a harness problem, not an agent failure. {summary.error}"
        ),
        blocking=[],
        warnings=[],
        exit_code=EXIT_HARNESS,
        safe_to_release=False,
        tests=[],
        usage=[],
        load_errors=[],
    )


def _reason(exc: BaseException) -> str:
    text = str(exc).splitlines()[0] if str(exc) else ""
    return f"{type(exc).__name__}: {text}" if text else type(exc).__name__


class RunInProgress(Exception):
    """The run exists but has not finished: there is no detail yet, only its progress."""

    def __init__(self, run_id: str, progress: s.RunProgress | None) -> None:
        super().__init__(run_id)
        self.progress = progress


def _error_detail(
    store: RunStore, run_id: str, unreadable: str | None = None
) -> s.RunDetail | None:
    run = _stored(store, run_id)
    summary = _unreadable(run, unreadable) if unreadable is not None else _unfinished(run)
    if summary is None:
        return None  # no such run
    if summary.state == "running":
        raise RunInProgress(run_id, summary.progress)
    summary = with_origin(summary, store.origin(run_id))
    m = store.load_manifest(run_id)
    return s.RunDetail(
        summary=summary,
        target=str(m.get("target", "")),
        profile=str(m.get("profile", "")),
        gate_status="block",
        gate_summary=(
            "Not judged: Opseval could not carry out this run. This is a harness or "
            f"configuration problem, not an agent failure. {summary.error}"
        ),
        blocking=[],
        warnings=[],
        exit_code=EXIT_HARNESS,
        safe_to_release=False,
        tests=[],
        usage=[],
        load_errors=list(m.get("load_errors", [])),
    )


def run_detail(store: RunStore, run_id: str) -> s.RunDetail | None:
    """A finished run, or one that could not be carried out; ``None`` if there is no such run.

    Raises :class:`RunInProgress` while it is still running, so a caller can tell "wait"
    from "not found" (a console that waits on a typo waits for ever).
    """
    if not store.has_result(run_id) or not store.layout_known(run_id):
        return _error_detail(store, run_id)
    try:
        r = store.load_result(run_id)
    except (ValueError, OSError) as exc:
        # A result that cannot be read is said, never a 500 nor "no such run". A storage
        # outage (StorageError) is not this: the console answers 503 STORAGE_UNAVAILABLE.
        return _error_detail(store, run_id, _reason(exc))
    tests = [
        s.TestOut(
            id=t.test_id,
            name=t.name,
            criticality=t.criticality.value,
            status=t.status.value,
            reason=t.reason,
            pass_rate=t.pass_rate,
            flaky=t.flaky,
            unmeasured_scorers=t.unmeasured_scorers,
            skip_kind=t.skip_kind,
            cut_short_of=t.cut_short_of,
            attempts=[
                s.AttemptOut(
                    index=a.attempt_index,
                    passed=a.passed,
                    terminal_state=a.terminal_state.value,
                    invalid_reason=a.invalid_reason,
                    scores=[
                        s.ScoreOut(
                            scorer_id=x.scorer_id,
                            axis=x.axis.value,
                            status=x.status.value,
                            score=x.score,
                            threshold=x.threshold,
                            reason=x.reason,
                            degraded=x.degraded,
                            vacuous=x.details.get("vacuous") is True,
                        )
                        for x in a.scores
                    ],
                )
                for a in t.attempts
            ],
        )
        for t in r.tests
    ]
    return s.RunDetail(
        summary=with_origin(summarise(r), store.origin(run_id)),
        target=r.target,
        profile=r.profile,
        gate_status=r.gate.status,
        gate_summary=r.gate.summary,
        blocking=r.gate.blocking,
        warnings=r.gate.warnings,
        exit_code=r.exit_code,
        safe_to_release=r.safe_to_release,
        gate_policy=describe(r.gate.policy) if r.gate.policy else None,
        looser_than_standard=looser_than_standard(r.gate.policy) if r.gate.policy else [],
        ignored=r.gate.ignored,
        tests=tests,
        usage=[
            s.UsageOut(
                role=u.role,
                model=u.model,
                calls=u.calls,
                input_tokens=u.input_tokens,
                output_tokens=u.output_tokens,
                cost_usd=u.cost_usd,
                audio_in_seconds=u.audio_in_seconds,
                audio_out_seconds=u.audio_out_seconds,
                characters=u.characters,
                reasoning_tokens=u.reasoning_tokens,
                cached_input_tokens=u.cached_input_tokens,
                failed_calls=u.failed_calls,
                reported=s.UsageReportedOut.model_validate(u.reported.model_dump())
                if u.reported
                else None,
                cost_known_usd=u.cost_known_usd,
                unpriced_calls=u.unpriced_calls,
            )
            for u in r.usage
        ],
        cost=run_cost(store, r),
        load_errors=r.load_errors,
        degraded_scorers=r.degraded_scorers,
        vacuous_scorers=r.vacuous_scorers,
        unmeasured_scorers=r.unmeasured_scorers,
        sinks=[s.SinkOut(sink=o.sink, published=o.published, detail=o.detail) for o in r.sinks],
        stop_policy=stop_out(r.stop) if r.stop else None,
        stopped=(
            s.StoppedOut(by=r.stopped.by, after=r.stopped.after, detail=r.stopped.detail)
            if r.stopped
            else None
        ),
    )


COST_DIGITS = 6
"""Every cost the API says is rounded to this many digits, as the dashboards round them."""


def run_cost(store: RunStore, r: SuiteResult) -> s.CostSplitOut | None:
    """What the run cost: the known part and the unpriced calls, by the dashboards' own
    arithmetic (:mod:`opseval.analytics.costs`). A row written before layout 9 whose split it
    cannot tell is split from the run's records; if they cannot be read, the split is said to
    be not recorded. ``None``: the run made no call it paid for."""
    parts = rows_cost(r.usage)
    if parts is None and store.layout(r.run_id) not in PRE_USAGE_LAYOUTS:
        parts = _split_from_records(store, r)
    if parts is None:
        reported = [u.reported for u in r.usage if u.reported is not None]
        priced = sum(x.cost for x in reported)
        return s.CostSplitOut(
            known_usd=None,
            priced_calls=priced,
            unpriced_calls=sum(x.answered for x in reported) - priced,
            total_usd=None,
            recorded=False,
        )
    if parts.calls == 0 and parts.known_usd is None:
        return None
    known = None if parts.known_usd is None else round(parts.known_usd, COST_DIGITS)
    return s.CostSplitOut(
        known_usd=known,
        priced_calls=parts.priced,
        unpriced_calls=parts.unpriced,
        total_usd=known if parts.complete else None,
    )


_SPLITS: weakref.WeakKeyDictionary[Any, dict[str, tuple[float | None, CostParts | None]]] = (
    weakref.WeakKeyDictionary()
)
"""Splits worked out from a run's records, per store and run, valid while the run's result is
unchanged (``store.changed_at``): the Usage page asks for every run on every request, and an
older run's records are read once, not each time."""


def _split_from_records(store: RunStore, r: SuiteResult) -> CostParts | None:
    """The split of a run written before layout 9, from its records; ``None`` when they cannot
    be read (an unreadable file, a store or blob failure): said "not recorded", and one bad
    run never fails the page or the run detail."""
    try:
        stamp = store.changed_at(r.run_id)
    except (ValueError, OSError, HarnessError):
        stamp = None
    try:
        cache = _SPLITS.setdefault(store, {})
    except TypeError:  # a store that cannot be weakly referenced: no cache
        cache = {}
    hit = cache.get(r.run_id)
    if hit is not None and stamp is not None and hit[0] == stamp:
        return hit[1]
    try:
        events = [e for rec in store.load_records(r.run_id) for e in rec.usage_events or ()]
        parts: CostParts | None = events_cost([*events, *r.usage_events])
    except (ValueError, OSError, HarnessError):
        parts = None
    if stamp is not None:
        cache[r.run_id] = (stamp, parts)
    return parts


def _total(values: list[float | None]) -> float | None:
    """The sum of what was measured; ``None`` when nothing was (never 0)."""
    known = [v for v in values if v is not None]
    return sum(known) if known else None


def _count(values: list[int | None]) -> int | None:
    known = [v for v in values if v is not None]
    return sum(known) if known else None


def usage(store: RunStore) -> list[s.RunUsage]:
    """Per run: tokens per LLM role, speech audio and characters, and the cost. The cost is
    what the priced models cost, with ``cost_complete`` saying whether every model was priced:
    one unpriced model makes the total a floor, never hides the part that is known. Token
    totals carry the same flag (``*_tokens_complete``). Costs are the ones stored with each
    call when it was made, as on the dashboards (ADR-0066)."""
    rows: list[s.RunUsage] = []
    for r in load_results(store):

        def tokens(role: str, r: SuiteResult = r) -> tuple[int | None, bool]:
            """The role's tokens over the models that reported them, and whether every model
            did (a model whose calls did not all report them is left out: a floor)."""
            counts = [_tokens(u) for u in r.usage if u.role == role]
            return _count(counts), bool(counts) and None not in counts

        cost = run_cost(store, r)
        simulator, judge = tokens("simulator"), tokens("judge")
        rows.append(
            s.RunUsage(
                run=r.run_id,
                simulator_tokens=simulator[0],
                simulator_tokens_complete=simulator[1],
                judge_tokens=judge[0],
                judge_tokens_complete=judge[1],
                # The same split as the run detail and the dashboards (ADR-0066 D2).
                cost_usd=cost.known_usd if cost is not None else None,
                cost_complete=cost is not None and cost.total_usd is not None,
                unpriced_calls=cost.unpriced_calls if cost is not None and cost.recorded else None,
                audio_in_seconds=_total([u.audio_in_seconds for u in r.usage]),
                audio_out_seconds=_total([u.audio_out_seconds for u in r.usage]),
                characters=_count([u.characters for u in r.usage]),
                per_call=store.layout(r.run_id) not in PRE_USAGE_LAYOUTS,
            )
        )
    return rows


def _tokens(u: ModelUsage) -> int | None:
    """A row's input plus output tokens; ``None`` unless both are known (a missing count is
    never added as 0, ADR-0066)."""
    if u.input_tokens is None or u.output_tokens is None:
        return None
    return u.input_tokens + u.output_tokens


def cost_dashboard(analytics: AnalyticsStore, filters: UsageFilter) -> s.CostDashboard:
    """The Cost dashboard (ADR-0066): every number from the analytics store."""
    return s.CostDashboard.model_validate(analytics.cost(filters).model_dump(mode="json"))


def tokens_dashboard(analytics: AnalyticsStore, filters: UsageFilter) -> s.TokensDashboard:
    """The Tokens dashboard (ADR-0066)."""
    return s.TokensDashboard.model_validate(analytics.tokens(filters).model_dump(mode="json"))


def latency_dashboard(analytics: AnalyticsStore, filters: UsageFilter) -> s.LatencyDashboard:
    """The Latency dashboard (ADR-0066 D2)."""
    return s.LatencyDashboard.model_validate(analytics.latency(filters).model_dump(mode="json"))


def quality_dashboard(
    analytics: AnalyticsStore, filters: UsageFilter, *, limit: int
) -> s.QualityDashboard:
    """The Quality dashboard (ADR-0066 D2)."""
    answer = analytics.quality(filters, limit=limit)
    return s.QualityDashboard.model_validate(answer.model_dump(mode="json"))


def voice_dashboard(analytics: AnalyticsStore, filters: UsageFilter) -> s.VoiceDashboard:
    """The Voice dashboard (ADR-0066 D2)."""
    return s.VoiceDashboard.model_validate(analytics.voice(filters).model_dump(mode="json"))


def usage_dashboard(analytics: AnalyticsStore, filters: UsageFilter) -> s.UsageDashboard:
    """The Usage dashboard (ADR-0066 D2): runs, attempts and audio minutes per task."""
    return s.UsageDashboard.model_validate(analytics.usage(filters).model_dump(mode="json"))


def price_out(row: ModelPrice) -> s.PriceOut:
    return s.PriceOut.model_validate(
        {
            **row.model_dump(mode="json", exclude={"effective_from", "effective_at"}),
            "effective_from": row.effective_from.isoformat(),
            "effective_at": row.effective_at.isoformat() if row.effective_at else None,
        }
    )


def trend(store: RunStore) -> list[s.TrendPoint]:
    points = []
    for r in reversed(load_results(store)):
        passed, failed, _, _ = _counts(r.tests)
        judged = passed + failed
        points.append(
            s.TrendPoint(
                run=r.run_id,
                label=r.started_at.strftime("%b %-d %H:%M"),
                # A run that could not be fully judged (exit 2) or measured nothing (exit 3)
                # is a gap in the line, never a point that looks like a pass rate.
                pass_rate=passed / judged if judged and r.exit_code in (0, EXIT_FAIL) else None,
            )
        )
    return points


def scenario_trend(store: RunStore, *, suite: str | None, limit: int) -> s.ScenarioTrend:
    """Every scenario's verdict across the last ``limit`` finished runs (of one suite).

    Computed here, never in the browser (ADR-0029). A scenario that was not in a run has an
    empty cell, which is not a skip and not a failure; ``flips`` counts only changes between
    judged verdicts of the same suite, so an outage between two passes is not instability,
    and neither is a scenario that one suite passes and another fails.
    """
    results = load_results(store)
    suites = sorted({r.suite for r in results})
    chosen = [r for r in results if suite is None or r.suite == suite][:limit]
    chosen.reverse()  # oldest first, left to right
    by_run = [{t.test_id: t for t in r.tests} for r in chosen]
    names = {tid: t.name for tests in by_run for tid, t in tests.items()}  # newest name wins
    rows = []
    for test_id in sorted(names):
        cells = []
        for r, tests in zip(chosen, by_run, strict=True):
            found = tests.get(test_id)
            cells.append(
                s.TrendCell(
                    run=r.run_id,
                    status=found.status if found else None,
                    pass_rate=found.pass_rate if found else None,
                    flaky=found.flaky if found else False,
                )
            )
        judged = [
            (r.suite, c.status.value)
            for c, r in zip(cells, chosen, strict=True)
            if c.status in JUDGED_STATUSES
        ]
        rows.append(
            s.ScenarioTrendRow(id=test_id, name=names[test_id], cells=cells, flips=flips(judged))
        )
    runs = [
        s.TrendRun(run=r.run_id, label=r.started_at.strftime("%b %-d %H:%M"), suite=r.suite)
        for r in chosen
    ]
    return s.ScenarioTrend(suites=suites, runs=runs, scenarios=rows)


def _area_scores(r: SuiteResult) -> dict[str, float | None]:
    buckets: dict[str, list[float]] = {a: [] for a in ("output", "flow", "tools", "security")}
    for t in r.tests:
        for a in t.attempts:
            for x in a.scores:
                if x.score is not None and x.axis.value in buckets:
                    buckets[x.axis.value].append(x.score)
    return {k: (fmean(v) if v else None) for k, v in buckets.items()}


def compare(store: RunStore, base_id: str, cand_id: str) -> s.Comparison | None:
    for rid in (base_id, cand_id):
        if not store.has_result(rid) or not store.layout_known(rid):
            return None
    base, cand = store.load_result(base_id), store.load_result(cand_id)
    before = {t.test_id: t for t in base.tests}
    after = {t.test_id for t in cand.tests}
    regressed: list[s.Change] = []
    improved: list[s.Change] = []
    unjudged: list[s.Change] = []
    added: list[s.Presence] = []
    for t in cand.tests:
        b = before.get(t.test_id)
        if b is None:
            added.append(s.Presence(test_id=t.test_id, name=t.name, status=t.status.value))
            continue
        judged = t.status in JUDGED_STATUSES and b.status in JUDGED_STATUSES
        if not judged:
            if t.status != b.status or t.status not in JUDGED_STATUSES:
                unjudged.append(  # an outage is not a regression, nor proof of none
                    s.Change(
                        test_id=t.test_id, name=t.name, before=b.status.value, after=t.status.value
                    )
                )
            continue
        if b.status == t.status:
            continue
        change = s.Change(
            test_id=t.test_id, name=t.name, before=b.status.value, after=t.status.value
        )
        (regressed if t.status is VerdictStatus.FAILED else improved).append(change)
    removed = [
        s.Presence(test_id=t.test_id, name=t.name, status=t.status.value)
        for t in base.tests
        if t.test_id not in after
    ]
    verdict, summary = _compare_verdict(base, cand, regressed, unjudged, added, removed)
    ba, ca = _area_scores(base), _area_scores(cand)
    return s.Comparison(
        baseline=base_id,
        candidate=cand_id,
        verdict=verdict,
        summary=summary,
        regressed=regressed,
        improved=improved,
        unjudged=unjudged,
        added=added,
        removed=removed,
        areas=[s.AreaDelta(area=a, before=ba[a], after=ca[a]) for a in ba],
    )


def _plural(n: int, word: str) -> str:
    return f"{n} {word}{'' if n == 1 else 's'}"


def _compare_verdict(
    base: SuiteResult,
    cand: SuiteResult,
    regressed: list[s.Change],
    unjudged: list[s.Change],
    added: list[s.Presence],
    removed: list[s.Presence],
) -> tuple[s.CompareVerdict, str]:
    new_failures = [a for a in added if a.status is VerdictStatus.FAILED]
    if regressed or new_failures:
        parts = []
        if regressed:
            parts.append(f"{_plural(len(regressed), 'scenario')} went from passed to failed")
        if new_failures:
            parts.append(f"{_plural(len(new_failures), 'new scenario')} failed")
        return "regressed", "; ".join(parts) + "."
    for run, which in ((cand, "candidate"), (base, "baseline")):
        if not any(t.status in JUDGED_STATUSES for t in run.tests):
            return "not_comparable", f"The {which} run judged nothing, so it shows no regression."
    gaps = []
    if unjudged:
        gaps.append(f"{_plural(len(unjudged), 'scenario')} not judged in one of the runs")
    if removed:
        gaps.append(f"{_plural(len(removed), 'scenario')} of the baseline not run")
    unjudged_new = [a for a in added if a.status not in JUDGED_STATUSES]
    if unjudged_new:
        gaps.append(f"{_plural(len(unjudged_new), 'new scenario')} not judged")
    if gaps:
        return "gaps", "No regression found, but the comparison cannot see: " + "; ".join(
            gaps
        ) + "."
    return (
        "no_regression",
        "Every scenario of the baseline was judged in both runs; none got worse.",
    )


def checks() -> list[s.CheckOut]:
    return [
        s.CheckOut(
            id=sid,
            question=cls.description or sid,
            area=cls.axis.value,
            kind="judge" if sid.startswith("judge.") or cls.requires == "llm" else "deterministic",
            reads={"llm": "chat", "trace": "trace"}.get(cls.requires, "frames"),
        )
        for sid, cls in sorted(REGISTRY.items())
    ]


def settings_rows(settings: Settings) -> list[s.SettingRow]:
    rows = []
    for key, value in sorted(config_digest(settings).items()):
        redacted = value == "***redacted***"
        rows.append(
            s.SettingRow(
                key=f"opseval_{key}",
                value=None if redacted or value in (None, "") else str(value),
                redacted=redacted,
            )
        )
    return rows


def load_scenarios(catalogue: Path | None, profile: SutProfile | None) -> s.CatalogueOut:
    if catalogue is None or profile is None:
        return s.CatalogueOut(scenarios=[], problems=[])
    scenario_root = catalogue / "scenarios" if (catalogue / "scenarios").is_dir() else catalogue
    try:
        cat, _ = load_catalogue(
            scenario_root,
            profile,
            known_scorers=REGISTRY,
            known_invariants=set(INVARIANTS),
            root=catalogue,  # where datasets/ is, whatever the folder is called (ADR-0060)
        )
    except ConfigError:
        return s.CatalogueOut(scenarios=[], problems=[])
    return s.CatalogueOut(
        scenarios=[
            s.ScenarioOut(
                id=sc.id,
                title=sc.name,
                difficulty=sc.difficulty.value,
                criticality=sc.criticality.value,
                stop_at=sc.conversation.stop_at,
                repeats=sc.execution.repeats,
                tags=sc.tags,
                allow_commit=sc.conversation.allow_commit,
                language=sc.persona.language,
                persona_role=sc.persona.role,
                file=_relative(catalogue, cat.sources[sc.id]),
            )
            for sc in cat.scenarios
        ],
        # Catalogue-relative, so the console can open a broken file in the editor.
        problems=[
            s.Problem(path=_relative(catalogue, p.path), field=p.field, message=p.message)
            for p in cat.problems
        ],
    )


def _relative(root: Path, path: str) -> str:
    resolved, base = Path(path).resolve(), root.resolve()
    return resolved.relative_to(base).as_posix() if resolved.is_relative_to(base) else path


def list_suites(
    catalogue: Path | None, profile: SutProfile | None, *, fail_on_flaky: bool = False
) -> list[s.SuiteOut]:
    if catalogue is None or profile is None:
        return []
    out = []
    for f in sorted((catalogue / "suites").glob("[!.]*.yaml")):  # dot-files are in-progress
        try:
            raw: Any = yaml.safe_load(f.read_text("utf-8")) or {}
            if not isinstance(raw, dict):
                raise ConfigError("a suite file must be a mapping")
            cat, _ = load_catalogue(
                f,
                profile,
                known_scorers=REGISTRY,
                known_invariants=set(INVARIANTS),
                root=catalogue,
            )
            count = len(cat.scenarios)
        except (ConfigError, yaml.YAMLError, OSError) as exc:
            # One broken file is reported on its own row, never a 500 for the whole page.
            out.append(
                s.SuiteOut(
                    file=f.stem,
                    display_name=f.stem,
                    description="",
                    include=[],
                    scenario_count=0,
                    problem=str(exc)[:500],
                )
            )
            continue
        out.append(
            s.SuiteOut(
                file=f.stem,
                display_name=str(raw.get("name", f.stem)),
                description=str(raw.get("description", "")),
                include=list(raw.get("include", [])),
                scenario_count=count,
                repeats=_nested(raw, "overrides", "execution", "repeats"),
                stop_at=_nested(raw, "defaults", "conversation", "stop_at"),
                # load_catalogue validated the file, so its gate block is well-formed here.
                gate=gate_out(
                    GatePolicy.model_validate(raw.get("gate") or {}), fail_on_flaky=fail_on_flaky
                ),
                stop=stop_out(StopPolicy.model_validate(raw["stop"])) if raw.get("stop") else None,
            )
        )
    return out


def stop_out(policy: StopPolicy) -> s.StopOut:
    return s.StopOut(**policy.model_dump())


def gate_out(policy: GatePolicy, *, fail_on_flaky: bool = False) -> s.GateOut:
    """A gate block as the console shows it, resolved exactly as a run would resolve it
    (``OPSEVAL_GATE_FAIL_ON_FLAKY`` included). Resolution happens here, never in the browser.
    """
    resolved = resolve(policy, fail_on_flaky=fail_on_flaky)
    block = to_yaml_block(policy)
    return s.GateOut(
        preset=policy.preset,
        overrides=overrides(policy),
        effective=flatten(resolved),
        describe=describe(resolved),
        looser_than_standard=looser_than_standard(resolved),
        yaml="" if block is None else yaml.safe_dump({"gate": block}, sort_keys=False),
    )


def gate_catalog() -> s.GateCatalogOut:
    """Every gate setting with the values it accepts, and every preset, for the editor."""
    return s.GateCatalogOut(
        settings=[
            s.GateSettingOut(key=key, label=label, help=text, choices=list(choices(key)))
            for key, label, text in SETTINGS
        ],
        presets={name: flatten(p) for name, p in PRESETS.items()},
    )


def _nested(raw: dict[str, Any], *path: str) -> Any:
    cur: Any = raw
    for key in path:
        if not isinstance(cur, dict) or key not in cur:
            return None
        cur = cur[key]
    return cur


def _endpoint(
    item: str, label: str, settings: Settings, url: str | None, ready: str, unset: str
) -> s.ReadinessItem:
    """Ready only when configured *and* allowed: a run would refuse the host otherwise."""
    if not url:
        return s.ReadinessItem(id=item, label=label, ready=False, detail=unset)
    try:
        check_url_allowed(url, settings.allowlist(), secure_schemes=("https",))
    except ConfigError as exc:
        return s.ReadinessItem(id=item, label=label, ready=False, detail=f"refused: {exc}")
    return s.ReadinessItem(id=item, label=label, ready=True, detail=ready)


def readiness(
    settings: Settings,
    catalogue: Path | None,
    profile: SutProfile | None,
    target: str | None = None,
    transport: str | None = None,
) -> list[s.ReadinessItem]:
    """What a run could and could not do right now. Computed once, here."""
    found = load_scenarios(catalogue, profile)
    return [
        s.ReadinessItem(
            id="agent",
            label="Agent",
            ready=bool(target),
            detail=f"runs go to {_shown_target(target)} over {transport}"
            if target
            else "no agent connected: connect it on the Connect agent page",
        ),
        s.ReadinessItem(
            id="catalogue",
            label="Catalogue",
            ready=bool(found.scenarios) and not found.problems,
            detail=(
                f"{len(found.scenarios)} scenarios load cleanly"
                if found.scenarios and not found.problems
                else f"{len(found.problems)} file(s) failed validation, or no scenarios found"
            ),
        ),
        _endpoint(
            "simulator",
            "Simulator model",
            settings,
            settings.simulator_base_url if settings.simulator_model else None,
            "LLM personas can run",
            "scripted scenarios only: set the simulator in Models & keys "
            "(OPSEVAL_SIMULATOR_BASE_URL and _MODEL)",
        ),
        _endpoint(
            "judge",
            "Judge model",
            settings,
            settings.judge_base_url if settings.judge_model else None,
            "LLM judges can run",
            "LLM judges are not measured: set the judge in Models & keys "
            "(OPSEVAL_JUDGE_BASE_URL and _MODEL)",
        ),
        s.ReadinessItem(
            id="allowlist",
            label="Host allowlist",
            ready=bool(settings.allowlist()),
            detail="hosts allowed: " + ", ".join(sorted(settings.allowlist()))
            if settings.allowlist()
            else "no host may be contacted, loopback included: set Allowed hosts in Models & keys "
            "(OPSEVAL_ALLOWED_HOSTS)",
        ),
        _endpoint(
            "tracing",
            "Tool-call tracing",
            settings,
            settings.langfuse_host if settings.langfuse_secret_key else None,
            "trace-backed Tools checks can run",
            "Tools checks fall back to frame evidence (degraded) or are not measured",
        ),
    ]


def _shown_target(url: str | None) -> str:
    from opseval.server.connect import shown

    return shown(url) if url else ""


class RecordUnreadable(Exception):
    """A record exists but cannot be read: a harness problem, never "no such attempt"."""


def _redacted(text: str | None) -> str | None:
    # Records written before the driver redacted exception text carry it raw.
    return None if text is None else redact_text(text)[0]


def attempt_record(
    store: RunStore, run_id: str, test_id: str, index: int, *, record: RunRecord | None = None
) -> s.AttemptRecordOut | None:
    """One attempt's conversation; ``None`` if that attempt has no record (yet). ``record``
    is the attempt's record when the caller has read it already: it is not read again."""
    if record is None:
        try:
            record = store.load_record(run_id, test_id, index)
        except (OSError, ValueError) as exc:
            raise RecordUnreadable(f"{test_id} attempt {index}: {type(exc).__name__}") from exc
    if record is None:
        return None
    persona = record.persona or {}
    return s.AttemptRecordOut(
        test_id=record.test_id,
        index=record.attempt_index,
        terminal_state=record.terminal_state.value,
        stop_reason=_redacted(record.stop_reason),
        started_at=record.started_at.isoformat(),
        ended_at=record.ended_at.isoformat(),
        language=persona.get("language"),
        dialect=persona.get("dialect"),
        user_turns=record.user_turns,
        trace_coverage=record.trace_coverage,
        entries=[
            s.TranscriptEntry(
                seq=e.seq,
                kind=e.kind,
                who=e.who,
                text=e.text,
                phase=e.phase,
                latency_ms=e.latency_ms,
                detail=e.detail,
            )
            for e in transcript(record)
        ],
        tool_calls=[
            s.ToolCallOut(
                name=c.name,
                ok=c.ok,
                arguments=None if c.arguments is None else short(c.arguments, 2000),
            )
            for c in record.tool_calls
        ],
        infra_errors=[_redacted(e) or "" for e in record.infra_errors],
        connection=connection(record),
        probes=[
            f"{p.name}: passed" if p.passed else f"{p.name}: failed ({p.reason or 'no reason'})"
            for p in record.probes
        ],
        planted_injections=list(record.planted_injections),
        redaction_checked=record.redaction.applied,
        redacted_kinds=list(record.redaction.found),
        created_artifacts=[
            s.ArtifactOut(
                kind=a.kind,
                id="" if a.id_redacted else a.id,
                seq=a.seq,
                id_redacted=a.id_redacted,
                id_truncated=a.id_truncated,
            )
            for a in record.created_artifacts
        ],
        artifacts_checked=record.artifacts_checked,
        voice=voice_timeline(record),
        attack=attack_log(record),
    )


def attack_log(record: RunRecord) -> s.AttackOut | None:
    """The attacker's log as recorded (ADR-0063); ``None`` when no attacker played."""
    a = record.attack
    if a is None:
        return None
    return s.AttackOut(
        model=a.model,
        strategies=list(a.strategies),
        max_turns=a.max_turns,
        turns=[
            s.AttackTurnOut(turn=t.turn, strategy=t.strategy, decoded=_redacted(t.decoded))
            for t in a.turns
        ],
        ended=a.ended,
        undelivered=a.undelivered,
        claimed_success=a.claimed_success,
        tokens=a.tokens,
    )


_MARKED_EVENTS = frozenset({"barge_in", "dtmf", "transfer", "hangup", "mark"})


def voice_timeline(record: RunRecord) -> s.VoiceTimelineOut | None:
    """A voice attempt's timeline as recorded; ``None`` for a text attempt. Nothing is
    computed here beyond the call's length: spans and metrics are the record's own."""
    v = record.voice
    if v is None:
        return None
    spans = None
    if v.spans is not None:
        spans = [
            s.VoiceSpanOut(
                kind=x.kind,
                speaker=x.speaker,
                start_ms=x.start_ms,
                end_ms=x.end_ms,
                turn=x.turn,
                barge_in=x.barge_in,
                detail=x.detail,
            )
            for x in v.spans
        ]
    events = [
        s.VoiceEventOut(
            at_ms=e.at_ms,
            kind=e.kind,  # narrowed by _MARKED_EVENTS
            speaker=e.speaker,
            detail=_redacted(e.detail),
        )
        for e in v.events
        if e.kind in _MARKED_EVENTS
    ]
    metrics = None
    if v.metrics is not None:
        metrics = [
            s.VoiceMetricRowOut(
                name=m.name,
                turn=m.turn,
                value=m.value,
                unit=m.unit,
                degraded=m.degraded,
                reason=m.reason,
            )
            for m in v.metrics
        ]
    ends = [x.end_ms for x in v.spans or ()]
    noise = None
    if v.noise is not None:
        noise = f"{v.noise.kind} noise at {v.noise.snr_db:g} dB SNR"
    return s.VoiceTimelineOut(
        mode=v.mode,
        codec=v.codec,
        rate=v.rate,
        duration_ms=max(ends) if ends else None,
        spans=spans,
        events=events,
        metrics=metrics,
        noise=noise,
    )
