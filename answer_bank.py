"""Prescored answer lists: one file per prompt in answers/, built by build_answers.py.

File format (answers/<slug>.json):
    {"prompt": "Name a cheese",
     "answers": [{"name": "Cheddar", "niche": 4, "aliases": ["Cheddar cheese"]}, ...]}

lookup() matches a typed answer against a prompt's list without calling Claude: an exact match on
the name or an alias (ignoring case, accents, punctuation, spacing and a leading "the"), or else
a close misspelling. Anything else goes to the judge, which sees the whole list.
"""
from __future__ import annotations

import difflib
import json
import re
import unicodedata
from pathlib import Path

HERE = Path(__file__).resolve().parent
ANSWERS_DIR = HERE / "answers"

# A misspelling is accepted locally only when it is long enough, close enough, and clearly
# closer to one entry than to any other. Everything less certain is left to the judge.
FUZZY_MIN_LEN = 5
FUZZY_RATIO = 0.88
FUZZY_MARGIN = 0.06


def slug(prompt: str) -> str:
    text = unicodedata.normalize("NFKD", prompt).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")


def key(text: str) -> str:
    """Compact comparison key: 'The Spider-Man ' and 'spiderman' both become 'spiderman'."""
    text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode().casefold()
    text = text.replace("&", " and ")
    text = re.sub(r"[^a-z0-9 ]+", " ", text).split()
    if len(text) > 1 and text[0] in ("the", "a", "an"):
        text = text[1:]
    return "".join(text)


def path_for(prompt: str) -> Path:
    return ANSWERS_DIR / f"{slug(prompt)}.json"


class Bank:
    def __init__(self, entries: list[dict]):
        self.entries = entries
        self.by_name = {e["name"]: e for e in entries}
        self.keys: dict[str, dict] = {}
        owners: dict[str, set[str]] = {}
        for e in entries:
            for alias in e.get("aliases", []):
                owners.setdefault(key(alias), set()).add(e["name"])
        for e in entries:  # an alias shared by two entries ("Adams") is ambiguous: the judge decides
            for alias in e.get("aliases", []):
                if len(owners[key(alias)]) == 1:
                    self.keys[key(alias)] = e
        for e in entries:
            self.keys[key(e["name"])] = e

    def lookup(self, answer: str) -> tuple[dict, str] | None:
        """Return (entry, how) with how in {"exact", "spelling"}, or None."""
        k = key(answer)
        if not k:
            return None
        if k in self.keys:
            return self.keys[k], "exact"
        if len(k) < FUZZY_MIN_LEN:
            return None
        scored = sorted(((difflib.SequenceMatcher(None, k, cand).ratio(), cand) for cand in self.keys
                         if abs(len(cand) - len(k)) <= max(2, len(k) // 4)), reverse=True)
        if not scored or scored[0][0] < FUZZY_RATIO:
            return None
        best_ratio, best = scored[0]
        rivals = [r for r, c in scored[1:] if self.keys[c] is not self.keys[best]]
        if rivals and best_ratio - rivals[0] < FUZZY_MARGIN:
            return None
        return self.keys[best], "spelling"


_CACHE: dict[str, Bank | None] = {}


def get(prompt: str) -> Bank | None:
    """The prompt's bank, or None when its list hasn't been built (the judge then scores ad hoc)."""
    if prompt not in _CACHE:
        p = path_for(prompt)
        _CACHE[prompt] = Bank(json.loads(p.read_text())["answers"]) if p.exists() else None
    return _CACHE[prompt]


def comment_for(entry: dict, typed: str) -> str:
    n = entry["niche"]
    if n < 10:
        line = "The first answer everyone reaches for."
    elif n < 20:
        line = "One of the usual suspects."
    elif n < 30:
        line = "Solid, but plenty of people would say it."
    elif n < 40:
        line = "Well known, though not top of mind."
    elif n < 50:
        line = "Familiar, yet rarely named. Nice."
    elif n < 60:
        line = "That takes some real knowledge."
    elif n < 70:
        line = "Enthusiast territory."
    elif n < 80:
        line = "Obscure! Most people have never heard of it."
    elif n < 90:
        line = "A genuine deep cut."
    else:
        line = "Absurdly obscure, and still correct."
    if key(typed) != key(entry["name"]):
        line = f"Counted as {entry['name']}. {line}"
    return line
