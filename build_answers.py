"""Build the prescored answer list for every prompt in prompts.json, using headless Claude Code.

    uv run python build_answers.py              # build lists that are missing
    uv run python build_answers.py --force      # rebuild all of them
    uv run python build_answers.py --only "Name a cheese" "Name a bird"
    uv run python build_answers.py --check      # report what's built, change nothing

Each list is written to answers/<slug>.json as soon as it is ready, so an interrupted run can
simply be run again. Model: REVEAL_BUILD_MODEL (default sonnet). Parallel jobs: --jobs (default 6).
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from concurrent.futures import ThreadPoolExecutor, as_completed

import answer_bank
from judge import BANDS, JudgeError, extract_json, run_claude

MODEL = os.environ.get("REVEAL_BUILD_MODEL") or "sonnet"
TARGET = 100
ASK = 112      # ask for a few extra: some come back as duplicates and are dropped
TIMEOUT_S = 600
TRIES = 3

INSTRUCTIONS = """You are building the answer key for a party game called Niche Hunt. Players are
given a category and name ONE thing in it; the more obscure (yet genuinely correct) the answer,
the more points it earns.

Category: {prompt}

List exactly {n} distinct, genuinely valid answers to this category. If fewer than {n} valid
answers exist, list every one of them and set "complete_set" to true. Never pad the list with
invalid, made-up, duplicate or borderline entries.

Choose them like this: start with the answers people name most often, then keep going into
progressively more obscure ones, so the list covers the whole range from the obvious to deep
cuts that only experts would know.

For each answer give:
- name: its most standard name.
- niche: 1-100, how niche it is as an answer to this category, using these bands:
{bands}
  Score each one on its own merits, comparing it to the rest of the list. The most obvious
  answer should be in the single digits. Exactly one entry, the single most obvious, scores 1,
  and exactly one, the most obscure of all, scores 100. Every entry must be real: if you are not
  certain it exists, leave it out.
- aliases: other names players might type for the SAME thing (alternate or full names,
  nicknames, translations, abbreviations, common variant spellings). Up to 6; an empty list
  is fine. An alias must never be the name of a different entry.

Use no tools. Reply with ONLY a JSON object, no prose, no code fence:
{{"complete_set": false, "answers": [{{"name": "", "niche": 1, "aliases": []}}]}}"""


def _clean(raw: dict) -> tuple[list[dict], bool]:
    """Validate the reply: unique names, integer scores 1-100, aliases that don't collide."""
    seen: set[str] = set()
    out: list[dict] = []
    for item in raw.get("answers") or []:
        if not isinstance(item, dict):
            continue
        name = " ".join(str(item.get("name", "")).split())
        k = answer_bank.key(name)
        if not k or k in seen:
            continue
        try:
            niche = max(1, min(100, int(item.get("niche"))))
        except (TypeError, ValueError):
            continue
        seen.add(k)
        aliases = item.get("aliases") if isinstance(item.get("aliases"), list) else []
        out.append({"name": name, "niche": niche,
                    "aliases": [" ".join(str(a).split()) for a in aliases if str(a).strip()][:6]})
    names = {answer_bank.key(e["name"]) for e in out}
    for e in out:  # drop aliases that repeat the name or point at another entry
        own = answer_bank.key(e["name"])
        uniq: dict[str, str] = {}
        for a in e["aliases"]:
            ak = answer_bank.key(a)
            if ak and ak != own and ak not in names:
                uniq.setdefault(ak, a)
        e["aliases"] = list(uniq.values())
    out.sort(key=lambda e: e["niche"])
    while len(out) > TARGET:  # trim extras from the most crowded band, keeping the full range
        bands: dict[int, list[int]] = {}
        for i, e in enumerate(out):
            bands.setdefault(min(e["niche"], 99) // 10, []).append(i)
        crowded = max(bands.values(), key=len)
        del out[crowded[len(crowded) // 2]]
    if len(out) > 1:  # exactly one 1 (the most obvious answer) and one 100 (the most niche)
        for e in out[1:-1]:
            e["niche"] = max(2, min(99, e["niche"]))
        out[0]["niche"], out[-1]["niche"] = 1, 100
    return out, bool(raw.get("complete_set"))


def build(prompt: str) -> str:
    last = ""
    for attempt in range(1, TRIES + 1):
        try:
            reply = run_claude(INSTRUCTIONS.format(prompt=prompt, n=ASK, bands=BANDS), MODEL, TIMEOUT_S)
            entries, complete = _clean(extract_json(reply))
        except JudgeError as e:
            last = str(e)
            continue
        if len(entries) >= TARGET or (complete and len(entries) >= 10):
            answer_bank.ANSWERS_DIR.mkdir(exist_ok=True)
            answer_bank.path_for(prompt).write_text(json.dumps(
                {"prompt": prompt, "model": MODEL, "complete_set": complete and len(entries) < TARGET,
                 "answers": entries}, indent=1, ensure_ascii=False) + "\n")
            note = " (every valid answer)" if len(entries) < TARGET else ""
            return f"ok   {prompt}: {len(entries)} answers{note}"
        last = f"only {len(entries)} answers"
    return f"FAIL {prompt}: {last}"


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--force", action="store_true", help="rebuild lists that already exist")
    ap.add_argument("--only", nargs="+", metavar="PROMPT", help="build just these prompts")
    ap.add_argument("--jobs", type=int, default=6)
    ap.add_argument("--check", action="store_true", help="report which lists exist and stop")
    args = ap.parse_args()

    prompts: list[str] = json.loads((answer_bank.HERE / "prompts.json").read_text())
    if args.check:
        missing = 0
        for p in prompts:
            path = answer_bank.path_for(p)
            if path.exists():
                n = len(json.loads(path.read_text())["answers"])
                print(f"{n:4d}  {p}")
            else:
                missing += 1
                print(f"   -  {p}")
        print(f"\n{len(prompts) - missing}/{len(prompts)} prompts have a list.")
        return 0

    if args.only:
        unknown = [p for p in args.only if p not in prompts]
        if unknown:
            print(f"Not in prompts.json: {unknown}", file=sys.stderr)
            return 2
        todo = args.only
    else:
        todo = [p for p in prompts if args.force or not answer_bank.path_for(p).exists()]
    print(f"Building {len(todo)} list(s) with {MODEL}, {args.jobs} at a time.", flush=True)
    failed = 0
    with ThreadPoolExecutor(max_workers=max(1, args.jobs)) as pool:
        for fut in as_completed([pool.submit(build, p) for p in todo]):
            line = fut.result()
            failed += line.startswith("FAIL")
            print(line, flush=True)
    print(f"Done: {len(todo) - failed} built, {failed} failed.")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
