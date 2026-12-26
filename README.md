# Ninety North

A browser game: name niche things to climb from the South Pole to the North Pole.

## The game
The background is an interactive world map. Drag it to pan, hover a country to see its name, and scroll to look around; the view stops at both poles. The player's box starts at the **South Pole**, and the goal is to climb **180° of latitude** to the North Pole in **at most 5 answers**. Each prompt card counts down from **30 seconds** (`PROMPT_SECONDS`). If it reaches 0, the prompt expires and that round scores **0°**.

Each round shows a category and the player names one thing in it. The answer gets a niche rating from 0 to 100, and invalid answers score 0. Most answers are scored instantly from the category's prescored list (see **Answer lists** below). Anything else goes to headless Claude Code (`claude -p`, model `haiku`), with an OpenRouter fallback model (`deepseek/deepseek-v4.1-flash-1214` by default) if Claude fails and `OPENROUTER_API_KEY` is set. The server converts that rating to degrees in direct proportion: `degrees = 72 × niche / 100`. The formula is the same in every round and every run. One answer can earn at most 72°, which means it takes at least 3 answers to reach the pole.

When an answer is submitted, it lifts out of the box and is left on the map as a chip. Then the box climbs north, and the camera follows.

- **Reach 90°N**: the run ends right away with a win, showing the answer count, the time and a recap.
- **Run out of answers**: the player sees where they stopped, as a tier based on degrees climbed: Pack Ice <60°, Doldrums <108°, Westerlies <150°, Tundra <180°.
Either way the player can play again with new categories. Runs are independent: nothing is counted or carried over between them.

The settings are `ROUNDS`, `GOAL_DEG` and `MAX_ANSWER_DEG` in `app.py`. Scores and time are kept on the server. Edit the categories in `prompts.json`. The map data loads from the jsDelivr CDN (d3 and world-atlas).

## Files
| file | what it does |
|---|---|
| `app.py` | FastAPI routes and in-memory runs |
| `judge.py` | runs `claude -p` (with OpenRouter fallback) and parses the verdict |
| `prompts.json` | category pool (100 prompts) |
| `answers/` | one prescored answer list per prompt, built by `build_answers.py` |
| `answer_bank.py` | loads the lists and matches typed answers to them |
| `build_answers.py` | builds the lists with Claude |
| `simulate.py` | estimates the pass rate for modelled players |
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
- `GET /admin` — live dashboard of every connected page: device, IP address, prompt, typed answer, map position, clock, and the current run's answers.
- `POST /api/presence` / `POST /api/presence/leave` — pages report their live state once a second; `GET /api/admin/live` feeds the dashboard. Presence is in memory. A card stays until its tab closes; a page that goes quiet for 30s (a locked phone, a sleeping laptop) is marked asleep, and one that never says goodbye is dropped after 12 hours.
- `GET /api/config`
- `POST /api/challenge/start` → `{run_id}`. Prompts are not sent up front.
- `POST /api/challenge/{run_id}/round/{n}/open` → `{prompt, seconds, remaining}`. This shows round *n* and starts its countdown. Opening it again, for example after a refresh, returns the time left and does not reset the clock.
- **Expiry rules:** the server times each answer when it arrives, before the judge runs. Anything later than `PROMPT_SECONDS` + 1.5 s of grace scores 0° with `expired: true`, and the judge is never called. When the page's countdown hits zero it sends `timed_out: true`, and that is accepted only once the time has really run out.
- `POST /api/challenge/{run_id}/answer {round, answer, timed_out?}` → `{valid, niche, degrees, comment, matched, source, expired, secs, climbed, done, elapsed}`
- `GET /api/challenge/{run_id}/result` (only once `done`) → `{passed, climbed, goal_deg, answers_used, elapsed}`

## Run locally
```bash
cd reveal_page
uv sync
uv run uvicorn app:app --port 8800
# open http://127.0.0.1:8800
```
This needs `claude` on PATH and logged in. To enable the OpenRouter fallback judge, set `OPENROUTER_API_KEY`; optionally override the fallback model with `REVEAL_JUDGE_FALLBACK_MODEL` (default `deepseek/deepseek-v4.1-flash-1214`).

## Deploy on AWS (EC2)
1. Launch a small instance (for example t4g.small, Ubuntu). Install `uv`, Node, and Claude Code (`npm i -g @anthropic-ai/claude-code`).
2. Run `claude setup-token` and keep the token as `CLAUDE_CODE_OAUTH_TOKEN`.
3. Create a systemd unit that runs `uv run uvicorn app:app --host 127.0.0.1 --port 8800` with that environment variable set.
4. Put Caddy in front for HTTPS: `reverse_proxy 127.0.0.1:8800`.

Lambda isn't a good fit, because the judge shells out to the `claude` CLI. Using a personal Claude subscription is fine for a small family audience. For anything larger, switch `judge.py` to the Anthropic API with an API key.
