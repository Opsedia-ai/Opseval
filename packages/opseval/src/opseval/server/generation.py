# SPDX-License-Identifier: Apache-2.0
"""Proposing test cases from the console (ADR-0062): the same :mod:`opseval.generate` code
``opseval generate`` runs. The browser generates nothing; drafts are written under the
catalogue's ``drafts/`` and become test cases only when a person accepts them."""

from __future__ import annotations

from pathlib import Path

from opseval.advice import Configured, scenario_warnings
from opseval.errors import ConfigError, HarnessError
from opseval.generate import (
    DRAFTS,
    accept_draft,
    generate,
    generator_client,
    list_drafts,
    text_source,
)
from opseval.generate import _check as check_draft
from opseval.llm import UsageMeter
from opseval.server import schemas as s
from opseval.server.actions import ApiError, ServerContext


def _configured(ctx: ServerContext) -> Configured:
    st = ctx.settings
    return Configured(
        judge=bool(st.judge_base_url and st.judge_model),
        simulator=bool(st.simulator_base_url and st.simulator_model),
    )


def _draft_out(ctx: ServerContext, root: Path, path: Path) -> s.GeneratedDraftOut:
    _, profile = ctx.need_catalogue()
    rel = path.relative_to(root).as_posix()
    text = path.read_text("utf-8")
    scenario, problems = check_draft(text, rel, profile, root)
    warnings: list[str] = []
    if scenario is not None:
        warnings = [
            f"{w.field}: {w.message}" if w.field else w.message
            for w in scenario_warnings(scenario, rel, profile, _configured(ctx))
        ]
    return s.GeneratedDraftOut(
        file=rel,
        id=scenario.id if scenario else None,
        name=scenario.name if scenario else None,
        yaml=text,
        warnings=warnings,
        problems=[f"{p.field}: {p.message}" if p.field else p.message for p in problems],
    )


def drafts(ctx: ServerContext) -> list[s.GeneratedDraftOut]:
    root, _ = ctx.need_catalogue()
    return [_draft_out(ctx, root, p) for p in list_drafts(root)]


async def propose(ctx: ServerContext, body: s.GenerateIn) -> s.GenerateOut:
    root, profile = ctx.need_writable()
    try:
        client = generator_client(ctx.settings, UsageMeter())
        source = text_source(body.source_name, body.source)
        out = await generate(
            [source],
            profile,
            root,
            client,
            count=body.count,
            configured=_configured(ctx),
            max_tokens=ctx.settings.generator_max_tokens,
        )
    except ConfigError as exc:
        raise ApiError(409, "GENERATOR_NOT_READY", str(exc)) from exc
    except HarnessError as exc:
        # The generator's outage, never a problem with the agent or the catalogue.
        raise ApiError(502, "GENERATOR_UNAVAILABLE", str(exc)) from exc
    return s.GenerateOut(
        drafts=[_draft_out(ctx, root, root / d.file) for d in out.drafts],
        requested=out.requested,
        invalid=out.invalid,
        dropped=out.dropped,
        notes=out.notes,
    )


def _draft_path(root: Path, file: str) -> Path:
    path = (root / file).resolve()
    if (
        not path.is_relative_to((root / DRAFTS).resolve())
        or path.suffix != ".yaml"
        or not path.is_file()
        or (root / file).is_symlink()
    ):
        raise ApiError(404, "NO_SUCH_DRAFT", f"{file} is not a draft under {DRAFTS}/")
    return path


def accept(ctx: ServerContext, body: s.DraftFileIn, by: str) -> s.AcceptedOut:
    root, profile = ctx.need_writable()
    path = _draft_path(root, body.file)
    rel = path.relative_to(root.resolve()).as_posix()
    _, problems = check_draft(path.read_text("utf-8"), rel, profile, root)
    if problems:
        raise ApiError(422, "DRAFT_INVALID", f"{rel} does not load: {problems[0].message}")
    try:
        target = accept_draft(root, rel, by=by)
    except ConfigError as exc:
        raise ApiError(422, "DRAFT_INVALID", str(exc)) from exc
    return s.AcceptedOut(file=target.relative_to(root.resolve()).as_posix())


def discard(ctx: ServerContext, body: s.DraftFileIn) -> None:
    root, _ = ctx.need_writable()
    _draft_path(root, body.file).unlink()
