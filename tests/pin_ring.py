"""Where an October pin fixture sits on the indicator ring the game draws since 2026-12-02.

The pin fixtures were cut from frames of 2026-10-02 and 2026-10-09, when the
game drew an off-screen objective's pin 0.170 of the frame height from the
centre. From 2026-12-02 it draws the same pin at about 0.210 (Anomaly 027).
`on_new_ring` moves a crop's origin out along the line from the frame centre
through the crop's centre, so the pin keeps its direction and sits on the new
ring. The pin's look is the same apart from its pointer, which the December
fixtures (`resupply_pin_dec_*`) cover.
"""

from pathlib import Path

import cv2

FIXTURES = Path(__file__).parent / "fixtures"
OLD_RING, NEW_RING = 0.170, 0.210
FRAME_W, FRAME_H = 1920, 1200


def on_new_ring(name: str, origin: "tuple[int, int]") -> "tuple[int, int]":
    """The origin that puts the crop `name`, placed at `origin` on the old ring,
    at the same direction on the new one."""
    crop = cv2.imread(str(FIXTURES / name))
    assert crop is not None, name
    h, w = crop.shape[:2]
    cx, cy = FRAME_W / 2, FRAME_H / 2
    px, py = origin[0] + w / 2, origin[1] + h / 2
    k = NEW_RING / OLD_RING
    return (round(cx + (px - cx) * k - w / 2), round(cy + (py - cy) * k - h / 2))
