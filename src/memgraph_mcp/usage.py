"""Conservative quota reservation and phase accounting for sequential API calls."""

import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, NonNegativeInt

Phase = Literal["build", "search", "answer", "judge"]
TOKEN_CAP = 1_000_000


class ProbeError(Exception):
    """Only fixed diagnostic codes may be passed to the experiment logger."""


class Usage(BaseModel):
    model_config = ConfigDict(strict=True)
    prompt_tokens: NonNegativeInt
    completion_tokens: NonNegativeInt
    total_tokens: NonNegativeInt


class Budget:
    """One local ledger per allocation. An interrupted call blocks further spending."""

    def __init__(self, path: Path, quota: int):
        self.path = path
        self.limit = min(quota, TOKEN_CAP)
        path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(path)) as db, db:
            db.execute("CREATE TABLE IF NOT EXISTS calls (id INTEGER PRIMARY KEY, tokens INTEGER)")

    def reserve(self, bound: int) -> int:
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            spent, pending = db.execute(
                "SELECT coalesce(sum(tokens),0), count(*)-count(tokens) FROM calls"
            ).fetchone()
            if pending:
                raise ProbeError("USAGE_UNKNOWN")
            if bound <= 0 or spent + bound > self.limit:
                raise ProbeError("BUDGET_EXCEEDED")
            key = db.execute("INSERT INTO calls(tokens) VALUES(NULL)").lastrowid
            assert key is not None
            return key

    def settle(self, key: int, tokens: int) -> None:
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("UPDATE calls SET tokens=? WHERE id=? AND tokens IS NULL", (tokens, key))
