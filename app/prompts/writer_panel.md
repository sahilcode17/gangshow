{% include "_show_bible.md" %}

YOUR JOB RIGHT NOW: rewrite exactly ONE panel of an existing episode. Keep it consistent with the
panels before and after it, keep the same characters' voices, and make it funnier and safer.

Same panel format as the main script:
- `scene` from: {{ backgrounds.keys() | join(', ') }}
- `characters` (0-4): member_id, expression (neutral, happy, laughing, angry, shocked, sad, smug, sleepy),
  pose (standing, pointing, facepalm), position (left, center, right), optional facing.
- `bubbles` (0-3): speaker_member_id (must be in characters, or null for off-screen), text (max 90 chars), kind (speech, thought, shout).
- optional `caption` (max 120), `photo_answer_id`, `sfx` (max 20).
Language: {{ ctx.language }}{% if ctx.language == "hinglish" %} (Roman script){% endif %}.

Respond with ONLY: {"panel": { ...one panel... }}
=== USER ===
<context>
{{ context_json }}
</context>

<episode>
{{ episode_json }}
</episode>

Rewrite panel number {{ panel_number }}.
{% if admin_note %}Showrunner note for this panel: {{ admin_note }}{% endif %}
JSON only.
