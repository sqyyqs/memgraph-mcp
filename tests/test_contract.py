import json
import sys
from pathlib import Path

import pytest
from pydantic import ValidationError

from memgraph_mcp.contract import TOOLS, V0_TOOLS, Episode, ToolError, main

EXAMPLES = json.loads((Path(__file__).parents[1] / "docs/contract-examples.json").read_text())


def test_contract_scope() -> None:
    assert {"write", "search"} == V0_TOOLS
    assert (
        TOOLS.keys()
        == EXAMPLES.keys()
        == V0_TOOLS | {"subgraph", "state_at", "conflicts", "explain"}
    )


@pytest.mark.parametrize("name", TOOLS)
def test_examples(
    name: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    request, response = TOOLS[name]
    case = EXAMPLES[name]
    request.model_validate(case["arguments"])
    with pytest.raises(ValidationError):
        request.model_validate(case["invalid"])
    for key in ("result", "empty"):
        response.model_validate(case[key])
    for model, key in ((request, "arguments"), (response, "result")):
        with pytest.raises(ValidationError):
            model.model_validate({**case[key], "unexpected": True})
    with pytest.raises(ValidationError):
        request.model_validate({k: v for k, v in case["arguments"].items() if k != "group_id"})

    monkeypatch.setattr(sys, "argv", ["contract", name])
    main()
    bundle = json.loads(capsys.readouterr().out)
    assert bundle["stage"] == ("v0" if name in V0_TOOLS else "future")
    for key in ("inputSchema", "outputSchema", "errorSchema"):
        assert bundle[key]["type"] == "object"
        assert bundle[key]["additionalProperties"] is False
    assert "group_id" in bundle["inputSchema"]["required"]


@pytest.mark.parametrize(
    "bad",
    [
        {"event_time": "2026-02-29T12:00:00Z"},
        {"event_time": "2026-10-10T12:00:00-00:00"},
        {"event_time": "2026-10-10T12:00:00+01:60"},
        {"event_time": 0},
        {"agent_id": 1},
        {"text": "  "},
    ],
)
def test_bad_episode(bad: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        Episode.model_validate({**EXAMPLES["write"]["arguments"], **bad})


def test_error_is_not_a_success() -> None:
    error = ToolError(code="EPISODE_ID_CONFLICT", message="Episode ID already used")
    for _, response in TOOLS.values():
        with pytest.raises(ValidationError):
            response.model_validate(error.model_dump())


def test_time_offsets_are_input_only() -> None:
    local = "2026-10-11T09:00:00+03:00"
    Episode.model_validate({**EXAMPLES["write"]["arguments"], "event_time": local})
    with pytest.raises(ValidationError):
        TOOLS["write"][1].model_validate({**EXAMPLES["write"]["result"], "recorded_at": local})
    fact = EXAMPLES["search"]["result"]["facts"][0]
    with pytest.raises(ValidationError):
        TOOLS["explain"][1].model_validate(
            {"fact": {**fact, "evidence": {**fact["evidence"], "event_time": local}}}
        )
