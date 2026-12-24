# Reveal page

Pick your name, climb from the South Pole to the North Pole in **Ninety North**, then see your gift and the reasoning behind it.

## The challenge: Ninety North
The background is an interactive world map. Drag it to pan, hover a country to see its name, and scroll to look around; the view stops at both poles. The player's box starts at the **South Pole**, and the goal is to climb **180° of latitude** to the North Pole in **at most 5 answers**. Each prompt card counts down from **30 seconds** (`PROMPT_SECONDS`). If it reaches 0, the prompt expires and that round scores **0°**.

Each round shows a category and the player names one thing in it. The answer gets a niche rating from 0 to 100, and invalid answers score 0. Most answers are scored instantly from the category's prescored list (see **Answer lists** below). Anything else goes to headless Claude Code (`claude -p`, model `haiku`), with an OpenRouter fallback model (`deepseek/deepseek-v4.1-flash-1214` by default) if Claude fails and `OPENROUTER_API_KEY` is set. The server converts that rating to degrees on a concave curve: `degrees = 72 × (niche / 100) ^ 0.5`, so common answers still climb a meaningful amount. One answer can earn at most 72°, which means it takes at least 3 answers to reach the pole.

When an answer is submitted, it lifts out of the box and is left on the map as a chip. Then the box climbs north, and the camera follows.

- **Reach 90°N**: the run ends right away, and the gift is revealed along with the answer count and the time.
- **Run out of answers**: the player sees where they stopped, as a tier based on degrees climbed: Pack Ice <60°, Doldrums <108°, Westerlies <150°, Tundra <180°. They can then retry with new categories.

The settings are `ROUNDS`, `GOAL_DEG`, `MAX_ANSWER_DEG` and `NICHE_EXPONENT` in `app.py`. Scores and time are kept on the server. Edit the categories in `prompts.json`. The map data loads from the jsDelivr CDN (d3 and world-atlas).

## Files
| file | what it does |
|---|---|
| `app.py` | FastAPI routes and in-memory challenge runs |
| `judge.py` | runs `claude -p` (with OpenRouter fallback) and parses the verdict |
| `db.py` | gift store (placeholder, see below) |
| `names.json` | names shown in the dropdown; must match the `person` names giftbot used |
| `prompts.json` | category pool (100 prompts) |
| `answers/` | one prescored answer list per prompt, built by `build_answers.py` |
| `answer_bank.py` | loads the lists and matches typed answers to them |
| `build_answers.py` | builds the lists with Claude |
| `static/index.html` | the whole UI |
| `static/admin.html` | live `/admin` dashboard of connected players |

## Answer lists
Every prompt has a list in `answers/<slug>.json` of up to 100 valid answers. Claude rated each one from 1 to 100 for how niche it is, using the same scale as the judge. Each list has exactly one 1 (the most obvious answer) and one 100 (the most niche). The judge can still score an unlisted answer anywhere from 0 to 100. Each answer also has aliases (other names for the same thing). An answer is scored like this:

1. **On the list.** If it matches a name or alias (case, accents, punctuation and a leading "the" don't matter) or is a close misspelling, it gets the list's score right away, with no Claude call. An alias that two entries share (for example "Adams" for the presidents) doesn't count for either one.
2. **Another name for a list entry.** Otherwise `claude -p` sees the whole list. If the answer is the same thing under another name, or a misspelling too loose to match in step 1, Claude names the entry and the list's score is used. The comment says "Counted as …".
3. **Not on the list.** Claude scores the answer ad hoc, keeping it consistent with the scores on the list.

The answer response includes `matched` (the list entry, or null) and `source` (`list`, `list+ai`, `ai`, or `timeout` when the prompt expired). A prompt with no list file still works, and every answer to it is judged ad hoc.

Some categories have fewer than 100 valid answers, for example U.S. presidents. Their lists hold every valid answer and have `"complete_set": true`.

```bash
uv run python build_answers.py           # build the missing lists (sonnet, 6 at a time)
uv run python build_answers.py --check   # how many answers each prompt has
uv run python build_answers.py --only "Name a cheese" --force   # rebuild one list
```
To add a prompt, add it to `prompts.json` and run `build_answers.py`. You can hand-edit a list file to change a score or add an alias. Restart the server afterwards, because the lists are cached.

## API
- `GET /admin` — live dashboard of every connected page: player name, prompt, typed answer, map position, attempt, and clock. Once a player reveals their gift, the gift and its reasoning replace the prompt and typed answer.
- `POST /api/presence` / `POST /api/presence/leave` — pages report their live state once a second; `GET /api/admin/live` feeds the dashboard. Presence is in memory. A card stays until its tab closes; a page that goes quiet for 30s (a locked phone, a sleeping laptop) is marked asleep, and one that never says goodbye is dropped after 12 hours.
- `GET /api/names`, `GET /api/config`
- `POST /api/challenge/start {name}` → `{run_id}`. Prompts are not sent up front.
- `POST /api/challenge/{run_id}/round/{n}/open` → `{prompt, seconds, remaining}`. This shows round *n* and starts its countdown. Opening it again, for example after a refresh, returns the time left and does not reset the clock.
- **Expiry rules:** the server times each answer when it arrives, before the judge runs. Anything later than `PROMPT_SECONDS` + 1.5 s of grace scores 0° with `expired: true`, and the judge is never called. When the page's countdown hits zero it sends `timed_out: true`, and that is accepted only once the time has really run out.
- `POST /api/challenge/{run_id}/answer {round, answer, timed_out?}` → `{valid, niche, degrees, comment, matched, source, expired, secs, climbed, done, elapsed}`
- `GET /api/challenge/{run_id}/result` (only once `done`) → `{passed, climbed, goal_deg, answers_used, elapsed, reveal?}`. `reveal` is included only when `passed` is true.

## Database
`db.py` defines one table with a row for every name in `names.json`:

```sql
reveals(person TEXT PRIMARY KEY, gift TEXT NOT NULL, reasoning TEXT NOT NULL)
```

- **Seeding:** each row starts with the placeholder text `"Gift"` / `"Reasoning"`. Seeding uses insert-if-missing, so it never overwrites a row that already exists.
- **SQLite** (`REVEAL_DB=sqlite`, the default, `./reveals.db`): seeded automatically when the server starts. Adding a name to `names.json` and restarting gives that name a row.
- **DynamoDB** (`REVEAL_DB=dynamodb` plus `REVEAL_DYNAMO_TABLE=<name>`, partition key `person`): run `uv run python db.py seed` once. This needs `uv sync --extra aws`.
- **Missing rows:** if a player passes but has no row, the result endpoint returns a 404 "no gift on file" error instead of showing a reveal.

To put real gifts in later, update `gift` and `reasoning` for each `person`, for example from giftbot's `history.db`: `data.gift.product_name` → `gift` and `data.reason` → `reasoning`.

## Run locally
```bash
cd reveal_page
uv sync

# open http://127.0.0.1:8800
```
This needs `claude` on PATH and logged in. To enable the OpenRouter fallback judge, set `OPENROUTER_API_KEY`; optionally override the fallback model with `REVEAL_JUDGE_FALLBACK_MODEL` (default `deepseek/deepseek-v4.1-flash-1214`).

## Deploy on AWS (EC2)
1. Launch a small instance (for example t4g.small, Ubuntu). Install `uv`, Node, and Claude Code (`npm i -g @anthropic-ai/claude-code`).
2. Run `claude setup-token` and keep the token as `CLAUDE_CODE_OAUTH_TOKEN`.
3. Create a systemd unit that runs `uv run uvicorn app:app --host 127.0.0.1 --port 8800` with that environment variable set.
4. Put Caddy in front for HTTPS: `reverse_proxy 127.0.0.1:8800`.
5. For DynamoDB, attach an IAM role with `dynamodb:GetItem` on the table and set `REVEAL_DB=dynamodb`.

Lambda isn't a good fit, because the judge shells out to the `claude` CLI. Using a personal Claude subscription is fine for a small family audience. For anything larger, switch `judge.py` to the Anthropic API with an API key.
