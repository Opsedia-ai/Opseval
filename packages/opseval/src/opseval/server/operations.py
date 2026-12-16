# SPDX-License-Identifier: Apache-2.0
"""Operations that were CLI-only, from the console: re-scoring a run (``opseval rescore``,
ADR-0013), calibrating a judge against human labels (``opseval calibrate``, ADR-0018) and
retention (``opseval prune``, ADR-0037). Each calls the same function the command does, so the
console and the CLI cannot disagree; this module only shapes requests and answers.
"""

from __future__ import annotations

from opseval.calibrate import CRITERION, _criteria, calibrate_result, check_labels
from opseval.errors import ConfigError, HarnessError
from opseval.models.calibration import HumanLabel, Label, LabelSet
from opseval.models.results import SuiteResult, VerdictStatus
from opseval.server import schemas as s
from opseval.server.actions import ApiError, ServerContext
from opseval.verdicts import gate_state

JUDGE_PREFIXES = ("judge.", "security.")
"""Scorers a person can usefully label: the LLM-graded ones. A deterministic check is
calibrated by its tests, not by humans."""


def _finished(ctx: ServerContext, run_id: str) -> SuiteResult:
    if not ctx.store.has_result(run_id):
        raise ApiError(404, "RUN_NOT_FINISHED", f"run {run_id} has no result (yet)")
    return ctx.store.load_result(run_id)


def rescore_out(result: SuiteResult, stamp: str) -> s.RescoreOut:
    info = result.rescore
    if info is None:  # a re-score always carries it; anything else was not one
        raise ApiError(500, "RESCORE_UNREADABLE", f"{stamp} is not a re-score")
    passed = sum(t.status is VerdictStatus.PASSED for t in result.tests)
    failed = sum(t.status is VerdictStatus.FAILED for t in result.tests)
    return s.RescoreOut(
        stamp=stamp,
        of_run_id=info.of_run_id,
        rescored_at=info.rescored_at.isoformat(),
        scenario_source=info.scenario_source,
        scorer_changes=[
            s.ScorerChangeOut(scorer_id=c.scorer_id, what=c.what, before=c.before, after=c.after)
            for c in info.scorer_changes
        ],
        verdict_changes=[
            s.VerdictChangeOut(test_id=c.test_id, before=c.before, after=c.after)
            for c in info.verdict_changes
        ],
        reused_judge_scores=info.reused_judge_scores,
        gate=gate_state(result),
        exit_code=result.exit_code,
        passed=passed,
        failed=failed,
        unjudged=len(result.tests) - passed - failed,
    )


def rescores(ctx: ServerContext, run_id: str) -> list[s.RescoreOut]:
    _finished(ctx, run_id)
    out = []
    for stamp in ctx.store.rescores(run_id):
        try:
            out.append(rescore_out(ctx.store.load_rescore(run_id, stamp), stamp))
        except (OSError, ValueError):
            continue  # an unreadable re-score is skipped here; the run itself is unchanged
    return out


async def rescore(ctx: ServerContext, run_id: str, body: s.RescoreIn) -> s.RescoreOut:
    """Re-score a finished run with today's scorers; saved beside it, never over it."""
    from opseval.rescore import rescore_stored

    _finished(ctx, run_id)
    catalogue = profile = None
    if body.source == "catalogue":
        catalogue, _ = ctx.need_catalogue()
        profile = ctx.profile_path
    try:
        outcome = await rescore_stored(
            ctx.store,
            run_id,
            ctx.settings,
            catalogue=catalogue,
            profile=profile,
            gate=body.gate,
        )
    except ConfigError as exc:
        raise ApiError(422, "RESCORE_REFUSED", str(exc)) from exc
    except HarnessError as exc:
        raise ApiError(503, "RESCORE_FAILED", f"{type(exc).__name__}: {exc}") from exc
    return rescore_out(outcome.result, outcome.stamp)


def _labelable(result: SuiteResult) -> list[str]:
    found: set[str] = set()
    for test in result.tests:
        for attempt in test.attempts:
            for score in attempt.scores:
                if not score.scorer_id.startswith(JUDGE_PREFIXES):
                    continue
                found.add(score.scorer_id)
                found.update(f"{score.scorer_id}{CRITERION}{c}" for c in _criteria(score))
    return sorted(found)


def calibration_targets(
    ctx: ServerContext, run_id: str, scorer: str | None
) -> s.CalibrationTargetsOut:
    result = _finished(ctx, run_id)
    scorers = _labelable(result)
    attempts: list[s.LabelTargetOut] = []
    if scorer:
        if scorer not in scorers:
            raise ApiError(404, "UNKNOWN_SCORER", f"run {run_id} has no {scorer!r} scores")
        base, _, criterion = scorer.partition(CRITERION)
        for test in result.tests:
            for attempt in test.attempts:
                if any(
                    sc.scorer_id == base and (not criterion or criterion in _criteria(sc))
                    for sc in attempt.scores
                ):
                    attempts.append(
                        s.LabelTargetOut(test_id=test.test_id, attempt_index=attempt.attempt_index)
                    )
    return s.CalibrationTargetsOut(scorers=scorers, attempts=attempts)


def calibrate(ctx: ServerContext, run_id: str, body: s.CalibrateIn) -> s.CalibrationOut:
    """Compare a run's judge scores with labels given in the console. Writes nothing."""
    result = _finished(ctx, run_id)
    labels = LabelSet(
        labels=[
            HumanLabel(
                test_id=item.test_id,
                attempt_index=item.attempt_index,
                scorer_id=item.scorer_id,
                verdict=Label(item.verdict),
                note=item.note,
            )
            for item in body.labels
        ]
    )
    try:
        check_labels(labels)
        out = calibrate_result(
            result,
            labels,
            min_labels=body.min_labels,
            min_agreement=body.min_agreement,
            max_false_pass_rate=body.max_false_pass_rate,
            labelled_by=body.labelled_by,
        )
    except ConfigError as exc:
        raise ApiError(422, "INVALID_LABELS", str(exc)) from exc
    return s.CalibrationOut(
        run_id=out.run_id,
        status=out.status,
        summary=out.summary,
        scorers=[
            s.ScorerAgreementOut(
                scorer_id=a.scorer_id,
                status=a.status.value,
                reason=a.reason,
                labels=a.labels,
                usable=a.usable,
                agreed=a.agreed,
                agreement=a.agreement,
                kappa=a.kappa,
                false_pass=a.false_pass,
                false_fail=a.false_fail,
                false_pass_rate=a.false_pass_rate,
            )
            for a in out.scorers
        ],
    )


def retention_plan(ctx: ServerContext, older_than_days: int | None) -> s.RetentionOut:
    from opseval import retention

    days = older_than_days or ctx.settings.retention_days
    items = retention.plan(ctx.store, older_than_days=days)
    deleting = frozenset(i.run_id for i in items if i.action == "delete")
    audio_days = ctx.settings.audio_retention_days
    audio = retention.plan_audio(ctx.store, older_than_days=audio_days, skip=deleting)
    return s.RetentionOut(
        older_than_days=days,
        runs=[
            s.PruneItemOut(
                run_id=i.run_id,
                action=i.action,
                reason=i.reason,
                started_at=i.started_at.isoformat() if i.started_at else None,
            )
            for i in items
        ],
        audio_retention_days=audio_days,
        audio_runs=[a.run_id for a in audio],
    )


def prune(ctx: ServerContext, body: s.PruneIn) -> s.PruneOut:
    """Delete what the person confirmed *and* a fresh plan still marks; nothing else."""
    from opseval import retention

    items = retention.plan(ctx.store, older_than_days=body.older_than_days)
    confirmed = set(body.run_ids)
    chosen = [i for i in items if i.action == "delete" and i.run_id in confirmed]
    kept = sorted(confirmed - {i.run_id for i in chosen})
    outcome = retention.apply(ctx.store, chosen)
    audio_days = ctx.settings.audio_retention_days
    audio_items = [
        a
        for a in retention.plan_audio(
            ctx.store, older_than_days=audio_days, skip=frozenset(outcome.deleted)
        )
        if a.run_id in set(body.audio_run_ids)
    ]
    audio = retention.apply_audio(ctx.store, audio_items, older_than_days=audio_days)
    return s.PruneOut(
        deleted=outcome.deleted,
        audio_emptied=audio.deleted,
        kept=kept,
        failed=[f"{r}: {why}" for r, why in [*outcome.failed, *audio.failed]],
    )


__all__ = [
    "calibrate",
    "calibration_targets",
    "prune",
    "rescore",
    "rescores",
    "retention_plan",
]
