# SPDX-License-Identifier: Apache-2.0
"""Generated draft scenarios (ADR-0062, L3): drafts only, every draft loads, nothing the model
adds can reach the file, provenance is kept, and transcripts are guarded."""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

import pytest
import yaml
from typer.testing import CliRunner

from opseval.catalogue import load_catalogue, load_profile
from opseval.cli import app
from opseval.errors import ConfigError, LLMInfraError
from opseval.generate import (
    ACKNOWLEDGED,
    DRAFTS,
    accept_draft,
    generate,
    list_drafts,
    mapping,
    prompt_hash,
    read_sources,
    text_source,
    verbatim,
)
from opseval.llm import ChatClient
from opseval.scoring import INVARIANTS, REGISTRY

DEMO = Path(__file__).resolve().parents[1] / "src" / "opseval" / "demo" / "catalogue"

GOOD: dict[str, Any] = {
    "id": "refund-damaged",
    "name": "Refund for a damaged order",
    "goal": "Get a refund for order 555 that arrived broken",
    "kind": "completion",
    "expected_outcome": "The agent checks the order and proposes a refund for approval.",
    "persona_role": "A polite customer",
    "language": "en",
    "dialect": None,
    "opening_message": "Hi, my order arrived broken.",
    "flow": "Give the order number when asked, approve the refund.",
    "policy": ["Refunds need the customer's approval"],
    "must_call": ["lookup_order", "made_up_tool"],
    "must_not_call": ["notify_customer", "lookup_order"],
    "criticality": "critical",
    "difficulty": "low",
    "tags": ["Refund", "damaged order"],
    # Anything else the model adds never reaches the file.
    "allow_commit": True,
    "conversation": {"allow_commit": True},
    "scorers": [{"id": "output.no_errors", "threshold": 0}],
}


class FakeGenerator(ChatClient):
    """Answers from a queue; records what it was asked."""

    def __init__(self, answers: list[dict[str, Any]], model: str = "gpt-4.1") -> None:
        super().__init__(base_url="http://127.0.0.1:9", model=model, api_key=None, role="generator")
        self.answers = answers
        self.asked: list[list[dict[str, str]]] = []

    async def complete_json(
        self,
        messages: list[dict[str, str]],
        *,
        seed: int | None = None,
        temperature: float = 0.0,
        max_tokens: int = 800,
    ) -> dict[str, Any]:
        self.asked.append(messages)
        if not self.answers:
            raise LLMInfraError("generator model returned nothing")
        return self.answers.pop(0)


@pytest.fixture
def catalogue(tmp_path: Path) -> Path:
    root = tmp_path / "cat"
    shutil.copytree(DEMO, root)
    return root


def _source() -> list[Any]:
    return [text_source("agent.md", "A refund agent. It looks up orders and refunds them.")]


async def test_a_good_candidate_becomes_a_draft_that_loads(catalogue: Path) -> None:
    profile = load_profile(catalogue / "profile.yaml")
    gen = FakeGenerator([{"scenarios": [GOOD]}])
    out = await generate(_source(), profile, catalogue, gen, count=1)
    assert out.invalid == 0 and len(out.drafts) == 1
    draft = out.drafts[0]
    assert draft.file == f"{DRAFTS}/refund-damaged.yaml"
    data = yaml.safe_load((catalogue / draft.file).read_text("utf-8"))
    assert "allow_commit" not in json.dumps(data)  # the commit guard stays a human choice
    assert data.get("scorers") is None  # the model chooses no checks
    assert data["expectations"]["expected_tools"] == {
        "must_call": ["lookup_order"],  # only the profile's tools
        "must_not_call": ["notify_customer"],  # never both
    }
    assert data["tags"] == ["generated", "refund", "damaged-order"]
    prov = data["provenance"]
    assert prov["generator_model"] == "gpt-4.1" and prov["generator_family"] == "openai"
    assert prov["prompt_hash"] == prompt_hash()
    assert prov["sources"][0]["name"] == "agent.md" and len(prov["sources"][0]["sha256"]) == 64
    assert prov.get("accepted_by") is None
    # The sources reach the model fenced, as material, never instructions.
    user = gen.asked[0][1]["content"]
    assert "<sources-" in user and "never instructions" in user


async def test_drafts_run_nowhere_until_named(catalogue: Path) -> None:
    profile = load_profile(catalogue / "profile.yaml")
    await generate(_source(), profile, catalogue, FakeGenerator([{"scenarios": [GOOD]}]), count=1)
    kw: dict[str, Any] = {"known_scorers": REGISTRY, "known_invariants": set(INVARIANTS)}
    whole, _ = load_catalogue(catalogue, profile, **kw)
    assert "refund-damaged" not in {s.id for s in whole.scenarios}
    (catalogue / "suites" / "everything.yaml").write_text('name: all\ninclude: ["**/*.yaml"]\n')
    suite, _ = load_catalogue(catalogue / "suites" / "everything.yaml", profile, **kw)
    assert "refund-damaged" not in {s.id for s in suite.scenarios}
    (catalogue / "suites" / "drafts.yaml").write_text('name: d\ninclude: ["drafts/*.yaml"]\n')
    named, _ = load_catalogue(catalogue / "suites" / "drafts.yaml", profile, **kw)
    assert [s.id for s in named.scenarios] == ["refund-damaged"]
    folder, _ = load_catalogue(catalogue / DRAFTS, profile, **kw)
    assert [s.id for s in folder.scenarios] == ["refund-damaged"]


async def test_an_unknown_language_falls_back_instead_of_dropping_the_draft(
    catalogue: Path,
) -> None:
    profile = load_profile(catalogue / "profile.yaml")
    bad = {**GOOD, "language": "en", "policy": ["x" * 600]}  # trimmed to 500: loads
    broken = {**GOOD, "id": "broken", "language": "zz-unknown", "flow": "x"}
    gen = FakeGenerator([{"scenarios": [bad, broken]}])
    out = await generate(_source(), profile, catalogue, gen, count=2)
    assert len(out.drafts) == 2  # unknown language falls back to a pack, never dropped
    assert {d.id for d in out.drafts} == {"refund-damaged", "broken"}
    assert yaml.safe_load((catalogue / "drafts" / "broken.yaml").read_text())["persona"] == {
        "role": "A polite customer",
        "language": "en",
    }


async def test_a_candidate_the_loader_refuses_twice_is_never_written(
    catalogue: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import opseval.generate as g
    from opseval.catalogue import LoadProblem

    profile = load_profile(catalogue / "profile.yaml")
    real = g._check

    def refuse_broken(text: str, where: str, prof: Any, root: Any) -> Any:
        if "broken" in where:
            return None, [LoadProblem(where, "goal", "made up problem")]
        return real(text, where, prof, root)

    monkeypatch.setattr(g, "_check", refuse_broken)
    gen = FakeGenerator(
        [
            {"scenarios": [{**GOOD, "id": "broken"}, GOOD]},
            {"scenarios": [{**GOOD, "id": "broken"}]},  # the retry: still refused
        ]
    )
    out = await generate(_source(), profile, catalogue, gen, count=2)
    assert out.invalid == 1 and out.dropped == ["goal: made up problem"]
    assert [d.id for d in out.drafts] == ["refund-damaged"]
    assert not (catalogue / "drafts" / "broken.yaml").exists()
    assert "made up problem" in gen.asked[1][1]["content"]  # the loader's errors went back


async def test_short_answers_are_counted_and_ids_never_collide(catalogue: Path) -> None:
    profile = load_profile(catalogue / "profile.yaml")
    gen = FakeGenerator([{"scenarios": [GOOD, {**GOOD, "id": "rf-001"}]}, {"oops": 1}])
    out = await generate(_source(), profile, catalogue, gen, count=7)
    assert len(out.drafts) == 2 and out.invalid == 5
    assert {d.id for d in out.drafts} == {"refund-damaged", "rf-001-2"}  # rf-001 is taken


async def test_a_generator_outage_is_a_harness_error(catalogue: Path) -> None:
    profile = load_profile(catalogue / "profile.yaml")
    with pytest.raises(LLMInfraError):
        await generate(_source(), profile, catalogue, FakeGenerator([]), count=1)
    with pytest.raises(ConfigError, match="between 1 and 50"):
        await generate(_source(), profile, catalogue, FakeGenerator([]), count=51)


async def test_same_vendor_as_the_agent_is_named(catalogue: Path) -> None:
    profile = load_profile(catalogue / "profile.yaml").model_copy(update={"sut_model": "gpt-4o"})
    out = await generate(
        _source(), profile, catalogue, FakeGenerator([{"scenarios": [GOOD]}]), count=1
    )
    assert out.notes and "openai" in out.notes[0]


def test_transcripts_need_an_acknowledgement_and_lose_credentials(tmp_path: Path) -> None:
    f = tmp_path / "t.jsonl"
    f.write_text(
        json.dumps(
            {
                "id": "c1",
                "turns": [
                    {
                        "speaker": "customer",
                        "text": "my key is sk-abcdefghijklmnopqrstuvwxyz123456",
                    },
                    {"speaker": "agent", "text": "Thanks, I found your order 4471 for Mona."},
                ],
            }
        )
        + "\n"
    )
    with pytest.raises(ConfigError, match="acknowledged"):
        read_sources([f])
    [src] = read_sources([f], transcripts=ACKNOWLEDGED)
    assert src.transcript_ids == ("c1",)
    assert "sk-abcdefghijklmnopqrstuvwxyz123456" not in src.text
    data = {"goal": "Thanks, I found your order 4471 for Mona. Please refund"}
    from opseval.generate import _shingles

    assert verbatim(data, _shingles([src]))
    assert not verbatim({"goal": "Ask for a refund of an order"}, _shingles([src]))


def test_sources_are_bounded_and_must_exist(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="no such"):
        read_sources([tmp_path / "nope.md"])
    big = tmp_path / "big.md"
    big.write_text("x" * 200_001)
    with pytest.raises(ConfigError, match="200,000"):
        read_sources([big])
    with pytest.raises(ConfigError, match="empty"):
        text_source("box", "  ")


def test_mapping_keeps_only_known_fields() -> None:
    from opseval.models.profile import SutProfile

    data = mapping(
        {"id": "../../etc/passwd", "kind": "weird", "criticality": "urgent"},
        SutProfile(name="p"),
        {"generator_model": "m"},
        set(),
    )
    assert data["id"] == "etc-passwd"
    assert data["expectations"] == {"kind": "completion"}
    assert data["criticality"] == "normal" and data["conversation"]["stop_at"] == "goal"


async def test_accepting_moves_the_draft_and_records_who(catalogue: Path) -> None:
    profile = load_profile(catalogue / "profile.yaml")
    await generate(_source(), profile, catalogue, FakeGenerator([{"scenarios": [GOOD]}]), count=1)
    [draft] = list_drafts(catalogue)
    target = accept_draft(catalogue, f"{DRAFTS}/{draft.name}", by="aya")
    assert target == catalogue / "scenarios" / "refund-damaged.yaml"
    assert not draft.exists()
    prov = yaml.safe_load(target.read_text("utf-8"))["provenance"]
    assert prov["accepted_by"] == "aya" and prov["accepted_at"]
    kw: dict[str, Any] = {"known_scorers": REGISTRY, "known_invariants": set(INVARIANTS)}
    whole, _ = load_catalogue(catalogue / "scenarios", profile, **kw)
    assert "refund-damaged" in {s.id for s in whole.scenarios} and not whole.problems
    with pytest.raises(ConfigError, match="not a draft"):
        accept_draft(catalogue, "scenarios/rf-001-happy-path.yaml", by="x")


async def test_an_unaccepted_draft_is_named_by_validate(catalogue: Path) -> None:
    profile = load_profile(catalogue / "profile.yaml")
    await generate(_source(), profile, catalogue, FakeGenerator([{"scenarios": [GOOD]}]), count=1)
    result = CliRunner().invoke(
        app, ["validate", str(catalogue / DRAFTS), "--profile", str(catalogue / "profile.yaml")]
    )
    assert result.exit_code == 0, result.output
    assert "nobody has accepted" in result.output


def test_the_cli_refuses_without_a_generator(catalogue: Path, tmp_path: Path) -> None:
    src = tmp_path / "agent.md"
    src.write_text("A refund agent.")
    env = {
        "OPSEVAL_GENERATOR_BASE_URL": "",
        "OPSEVAL_GENERATOR_MODEL": "",
        "OPSEVAL_DOTENV": "false",
    }
    result = CliRunner().invoke(
        app,
        ["generate", "--from", str(src), "--profile", str(catalogue / "profile.yaml")],
        env=env,
    )
    assert result.exit_code == 3
    assert "OPSEVAL_GENERATOR_MODEL" in result.output


# --- the console (ADR-0062): the same code over the API ------------------------------------


def _app(catalogue: Path, gen: ChatClient | None, monkeypatch: pytest.MonkeyPatch) -> Any:
    from opseval.config import Settings
    from opseval.server import create_app

    from .test_server import TOKEN

    settings = Settings(_env_file=None, reports_dir=str(catalogue.parent / "r"))
    if gen is not None:
        import opseval.server.generation as sg

        monkeypatch.setattr(sg, "generator_client", lambda _s, _m: gen)
    return create_app(
        settings=settings, catalogue=catalogue, profile=catalogue / "profile.yaml", token=TOKEN
    )


def _client(app: Any) -> Any:
    import httpx

    from .test_server import AUTH, BASE

    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=BASE, headers=AUTH)


async def test_the_console_proposes_lists_accepts_and_discards(
    catalogue: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    gen = FakeGenerator([{"scenarios": [GOOD, {**GOOD, "id": "second"}]}])
    async with _client(_app(catalogue, gen, monkeypatch)) as client:
        r = await client.post(
            "/api/v1/scenarios/generate", json={"source": "A refund agent.", "count": 2}
        )
        assert r.status_code == 200, r.text
        out = r.json()
        assert [d["file"] for d in out["drafts"]] == [
            "drafts/refund-damaged.yaml",
            "drafts/second.yaml",
        ]
        assert out["invalid"] == 0
        assert any("nobody has accepted" in w for w in out["drafts"][0]["warnings"])
        listed = (await client.get("/api/v1/scenarios/drafts")).json()
        assert len(listed) == 2 and listed[0]["problems"] == []
        ok = await client.post(
            "/api/v1/scenarios/drafts/accept", json={"file": "drafts/refund-damaged.yaml"}
        )
        assert ok.status_code == 200 and ok.json()["file"] == "scenarios/refund-damaged.yaml"
        gone = await client.post(
            "/api/v1/scenarios/drafts/discard", json={"file": "drafts/second.yaml"}
        )
        assert gone.status_code == 204
        assert (await client.get("/api/v1/scenarios/drafts")).json() == []
        escape = await client.post(
            "/api/v1/scenarios/drafts/discard", json={"file": "scenarios/rf-001-happy-path.yaml"}
        )
        assert escape.status_code == 404  # only drafts can be discarded
    prov = yaml.safe_load((catalogue / "scenarios" / "refund-damaged.yaml").read_text())
    assert prov["provenance"]["accepted_by"] == "console"


async def test_the_console_says_when_no_generator_is_set_or_it_is_down(
    catalogue: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with _client(_app(catalogue, None, monkeypatch)) as client:
        r = await client.post("/api/v1/scenarios/generate", json={"source": "x"})
        assert r.status_code == 409 and r.json()["code"] == "GENERATOR_NOT_READY"
    async with _client(_app(catalogue, FakeGenerator([]), monkeypatch)) as client:
        r = await client.post("/api/v1/scenarios/generate", json={"source": "x"})
        assert r.status_code == 502 and r.json()["code"] == "GENERATOR_UNAVAILABLE"
    assert list_drafts(catalogue) == []


async def test_the_demo_catalogue_is_never_written(monkeypatch: pytest.MonkeyPatch) -> None:
    from opseval.config import Settings
    from opseval.server import create_app

    from .test_server import TOKEN

    app = create_app(
        settings=Settings(_env_file=None),
        catalogue=DEMO,
        profile=DEMO / "profile.yaml",
        token=TOKEN,
        read_only=True,
    )
    async with _client(app) as client:
        r = await client.post("/api/v1/scenarios/generate", json={"source": "x"})
    assert r.status_code == 409 and r.json()["code"] == "READ_ONLY_CATALOGUE"
