"""Dart tip detection from a clean frame + a dart frame, using a calibrated homography."""
import math
import numpy as np
import cv2

from . import board
from .calib import project

def _ecc(clean, cur, H, scale, Wf):
    g0 = cv2.cvtColor(cv2.resize(clean, None, fx=scale, fy=scale), cv2.COLOR_BGR2GRAY).astype(np.float32)
    g1 = cv2.cvtColor(cv2.resize(cur, None, fx=scale, fy=scale), cv2.COLOR_BGR2GRAY).astype(np.float32)
    S = np.diag([scale, scale, 1.0])
    reg = board_region(S @ H, g0.shape, r=225)
    W = (S @ Wf @ np.linalg.inv(S)).astype(np.float32)
    cc, W = cv2.findTransformECC(g0, g1, W, cv2.MOTION_HOMOGRAPHY,
                                 (cv2.TERM_CRITERIA_EPS | cv2.TERM_CRITERIA_COUNT, 100, 1e-5), reg, 5)
    return cc, np.linalg.inv(S) @ W.astype(np.float64) @ S

def align(clean, cur, H):
    """The board (and cameras) move when darts go in or come out - shifts and small rotations.
    Find the homography that maps the reference frame onto cur over the board area and warp
    cur back onto the reference. Returns (aligned cur, Wf: ref px -> cur px)."""
    Wf, cc = np.eye(3), -1.0
    try:
        cc, Wf = _ecc(clean, cur, H, 0.5, np.eye(3))
    except cv2.error:
        pass
    if cc < 0.9:
        # bigger move (e.g. the board turned): go coarse to fine
        try:
            _, W1 = _ecc(clean, cur, H, 0.25, np.eye(3))
            c2, W2 = _ecc(clean, cur, H, 0.5, W1)
            if c2 > cc:
                cc, Wf = c2, W2
        except cv2.error:
            pass
    out = cv2.warpPerspective(cur, Wf, (cur.shape[1], cur.shape[0]), flags=cv2.INTER_LINEAR | cv2.WARP_INVERSE_MAP, borderMode=cv2.BORDER_REPLICATE)
    # lighting/auto-exposure drifts between frames: divide out a smooth per-channel gain field
    sm = 0.125
    a = cv2.resize(clean, None, fx=sm, fy=sm, interpolation=cv2.INTER_AREA).astype(np.float32) + 4
    b = cv2.resize(out, None, fx=sm, fy=sm, interpolation=cv2.INTER_AREA).astype(np.float32) + 4
    ratio = np.dstack([cv2.medianBlur(np.clip(b[..., c] / a[..., c] * 64, 0, 255).astype(np.uint8), 9) for c in range(3)]).astype(np.float32) / 64
    ratio = cv2.GaussianBlur(cv2.resize(ratio, (cur.shape[1], cur.shape[0])), (0, 0), 8)
    return np.clip(out.astype(np.float32) / np.maximum(ratio, 0.2), 0, 255).astype(np.uint8), Wf

def dart_mask(clean, cur, H, thr=28, return_warp=False):
    cur, Wf = align(clean, cur, H)
    d = cv2.absdiff(cv2.GaussianBlur(clean, (5, 5), 0), cv2.GaussianBlur(cur, (5, 5), 0)).max(axis=2)
    m = (d > thr).astype(np.uint8) * 255
    m &= board_region(H, m.shape, r=235)
    m = cv2.morphologyEx(m, cv2.MORPH_OPEN, np.ones((3, 3), np.uint8))
    m = cv2.morphologyEx(m, cv2.MORPH_CLOSE, np.ones((7, 7), np.uint8))
    return (m, d, Wf) if return_warp else (m, d)

def board_region(H, shape, r=230):
    t = np.linspace(0, 2 * np.pi, 180)
    p = project(H, np.c_[r * np.cos(t), r * np.sin(t)]).astype(np.int32)
    reg = np.zeros(shape[:2], np.uint8)
    cv2.fillPoly(reg, [p], 255)
    return reg

def dart_axis(pts, iters=150, tol=6.0):
    """Robust line through a blob: RANSAC so a shadow or a wire stuck to the dart can't tilt it.
    Returns (centre, unit direction pointing down the image, elongation, inlier mask)."""
    rng = np.random.default_rng(1)
    sub = pts if len(pts) <= 4000 else pts[rng.choice(len(pts), 4000, replace=False)]
    best, best_n = None, -1
    for _ in range(iters):
        a, b = sub[rng.choice(len(sub), 2, replace=False)]
        v = b - a; L = np.hypot(*v)
        if L < 10: continue
        nrm = np.array([-v[1], v[0]]) / L
        n_in = (np.abs((sub - a) @ nrm) < tol).sum()
        if n_in > best_n: best, best_n = (a, nrm), n_in
    if best is None:
        inl = np.ones(len(pts), bool)
    else:
        a, nrm = best
        # widen to the full dart width around that line
        dist = np.abs((pts - a) @ nrm)
        inl = dist < max(tol, np.percentile(dist[dist < 4 * tol], 90) if (dist < 4 * tol).any() else tol)
    q = pts[inl]
    mu = q.mean(0)
    _, sv, Vt = np.linalg.svd(q - mu, full_matrices=False)
    d = Vt[0]
    if d[1] < 0: d = -d                             # axis points down the image, toward the board
    elong = sv[0] / max(sv[1], 1e-6)
    return mu, d, elong, inl

def extend_tip(mask, tip, d, band=4.0, gap=30, max_len=150):
    """The thin steel point often shows up as a separate little blob below the barrel.
    Walk on down the dart axis, hopping small gaps, and take the last changed pixel."""
    ys, xs = np.nonzero(mask)
    if not len(xs):
        return tip
    rel = np.c_[xs, ys] - tip
    t = rel @ d
    perp = np.abs(rel @ np.array([-d[1], d[0]]))
    sel = (perp <= band) & (t > 0) & (t <= max_len)
    t = np.sort(t[sel])
    reach = 0.0
    for v in t:
        if v - reach > gap:
            break
        reach = v
    return tip + d * reach

def find_darts(mask, H, max_cands=3):
    """Candidate darts in one camera, best first: list of (tip_px, axis_dir, score)."""
    n, lab, stats, cent = cv2.connectedComponentsWithStats(mask)
    reg = board_region(H, mask.shape, r=172)        # the tip has to be on the scoring area (or close)
    out = []
    for i in range(1, n):
        area = stats[i, cv2.CC_STAT_AREA]
        if area < 150: continue
        ys, xs = np.nonzero(lab == i)
        pts = np.c_[xs, ys].astype(np.float64)
        mu, d, elong, inl = dart_axis(pts)
        if elong > 2.5 and abs(math.degrees(math.atan2(d[0], d[1]))) > 40:
            continue                                # long and lying flat: wire/edge residue, not a dart
        # tip: the far "down" end of the pixels hugging the axis (a shadow that branches off
        # sideways from the tip is ignored)
        t = (pts - mu) @ d
        perp = np.abs((pts - mu) @ np.array([-d[1], d[0]]))
        band = min(np.percentile(perp[inl], 60) + 2, 8)
        near = perp <= band
        tip = pts[np.argmax(np.where(near, t, -1e9))]
        x, y = int(round(tip[0])), int(round(tip[1]))
        on_board = 0 <= y < mask.shape[0] and 0 <= x < mask.shape[1] and reg[y, x] > 0
        if not on_board and math.hypot(*project(np.linalg.inv(H), [tip])[0]) > 200: continue
        sc = area * min(elong, 8)
        group = [(tip, d, sc)]
        # the thin steel point is often a separate faint blob below the barrel; offer the
        # extended tip as an alternative and let the other camera decide which one is right
        ext = extend_tip(mask, tip, d)
        if np.hypot(*(ext - tip)) > 3:
            group.append((ext, d, sc * 0.999))
        out.append(group)
    out.sort(key=lambda g: -g[0][2])
    return [c for g in out[:max_cands] for c in g]

def jacobian(H, p, e=0.5):
    """d(image px)/d(board mm) at board point p."""
    p = np.asarray(p, float)
    a = project(H, [p, p + [e, 0], p + [0, e]])
    return np.c_[(a[1] - a[0]) / e, (a[2] - a[0]) / e]

def fuse(cands_by_cam, Hs, agree_mm=20.0):
    """Pick one candidate per camera so the cameras agree; average their board positions.
    Returns (x_mm, y_mm, used) or None."""
    pts = {c: [project(np.linalg.inv(Hs[c]), [t])[0] for t, _, _ in cands] for c, cands in cands_by_cam.items()}
    cams = [c for c in pts if pts[c]]
    if not cams: return None
    if len(cams) == 1:
        p = pts[cams[0]][0]; return p[0], p[1], {cams[0]: 0}
    c0, c1 = cams[:2]
    s0 = [c[2] / cands_by_cam[c0][0][2] for c in cands_by_cam[c0]]
    s1 = [c[2] / cands_by_cam[c1][0][2] for c in cands_by_cam[c1]]
    pairs = [(s0[i] + s1[j] - 0.02 * np.linalg.norm(a - b), i, j)
             for i, a in enumerate(pts[c0]) for j, b in enumerate(pts[c1])
             if np.linalg.norm(a - b) <= agree_mm]
    if pairs:
        _, i, j = max(pairs)
        # weight each camera by how precisely it sees that spot: tip pixel error (larger along the
        # dart axis than across it) pushed through the local board<-image Jacobian
        infos, wsum = [], np.zeros(2)
        for c, k in ((c0, i), (c1, j)):
            tip, ax, _ = cands_by_cam[c][k]
            Ji = np.linalg.inv(jacobian(Hs[c], pts[c][k]))           # image px -> board mm
            perp = np.array([-ax[1], ax[0]])
            S_img = 4.0 ** 2 * np.outer(ax, ax) + 1.5 ** 2 * np.outer(perp, perp)
            w = 1.0 / np.sqrt(np.linalg.det(Ji @ S_img @ Ji.T))      # 1 / error-ellipse area
            infos.append(w); wsum += w * pts[c][k]
        p = wsum / sum(infos)
        return p[0], p[1], {c0: i, c1: j}
    # cameras disagree: trust the camera whose best blob stands out most from its other blobs
    dom = lambda c: cands_by_cam[c][0][2] / sum(x[2] for x in cands_by_cam[c])
    c = max((c0, c1), key=dom); p = pts[c][0]
    return p[0], p[1], {c: 0, "low_confidence": True}

def score_px(H, tip):
    x, y = project(np.linalg.inv(H), [tip])[0]
    return (x, y), board.score(x, y)


def detect(refs, frames, Hs):
    """refs/frames/Hs: dicts keyed by camera id. refs = frames with no new dart.
    Returns dict(x_mm, y_mm, segment, ring, label, low_confidence, H_after) or None.
    H_after is the board calibration for the new frame (the board may have moved since the
    reference); pass it in as Hs next time, with this frame as the new reference."""
    cands, H_after = {}, {}
    for c in frames:
        m, _, Wf = dart_mask(refs[c], frames[c], Hs[c], return_warp=True)
        cands[c] = find_darts(m, Hs[c])
        H_after[c] = Wf @ Hs[c]
    f = fuse(cands, Hs)
    if not f:
        return {"label": "none", "H_after": H_after, "candidates": cands, "found": False}
    x, y, used = f
    seg, ring = board.score(x, y)
    return {"x_mm": float(x), "y_mm": float(y), "segment": seg, "ring": ring,
            "label": board.label(seg, ring), "low_confidence": bool(used.get("low_confidence")),
            "candidates": cands, "H_after": H_after, "found": True}
