"""Board geometry + synthetic top-down template."""
import math, numpy as np, cv2

SEGMENTS = [20, 1, 18, 4, 13, 6, 10, 15, 2, 17, 3, 19, 7, 16, 8, 11, 14, 9, 12, 5]
R_BULLSEYE, R_BULL = 6.35, 15.9
R_TRIPLE_IN, R_TRIPLE_OUT = 99.0, 107.0
R_DOUBLE_IN, R_DOUBLE_OUT = 162.0, 170.0

def score(x, y):
    """Board mm coords: origin bull, x right, y DOWN, 20 at top. Returns (segment, ring)."""
    r = math.hypot(x, y)
    if r <= R_BULLSEYE: return 25, "bullseye"
    if r <= R_BULL: return 25, "bull"
    if r > R_DOUBLE_OUT: return 0, "miss"
    ang = (math.degrees(math.atan2(x, -y)) + 9) % 360     # 0 = up, clockwise
    seg = SEGMENTS[int(ang // 18)]
    if R_TRIPLE_IN <= r <= R_TRIPLE_OUT: return seg, "triple"
    if r >= R_DOUBLE_IN: return seg, "double"
    return seg, "single"

def label(seg, ring):
    if ring == "miss": return "MISS"
    if ring == "bullseye": return "BULLSEYE"
    if ring == "bull": return "BULL"
    return {"single": "S", "double": "D", "triple": "T"}[ring] + str(seg)

def template(s=2.0, R=185, dark=40, light=200, red=90, green=80, outside=25):
    """Grayscale top-down board at s px/mm, centre at (R*s, R*s)."""
    n = int(2 * R * s); c = R * s
    yy, xx = np.mgrid[0:n, 0:n].astype(np.float32)
    x = (xx - c) / s; y = (yy - c) / s
    r = np.hypot(x, y)
    ang = (np.degrees(np.arctan2(x, -y)) + 9) % 360
    idx = (ang // 18).astype(int)
    darkseg = (idx % 2 == 0)                      # 20 is a dark segment
    img = np.where(darkseg, dark, light).astype(np.float32)
    ringc = np.where(darkseg, red, green)
    img = np.where(((r >= R_TRIPLE_IN) & (r <= R_TRIPLE_OUT)) | ((r >= R_DOUBLE_IN) & (r <= R_DOUBLE_OUT)), ringc, img)
    img = np.where(r <= R_BULL, green, img)
    img = np.where(r <= R_BULLSEYE, red, img)
    img = np.where(r > R_DOUBLE_OUT, outside, img)
    return img.astype(np.float32), c
