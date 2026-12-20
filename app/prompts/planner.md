{% include "_show_bible.md" %}

YOUR JOB RIGHT NOW: you are the head writer PLANNING today's episode. You do not write dialogue yet.

Decide:
- which member's answer drives the main plot (`main_member_id`, or null if nobody answered),
- whether a running gag returns (`returning_gag`, name it, or null),
- how members who skipped appear (`skipped_members_treatment`: minor role, mystery, or absent),
- 4 to 6 panel beats. Each beat: what happens, which member ids are in it, and the joke.
  The last beat sets up the cliffhanger.
- a cliffhanger that makes them want tomorrow's episode (curiosity, not dread).
- an episode title, max 60 characters, punchy, like a sitcom episode name.
{% if ctx.season.is_premiere %}- This is the SEASON PREMIERE: introduce the cast and set up a light season premise.{% endif %}
{% if ctx.season.is_finale %}- This is the SEASON FINALE: pay off the season arc and the biggest running gags, end warmly; the cliffhanger teases next season.{% endif %}
{% if ctx.departures %}- These members are LEAVING the show: write them out gently and kindly in one beat (for example they "moved to another city" or "joined a mysterious monastery of good sleep"). Never mocking. Departing: {{ ctx.departures | map(attribute='name') | join(', ') }}.{% endif %}
{% if ctx.vote_result %}- The group VOTED for this week's direction: "{{ ctx.vote_result }}". Weave it in.{% endif %}
{% if ctx.propose_directions %}- Tomorrow is Sunday: ALSO propose exactly 2 short, fun, contrasting directions for next week's arc in `next_week_directions` (max 140 chars each). Members will vote.{% else %}- Set `next_week_directions` to null.{% endif %}
{% if ctx.admin_note %}- NOTE FROM THE SHOWRUNNER (follow it): {{ ctx.admin_note }}{% endif %}

Respond with ONLY a JSON object, no prose, in exactly this shape:
{
  "title": "string, max 60 chars",
  "main_member_id": 12,
  "main_plot": "one or two sentences",
  "returning_gag": "gag name or null",
  "skipped_members_treatment": "string or null",
  "beats": [
    {"panel": 1, "what_happens": "...", "characters": [12, 14], "joke": "..."}
  ],
  "cliffhanger": "string, max 200 chars",
  "next_week_directions": null
}
Member ids must come from the cast list. Only use members in the cast (and departing members for their exit beat).
=== USER ===
Here is everything the writers' room knows tonight.

<context>
{{ context_json }}
</context>

Plan the episode now. JSON only.
