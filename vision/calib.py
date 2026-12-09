"""Automatic board calibration: homography from board mm -> image pixels.

No clicking: rings are found by colour, then the fit is refined against a synthetic
top-down dartboard with ECC. The only hint needed is roughly where the "20" is,
because the board pattern repeats every 36 degrees.
"""
import math
import numpy as np
import cv2

from . import board

def colour_masks(img):
    hsv = cv2.cvtColor(img, cv2.COLOR_BGR2HSV)
    h, s, v = cv2.split(hsv)
    red = ((h < 10) | (h > 170)) & (s > 90) & (v > 50)
    green = (h > 45) & (h < 90) & (s > 70) & (v > 30)
    return red, green

def ring_mask(img):
    red, green = colour_masks(img)
    m = ((red | green) * 255).astype(np.uint8)
    return cv2.morphologyEx(m, cv2.MORPH_CLOSE, np.ones((9, 9), np.uint8))

def fit_outer(cnts, shape, margin=4):
    """Ellipse through the outside of the ring pieces. Points on the image border are dropped,
    so a board that runs off the edge of the frame still fits correctly."""
    hull = cv2.convexHull(np.vstack(cnts))[:, 0, :].astype(np.float64)
    pts = []
    for a, b in zip(hull, np.roll(hull, -1, axis=0)):
        n = max(int(np.hypot(*(b - a)) / 4), 1)
        pts.append(a + (b - a) * np.linspace(0, 1, n, endpoint=False)[:, None])
    pts = np.vstack(pts)
    h, w = shape[:2]
    keep = (pts[:, 0] > margin) & (pts[:, 0] < w - 1 - margin) & (pts[:, 1] > margin) & (pts[:, 1] < h - 1 - margin)
    if keep.sum() >= 20:
        pts = pts[keep]
    pts = pts.astype(np.float32)
    # RANSAC: stray coloured things in the background can pull the hull out of shape
    rng = np.random.default_rng(0)
    best, best_in = None, None
    for _ in range(300):
        sample = pts[rng.choice(len(pts), 6, replace=False)]
        try:
            (cx, cy), (w, h), a = cv2.fitEllipse(sample)
        except cv2.error:
            continue
        if not (w > 50 and h > 20 and np.isfinite([cx, cy, w, h]).all()):
            continue
        ta = math.radians(a)
        dx, dy = pts[:, 0] - cx, pts[:, 1] - cy
        u = dx * math.cos(ta) + dy * math.sin(ta); v = -dx * math.sin(ta) + dy * math.cos(ta)
        r = np.hypot(u / (w / 2), v / (h / 2))
        inl = np.abs(r - 1) < 0.02
        if best_in is None or inl.sum() > best_in.sum():
            best, best_in = (cx, cy, w, h, a), inl
    if best_in is not None and best_in.sum() >= 0.5 * len(pts):
        pts = pts[best_in]
    return cv2.fitEllipse(pts)

def initial_guess(img, hint_deg, drop=None):
    """Rough board->image homography from the coloured rings: outer double ring ellipse + bull blob,
    rectified with the pole/polar trick so perspective is mostly right from the start."""
    m = ring_mask(img)
    cnts, _ = cv2.findContours(m, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_NONE)
    cnts = sorted([c for c in cnts if cv2.contourArea(c) > 300], key=cv2.contourArea, reverse=True)
    if drop is not None:            # leave one blob out (something coloured that isn't the board)
        cnts = cnts[:drop] + cnts[drop + 1:]
    big = max(cv2.contourArea(c) for c in cnts)
    use = [c for c in cnts if cv2.contourArea(c) > 0.15 * big]      # big ring pieces only
    if big > 0.5 * sum(cv2.contourArea(c) for c in use):
        use = [max(cnts, key=cv2.contourArea)]   # rings came out as one piece: start from that alone
    for _ in range(4):
        (cx, cy), (w, h), a = fit_outer(use, img.shape)
        ta = math.radians(a)
        def nrad(c):
            mx, my = c[:, 0, :].mean(0) - (cx, cy)
            u = mx * math.cos(ta) + my * math.sin(ta); v = -mx * math.sin(ta) + my * math.cos(ta)
            return math.hypot(u / (w / 2), v / (h / 2))
        use = [c for c in cnts if nrad(c) < 1.12]
    (cx, cy), (w, h), a = fit_outer(use, img.shape)
    ta = math.radians(a)
    # bull = biggest coloured blob near the middle
    red, green = colour_masks(img)
    def two_tone(c):        # the bull is the only blob with red inside green
        mk = np.zeros(red.shape, np.uint8); cv2.drawContours(mk, [c], -1, 1, -1)
        n = mk.sum(); fr = (red & (mk > 0)).sum() / n; fg = (green & (mk > 0)).sum() / n
        solid = cv2.contourArea(c) / max(cv2.contourArea(cv2.convexHull(c)), 1)
        return fr > 0.03 and fg > 0.3 and solid > 0.85
    inner = [c for c in cnts if nrad(c) < 0.6 and two_tone(c)]
    bull = max(inner, key=cv2.contourArea)
    p = np.array([*bull[:, 0, :].mean(0), 1.0])
    # conic matrix of the outer-double ellipse
    ca, sa, A2, B2 = math.cos(ta), math.sin(ta), (w / 2) ** 2, (h / 2) ** 2
    Q = np.array([[ca * ca / A2 + sa * sa / B2, ca * sa * (1 / A2 - 1 / B2)],
                  [ca * sa * (1 / A2 - 1 / B2), sa * sa / A2 + ca * ca / B2]])
    T = np.array([[1, 0, -cx], [0, 1, -cy], [0, 0, 1.0]])
    C = T.T @ np.block([[Q, np.zeros((2, 1))], [np.zeros((1, 2)), -np.ones((1, 1))]]) @ T
    # polar of the bull image = image of the line at infinity -> remove projective part
    l = C @ p; l = l / l[2]
    Hp = np.array([[1, 0, 0], [0, 1, 0], [l[0], l[1], l[2]]])
    Hp = Hp / np.linalg.norm(Hp[2])                     # keep numbers sane
    Ci = np.linalg.inv(Hp)
    C2 = Ci.T @ C @ Ci
    q = Hp @ p; q = q / q[2]                              # centre of the rectified ellipse
    Tq = np.array([[1, 0, q[0]], [0, 1, q[1]], [0, 0, 1.0]])
    C3 = Tq.T @ C2 @ Tq                                   # centred conic: [[M,0],[0,-k]]
    M = C3[:2, :2] / -C3[2, 2]
    ev, V = np.linalg.eigh(M)
    if ev.min() <= 0: raise RuntimeError("calibration: ellipse rectification failed")
    Aff = np.diag(np.sqrt(ev)) @ V.T * board.R_DOUBLE_OUT  # rectified px -> board mm (up to rotation)
    B = np.eye(3); B[:2, :2] = Aff
    G = B @ np.linalg.inv(Tq) @ Hp                        # image -> board (unrotated)
    # make sure we didn't build a mirror image (seen from the front, numbers run clockwise)
    pb = np.array([p[0], p[1]])
    a0, ax, ay = project(G, [pb, pb + [5, 0], pb + [0, 5]])
    u, v = ax - a0, ay - a0
    if u[0] * v[1] - u[1] * v[0] < 0:
        G = np.diag([-1.0, 1, 1]) @ G
    best = None
    for th in np.radians(np.arange(0, 360, 0.5)):
        R = np.array([[math.cos(th), -math.sin(th), 0], [math.sin(th), math.cos(th), 0], [0, 0, 1]])
        H = np.linalg.inv(R @ G)
        v = project(H, [[0, 0], [0, -100]])
        d = v[1] - v[0]
        err = abs(((math.degrees(math.atan2(d[1], d[0])) - hint_deg) + 180) % 360 - 180)
        if best is None or err < best[0]: best = (err, H)
    H = best[1] / best[1][2, 2]
    return H   # board mm -> image px

def to_gray(img):
    g = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY).astype(np.float32)
    return g

def rotation_search(img, H, hint_pt, span=180, step=1.0, return_score=False):
    """Board rotation is only known roughly from the hint; pick the best-correlating rotation."""
    s = 1.0; tmpl, c = board.template(s=s)
    T = np.array([[1 / s, 0, -c / s], [0, 1 / s, -c / s], [0, 0, 1]])
    g = cv2.GaussianBlur(to_gray(img), (0, 0), 2)
    r = np.hypot(*np.mgrid[0:tmpl.shape[0], 0:tmpl.shape[1]] - c) < board.R_DOUBLE_OUT * s
    res = []
    for d in np.arange(-span, span, step):
        th = math.radians(d)
        R = np.array([[math.cos(th), -math.sin(th), 0], [math.sin(th), math.cos(th), 0], [0, 0, 1]])
        Hr = H @ R
        w = cv2.warpPerspective(g, Hr @ T, tmpl.shape[::-1], flags=cv2.INTER_LINEAR | cv2.WARP_INVERSE_MAP)
        cc = np.corrcoef(w[r], tmpl[r])[0, 1]
        res.append((cc, Hr))
    # the colour pattern repeats every 36 deg; among the equally good fits,
    # take the one that puts the 20 nearest the hint point
    top = max(r[0] for r in res)
    n = len(res)
    peaks = [res[i] for i in range(n) if res[i][0] > 0.8 * top and res[i][0] >= res[i - 1][0] and res[i][0] >= res[(i + 1) % n][0]]
    best = min(peaks, key=lambda r: np.linalg.norm(project(r[1], [[0, -185]])[0] - hint_pt))
    return (best[1], best[0]) if return_score else best[1]

def rot(deg):
    t = math.radians(deg)
    return np.array([[math.cos(t), -math.sin(t), 0], [math.sin(t), math.cos(t), 0], [0, 0, 1.0]])

def pick_20(H, hint_pt):
    """The board looks identical every 36 deg; choose the turn that puts the 20 by the hint."""
    return min((H @ rot(36 * k) for k in range(10)),
               key=lambda Hk: np.linalg.norm(project(Hk, [[0, -185]])[0] - hint_pt))

def refine(img, H, scales=((0.5, 2.0), (1.0, 3.0))):
    """ECC homography refinement, coarse to fine. scales = (image scale, template px/mm)."""
    g_full = to_gray(img)
    for k, (isc, s) in enumerate(scales):
        g = cv2.resize(g_full, None, fx=isc, fy=isc, interpolation=cv2.INTER_AREA)
        g = cv2.GaussianBlur(g, (0, 0), 1.5 if isc < 1 else 2.0).astype(np.float32)
        tmpl, c = board.template(s=s)
        tmpl = cv2.GaussianBlur(tmpl, (0, 0), 1.5).astype(np.float32)
        T = np.array([[1 / s, 0, -c / s], [0, 1 / s, -c / s], [0, 0, 1]])        # template px -> mm
        S = np.diag([isc, isc, 1.0])
        W = (S @ H @ T).astype(np.float32)
        mask = (np.hypot(*np.mgrid[0:tmpl.shape[0], 0:tmpl.shape[1]] - c) < board.R_DOUBLE_OUT * s * 1.04).astype(np.uint8)
        crit = (cv2.TERM_CRITERIA_EPS | cv2.TERM_CRITERIA_COUNT, 200, 1e-6)
        imask = cv2.warpPerspective(mask * 255, W.astype(np.float64), (g.shape[1], g.shape[0]), flags=cv2.INTER_NEAREST)
        imask = cv2.dilate(imask, np.ones((15, 15), np.uint8))
        cc, W = cv2.findTransformECC(tmpl, g, W, cv2.MOTION_HOMOGRAPHY, crit, imask, 5)
        H = np.linalg.inv(S) @ W.astype(np.float64) @ np.linalg.inv(T)
        H /= H[2, 2]
    return H, cc

def project(H, pts):
    p = cv2.perspectiveTransform(np.asarray(pts, np.float64).reshape(-1, 1, 2), H)
    return p.reshape(-1, 2)

def draw_overlay(img, H, color=(0, 255, 255)):
    out = img.copy()
    for r in (board.R_BULLSEYE, board.R_BULL, board.R_TRIPLE_IN, board.R_TRIPLE_OUT, board.R_DOUBLE_IN, board.R_DOUBLE_OUT):
        t = np.linspace(0, 2 * np.pi, 360)
        p = project(H, np.c_[r * np.cos(t), r * np.sin(t)]).astype(np.int32)
        cv2.polylines(out, [p], True, color, 2)
    for i in range(20):
        a = math.radians(i * 18 - 9)
        p = project(H, [[board.R_BULL * math.sin(a), -board.R_BULL * math.cos(a)], [board.R_DOUBLE_OUT * math.sin(a), -board.R_DOUBLE_OUT * math.cos(a)]]).astype(int)
        cv2.line(out, tuple(p[0]), tuple(p[1]), color, 2)
    p = project(H, [[0, -185]])[0].astype(int)
    cv2.putText(out, "20", tuple(p), cv2.FONT_HERSHEY_SIMPLEX, 1.6, (0, 0, 255), 4)
    return out


def calibrate(img, twenty_px):
    """Full automatic calibration from one clean frame.
    twenty_px: rough image position (x, y) of the printed "20" (may be off-frame).
    Returns (H board-mm -> image-px, correlation score 0..1)."""
    hint = np.asarray(twenty_px, float)
    bx, by = img.shape[1] / 2, img.shape[0] / 2
    hint_deg = math.degrees(math.atan2(hint[1] - by, hint[0] - bx))

    def rough(drop=None):
        try:
            return rotation_search(img, initial_guess(img, hint_deg, drop), hint, return_score=True)
        except (cv2.error, RuntimeError, ValueError):
            return None, -1.0

    H0, c0 = rough()
    H, cc = refine(img, H0) if H0 is not None else (None, -1.0)
    if cc < 0.75:
        # something else red/green in view (a light, a box) probably threw off the ring fit:
        # leave out each of the larger blobs in turn, keep the best rough fit, and refine that
        print("  first fit looked poor; retrying without stray coloured blobs (can take a minute or two)...", flush=True)
        tries = [rough(k) for k in range(12)]
        Hk, ck = max(tries, key=lambda t: t[1])
        if Hk is not None and ck > c0:
            Hr, cr = refine(img, Hk)
            if cr > cc:
                H, cc = Hr, cr
    if H is None:
        raise RuntimeError("calibration failed: board not found")
    return pick_20(H, hint), cc

def recheck(img, H):
    """Cheap re-fit from a previous calibration (board/camera nudged)."""
    return refine(img, H)
