"""Export individual MCP argument/result schemas. No handlers are registered here."""

import argparse
import json
from datetime import datetime
from typing import Annotated, Literal

from pydantic import AfterValidator, BaseModel, ConfigDict, Field


def check_time(value: str) -> str:
    if value.endswith("-00:00"):
        raise ValueError("Expected a known UTC offset")
    datetime.fromisoformat(value)
    return value


Identifier = Annotated[str, Field(pattern=r"^[a-zA-Z0-9._:-]{1,128}$")]
Text = Annotated[str, Field(pattern=r"\S")]
TIME_PREFIX = r"^[0-9]{4}-[0-9]{2}-[0-9]{2}T([01][0-9]|2[0-3]):[0-5][0-9]:[0-5][0-9](\.[0-9]{1,6})?"
Timestamp = Annotated[
    str,
    Field(
        pattern=TIME_PREFIX + r"(Z|[+-]([01][0-9]|2[0-3]):[0-5][0-9])$",
        json_schema_extra={"format": "date-time"},
    ),
    AfterValidator(check_time),
]
UtcTime = Annotated[
    str,
    Field(pattern=TIME_PREFIX + "Z$", json_schema_extra={"format": "date-time"}),
    AfterValidator(check_time),
]


class Record(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Scoped(Record):
    group_id: Identifier


class Episode(Scoped):
    episode_id: Identifier
    agent_id: Identifier
    source: Identifier
    speaker: Text | None
    event_time: Timestamp | None
    text: Text


class Evidence(Episode):
    event_time: UtcTime | None
    recorded_at: UtcTime


class Fact(Record):
    fact_id: Identifier
    subject_id: Identifier
    predicate: Text
    value: Text
    object_id: Identifier | None
    evidence: Evidence


class Receipt(Scoped):
    episode_id: Identifier
    recorded_at: UtcTime
    status: Literal["created", "replayed"]
    fact_ids: list[Identifier]


class Search(Scoped):
    query: Text


class Matches(Record):
    facts: list[Fact]


class Subgraph(Scoped):
    entity_id: Identifier
    hops: int = Field(ge=1, le=3)


class Entity(Record):
    entity_id: Identifier
    name: Text


class Graph(Matches):
    entities: list[Entity]


class StateAt(Scoped):
    entity_id: Identifier
    at: Timestamp
    known_at: Timestamp


class FactLookup(Scoped):
    fact_id: Identifier


class Conflict(Fact):
    overlap_from: UtcTime
    overlap_to: UtcTime | None


class Conflicts(Record):
    conflicting_facts: list[Conflict]


class Explanation(Record):
    fact: Fact | None


class ToolError(Record):
    code: Literal[
        "INVALID_ARGUMENT",
        "UNSUPPORTED_PARAMETER",
        "ACCESS_DENIED",
        "EPISODE_ID_CONFLICT",
        "EXTRACTION_FAILED",
        "STORAGE_ERROR",
        "UNAVAILABLE",
    ]
    message: Text


V0_TOOLS = frozenset({"write", "search"})
TOOLS: dict[str, tuple[type[Record], type[Record]]] = {
    "write": (Episode, Receipt),
    "search": (Search, Matches),
    "subgraph": (Subgraph, Graph),
    "state_at": (StateAt, Matches),
    "conflicts": (FactLookup, Conflicts),
    "explain": (FactLookup, Explanation),
}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("tool", choices=TOOLS)
    args = parser.parse_args()
    request, response = TOOLS[args.tool]
    print(
        json.dumps(
            {
                "name": args.tool,
                "stage": "v0" if args.tool in V0_TOOLS else "future",
                "inputSchema": request.model_json_schema(),
                "outputSchema": response.model_json_schema(),
                "errorSchema": ToolError.model_json_schema(),
            },
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
