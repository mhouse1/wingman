# Anomaly 022 — The Glyph Reader Cut Short Numbers That Poked Above Their Band

| Status   | Date       | Wingman Version |
|----------|------------|-----------------|
| Draft    | 2026-12-10 | 1.10.0          |

## Summary

The [ADR 225](../adr/225-the-hud-numbers-are-read-by-glyph-templates-in-shadow.md) shadow saves
the crops where the glyph reader and EasyOCR disagree. It saved 41 crops on 2026-12-10: 39 in the
22:32 to 23:05 session and 2 in the session started at 23:08. Read by eye, the 41 crops hold 49
rows where the two readers disagree. EasyOCR was wrong in 30 of them and the glyph reader in 15.

The glyph reader's 15 wrong rows came from three mechanisms:

| Mechanism | Rows | Examples (truth, then read) |
|---|---|---|
| A. A digit fused to a pixel or two of green above the band was dropped, so the number was cut short | 8 | 1821 → 18, 2111 → 11, 1856 → 18, 1291 → 91, 764 → 64, 1715 → 5, 1006 → 10, 1310 → 131 |
| E. A stray row fused to the top of a 5 made it a 6 | 2 | 540 → 640, 1536 → 1636 |
| D. A cyan glow or bright sky, inside the mask's hue range, fused to the digits and read as more digits | 5 | 1102 → 11152, 1616 → 151651111, 1873 → 11173, 814 → 1114, a hidden altitude → 253 |

A and E are fixed in `_band_pieces` (ADR 225 D1 step 1). On the same crops the fixed reader reads
9 of those 10 rows right and leaves one unread (1310, under green terrain). D is open.

[ADR 230](../adr/230-the-pull-out-check-runs-on-every-new-picture-in-shadow.md)'s fast pull-out
check reads the altitude by glyph on every new picture, so A matters most there. A cut-short
altitude looks like a dropped digit, and the check holds such a read. In the session started at
23:08 it held 35 reads as dropped digits in one ten-minute window. How many of them were cut-short
numbers was not counted.

Measured unless marked.

## How it was found

ADR 230's evidence noted the reader truncating live altitudes (1821 read 18). Each crop's file name
carries both readings, for example `20261210_224009_glyph1160_18_ocr1160_1821.png`. Every crop was
scaled up 8 times and read by eye. In one crop (224336) the altitude is hidden behind a marker, so
no reading of it is right.

The 49 disagreeing rows, by who was right:

| Glyph reader | EasyOCR | Rows | After the fix |
|---|---|---|---|
| right | wrong | 26 | right |
| wrong | right | 12 | 9 right, 1 unread, 2 wrong (D) |
| wrong | wrong | 3 | wrong (D) |
| unread | right | 7 | unread |
| unread | wrong | 1 | unread |

EasyOCR's 30 wrong rows are its known faults: an extra digit (1776 for 776, 71490 for 1490), a
dropped digit (14 for 714, 9 for 999) and confusions (1109 for 1189, 9408 for 3408).

## The mechanisms

The reader finds the digit band: the glyphs that share a top and a height. Before the fix, a
component joined the band in two ways:

1. **Whole.** Its top is within 1 px of the band's top and its height is from 0.9 of the band's to
   2 px more.
2. **Cut.** It is more than 2 px taller than the band and spans it. It is cut to the band's rows
   and split into the pieces left there.

**A.** A digit fused to 1 or 2 px of green above it starts 2 px or more above the band. It fails
rule 1 on its top and rule 2 on its height, so it was dropped. The number then breaks at the gap.
1821 read 18 because its 2 was dropped and the largest run left was 18. When the gap touches the
last digit kept, the row reads None instead, as in the synthetic test.

**E.** A component starting 1 px above the band passes rule 1 and was taken whole, stray row
included. A row of terrain fused to a 5's top bar widens its top and changes the template match:
540 read 640 (224622) and 1536 read 1636 (225958).

**D.** The mask takes hues up to 90, which includes a cyan glow and bright sky. Fused to the
digits, they read as more digits: 11152 for 1102 (223856), 151651111 for 1616 (225129), 11173 for
1873 (230020), 1114 for 814 (225320). In 224336 a marker hid the altitude and the reader read 253.

## The fix

Two changes to `_band_pieces`, scored together:

- **V1.** Rule 2 cuts any component taller than the band that spans it, not only one more than
  2 px taller.
- **V2.** Rule 1 drops a component's rows above the band's top, then trims the glyph to its
  pixels. The glyph's x moves with the trim, so the gap and touching-digit checks see its true
  edge.

Each variant was scored on three sets:

- **live:** the 41 crops' 82 rows against the eye-read truth;
- **corpus:** the 413 full frames in `test_screenshots/corpus`, against EasyOCR. This gives the
  rows on which the readers agree, and the rows only EasyOCR read;
- **telemetry:** the labelled telemetry corpus, 34 rows, with the truth in the file names.

| Variant | Live right | Live unread | Live wrong | Corpus agree | Corpus OCR only | Telemetry exact |
|---|---|---|---|---|---|---|
| Before | 59 | 8 | 15 | 788 | 22 | 31 of 34 |
| V1, cut a blob taller than the band | 66 | 9 | 7 | 788 | 22 | 31 of 34 |
| V2, drop rows above the band | 61 | 8 | 13 | 788 | 22 | 31 of 34 |
| V1 and V2 (shipped) | 68 | 9 | 5 | 788 | 22 | 31 of 34 |
| V3, a band-top guard after the last digit | 56 | 15 | 10 | 779 | 31 | 31 of 34 |
| V4, `min_score` 0.70 | 59 | 12 | 11 | 777 | 33 | 29 of 34 |
| V5, at most 4 speed and 5 altitude digits | 59 | 9 | 14 | 788 | 22 | 31 of 34 |
| All five | 63 | 17 | 1 | 772 | 38 | 29 of 34 |

V1 and V2 change nothing on the corpus or the telemetry set. V3 and V4 remove wrong reads but also
lose rows the readers agreed on. V5 removes only 151651111, which ADR 230's 60,000 m ceiling
already refuses (inferred from its bounds; not counted live).

The live scores are in-sample: these are the crops the fix was built on. The corpus and the
telemetry set are the out-of-sample checks, and the next sessions are the verdict.

## Sessions

| Session | Code | Rounds | What it showed |
|---|---|---|---|
| 2026-12-10 22:32, `make r` | before the fix | 4 | 39 saved crops, 13 glyph errors (A, E, D) |
| 2026-12-10 23:08, `make r` | before the fix | 9 | 2 saved crops by 23:18. Ended at 00:21:43 by the liveness guard after 15 min stuck in matchmaking (`GAME_STARTING_STALLED`, then `GAME_UNKNOWN`), not by a switch. Fast check: 0, then 35 reads held as dropped digits in its first two ten-minute windows |
| 2026-12-11 04:46, `make r2` (the operator's) | the fix (`hud_digits.py` saved 2026-12-10 23:33, gated green: 5517 passed) | running | First on the fix. In its first 11 minutes it saved 13 crops. The fix changed one row, which it read right (045711: 586, which the old rules read as 86). There was no A or E misread. Four glyph errors were of other kinds: 660 read 860, 678 read 676, 693 read 1593 (forest green left of the number), and an altitude whose leading digit a yellow marker hid, read 31 (EasyOCR's 731 is wrong too). EasyOCR was wrong in 14 rows. Fast check, held as dropped digits: 4, then 0 in its second window (05:06, 2,993 pictures, 11% unread against 23 to 25% in the 23:08 session's windows) |

From 04:57 to 05:36 the `make r2` session saved 27 more crops. The fix changed no read in them, and none
showed A or E. Five showed D, which the crops split into three sources:

- **A green HUD line crossing the number.** The line is the digits' own colour, so no hue limit can
  drop it: 1094 read 10114 (052732), 913 read 11113 (052738), 2727 read 11727 (052959).
- **A yellow marker's edge left of the number.** Yellow sits at the mask's lower hue bound: 1088
  read 111088 (050541).
- **Pale, bright sky:** 1507 read 171507 (052112).

Every one adds digits, most of them 1s. V5's digit bound (4 speed digits, 5 altitude digits) refuses
four of the five. 11727 is five digits and passes it.

## What to watch

- The saved crops from the first session on the fixed reader should hold no A or E misreads.
- ADR 230's ten-minute summary counts the reads it held as dropped digits. Cut-short numbers were
  their main source (inferred), so the count should fall from the 35 seen at 23:28.
- The `HUDDIGITS:` summaries' differ rows should fall by about a fifth (inferred: 9 of the 49
  disagreeing rows become agreements if the mix holds).
- D needs its own change. A narrower hue cannot drop the green HUD line, its main source since the
  fix. The candidates are V5's digit bound, which costs nothing on the corpus and catches four of the
  five, and refusing a slanted stroke read as a 1. Score them with the same three sets before
  choosing.
