"""Project-scoped Neo4j persistence for already extracted facts."""

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from uuid import uuid4

from neo4j import Driver, ManagedTransaction, Session
from neo4j.exceptions import ServiceUnavailable, SessionExpired
from pydantic import TypeAdapter

from .contract import Entity, Episode, Fact, Identifier, Receipt, Record, Text


class Assertion(Record):
    subject: Entity
    predicate: Text
    value: Text
    target: Entity | None = None


class EpisodeConflictError(ValueError):
    """The project already contains this ID with different input."""


class StorageUnavailableError(RuntimeError):
    """Transient database connectivity failure."""


_KEYS = {
    "Agent": "agent_id",
    "Source": "source",
    "Episode": "episode_id",
    "Fact": "fact_id",
    "Entity": "entity_id",
}


@contextmanager
def _session(driver: Driver) -> Iterator[Session]:
    try:
        with driver.session(database="neo4j") as session:
            yield session
    except (ServiceUnavailable, SessionExpired) as exc:
        raise StorageUnavailableError("UNAVAILABLE") from exc


def initialize(driver: Driver) -> None:
    """Install database-wide schema once, before serving requests."""
    with _session(driver) as session:
        for label, key in _KEYS.items():
            session.run(
                f"CREATE CONSTRAINT memory_{label} IF NOT EXISTS "
                f"FOR (n:{label}) REQUIRE (n.group_id, n.{key}) IS UNIQUE"
            ).consume()
        session.run(
            "CREATE INDEX memory_events IF NOT EXISTS FOR (e:Episode) ON (e.group_id, e.event_time)"
        ).consume()


class MemoryStore:
    def __init__(self, driver: Driver, group_id: str):
        self._driver = driver
        self._group = TypeAdapter(Identifier).validate_python(group_id, strict=True)

    def write(self, episode: Episode, facts: list[Assertion]) -> Receipt:
        if episode.group_id != self._group:
            raise PermissionError("ACCESS_DENIED")
        with _session(self._driver) as session:
            return session.execute_write(self._write, episode, facts)

    def _write(self, tx: ManagedTransaction, episode: Episode, facts: list[Assertion]) -> Receipt:
        event = (
            datetime.fromisoformat(episode.event_time).astimezone(UTC)
            if episode.event_time
            else None
        )
        values = {**episode.model_dump(), "event_time": event}
        row = tx.run(
            """
            MERGE (e:Episode {group_id:$group_id, episode_id:$episode_id})
            ON CREATE SET e += $values, e.recorded_at = $now, e.pending = true
            WITH e, coalesce(e.pending, false) AS created
            REMOVE e.pending
            RETURN created, properties(e) AS stored
            """,
            **values,
            values=values,
            now=datetime.now(UTC),
        ).single(strict=True)
        assert row is not None
        stored = row["stored"]
        if not row["created"]:
            if any(stored.get(k) != v for k, v in values.items()):
                raise EpisodeConflictError("EPISODE_ID_CONFLICT")
            ids = stored["fact_ids"]
        else:
            ids = [uuid4().hex for _ in facts]
            tx.run(
                """
                MATCH (e:Episode {group_id:$group_id, episode_id:$episode_id})
                SET e.fact_ids = $ids
                MERGE (a:Agent {group_id:$group_id, agent_id:$agent_id})
                MERGE (s:Source {group_id:$group_id, source:$source})
                CREATE (a)-[:WROTE]->(e)-[:FROM]->(s)
                WITH e
                UNWIND $items AS item
                MERGE (x:Entity {group_id:$group_id, entity_id:item.subject.entity_id})
                ON CREATE SET x.name = item.subject.name
                CREATE (e)-[:SUPPORTS]->(f:Fact {group_id:$group_id, fact_id:item.id,
                    predicate:item.predicate, value:item.value, position:item.position})
                    -[:SUBJECT]->(x)
                FOREACH (obj IN CASE WHEN item.target IS NULL THEN [] ELSE [item.target] END |
                    MERGE (y:Entity {group_id:$group_id, entity_id:obj.entity_id})
                    ON CREATE SET y.name = obj.name
                    CREATE (f)-[:OBJECT]->(y))
                """,
                **values,
                ids=ids,
                items=[
                    dict(fact.model_dump(), id=ids[i], position=i) for i, fact in enumerate(facts)
                ],
            ).consume()
        return Receipt(
            group_id=self._group,
            episode_id=episode.episode_id,
            recorded_at=stored["recorded_at"].to_native().isoformat().replace("+00:00", "Z"),
            status="created" if row["created"] else "replayed",
            fact_ids=ids,
        )

    def read(self, fact_id: str) -> Fact | None:
        with _session(self._driver) as session:
            row = session.run(
                """
                MATCH (a:Agent {group_id:$g})-[:WROTE]->(e:Episode {group_id:$g})
                    -[:FROM]->(s:Source {group_id:$g})
                MATCH (e)-[:SUPPORTS]->(f:Fact {group_id:$g, fact_id:$id})
                    -[:SUBJECT]->(x:Entity {group_id:$g})
                OPTIONAL MATCH (f)-[:OBJECT]->(y:Entity {group_id:$g})
                RETURN f.fact_id AS fact_id, x.entity_id AS subject_id, y.entity_id AS object_id,
                    f.predicate AS predicate, f.value AS value,
                    e{.group_id,.episode_id,.text,.speaker, agent_id:a.agent_id, source:s.source,
                    event_time:toString(e.event_time),
                    recorded_at:toString(e.recorded_at)} AS evidence
                """,
                g=self._group,
                id=fact_id,
            ).single()
            return Fact.model_validate(dict(row)) if row else None

    def clear(self) -> None:
        with _session(self._driver) as session:
            session.run(
                """
                MATCH (n:Agent|Episode|Source|Fact|Entity {group_id:$g})
                OPTIONAL MATCH (n)-[r:WROTE|FROM|SUPPORTS|SUBJECT|OBJECT]->(m {group_id:$g})
                WITH collect(DISTINCT r) AS edges, collect(DISTINCT n) AS nodes
                FOREACH (edge IN edges | DELETE edge)
                FOREACH (node IN nodes | DELETE node)
                """,
                g=self._group,
            ).consume()
