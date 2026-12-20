# Prompt templates

Each file is a Jinja2 template. Everything above the line `=== USER ===` is the
system prompt; everything below is the user message. Edit freely — no code changes
needed. `_show_bible.md` is included by the others (`{% include "_show_bible.md" %}`).

Variables available in every template:
- `ctx` — the episode context dict (cast, answers, memory, season, ...)
- `context_json` — the same, pretty-printed JSON (what the model actually reads)
- `backgrounds` — scene id -> description
- step-specific extras: `plan_json` (writer), `episode_json` (safety, memory, panel),
  `violations_json` (writer rewrite), `admin_note`, `panel_number` (panel regen)
