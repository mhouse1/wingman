# ADR 225 — The HUD Numbers Are Read by Glyph Templates, in Shadow

| Status | Date       | Wingman Version |
|--------|------------|-----------------|
| Draft  | 2026-12-10 | 1.10.0          |

[Future 020](../FUTURE/020-architecture-assessment-third-pass.md) item 3. Speed and altitude
come from one EasyOCR pass on the `ALTITUDE_SPEED` crop per 1.5 s tick. On 2026-12-10 that pass
took 0.62 s at p50, 0.87 s at p90 and 1.23 s at p99 (2,042 passes, `Telemetry OCR:` in
`wingman.log`, 19:35 to 20:46). So the flight code's altitude is a tick old by the time it lands,
and nothing can read the HUD on the pursuit's own frames. The numbers are one fixed font in one
fixed place, which a template matcher can read in a millisecond.

## Decision

- **D1. A glyph-template reader.** `wingman/hud_digits.py` (`HudDigitReader`) reads the same crop
  with the OCR path's green mask:
  1. It finds the digit band: the glyphs sharing a top and height, which leaves out the shorter
     unit letters. A glyph fused to green above the band is cut to the band's rows, however
     little it pokes out (amended 2026-12-10,
     [Anomaly 022](../anomaly/022-the-glyph-reader-cut-short-numbers-that-poked-above-their-band.md)).
  2. It takes the number as the largest run in the band.
  3. It names each digit by normalised correlation against ten templates.
  4. Touching digits are cut by search: of all cuts into digit-sized pieces, it keeps the one
     whose worst piece matches best.
  5. A minus is read in the altitude row only. The HUD shows the mesh's signed height (Design 020),
     and the OCR drops the sign.

  numpy and OpenCV only, no state.
- **D2. Templates are generated, not drawn.** `make hud-digits` writes `wingman/hud_digit_glyphs.py`.
  It averages labelled glyphs from two sources:
  - the telemetry corpus, whose file names carry the truth;
  - the oldest 250 full frames in `test_screenshots/corpus`, labelled by the production OCR.

  A row is used only when its glyph count matches its label. `make hud-digits-eval` reads the
  newest frames both ways.
- **D3. A wrong number is worse than none.** A row reads None when any of these holds:
  - its worst digit scores under 0.6;
  - anything touches its last digit, since the number may continue under it;
  - its band is taller than half the crop (a flash);
  - a cut would need more than 4.5 digits.
- **D4. Shadow only.** `telemetry.glyph_shadow` (default on) runs the reader in the OCR pass's
  done-callback, after the harvest, on the same crop. It logs:
  - `HUDDIGITS:` at DEBUG for each pass;
  - an INFO summary every 10 minutes: per row agree, differ, glyph-only and OCR-only, minus signs,
    and read p50 and p99.

  The shadow saves up to 40 disagreeing crops a session to `test_screenshots/hud_digits/`, under
  the capture budget. Nothing reads its values, and a failure is suppressed.
- **D5. Not in this ADR.** Two uses of the reader each need their own ADR once Validation is met:
  - making the reader the primary source, with the OCR as fallback;
  - Future 020 item 3b, the fast terrain loop that reads altitude on the pursuit's grabs.

## Consequences

- EasyOCR keeps the telemetry decision; the flight code sees no change.
- Each OCR pass costs about 1 ms more on the pool thread.
- Templates change only through `make hud-digits`, and the result is reviewed like code.
- A HUD font or layout change shows up as falling agreement in the INFO summary before anything
  depends on the reader.

## Evidence (offline, 2026-12-10)

`make hud-digits-eval` measured the newest 150 corpus frames, none of which the build used:

```
150 frames, 300 rows: agree 287, differ 1, glyph only 1, ocr only 11, neither 0;
glyph read p50 0.96 ms, p99 6.65 ms, max 13.69 ms (the first read includes OpenCV warm-up)
corpus: 31 of 34 rows exact
```

Both disagreements were checked by eye, and the reader was right in both:

| Frame | Glyph reader | OCR |
|---|---|---|
| 114317 | 1005 | 106 |
| 133222 | 2968 | None |

The eleven OCR-only rows are digits fused to terrain or to a HUD line, and the reader leaves them
unread.

Over all 413 frames (250 of them in-sample) there were 788 agreements and 5 disagreements, and the
reader was right in all 5:

| Glyph reader | OCR |
|---|---|
| 852 | 952 |
| 3310 | 9310 |
| 1202 | 4202 |
| 427 | 421 |
| 1005 | 106 |

On the labelled corpus the reader read 31 of 34 rows exact and the other three not at all: frame
C's 4 is fused to terrain, and D is drawn in a thin outline. It read none of them wrong.

Read time on the 413 frames after D3's band limit: p50 0.36 ms, p90 2.5 ms, p99 5.5 ms, max 7.9 ms.
EasyOCR's p50 is 0.62 s, about 1,700 times longer.

## Validation

1. One live session's `HUDDIGITS:` summaries show every saved disagreement in
   `test_screenshots/hud_digits/` checked by eye, with no row where the glyph reader was wrong.
   Alternatively, they show every glyph error explained and fixed with a test.
   - 2026-12-10: not met. The 41 crops saved from 22:32 to 23:18 hold 49 disagreeing rows. EasyOCR
     was wrong in 30 of them and the glyph reader in 15. Ten of the 15 are explained and fixed
     with tests; the other five (glow fused to the digits) are explained but open
     ([Anomaly 022](../anomaly/022-the-glyph-reader-cut-short-numbers-that-poked-above-their-band.md)).
2. Agreement is at least 95% of the rows both readers read, across at least 1,000 passes.
3. The glyph read's p99 in the summaries stays under 10 ms.
4. `tests/test_hud_digits.py` passes in `make test`.

## Alternatives considered

- **A smaller EasyOCR model or a crop-only recogniser.** It still costs tens to hundreds of
  milliseconds and keeps its digit-dropping errors (ADR 150).
- **Majority vote across the existing OCR passes.** Tried in the ADR 038 history (2026-09-15/16):
  it fixed three frames and broke telemetryB.
