import os
import secrets
import subprocess
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import pytest
from neo4j import GraphDatabase

from memgraph_mcp.contract import Entity, Episode
from memgraph_mcp.storage import (
    Assertion,
    EpisodeConflictError,
    MemoryStore,
    StorageUnavailableError,
    initialize,
)


def test_scope_and_unavailable() -> None:
    with GraphDatabase.driver(
        "bolt://127.0.0.1:0", connection_timeout=1, max_transaction_retry_time=0
    ) as driver:
        store = MemoryStore(driver, "red")
        with pytest.raises(PermissionError):
            store.write(episode("blue"), [])
        with pytest.raises(StorageUnavailableError, match="UNAVAILABLE"):
            store.read("F1")


def episode(group: str) -> Episode:
    return Episode(
        group_id=group,
        episode_id="E1",
        agent_id="A",
        source="manual:D1",
        speaker="Mira",
        event_time="2026-10-12T12:00:00+03:00",
        text=group,
    )


@pytest.mark.skipif(os.getenv("RUN_NEO4J") != "1", reason="Requires Docker Compose")
def test_storage_restart() -> None:
    project = "storage-" + uuid4().hex
    password = secrets.token_hex(16)
    env = dict(os.environ, MEMGRAPH_PASSWORD=password, MEMGRAPH_PORT="0")

    def compose(*args: str) -> str:
        return subprocess.check_output(
            ["docker", "compose", "--env-file", "/dev/null", "-p", project, *args],
            env=env,
            text=True,
        )

    def start() -> str:
        compose("up", "-d", "--wait", "--wait-timeout", "150")
        return "bolt://" + compose("port", "neo4j", "7687").strip()

    subject = Entity(entity_id="X", name="Stand")
    target = Entity(entity_id="Y", name="Lab")
    facts = [
        Assertion(subject=subject, predicate="code", value="RED-17"),
        Assertion(subject=subject, predicate="location", value="Lab", target=target),
    ]
    try:
        uri = start()
        with GraphDatabase.driver(uri, auth=("neo4j", password)) as driver:
            initialize(driver)
            initialize(driver)
            red = MemoryStore(driver, "red")
            blue = MemoryStore(driver, "blue")
            with ThreadPoolExecutor(2) as pool:
                receipts = list(pool.map(lambda _: red.write(episode("red"), facts), range(2)))
            first, second = receipts
            assert {first.status, second.status} == {"created", "replayed"}
            assert first.fact_ids == second.fact_ids
            assert first.recorded_at == second.recorded_at
            with pytest.raises(EpisodeConflictError):
                red.write(episode("red").model_copy(update={"text": "changed"}), facts)
            other = blue.write(episode("blue"), [facts[0].model_copy(update={"value": "BLUE-29"})])
            assert blue.read(first.fact_ids[0]) is None
            assert red.read(other.fact_ids[0]) is None
            empty = episode("red").model_copy(update={"episode_id": "E2", "event_time": None})
            assert red.write(empty, []).fact_ids == []
            assert red.write(empty, []).status == "replayed"
        compose("down")
        with (
            GraphDatabase.driver(
                uri, auth=("neo4j", password), connection_timeout=2, max_transaction_retry_time=0
            ) as stopped,
            pytest.raises(StorageUnavailableError, match="UNAVAILABLE"),
        ):
            MemoryStore(stopped, "red").read(first.fact_ids[0])
        with GraphDatabase.driver(start(), auth=("neo4j", password)) as driver:
            red = MemoryStore(driver, "red")
            blue = MemoryStore(driver, "blue")
            literal, relation = map(red.read, first.fact_ids)
            assert literal and literal.value == "RED-17" and literal.object_id is None
            assert relation and relation.subject_id == "X" and relation.object_id == "Y"
            assert literal.evidence.model_dump() == {
                **episode("red").model_dump(),
                "event_time": "2026-10-12T09:00:00Z",
                "recorded_at": first.recorded_at,
            }
            red.clear()
            assert red.read(first.fact_ids[0]) is None
            preserved = blue.read(other.fact_ids[0])
            assert preserved and preserved.value == "BLUE-29"
            assert red.write(episode("red"), facts).status == "created"
    finally:
        compose("down", "--volumes")
