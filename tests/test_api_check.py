import json
from pathlib import Path
from typing import Any

import httpx
import mlflow
import pytest
import yaml
from pydantic import ValidationError

from memgraph_mcp.api_check import Models, live_client, probe, run_check
from memgraph_mcp.config import Settings
from memgraph_mcp.usage import TOKEN_CAP, Budget, ProbeError

CONFIG = Path(__file__).parents[1] / "configs/models.yaml"


def test_access_and_judge() -> None:
    raw = yaml.safe_load(CONFIG.read_text())
    with pytest.raises(ProbeError, match="MISSING_QUOTA_OR_LIMITS"):
        live_client(Models.model_validate({**raw, "quota_tokens": None}))
    with pytest.raises(ValidationError):
        Models.model_validate({**raw, "judge": raw["generator"]})


def test_budget_across_runs(tmp_path: Path) -> None:
    path = tmp_path / "budget.db"
    budget = Budget(path, 2 * TOKEN_CAP)
    assert budget.limit == TOKEN_CAP
    budget.settle(budget.reserve(100), 40)
    next_run = Budget(path, 100)
    with pytest.raises(ProbeError, match="BUDGET_EXCEEDED"):
        next_run.reserve(61)
    next_run.reserve(60)
    with pytest.raises(ProbeError, match="USAGE_UNKNOWN"):
        Budget(path, 100).reserve(1)


@pytest.mark.parametrize("reason", ["TIMEOUT", "HTTP_429", "USAGE_UNKNOWN", "USAGE_INCONSISTENT"])
def test_failed_accounting(tmp_path: Path, reason: str) -> None:
    def respond(request: httpx.Request) -> httpx.Response:
        if reason == "TIMEOUT":
            raise httpx.ReadTimeout("private response")
        if reason == "HTTP_429":
            return httpx.Response(429, text="private response")
        if reason == "USAGE_INCONSISTENT":
            return httpx.Response(
                200, json={"usage": {"prompt_tokens": 3, "completion_tokens": 1, "total_tokens": 1}}
            )
        return httpx.Response(200, json={})

    budget = Budget(tmp_path / "budget.db", 100)
    row: dict[str, Any] = {}
    with (
        httpx.Client(
            base_url="https://fixture.invalid", transport=httpx.MockTransport(respond)
        ) as client,
        pytest.raises(ProbeError, match=reason),
    ):
        probe(client, budget, "answer", {}, 32, 2, row)
    assert row == {"attempted": True}
    with pytest.raises(ProbeError, match="USAGE_UNKNOWN"):
        budget.reserve(1)


def test_fixture_artifacts(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    settings = Settings(mlflow_tracking_uri=f"sqlite:///{tmp_path / 'mlflow.db'}")
    run_id, ok = run_check(CONFIG, settings)
    assert ok
    client = mlflow.MlflowClient()
    trace = Path(client.download_artifacts(run_id, "calls.jsonl"))
    rows = [json.loads(line) for line in trace.read_text().splitlines()]
    assert [r["phase"] for r in rows] == ["build", "search", "answer", "judge"]
    assert all(r["run_id"] == run_id and r["mode"] == "fixture" for r in rows)
    assert "RED-17" not in trace.read_text()
    assert client.get_run(run_id).data.metrics["search.dimension"] == 2


def test_missing_usage_stops_run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)

    def missing(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"error": "private response"})

    monkeypatch.setattr("memgraph_mcp.api_check.fixture", missing)
    settings = Settings(mlflow_tracking_uri=f"sqlite:///{tmp_path / 'mlflow.db'}")
    run_id, ok = run_check(CONFIG, settings)
    assert not ok
    client = mlflow.MlflowClient()
    run = client.get_run(run_id)
    assert run.info.status == "FAILED"
    assert "build.input_tokens" not in run.data.metrics
    entry = json.loads(Path(client.download_artifacts(run_id, "calls.jsonl")).read_text())
    assert entry["error"] == "USAGE_UNKNOWN"
    assert entry["input_tokens"] is None and entry["output_tokens"] is None
    assert "private response" not in str(entry)
