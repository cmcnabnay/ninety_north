"""Where each person's gift and reasoning are read from.

Schema (one row per person):
    reveals(person TEXT PRIMARY KEY, gift TEXT NOT NULL, reasoning TEXT NOT NULL)

Every name in names.json gets a row. Rows are seeded with the placeholder text "Gift" and
"Reasoning"; seeding never overwrites a row that already exists, so real gifts written later
are kept. To seed by hand (needed once for DynamoDB):  uv run python db.py seed

Backends, chosen by REVEAL_DB:
    sqlite   (default) local file at REVEAL_SQLITE_PATH, default ./reveals.db
    dynamodb table REVEAL_DYNAMO_TABLE (partition key "person"), for AWS; needs boto3
"""
from __future__ import annotations

import json
import os
import sqlite3
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
SQLITE_PATH = Path(os.environ.get("REVEAL_SQLITE_PATH") or HERE / "reveals.db")
SEED_GIFT, SEED_REASONING = "Gift", "Reasoning"


def _backend() -> str:
    return (os.environ.get("REVEAL_DB") or "sqlite").lower()


def names() -> list[str]:
    return json.loads((HERE / "names.json").read_text())


# --- SQLite -------------------------------------------------------------------------------

def _sqlite() -> sqlite3.Connection:
    con = sqlite3.connect(SQLITE_PATH)
    con.execute("CREATE TABLE IF NOT EXISTS reveals ("
                "person TEXT PRIMARY KEY, gift TEXT NOT NULL, reasoning TEXT NOT NULL)")
    return con


def _sqlite_seed(people: list[str]) -> int:
    with _sqlite() as con:
        cur = con.executemany("INSERT OR IGNORE INTO reveals (person, gift, reasoning) VALUES (?, ?, ?)",
                              [(p, SEED_GIFT, SEED_REASONING) for p in people])
        return cur.rowcount


def _sqlite_get(person: str) -> dict | None:
    with _sqlite() as con:
        row = con.execute("SELECT gift, reasoning FROM reveals WHERE person = ?", (person,)).fetchone()
    return {"gift": row[0], "reasoning": row[1]} if row else None


# --- DynamoDB -----------------------------------------------------------------------------

def _table():
    import boto3  # optional dependency: `uv sync --extra aws`

    return boto3.resource("dynamodb").Table(os.environ["REVEAL_DYNAMO_TABLE"])


def _dynamo_seed(people: list[str]) -> int:
    from botocore.exceptions import ClientError

    added, table = 0, _table()
    for p in people:
        try:
            table.put_item(Item={"person": p, "gift": SEED_GIFT, "reasoning": SEED_REASONING},
                           ConditionExpression="attribute_not_exists(person)")
            added += 1
        except ClientError as e:
            if e.response["Error"]["Code"] != "ConditionalCheckFailedException":
                raise
    return added


def _dynamo_get(person: str) -> dict | None:
    item = _table().get_item(Key={"person": person}).get("Item")
    return {"gift": item["gift"], "reasoning": item["reasoning"]} if item else None


# --- Public -------------------------------------------------------------------------------

def seed(people: list[str] | None = None) -> int:
    """Add a placeholder row for each person who has none. Returns how many rows were added."""
    people = names() if people is None else people
    return _dynamo_seed(people) if _backend() == "dynamodb" else _sqlite_seed(people)


def init() -> None:
    """On startup: make sure the SQLite table exists and every name has a row."""
    if _backend() == "sqlite":
        seed()


def get_reveal(person: str) -> dict | None:
    """The person's gift and reasoning, or None if they have no row.

    Only call this after the person has passed the challenge.
    """
    return _dynamo_get(person) if _backend() == "dynamodb" else _sqlite_get(person)


if __name__ == "__main__":
    if sys.argv[1:] == ["seed"]:
        print(f"Added {seed()} row(s) to the {_backend()} reveals table.")
    else:
        sys.exit("usage: python db.py seed")
