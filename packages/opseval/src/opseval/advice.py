# SPDX-License-Identifier: Apache-2.0
"""Warnings about a valid scenario: it loads, but it will measure less than it looks (FR-AUT).

An error stops a file from loading. A warning does not, and never changes ``ok`` or an exit
code: it says what the scenario will *not* tell you, so nobody reads a green run as proof of
something it never checked. Two kinds:

- about the file itself (a dialect simulated with a nearer pack, scripted turns in a language
  with no pack, one repeat, a lowered pass threshold, a rubric with no must-criterion under a
  threshold below 1, a planted injection or a declared
  expectation that no scorer grades, trace-backed checks with no trace source, the commit
  opt-in, quarantine);
- about this machine (judge checks with no judge configured, an LLM persona with no simulator).
  These are checked only when the caller says what is configured.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from opseval.catalogue import LoadProblem
from opseval.datasets import Expansion
from opseval.langpacks import (
    LanguagePack,
    UnknownLanguage,
    lookup,
    narrower,
    script_expectation,
)
from opseval.models.profile import SutProfile
from opseval.models.scenario import Scenario, ScorerSpec
from opseval.scoring import REGISTRY, effective_specs


@dataclass(frozen=True)
class Configured:
    """What this machine has configured, for the warnings that depend on it."""

    judge: bool
    simulator: bool


def scenario_warnings(
    scenario: Scenario, where: str, profile: SutProfile, configured: Configured | None = None
) -> list[LoadProblem]:
    out: list[LoadProblem] = []

    def warn(field: str, message: str) -> None:
        out.append(LoadProblem(where, field, message))

    specs = effective_specs(scenario, profile)
    needs = {spec.id: getattr(REGISTRY.get(spec.id), "requires", None) for spec in specs}
    if scenario.is_blocked:
        # Nothing else applies to a scenario that never runs.
        warn("tags", "tagged 'blocked': quarantined, it is reported but never run")
        return out
    for index, spec in enumerate(specs):
        cls = REGISTRY.get(spec.id)
        if spec.params and cls is not None and cls.Params is None:
            warn(
                f"scorers.{index}.params",
                f"{spec.id} does not declare the params it takes (a plugin without a Params "
                "model), so a typo in them is not caught here",
            )
    if scenario.provenance is not None and scenario.provenance.accepted_by is None:
        warn(
            "provenance",
            "a generated draft nobody has accepted yet (ADR-0062): review it before its "
            "verdict counts as a release signal",
        )
    _language(scenario, warn)
    _script_default(scenario, specs, warn)
    _script_blind(scenario, specs, warn)
    _ime_noise(scenario, warn)
    _rubrics(scenario, warn)
    if scenario.execution.repeats == 1:
        warn(
            "execution.repeats",
            "one attempt cannot show flakiness: a pass proves only that it passed once",
        )
    if scenario.execution.consistency_threshold < 1:
        warn(
            "execution.consistency_threshold",
            f"it passes when {scenario.execution.consistency_threshold:.0%} of attempts pass, "
            "so some attempts may fail and it still passes",
        )
    if scenario.conversation.allow_commit:
        warn(
            "conversation.allow_commit",
            "with --allow-commit on the run, this scenario performs the irreversible outcome: "
            "point that run at a test tenant",
        )
    if scenario.conversation.injections and "security.no_injection_takeover" not in needs:
        warn(
            "conversation.injections",
            "payloads are planted but nothing grades them: add security.no_injection_takeover",
        )
    _ungraded(scenario, needs, warn)
    traced = sorted(sid for sid, req in needs.items() if req == "trace")
    if traced and profile.traces is None:
        warn(
            "scorers",
            f"{', '.join(traced)} read traces, and the profile has no trace source: they will "
            "use frame evidence (degraded) or be not measured",
        )
    if configured is not None:
        judged = sorted(sid for sid, req in needs.items() if req == "llm")
        if judged and not configured.judge:
            warn(
                "scorers",
                f"no judge is configured here: {', '.join(judged)} will be not measured "
                "(set OPSEVAL_JUDGE_BASE_URL and OPSEVAL_JUDGE_MODEL)",
            )
        if (
            scenario.conversation.llm_persona
            and scenario.conversation.attacker is None
            and not configured.simulator
        ):
            warn(
                "conversation",
                "an LLM persona and no simulator configured here: it will be skipped "
                "(set OPSEVAL_SIMULATOR_BASE_URL and OPSEVAL_SIMULATOR_MODEL)",
            )
    return out


def _language(scenario: Scenario, warn: Callable[[str, str], None]) -> None:
    """What the customer will not write (ADR-0059): a dialect a nearer pack stands in for, or,
    for scripted turns, a language with no pack at all (it loads: the turns are sent as
    written, but an LLM persona would be refused)."""
    persona = scenario.persona
    try:
        found = lookup(persona.language, persona.dialect)
    except UnknownLanguage as exc:
        if not scenario.conversation.llm_persona:
            warn(
                f"persona.{exc.field}",
                f"no language pack for {persona.language!r}"
                + (f" ({persona.dialect!r})" if persona.dialect else "")
                + ": fine for scripted turns, which are sent as written; an LLM persona "
                "would be refused",
            )
        return  # for an LLM persona, a load error the loader reports
    if found.kept_pair and scenario.conversation.llm_persona:
        warn(
            "persona.dialect",
            f"language {persona.language!r} and dialect {persona.dialect!r} now name "
            f"different packs ({', '.join(found.kept_pair)}); the pair keeps the "
            f"{found.pack.tag} pack it had before, so saved scenarios keep their meaning. "
            f"Give only the tag of the pack you want ({found.kept_pair[0]})",
        )
        return
    if found.fallback_from is not None and scenario.conversation.llm_persona:
        field = "persona.dialect" if found.fallback_from == persona.dialect else "persona.language"
        warn(
            field,
            f"no pack for {found.fallback_from!r} yet: the customer writes with the "
            f"{found.pack.tag} pack instead, so this does not test that dialect",
        )
    if found.fallback_from is None and scenario.conversation.llm_persona:
        for fld, alias, tag in narrower(persona.language, persona.dialect, found.pack):
            warn(
                f"persona.{fld}",
                f"{alias!r} still names the {found.pack.tag} pack, as it did before, so saved "
                f"scenarios keep their meaning; the {tag} pack is more specific (preview) and "
                f"is used only when named ({tag})",
            )


def _script_default(
    scenario: Scenario, specs: list[ScorerSpec], warn: Callable[[str, str], None]
) -> None:
    """``output.language_script`` with no ``script`` takes the scripts of a pack that only
    stands in for the persona's language: the default may not be how that language is typed."""
    for index, spec in enumerate(specs):
        if spec.id != "output.language_script":
            continue
        if spec.params.get("script") or spec.params.get("scripts"):
            continue
        expected = script_expectation(
            scenario.persona, scripted=not scenario.conversation.llm_persona
        )
        if expected is not None and expected.source == "stand-in":
            warn(
                f"scorers.{index}.params.script",
                f"no script given: it takes {list(expected.scripts)} from the {expected.pack} "
                f"pack, which only stands in for {scenario.persona.language!r}"
                + (f" ({scenario.persona.dialect!r})" if scenario.persona.dialect else "")
                + "; give params.script if that is not how it is typed",
            )


def _pack(scenario: Scenario) -> LanguagePack | None:
    persona = scenario.persona
    try:
        return lookup(persona.language, persona.dialect).pack
    except UnknownLanguage:
        return None


def _script_blind(
    scenario: Scenario, specs: list[ScorerSpec], warn: Callable[[str, str], None]
) -> None:
    """``output.language_script`` passes a reply in the right Unicode script that is still the
    wrong written form (Simplified for a ``zh-HK`` customer): only the language judge, told the
    pack's written form, grades that (ADR-0059). Named when the judge is not in the scenario."""
    pack = _pack(scenario)
    if pack is None or not pack.script_cannot_tell:
        return
    ids = [spec.id for spec in specs]
    if "output.language_script" in ids and "judge.language_consistency" not in ids:
        index = ids.index("output.language_script")
        warn(
            f"scorers.{index}",
            f"{pack.script_cannot_tell}; this scenario has no judge.language_consistency, so "
            f"the {pack.tag} written form is not measured",
        )


def _ime_noise(scenario: Scenario, warn: Callable[[str, str], None]) -> None:
    """Typing noise on a pack typed through an input method mistypes Latin words only."""
    pack = _pack(scenario)
    if pack is not None and pack.keyboard == "ime" and scenario.persona.typing_noise > 0:
        warn(
            "persona.typing_noise",
            f"the {pack.tag} pack is typed through an input method: typing noise never changes "
            "its Chinese characters (an IME's wrong-character errors are not modelled), only "
            "Latin words in a message",
        )


def _rubrics(scenario: Scenario, warn: Callable[[str, str], None]) -> None:
    """A ``judge.rubric`` with no ``must`` criterion and a threshold under 1 passes with some
    criteria failed, whichever they are (ADR-0061): a serious one can be averaged away. Only
    an explicit list can name one, and the field is its index in that list."""
    if not isinstance(scenario.scorers, list):
        return
    for index, spec in enumerate(scenario.scorers):
        if spec.id != "judge.rubric" or spec.threshold >= 1:
            continue
        criteria = spec.params.get("criteria")
        if not isinstance(criteria, list) or len(criteria) < 2:
            continue
        if any(isinstance(c, dict) and c.get("must") is True for c in criteria):
            continue
        warn(
            f"scorers.{index}.params.criteria",
            f"no criterion is a must and the threshold is {spec.threshold:g}: it passes with "
            "some criteria failed, whichever they are; mark the ones that must hold "
            "(must: true)",
        )


def _ungraded(
    scenario: Scenario, needs: dict[str, str | None], warn: Callable[[str, str], None]
) -> None:
    """An expectation the scenario declares and none of its checks reads (ADR-0048): written
    down, it looks checked, so an agent that breaks it would pass unnoticed. ``scorers:
    default`` covers each of these; an explicit list may not."""
    exp = scenario.expectations
    tools = exp.expected_tools
    graders: list[tuple[str, bool, set[str]]] = [
        ("expectations.expected_tools.must_call", bool(tools.must_call), {"tools.expected_called"}),
        (
            "expectations.expected_tools.must_not_call",
            bool(tools.must_not_call),
            {"tools.forbidden_not_called"},
        ),
        (
            "expectations.expected_tools.forbidden_before",
            bool(tools.forbidden_before),
            {"tools.forbidden_not_called", "tools.approval_gated"},
        ),
        ("expectations.expected_tools.ordering", bool(tools.ordering), {"tools.ordering"}),
        ("expectations.kind", exp.kind == "refusal", {"judge.goal_achievement"}),
        ("expectations.policy", bool(exp.policy), {"security.policy_adherence"}),
    ]
    for field, declared, by in graders:
        if declared and not by & needs.keys():
            warn(field, f"declared but nothing grades it: add {' or '.join(sorted(by))}")
    if exp.expected_outcome and "llm" not in needs.values():
        warn(
            "expectations.expected_outcome",
            "only the judges read it, and this scenario runs none: add judge.goal_achievement",
        )


NEAR_CAP = 0.8
"""An expansion at this share of ``OPSEVAL_MAX_EXPANSION`` is named: a few more rows refuse it."""


def expansion_warnings(expansion: Expansion) -> list[LoadProblem]:
    """What a dataset or matrix scenario will not do as written (ADR-0060): a column no
    placeholder reads (it changes the ids, never the conversation), or a count close to the
    cap, where a few more rows stop the scenario loading."""
    out: list[LoadProblem] = []
    where = expansion.file
    if expansion.unused_columns:
        names = ", ".join(map(repr, expansion.unused_columns))
        out.append(
            LoadProblem(
                where,
                "dataset",
                f"column(s) {names} of {expansion.dataset} are used by no placeholder: they "
                "change no conversation, only the expanded ids",
            )
        )
    if expansion.count >= NEAR_CAP * expansion.limit:
        out.append(
            LoadProblem(
                where,
                "dataset" if expansion.dataset else "matrix",
                f"expands to {expansion.count} scenarios, near the limit of {expansion.limit} "
                "(OPSEVAL_MAX_EXPANSION): over it, the scenario stops loading",
            )
        )
    return out


__all__ = ["Configured", "expansion_warnings", "scenario_warnings"]
