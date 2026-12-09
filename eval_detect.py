#!/usr/bin/env python3
"""
Score every labelled throw in captures/darts/ and compare with the label.

Usage (repo root):  python3 eval_detect.py [--ref 002]
  --ref NNN   which captures/clean/camX_NNN.jpg to use as the empty-board reference (default 001)

Throws logged in captures/sequence.txt (capture_dataset.py writes it) are scored like a real
game: each dart is compared with the frame taken just before it, so with 3 darts in the board
the 2nd and 3rd darts are found next to the earlier ones. Older throws without a log entry are
compared with the clean reference frame.

Writes one debug strip per throw to captures/debug/eval/ (both cameras, tip circled).
"""
import glob
import json
import math
import sys
from pathlib import Path

import cv2
import numpy as np

from vision import board, calib, detect

ref = sys.argv[sys.argv.index("--ref") + 1] if "--ref" in sys.argv else "001"
cal = json.load(open("vision/homography.json"))
cams = sorted(cal)
Hs = {c: np.array(cal[c]["H"]) for c in cams}
refs = {c: cv2.imread(f"captures/clean/cam{c}_{ref}.jpg") for c in cams}
# the board can get nudged: re-fit the calibration on the reference frames we're using
for c in cams:
    Hs[c], _ = calib.recheck(refs[c], Hs[c])
H_ref = dict(Hs)

out_dir = Path("captures/debug/eval"); out_dir.mkdir(parents=True, exist_ok=True)


def margin(x, y):
    """mm to the nearest scoring wire."""
    r = math.hypot(x, y)
    m = min(abs(r - R) for R in (board.R_BULLSEYE, board.R_BULL, board.R_TRIPLE_IN,
                                 board.R_TRIPLE_OUT, board.R_DOUBLE_IN, board.R_DOUBLE_OUT))
    if r > board.R_BULL:
        a = (math.degrees(math.atan2(x, -y)) + 9) % 18
        m = min(m, r * math.radians(min(a, 18 - a)))
    return m


right = total = 0
by_pos = {}


def score(truth, n, frames, refs_now, pos=None, track=False):
    global right, total
    res = detect.detect(refs_now, frames, Hs)
    if track:                          # follow the board if it moved between frames
        Hs.update(res["H_after"])
    if not res["found"]:
        res = None
    total += 1
    got = res["label"] if res else "none"
    ok = got == truth
    right += ok
    if pos:
        a, b = by_pos.get(pos, (0, 0)); by_pos[pos] = (a + ok, b + 1)
    extra = f"({res['x_mm']:6.1f},{res['y_mm']:6.1f}) {margin(res['x_mm'], res['y_mm']):4.1f}mm from wire" if res else ""
    lc = "  low-confidence" if res and res["low_confidence"] else ""
    tag = f" dart{pos}" if pos else "      "
    print(f"{truth:>9} {n}{tag}: {got:>9}  {extra}{lc}{'' if ok else '   <-- WRONG'}")
    tiles = []
    for c in cams:
        vis = frames[c].copy()
        cands = res["candidates"][c] if res else []
        for k, (tip, ax, _) in enumerate(cands):
            cv2.circle(vis, tuple(tip.astype(int)), 10, (0, 255, 255) if k == 0 else (0, 128, 255), 2)
        cx, cy = (cands[0][0] if cands else np.array([960, 540])).astype(int)
        x0, y0 = max(0, cx - 250), max(0, cy - 300)
        crop = vis[y0:y0 + 400, x0:x0 + 500]
        crop = cv2.copyMakeBorder(crop, 0, 400 - crop.shape[0], 0, 500 - crop.shape[1], cv2.BORDER_CONSTANT)
        cv2.putText(crop, f"cam{c}", (8, 30), cv2.FONT_HERSHEY_SIMPLEX, 0.9, (0, 255, 0), 2)
        tiles.append(crop)
    strip = np.hstack(tiles)
    cv2.putText(strip, f"truth {truth}  got {got}", (8, 390), cv2.FONT_HERSHEY_SIMPLEX, 0.9,
                (0, 255, 0) if ok else (0, 0, 255), 2)
    cv2.imwrite(str(out_dir / f"{truth}_{n}.jpg"), strip)


def load(folder, n):
    return {c: cv2.imread(f"captures/{folder}/cam{c}_{n}.jpg") for c in cams}


# 1) throws logged in capture order: compare each dart with the frame right before it
seen = set()
seq = Path("captures/sequence.txt")
if seq.exists():
    prev, pos = None, 0
    entries = [l.split() for l in seq.read_text().splitlines() if l.strip()]
    for folder, n in entries:
        frames = load(folder, n)
        if any(f is None for f in frames.values()):
            continue
        if folder == "clean":
            prev, pos = frames, 0
            for c in cams:      # board can get nudged between rounds: re-fit on each clean frame
                Hs[c], _ = calib.recheck(frames[c], Hs[c])
            continue
        pos += 1
        truth = Path(folder).name
        seen.add((truth, n))
        if prev is not None:
            score(truth, n, frames, prev, pos, track=True)
        prev = frames

# 2) anything else: compare with the clean reference frame
Hs = dict(H_ref)
for p in sorted(glob.glob("captures/darts/*/cam0_*.jpg")):
    truth = Path(p).parent.name
    n = p[-7:-4]
    if (truth, n) in seen:
        continue
    score(truth, n, {c: cv2.imread(p.replace("cam0_", f"cam{c}_")) for c in cams}, refs)

if by_pos:
    print("\nby dart in the turn: " + ", ".join(f"dart {k}: {a}/{b}" for k, (a, b) in sorted(by_pos.items())))
print(f"\n{right}/{total} correct")
