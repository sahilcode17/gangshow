# GangShow (2-week pilot)

A private, mobile-first web app that turns a friend group's daily answers into a daily
4–6 panel comic. Every evening the group answers one prompt; overnight an LLM plans,
writes and safety-checks an episode; the admin reviews it; it publishes at 08:00 IST.

Stack: Python 3.12 · FastAPI · SQLAlchemy 2 · Alembic · Jinja2 + HTMX + one CSS file ·
APScheduler (in-process, Asia/Kolkata) · Anthropic SDK · SQLite (dev) / Postgres (prod).
No build step, no React, no AI images (characters and backgrounds are SVG).

---

## Quick start (local, SQLite)

```bash
python3.12 -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env          # then edit: SECRET_KEY, ADMIN_*, ANTHROPIC_API_KEY
make dev                      # runs migrations, serves http://localhost:8000
```

Admin login: `http://localhost:8000/admin/login` with `ADMIN_EMAIL` and the password
whose bcrypt hash is in `ADMIN_PASSWORD_HASH`. The default hash is for the password
`admin`. Make a real one with:

```bash
make hash PASSWORD='your-password'
```

Paste the output into `.env` inside single quotes (`ADMIN_PASSWORD_HASH='$2b$12$...'`):
the `$` signs must not be interpolated.

### Demo data

```bash
make demo        # seed the demo group (5 characters, 7 days of answers), then generate + approve all 7 episodes
```

`make seed` alone creates the group and answers and prints every member's personal link
and the invite link. Open a member link in a private window to see the member view.

Without an API key, set `LLM_MODE=fake` in `.env`: episodes come from a canned offline
writer, which is useful for clicking around but not funny.

### Make targets

| Target | What it does |
|---|---|
| `make dev` | migrate + run with auto-reload |
| `make test` | all tests except the live LLM test |
| `make test-live` | the live off-limits test (needs `ANTHROPIC_API_KEY`) |
| `make seed` | create the demo group (idempotent; `python -m scripts.seed --reset-demo` to recreate) |
| `make demo` | seed + generate and approve the demo week in order, so memory builds up |
| `make generate GROUP=<id> DATE=<yyyy-mm-dd>` | run the nightly pipeline for one group/day now. `NOTE="..."` passes a note to the writer |
| `make hash PASSWORD=...` | bcrypt hash for `ADMIN_PASSWORD_HASH` |
| `make docker-up` | `docker compose up --build` |

`DATE` is the day the answers were given; that episode publishes at 08:00 the next day.

---

## Deploy

### docker compose (app + Postgres)

```bash
cp .env.example .env            # set SECRET_KEY, ADMIN_*, ANTHROPIC_API_KEY, BASE_URL, COOKIE_SECURE=true
docker compose up -d --build
docker compose exec app python -m scripts.seed      # optional demo group
```

The container runs `alembic upgrade head` and then uvicorn with **one worker** (the
scheduler and the rate limiter live in-process; more workers would run the nightly job
twice). Photos go to the `uploads` volume; Postgres data to `pgdata`. Put it behind any
HTTPS reverse proxy (Caddy, nginx, Cloudflare Tunnel) and set `BASE_URL` to the public
URL so invite links and WhatsApp messages are right.

### Render (one click, for testing)

[![Deploy to Render](https://render.com/images/deploy-to-render-button.svg)](https://render.com/deploy?repo=https://github.com/sahilcode17/gangshow)

The button (or **New > Blueprint** in the Render dashboard, pointing at this repo) reads
`render.yaml` and creates a Docker web service plus a Postgres database in Singapore.
Render asks for these values:

- `ADMIN_EMAIL` and `ADMIN_PASSWORD`: your admin login (the plain password is hashed
  at startup; no need for `make hash`).
- `GROQ_API_KEY`: the Blueprint starts in Groq mode (free tier, see below). Get a key at
  console.groq.com. To use Claude instead, set `LLM_MODE=anthropic` and add
  `ANTHROPIC_API_KEY`; to try the app with canned episodes, set `LLM_MODE=fake`.

`SECRET_KEY` is generated for you, and links use Render's public URL automatically.
`SEED_DEMO=true` creates the demo group on first start; its member links are on the
admin group page. To make the demo episodes, open that page, pick each answer date
under **Generate now**, then approve the drafts in **Review**.

The free plan is for trying it out, not for the pilot:

- a free web service sleeps when nobody visits it, so the 16:55 / 01:00 / 08:00 jobs
  won't run. Use "Generate now" by hand, or switch the service to a paid plan.
- there's no persistent disk on free, so uploaded photos vanish on each redeploy or
  restart. For the pilot, use a paid plan with a disk at `/app/uploads`, or S3.
- free Postgres databases expire after a while (about 30 days).

For the real pilot set `DEV_ALWAYS_OPEN=false` (it's `true` in `render.yaml` so you can
answer at any hour while testing) and remove `SEED_DEMO`.

### Railway / Fly / any Docker host

1. Create a Postgres database and set `DATABASE_URL` (`postgres://` and `postgresql://` URLs are both accepted).
2. Deploy from the Dockerfile. Set the env vars from `.env.example`. `PORT` is honoured.
3. Run exactly one instance. Attach a persistent disk at `/app/uploads`, or set
   `STORAGE_BACKEND=s3` with the `S3_*` vars (any S3-compatible store: AWS, R2, B2).

### Environment variables

All config comes from the environment (`.env` is read in dev). See `.env.example` for
the full list with comments. The important ones:

| Var | Default | Notes |
|---|---|---|
| `DATABASE_URL` | `sqlite:///./gangshow.db` | Postgres in prod |
| `SECRET_KEY` | dev value | signs cookies; app logs a warning while it's the default |
| `BASE_URL` | `RENDER_EXTERNAL_URL`, else `http://localhost:8000` | used in links |
| `ADMIN_EMAIL`, `ADMIN_PASSWORD_HASH` | `admin@example.com` / hash of `admin` | or set `ADMIN_PASSWORD` (plain, hashed at startup) |
| `COOKIE_SECURE` | `false` | set `true` behind HTTPS |
| `LLM_MODE` | `anthropic` | `groq` = Groq free tier, `fake` = offline canned episodes |
| `LLM_MODEL` | `claude-sonnet-5-5`, or `openai/gpt-oss-120b` in groq mode | any model id the provider serves |
| `GROQ_API_KEY`, `GROQ_MAX_TOKENS` | – / `8192` | groq mode only |
| `LLM_EFFORT` | `medium` | `low`/`medium`/`high` … |
| `LLM_FALLBACKS` | `true` | server-side fallback model if a request is declined by safety classifiers |
| `LLM_COST_INPUT_PER_MTOK` / `_OUTPUT_` | `2.0` / `10.0` | USD per million tokens, for cost tracking |
| `STORAGE_BACKEND` | `local` | `s3` in prod if no persistent disk |
| `SCHEDULER_ENABLED` | `true` | |
| `DEV_ALWAYS_OPEN` | `false` | answer box open all day (local testing) |
| `SEASON_LENGTH_DAYS` / `MAX_GROUP_SIZE` | `42` / `8` | |

---

## How it works

### Daily loop (all times IST)

| When | Job |
|---|---|
| 16:55 | pick today's prompt per active group from the bank (no repeats within 45 days) |
| 17:00–23:30 | members answer (≤280 chars, optional photo), can edit until close |
| 01:00 | nightly pipeline per group, retried 02:30–06:30 for any group that failed |
| 08:00 | publish approved episodes (rechecked every 5 min, so late approvals go out right away) |
| hourly | close Sunday votes |

The nightly pipeline (`app/llm/pipeline.py`) for one group and day:

1. **Planner** (`app/prompts/planner.md`): reads the cast, character sheets, today's
   answers (and photo captions), who skipped, the group memory and any vote result, and
   returns 4–6 beats, a title and a cliffhanger. On Saturday nights it also proposes the
   2 directions for the Sunday vote.
2. **Writer** (`writer.md`, with two few-shot episodes): turns beats into panels:
   background id, characters with expression/pose/facing, ≤3 bubbles, caption, sfx.
3. **Safety**: two layers. A deterministic keyword check (`app/safety_rules.py`) for each
   panel's characters' off-limits topics, their free-text off-limits terms and hard-blocked
   words; then the LLM safety pass (`safety.md`) with each panel's effective roast level
   (the lowest of anyone in the panel). On a violation the writer gets exactly one
   rewrite; if that still fails the episode goes to `needs_review`.
4. Draft lands in the **review queue**. The admin can approve, edit any bubble or caption
   inline, regenerate one panel, regenerate the whole episode with a note, or skip.
5. On approval, **memory update** (`memory.md`): a 3-sentence summary, ≤10 running gags,
   character notes (filtered so they can't record off-limits material) and the season
   arc. Every update is a new version; the admin can roll back.

Every LLM call asks for JSON, is validated with Pydantic, and is retried up to 2 times
with the validation error fed back; after that the episode is marked `failed` and the
admin gets an alert. Each attempt is logged with tokens, cost, duration, prompt and
response (`/admin/llm`). The nightly job catches everything per group, so one bad group
never stops the others or the app.

### LLM providers

- `anthropic` (default): Claude via the Anthropic SDK. The prompts were written for it.
  Roughly $0.15 per episode on `claude-sonnet-5-5`; the real cost of every call is on
  `/admin/llm`.
- `groq`: Groq's OpenAI-compatible API, free tier, open models (default
  `openai/gpt-oss-120b`; set `LLM_MODEL` to any model Groq lists). Each step's schema
  is sent as a strict JSON schema (falling back to plain JSON mode if a model rejects
  it), retry prompts are kept short, and on a 429 the backend waits for `retry-after`.
  Costs are logged as $0. **Measured on the demo week (Dec 2026), it is not reliable
  enough for the pilot:** the free tier caps a single request at 8,000 tokens per
  minute, and the writer prompt passes that once the story memory has a few days in it,
  so only 2 of 7 episodes generated on `gpt-oss-120b` (also limited to 100 requests a
  day). `qwen/qwen3.8-27b` fits the cap but broke the format rules more often. The
  episodes that did come out were coherent but much less funny than the prompts aim
  for. Fine for trying the app; use `anthropic` for the pilot.
- `fake`: canned offline episodes, for development and tests.

### Tuning the comedy

Everything the model sees is in `app/prompts/`: `_show_bible.md` (voice and hard rules,
included in every step), one file per step, and the few-shot examples in `writer.md`.
Edit, then `make generate GROUP=1 DATE=...` and look at the episode at
`/admin/episodes/<id>` (beats, safety result, exact inputs and cost are all on that page).
`app/prompts/README.md` describes the template variables.

### Art

- Avatars: `app/avatar_parts/*.svg` are Jinja fragments (body per pose, head, eyes /
  brows / mouth per expression, hair front/back, accessories) composed by
  `app/avatar.py`. Colours are the dicts at the top of that file. `/admin/avatars` shows
  every option, expression and pose on one page.
- Backgrounds: `app/backgrounds/<id>.svg` (400×500). Add a file and a line in
  `BACKGROUNDS` in `app/comic.py`, and the writer can use it.
- Layout, bubbles, fonts (Bangers + Comic Neue): `app/static/css/gangshow.css`.

### Metrics

`/admin/metrics` (overall, or `?group=<id>`) shows per day: answer rate, read rate
(members who opened the episode), finishers, average read time, reactions/episode,
comments/episode, shares and the panels shared, vetoes with reasons, LLM cost per
episode and per group per day. `/admin/metrics.csv` exports the same rows. Raw events
are in the `events` table (`prompt_viewed`, `answer_submitted`, `episode_opened`,
`episode_finished`, `reaction_added`, `comment_added`, `panel_shared`, `panel_vetoed`,
`vote_cast`, `settings_changed`).

### Running the pilot

On a group's admin page: **Copy WhatsApp message** buttons for the evening prompt and
the morning episode link, the invite link (regenerate, open/close joining), each
member's personal link (regenerate if it leaks), the memory and its history.

---

## Tests

```bash
make test                     # 53 tests, no network
ANTHROPIC_API_KEY=... make test-live
```

Covers: LLM schema validation and the retry-then-fail path (mocked), off-limits topics
caught even when the LLM safety pass misses them, the one-rewrite rule, lowest roast
level, share gating, veto, delete-my-data (answers, photos, comments, reactions,
memory, panels and LLM logs scrubbed; EXIF stripped and photos resized), leaving a group,
the join flow with the 18+ block and consent, CSRF, rate limits, the answer window,
publish timing, the Sunday vote, reader events, every admin page, the CSV, and the
nightly job surviving an exception and skipping days nobody answered.

---

## Assumptions

Where the spec was silent I picked the simplest reasonable option:

**Schedule and episodes**
1. An episode is dated by the day the answers were given. Answers from Monday evening
   make the episode that publishes Tuesday 08:00.
2. If nobody answered, the nightly job makes no episode for that day (the admin can
   still force one with "Generate now"). If some answered, those who skipped can still appear, written lightly from memory.
3. Episode numbers are assigned at publish time, per season, so skipped or failed days
   leave no gaps.
4. An episode approved after 08:00 publishes immediately on approval. Approval before
   08:00 waits for 08:00. Nothing publishes without approval.
5. Memory is updated when an episode is approved (not when drafted), so a rejected draft
   never leaks into memory. Regenerating doesn't touch memory.
6. A failed night is retried automatically between 02:30 and 06:30. After that the
   admin can press "Generate now".
7. Seasons: day 1 is the first day an episode is generated for the group; day 42 is the finale (the
   planner is told to land the arc). The next day starts season 2 with a fresh arc but
   kept character notes and gags. Season Wrapped is available once a season has episodes.

**Sunday vote**
8. The episode that publishes on Sunday proposes the 2 directions. The vote is open all
   Sunday (IST), one ballot per member, changeable until close. Ties go to the first
   option. The winning direction is given to the planner on Monday night only.

**People and privacy**
9. A person's identity is a random personal-link token in a long-lived signed cookie. The
   same browser/person can be in several groups with different names and characters.
10. Pending members (joined but not finished consent + character) are not in the cast and
    don't count for the answer rate.
11. Group size max 8 counts active and pending members.
12. "Delete my data" deletes the person everywhere, across all their groups: answers,
    photos (files too), comments, reactions, ballots and their character. Their name and
    answer text are scrubbed from published panels, plans, safety logs, all memory
    versions and LLM call logs; they appear as a faceless "???" in old panels. Vetoes,
    shares and events are kept as anonymous counts so metrics stay correct. Their
    personal link stops working.
13. Leaving a group keeps past episodes as they are; the next episode writes the
    character out gently (the planner is told), then they're dropped from the cast.
14. Photos are only sent to members of the same group through an auth-checked route.
    The LLM gets the answer text and the member's optional caption, never the image.
15. The 18+ check is a self-declared checkbox; ticking "no" blocks joining.

**Content safety**
16. Off-limits topics are enforced twice: by the LLM safety pass and by a deterministic
    keyword list per topic (plus the member's own free-text terms). The keyword layer is
    deliberately strict, so a harmless word can send an episode to `needs_review`; the
    admin then edits or approves.
17. A panel's roast level is the lowest of the characters drawn in it; a panel with no
    characters uses "gentle".
18. A veto hides the panel for everyone at once and alerts the admin. Only a member who
    appears in that panel can veto it. The admin can remove it, replace it (regenerate)
    or restore it.

**Sharing**
19. A panel can be shared only if it's published, visible, and every member drawn in it
    has "allow sharing" on (default off). A deleted member blocks sharing. The PNG is
    made in the browser with html-to-image (loaded from jsdelivr) and always carries a
    small "made with GangShow" watermark. The share is logged server-side before the
    image is made.

**Metrics**
20. "Read" = opened the episode page. "Finished" = scrolled to the cliffhanger card.
    Read time = seconds the page was visible, sent by a beacon (capped at 60 minutes).
21. LLM cost is computed from token counts and the per-Mtok prices in env (USD), and
    includes failed attempts and rewrites.

**Tech**
22. Single process, single worker: the scheduler and the in-memory rate limiter (join:
    10/min/IP, answer: 20/min/person, comment: 15/min/person, admin login: 8 per 5 min/IP)
    live in it.
23. CSRF is a double-submit cookie checked on every POST (form field or HTMX header).
24. HTMX and fonts come from public CDNs (unpkg, Google Fonts); no build step.
25. Server-side model fallback (`LLM_FALLBACKS=true`) is on by default so a request
    declined by the API's safety classifiers is retried on a fallback model rather than
    failing the night.
26. Avatars for new members start from a random combination; everything is editable.
27. `prompts.yaml` is loaded into the database on first run; after that the admin manages
    the bank in `/admin/prompts` (add, disable, reload from the file).
28. Times are stored as UTC and shown in IST.

## Not verified here

This build was tested with the fake LLM backend and with mocked responses; neither the
live Anthropic path nor the live Groq path has been run against the real API yet, so
"the demo produces at least 3 funny episodes" still needs checking with a key:

```bash
ANTHROPIC_API_KEY=... make demo
LLM_MODE=groq GROQ_API_KEY=... make demo
```

Then read the 7 episodes in the member view and tune `app/prompts/` as needed.
