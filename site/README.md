# The Wingman website

A static page: no build step and nothing to install. three.js and the B612 typeface are in the folder.

**Preview**, from the repository root, then open http://localhost:8000:

```bash
uv run --active --no-sync python -m http.server 8000 -d site --bind 127.0.0.1
```

Opening `index.html` as a file shows the plain version, because browsers do not load modules from disk.

**Publish.** Set Settings → Pages → Source to "GitHub Actions" once, then run the workflow "Publish the website"
by hand. It never runs on a push.

## Files

| File | What it holds |
|---|---|
| `index.html`, `site.css` | The text and the look. The page reads without JavaScript. |
| `scene.js`, `jet.js`, `stack.js` | The 3D replay and the exploded view. The jet is drawn for this page. |
| `player.js` | The round played back in three panes |
| `figures.js` | The charts, drawn from the tables in `index.html` |
| `data/` | One round and the flown positions, made by `scripts/site-replay.py` |

## The round

`data/` comes from a log that exists on one machine only. To make it again there:

```bash
uv run --active --no-sync python scripts/site-replay.py --log logs/wingman_20261218_222443.log \
  --start "2026-12-18 21:10:20.571" --seconds 219.6 --air-before 2026-12-25 --out site/data \
  --round '{"jet":"J-10 Firebird","map":"Stormbreak","mode":"Team Deathmatch","score":1535,"kills":5,"deaths":0,"assists":2,"version":"1.10.0"}'
```

The script copies only the kinds of log line it names, so player names and account details stay out.
For another round, change the captions, the moments and the facts in `index.html` too.

## Where the numbers come from

| On the page | Source |
|---|---|
| The round, its times and heights | `data/run.json` |
| 539 points in a usual round, 3,903 rounds in December | Session statistics, read 2026-12-25 |
| Flying low: 47 crashes an hour against 6; 92% of pictures placed | Design 020 |
| 49 of 871 crashes near an overhang | ADR 215 |
| Dodging: 54/60 and 42/62, then 1,230/1,923 and 1,304/1,881 | ADR 070, Performance 009 |
| Reading speed and height: 0.62 s | ADR 225 |
| Flares: 1.26 s to 0.013 s; 0.66 s to 0.31 s | ADR 254, Performance 016 |
| The leak | ADR 091, Performance 008 |
| Recorded routes: 218 rounds | ADR 206 |
| Trial shares | The trials' state, read 2026-12-25 |
| The second jet | Performance 018 |
| Wingman against a person; control points | Performance 019, ADR 263 |

## Rules for changes

- Each figure keeps its sample and its date, and is not rounded in Wingman's favour.
- Blur every other player's name in a game picture. No host names, account details or terrain files.
- `media/hud-pursuit.webp` and `media/hud-lock-warning.webp` show the game. Everything else is drawn from Wingman's own logs.
