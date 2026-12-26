"""Short model probes with an offline default and a separate live quota."""

import argparse
import json
import math
import tempfile
from importlib.metadata import version
from pathlib import Path
from time import perf_counter
from typing import Any

import httpx
import mlflow
import yaml
from dotenv import dotenv_values
from pydantic import BaseModel, ConfigDict, Field, PositiveInt, ValidationError, model_validator

from .config import Settings, load_settings
from .pipeline import current_commit
from .usage import Budget, Phase, ProbeError, Usage


class Models(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)
    generator: str = Field(pattern=r"^[a-zA-Z0-9._:/-]+$")
    embedder: str = Field(pattern=r"^[a-zA-Z0-9._:/-]+$")
    judge: str = Field(pattern=r"^[a-zA-Z0-9._:/-]+$")
    timeout_seconds: PositiveInt
    max_output_tokens: PositiveInt
    generator_context: PositiveInt | None
    judge_context: PositiveInt | None
    embedder_context: PositiveInt | None
    embedding_dimension: PositiveInt | None
    quota_tokens: PositiveInt | None

    @model_validator(mode="after")
    def distinct_judge(self) -> "Models":
        if self.generator.casefold() == self.judge.casefold():
            raise ValueError("Generator and judge must differ")
        return self


def live_client(cfg: Models) -> httpx.Client:
    if None in (
        cfg.generator_context,
        cfg.judge_context,
        cfg.embedder_context,
        cfg.embedding_dimension,
        cfg.quota_tokens,
    ):
        raise ProbeError("MISSING_QUOTA_OR_LIMITS")
    if cfg.max_output_tokens >= min(cfg.generator_context or 0, cfg.judge_context or 0):
        raise ProbeError("INVALID_CONTEXT_LIMIT")
    env = dotenv_values(".env", interpolate=False)
    key = env.get("MODEL_API_KEY")
    url = httpx.URL(env.get("MODEL_API_BASE_URL") or "")
    if (
        not key
        or not key.isascii()
        or any(c.isspace() for c in key)
        or url.scheme != "https"
        or not url.host
        or url.userinfo
        or url.query
        or url.fragment
    ):
        raise ProbeError("MISSING_OR_INVALID_ACCESS")
    return httpx.Client(
        base_url=url,
        headers={"Authorization": f"Bearer {key}"},
        timeout=cfg.timeout_seconds,
        trust_env=False,
    )


def fixture(request: httpx.Request) -> httpx.Response:
    """Protocol fixtures with artificial counts, never sent to a provider."""
    body = json.loads(request.content)
    if "input" in body:
        return httpx.Response(
            200,
            json={
                "data": [{"embedding": [0.5, -0.5]}],
                "usage": {"prompt_tokens": 4, "total_tokens": 4},
            },
        )
    answer = '{"code":"RED-17"}' if "response_format" in body else "RED-17"
    if "Grade" in body["messages"][0]["content"]:
        answer = "PASS"
    return httpx.Response(
        200,
        json={
            "choices": [{"message": {"content": answer}}],
            "usage": {"prompt_tokens": 12, "completion_tokens": 3, "total_tokens": 15},
        },
    )


def parse_usage(data: dict[str, Any], embedding: bool) -> Usage:
    raw = data.get("usage")
    if not isinstance(raw, dict):
        raise ProbeError("USAGE_UNKNOWN")
    if embedding:
        raw = {"completion_tokens": 0, **raw}
    try:
        usage = Usage.model_validate(raw)
    except ValidationError:
        raise ProbeError("USAGE_UNKNOWN") from None
    if usage.prompt_tokens + usage.completion_tokens != usage.total_tokens:
        raise ProbeError("USAGE_INCONSISTENT")
    return usage


def validate_result(data: dict[str, Any], phase: Phase, dimension: int) -> None:
    if phase == "search":
        vector = data["data"][0]["embedding"]
        if (
            not isinstance(vector, list)
            or len(vector) != dimension
            or not all(type(x) in (float, int) and math.isfinite(x) for x in vector)
        ):
            raise ProbeError("INVALID_EMBEDDING")
        return
    answer = data["choices"][0]["message"]["content"]
    if phase == "build":
        if json.loads(answer) != {"code": "RED-17"}:
            raise ProbeError("INVALID_STRUCTURE")
    elif answer.strip() != ("PASS" if phase == "judge" else "RED-17"):
        raise ProbeError("UNEXPECTED_ANSWER")


def probe(
    client: httpx.Client,
    budget: Budget,
    phase: Phase,
    payload: dict[str, Any],
    bound: int,
    dimension: int,
    trace: dict[str, Any],
) -> None:
    key = budget.reserve(bound)
    trace["attempted"] = True
    embedding = phase == "search"
    try:
        response = client.post("embeddings" if embedding else "chat/completions", json=payload)
        if not response.is_success:
            raise ProbeError(f"HTTP_{response.status_code}")
        data = response.json()
        if not isinstance(data, dict):
            raise ProbeError("INVALID_RESPONSE")
        usage = parse_usage(data, embedding)
        trace.update(input_tokens=usage.prompt_tokens, output_tokens=usage.completion_tokens)
        if usage.total_tokens > bound:
            raise ProbeError("CONTEXT_BOUND_EXCEEDED")
        budget.settle(key, usage.total_tokens)
        validate_result(data, phase, dimension)
        if embedding:
            trace["dimension"] = dimension
    except httpx.TimeoutException:
        raise ProbeError("TIMEOUT") from None
    except httpx.HTTPError:
        raise ProbeError("NETWORK_ERROR") from None
    except (ValueError, TypeError, KeyError, IndexError, AttributeError, OverflowError):
        raise ProbeError("INVALID_RESPONSE") from None


def requests_for(cfg: Models) -> list[tuple[Phase, dict[str, Any], int]]:
    def chat(model: str, prompt: str) -> dict[str, Any]:
        return {
            "model": model,
            "messages": [{"role": "user", "content": prompt}],
            "max_tokens": cfg.max_output_tokens,
            "temperature": 0,
        }

    build = chat(cfg.generator, "Extract the code from 'Stand code: RED-17' as JSON.")
    build["response_format"] = {
        "type": "json_schema",
        "json_schema": {
            "name": "fact",
            "strict": True,
            "schema": {
                "type": "object",
                "properties": {"code": {"type": "string"}},
                "required": ["code"],
                "additionalProperties": False,
            },
        },
    }
    return [
        ("build", build, cfg.generator_context or 0),
        ("search", {"model": cfg.embedder, "input": "Stand code"}, cfg.embedder_context or 0),
        (
            "answer",
            chat(cfg.generator, "Stand code: RED-17. Return only the code."),
            cfg.generator_context or 0,
        ),
        (
            "judge",
            chat(cfg.judge, "Grade RED-17 against reference RED-17. Return PASS or FAIL."),
            cfg.judge_context or 0,
        ),
    ]


def run_check(path: Path, settings: Settings, live: bool = False) -> tuple[str, bool]:
    cfg = Models.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")))
    mode = "live" if live else "fixture"
    commit = current_commit()
    mlflow.set_tracking_uri(settings.mlflow_tracking_uri)
    mlflow.set_experiment(settings.mlflow_experiment_name)
    with tempfile.TemporaryDirectory() as tmp, mlflow.start_run(run_name=f"api-{mode}") as run:
        run_id = str(run.info.run_id)
        mlflow.set_tags(
            {
                "stage": "api-check",
                "dataset": "synthetic-code",
                "model_family": cfg.generator if live else "fixture",
                "pr": "pending-issue-9",
                "commit": commit,
                "mode": mode,
            }
        )
        mlflow.log_params(
            {
                **cfg.model_dump(),
                "seed": settings.seed,
                "config": str(path),
                "httpx_version": version("httpx"),
                "mlflow_version": version("mlflow"),
            }
        )
        artifact = Path(tmp) / "models.yaml"
        artifact.write_text(yaml.safe_dump(cfg.model_dump()), encoding="utf-8")
        mlflow.log_artifact(str(artifact))
        if live:
            client = live_client(cfg)
            quota = cfg.quota_tokens or 0
            dimension = cfg.embedding_dimension or 0
            ledger = settings.data_dir / "api-check.sqlite"
        else:
            client = httpx.Client(
                base_url="https://fixture.invalid/v1/", transport=httpx.MockTransport(fixture)
            )
            quota = 1000
            dimension = 2
            ledger = Path(tmp) / "fixture.sqlite"
        error = None
        traces = Path(tmp) / "calls.jsonl"
        with client, traces.open("w", encoding="utf-8") as stream:
            budget = Budget(ledger, quota)
            mlflow.log_param("effective_limit", budget.limit)
            for phase, payload, context in requests_for(cfg):
                row: dict[str, Any] = {
                    "run_id": run_id,
                    "commit": commit,
                    "config": str(path),
                    "seed": settings.seed,
                    "phase": phase,
                    "mode": mode,
                    "model": payload["model"],
                    "attempted": False,
                    "input_tokens": None,
                    "output_tokens": None,
                    "error": None,
                }
                started = perf_counter()
                try:
                    probe(
                        client,
                        budget,
                        phase,
                        payload,
                        context if live else 128,
                        dimension,
                        row,
                    )
                except ProbeError as exc:
                    error = str(exc)
                    row["error"] = error
                row["elapsed_ms"] = (perf_counter() - started) * 1000
                stream.write(json.dumps(row) + "\n")
                stream.flush()
                metrics = {
                    k: row[k]
                    for k in ("input_tokens", "output_tokens", "elapsed_ms", "dimension")
                    if row.get(k) is not None
                }
                metrics["errors"] = int(error is not None)
                mlflow.log_metrics({f"{phase}.{k}": v for k, v in metrics.items()})
                if error:
                    break
        mlflow.log_artifact(str(traces))
        mlflow.set_tag("outcome", error or "ok")
        mlflow.log_metric("success", int(error is None))
        if error:
            mlflow.end_run(status="FAILED")
        return run_id, error is None


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, default=Path("configs/models.yaml"))
    parser.add_argument("--live", action="store_true")
    args = parser.parse_args()
    try:
        run_id, ok = run_check(args.config, load_settings(), args.live)
    except (ValidationError, yaml.YAMLError, httpx.InvalidURL):
        parser.exit(2, "Invalid model configuration\n")
    except ProbeError as exc:
        parser.exit(2, f"{exc}\n")
    print(f"run_id={run_id} mode={'live' if args.live else 'fixture'} success={ok}")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
