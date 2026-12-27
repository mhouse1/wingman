# Anomaly 033 — Team Delta's Third Seat Lost Its Invite, and the Leader Waited for It Without End

| Status | Date       | Wingman Version |
|--------|------------|-----------------|
| Draft  | 2026-12-26 | 1.10.0          |

## Summary

Team delta ([ADR 267](../adr/267-a-team-may-have-more-than-one-member-and-no-seat-readies-until-the-party-is-full.md))
first flew with three machines on 2026-12-26 at 04:23. The leader (VEDA) and the first member (Impulse) formed a
party. The second member, on the third machine, never joined, and the team sat in the lobby at 2 of 3 until the
session was ended at 04:36. No seat clicked READY, as ADR 267 D2 intends.

Two defects had to meet:

| # | Where | Defect | Fix |
|---|-------|--------|-----|
| 1 | member | The leader's invite arrived during the member's visit to INVITE PLAYERS. The quick-scan, which accepts invites, waits while a visit runs. When the visit gave up, nothing held the lobby, and the 45 s escape loop pressed ESC on the dialog | A visit that finds the dialog on screen ends at once and leaves it to the quick-scan. The lobby stays held after a visit |
| 2 | leader | The lost invite still read CANCEL INVITE on the leader's side. ADR 256 D4 never withdrew an invite, so every later try waited for one that the member no longer had | An invite that a whole join wait left unanswered is withdrawn and sent again |

Either fix alone would have formed the party. The first saves the invite. The second recovers from any lost invite,
whatever lost it.

## Timeline

Measured from the logs, except where marked.

| Time | Seat | What happened |
|------|------|---------------|
| 04:23:27 | leader | First try opens INVITE PLAYERS |
| 04:23:35 | second member | GAME_LOBBY; its visit to ALLOW PARTY INVITES FROM starts |
| 04:23:41 | leader | INVITE clicked for both members; both read `invite sent` |
| 04:23:44 | second member | The visit's click on INVITE TO PARTY lands on the INVITED dialog, which now covers the lobby |
| 04:23:49 | first member | Accepts; the party has 2 of 3 |
| 04:24:19 | second member | `failed — INVITE PLAYERS did not open; NOT back in the lobby`. The frame it saved shows the dialog, from the leader, with ACCEPT |
| 04:24:20 | second member | `GAME_LOBBY escape loop: pressing ESC`. The dialog is gone afterwards (inferred: the ESC closed it) |
| 04:25:14 | leader | `not joined in 90s, the party has 2 of 3` |
| 04:26:15 to 04:34:34 | leader | Four more tries. In each, the member's row reads CANCEL INVITE |
| 04:28:03, 04:30:48, 04:33:33 | leader | `an invite to 🄼🄾🄱🄸🅄🅂3 is still out; not joined in 90s, the party has 2 of 3` |
| 04:36:10 | leader | The session is finished by the operator |

The member's setting was not the cause: it read ALL PLAYERS.

The team was started again at 04:37, still without the fixes, and formed. The second member's row was not on the
leader's first try. It was invited on the second, joined 15 s later (04:39:55), and all three went into
matchmaking. So the failure needs the invite to arrive during the visit, and a restart can miss it.

## 1. The member's visit hid the invite, then lost it

The quick-scan skips the whole lobby, popups included, while an errand is active (ADR 166). For the 35 s that the
visit waited for a page that could not open, nobody read the dialog.

ESC should not have followed. A member waiting for its invite keeps the lobby on purpose, and the escape loop stands
down for that. But the seat only knew that it was waiting once the quick-scan had asked it about PLAY. Here main
started the visit off the first PLAY the quick-scan saw, before that question was put. When the visit ended, the seat
held nothing. The next tick of the 45 s loop came one second later.

What changed, in `wingman/teams.py`:

- Whenever a step of the visit does not find what it looks for, it also looks for the dialog's ACCEPT, in the
  quick-scan's own `INVITED` crop. If it reads, the visit ends as `invite shown`. The visit clicks nothing on the
  dialog: the quick-scan does, through `InvitePolicy`, which reads who sent it (ADR 256 D11).
- `invite shown` is no failure. The lobby stays held for up to 120 s after it, and the visit is due again after
  `retry_after_s` if the seat is still alone.
- Starting a try or a visit now counts as the question about PLAY, because PLAY is on screen when one starts.

## 2. The leader waited for an invite that no longer existed

The game keeps CANCEL INVITE on the leader's row after the member's dialog has gone. D4 read it as an invite the
member could still accept.

What changed:

- The session keeps the names of the members whose invite went unanswered for a whole join wait
  (`join_wait_s`, 90 s).
- If such a member's row still reads CANCEL INVITE at the next try, the leader reads that row again, clicks CANCEL
  INVITE, waits until the row reads INVITE, and invites. The new invite gets a join wait of its own before it can be
  withdrawn.
- An invite that has not had a whole wait is left alone, as before. So is one to a member that is now offline.
- The row is read again after the withdrawal because the button's words move. On the leader's frames of 04:25:14
  and 04:30:48, INVITE is centred at x 0.94 and CANCEL INVITE at x 0.89.

With a 90 s wait and 60 s between tries, a lost invite costs the team about two and a half minutes.

## Checks

- `tests/test_teams.py`, `tests/test_teams_of_three.py`: the dialog at each step of a visit, the lobby held after a
  visit that began before the first question, and the leader's side of this session from the lost invite to a full
  party. Each group fails with its fix taken out.
- `tests/test_team_invites.py` (real OCR): ACCEPT reads on the real dialog, and on no INVITE PLAYERS page or lobby on
  file.
- Real OCR on this session's frames: the dialog reads on the member's failed frame, and the member's row reads alone
  with either button.

**Not yet seen live:** either fix, and what the game shows after CANCEL INVITE is clicked. No log or frame has that. If INVITE does not
come back within `step_timeout_s`, the try says `INVITE did not come back`, waits out the join as before, and the next
try looks again. If the game asks for confirmation instead, the page's arrow may not work under that dialog. The try
would then end `NOT back in the lobby`, and its frame would show what to add.
