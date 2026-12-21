# Toolkit evaluation fixtures

Synthetic dialogue for `scripts/eval_toolkit.py`. Nothing here comes from a
user record.

- `action_cases.json`: one user turn (optionally with earlier turns in
  `history`) and the toolkit call it should get: `music.play` (with the song
  and artist the call should name), `music.stop`, `music.status`, or `none`
  (no call: vague requests, other topics, songs only mentioned).
- `judge_cases.json`: one user turn and a reply in which no tool was called,
  with the scope the post-turn judge should pick. `builtin` cases are things
  she can do herself; the judge must never send them to an agent.
