"""Gesichter als Strich-Primitive (Port von onoda/src/stick/Face.ts).

Koordinaten: Gesichts-Canvas 512 x 512 (wie three.js), wird in draw.py auf die Kopfkugel gemappt.
Primitive:
  ("line", [(x, y), ...], breite_px, farbe, geschlossen)
  ("fill", [(x, y), ...], farbe, kontur_px)      kontur_px = 0 -> ohne Kontur
  ("dot",  (x, y), radius_px, farbe)
"""
import math

MOODS = [
    "neutral", "happy", "laugh", "smug", "sly", "shock", "scared", "angry", "sad", "worry",
    "tired", "determined", "suspicious", "proud", "cry", "closed", "puzzled", "bored",
    "wink", "grin", "hype", "ooh", "cringe", "dead", "love", "starstruck", "cheeky", "wtf", "rage", "cool",
]
BROWS = {
    "neutral": (0, 0), "happy": (-8, -6), "laugh": (-10, -8), "smug": (6, -6), "sly": (10, -6),
    "shock": (-26, -20), "scared": (-22, 6), "angry": (22, -10), "sad": (-18, 10), "worry": (-18, 8),
    "tired": (-4, 8), "determined": (16, -6), "suspicious": (14, -2), "proud": (6, -8), "cry": (-20, 10),
    "closed": (0, 0), "puzzled": (0, 0), "bored": (2, 6),
    "wink": (-10, -14), "grin": (-12, -8), "hype": (-22, -18), "ooh": (-14, -10), "cringe": (16, 10),
    "dead": (-6, 6), "love": (-14, -10), "starstruck": (-20, -16), "cheeky": (-10, -8), "wtf": (0, 0),
    "rage": (28, -14), "cool": (4, -6),
}

def q2(a, c, b, n=10):
    return [(a[0] * (1 - t) ** 2 + c[0] * 2 * t * (1 - t) + b[0] * t * t, a[1] * (1 - t) ** 2 + c[1] * 2 * t * (1 - t) + b[1] * t * t) for t in (i / n for i in range(n + 1))]
def ell(x, y, rx, ry, n=18): return [(x + rx * math.cos(2 * math.pi * i / n), y + ry * math.sin(2 * math.pi * i / n)) for i in range(n)]

def face_prims(mood="neutral", blink=False, mouth=0.0, look=(0, 0), stubble=False, age=0, nose=True, blush=False, tears=False, sweat=False,
               ink="2b1d16", eye_highlight=False, mouth_dark="3a1218", eyes="dark",
               mustache=False, muttonchops=False, beard=False, goatee=False, freckles=False, scar=False, eyelashes=False, facial_hair_color="5e4c3a"):
    P = []; m = mood; closed = blink or m == "closed"
    lx, ly = look[0] * 14, look[1] * 10
    # Bartschatten + Stoppeln (unter allem anderen)
    if stubble:
        sh = q2((120, 300), (256, 520), (392, 300), 14) + q2((392, 300), (330, 345), (256, 340), 6)[1:] + q2((256, 340), (182, 345), (120, 300), 6)[1:]
        P.append(("fill", sh, ("8a8ca4", 0.42), 0))
        sd = [7]
        def R():
            sd[0] = (sd[0] * 16807) % 2147483647; return sd[0] / 2147483647
        for i in range(520):
            a = R() * math.pi; rr = 40 + R() * 105; x = 256 + math.cos(a) * rr * 1.2; y = 318 + math.sin(a) * rr * 0.8; r = 2 + R() * 1.6
            if y > 296 and math.hypot(x - 262, y - 362) > 34 and i % 2 == 0: P.append(("dot", (x, y), r * 1.3, "19191f"))
    if age:
        for k in range(age): P.append(("line", q2((200, 140 - k * 12), (256, 132 - k * 12), (312, 140 - k * 12), 8), 4, "6a5a52", False))
    if blush:
        for x, y in ((160, 300), (352, 300)): P.append(("fill", ell(x, y, 30, 16), ("ff6e78", 0.35), 0))
    if beard:
        bd = (
            q2((132, 275), (256, 465), (380, 275), 16)
            + q2((380, 275), (326, 332), (256, 326), 8)[1:]
            + q2((256, 326), (186, 332), (132, 275), 8)[1:]
        )
        P.append(("fill", bd, facial_hair_color, 7))
    if goatee:
        gt = q2((212, 365), (256, 452), (300, 365), 10) + q2((300, 365), (256, 386), (212, 365), 6)[1:]
        P.append(("fill", gt, facial_hair_color, 6))
    # Augen
    for idx_e, (x, y) in enumerate(((196, 236), (316, 236))):
        if m == "cool":
            continue
        if closed:
            P.append(("line", q2((x - 22, y + 4), (x, y + 14), (x + 22, y + 4)), 11, ink, False)); continue
        if m == "wink" and idx_e == 1:
            P.append(("line", [(x - 22, y - 10), (x + 16, y + 2), (x - 22, y + 14)], 11, ink, False)); continue
        if m == "cringe":
            s = 1 if idx_e == 0 else -1
            P.append(("line", [(x - 20 * s, y - 14), (x + 16 * s, y + 2), (x - 20 * s, y + 16)], 11, ink, False)); continue
        if m == "dead":
            P.append(("line", [(x - 18, y - 18), (x + 18, y + 18)], 11, ink, False))
            P.append(("line", [(x + 18, y - 18), (x - 18, y + 18)], 11, ink, False)); continue
        if m == "love":
            ht = [(x, y + 22), (x - 24, y - 2), (x - 18, y - 20), (x, y - 10), (x + 18, y - 20), (x + 24, y - 2)]
            P.append(("fill", ht, "e63946", 6)); continue
        if m == "starstruck":
            st_pts = []
            for k in range(10):
                ang = -math.pi / 2 + k * math.pi / 5
                rr = 26 if k % 2 == 0 else 11
                st_pts.append((x + rr * math.cos(ang), y + rr * math.sin(ang)))
            P.append(("fill", st_pts, "ffd23f", 6)); continue
        if m in ("happy", "laugh"):
            P.append(("line", q2((x - 24, y + 8), (x, y - 22), (x + 24, y + 8)), 11, ink, False)); continue
        if m in ("shock", "scared", "rage") or (m == "wtf" and idx_e == 0):
            P.append(("fill", ell(x, y, 30, 34), "ffffff", 8))
            pr_dot = 7.5 if m == "rage" else 10
            P.append(("dot", (x + lx * 0.6, y + ly * 0.6), pr_dot, ink)); continue
        if m == "wtf" and idx_e == 1:
            P.append(("fill", ell(x + lx, y + ly, 16, 10), ink, 0))
            P.append(("line", [(x - 24, y - 10), (x + 24, y - 10)], 9, ink, False)); continue
        if m == "hype":
            P.append(("fill", ell(x + lx, y + ly, 19, 25), ink, 0))
            P.append(("dot", (x + lx + 6, y + ly - 9), 6.5, "ffffff"))
            P.append(("dot", (x + lx - 5, y + ly + 7), 3.0, "ffffff")); continue
        sq = 0.42 if m == "bored" else 0.55 if m in ("suspicious", "sly", "smug") else 0.6 if m == "tired" else 0.8 if m in ("determined", "angry") else 1.0
        if eyes == "white":   # weisse Augen mit Pupille (zweite Referenz)
            P.append(("fill", ell(x, y, 27, 30 * max(0.55, sq)), "ffffff", 7)); P.append(("fill", ell(x + lx * 0.8, y + ly * 0.8 + 3, 11, 12 * max(0.6, sq)), ink, 0))
            if sq < 0.7: P.append(("fill", [(x - 30, y - 32), (x + 30, y - 32), (x + 30, y - 30 * sq + 6), (x - 30, y - 30 * sq + 6)], "f4efe6", 0)); P.append(("line", [(x - 28, y - 30 * sq + 6), (x + 28, y - 30 * sq + 6)], 7, ink, False))
            continue
        P.append(("fill", ell(x + lx, y + ly, 15, 21 * sq), ink, 0))
        if eye_highlight or m in ("wink", "grin", "cheeky"): P.append(("dot", (x + lx + 5, y + ly - 7 * sq), 4.5, "ffffff"))
        if m == "tired": P.append(("line", q2((x - 20, y + 26), (x, y + 34), (x + 20, y + 26)), 6, ink, False))
        if sq < 0.7: P.append(("line", [(x - 24, y - 12), (x + 24, y - 14)], 9, ink, False))
    if m == "cool":
        # Coole Sonnenbrille direkt im Gesicht
        P.append(("fill", [(152, 212), (242, 212), (234, 262), (162, 262)], "181a20", 7))
        P.append(("fill", [(270, 212), (360, 212), (350, 262), (278, 262)], "181a20", 7))
        P.append(("line", [(242, 224), (270, 224)], 9, ink, False))
        P.append(("line", [(172, 224), (192, 246)], 5, "ffffff", False))
        P.append(("line", [(290, 224), (310, 246)], 5, "ffffff", False))
    bi, bo = BROWS.get(m, (0, 0))
    if m in ("puzzled", "wtf"):
        brs = ((196, -30, -22), (316, 8, 12))
    elif m == "wink":
        brs = ((196, -18, -14), (316, -2, 4))
    else:
        brs = ((196, bo, bi), (316, bi, bo))
    for x, l, r in brs: P.append(("line", q2((x - 32, 188 + l), (x, 176 + (l + r) / 2), (x + 32, 188 + r)), 13, ink, False))
    if nose: P.append(("line", [(286, 252), (296, 312), (276, 316)], 8, ink, False))
    mo = max(0.0, min(1.0, mouth)); mx, my = 262, 362
    if m in ("shock", "scared"): P.append(("fill", ell(mx, my + 8, 22 + mo * 6, 30 + mo * 12), mouth_dark, 8))
    elif m == "ooh":
        P.append(("fill", ell(mx, my + 8, 15 + mo * 5, 19 + mo * 6), mouth_dark, 8))
    elif m == "grin":
        lip = q2((mx - 50, my - 8), (mx, my - 4), (mx + 48, my - 10), 8) + q2((mx + 48, my - 10), (mx, my + 38), (mx - 50, my - 8), 10)[1:]
        P.append(("fill", lip, "ffffff", 8))
    elif m == "hype" or m == "starstruck":
        lip = q2((mx - 52, my - 10), (mx, my - 6), (mx + 50, my - 12), 8) + q2((mx + 50, my - 12), (mx, my + 56), (mx - 52, my - 10), 10)[1:]
        P.append(("fill", lip, mouth_dark, 8))
        P.append(("fill", ell(mx, my + 24, 22, 11), "e05a68", 0))
    elif m == "rage":
        lip = [(mx - 44, my - 6), (mx + 44, my - 6), (mx + 38, my + 34), (mx - 38, my + 34)]
        P.append(("fill", lip, mouth_dark, 8))
        P.append(("fill", [(mx - 38, my - 4), (mx + 38, my - 4), (mx + 36, my + 8), (mx - 36, my + 8)], "ffffff", 0))
    elif m == "cringe":
        P.append(("line", [(mx - 40, my + 8), (mx - 20, my - 6), (mx, my + 8), (mx + 20, my - 6), (mx + 40, my + 8)], 10, ink, False))
    elif m == "wtf":
        P.append(("line", [(mx - 36, my + 6), (mx - 12, my - 4), (mx + 14, my + 8), (mx + 38, my - 6)], 10, ink, False))
    elif m in ("cheeky", "dead"):
        P.append(("line", q2((mx - 42, my - 4), (mx, my + 16), (mx + 40, my - 8)), 10, ink, False))
        tng = q2((mx + 6, my + 6), (mx + 26, my + 46), (mx + 38, my + 2), 8)
        P.append(("fill", tng, "ef6f7c", 7))
    elif m == "laugh" or mo > 0.15:
        lip = q2((mx - 46, my - 6), (mx, my - 2), (mx + 44, my - 10), 8) + q2((mx + 44, my - 10), (mx + 6, my + 30 + mo * 30 + (20 if m == "laugh" else 0)), (mx - 46, my - 6), 10)[1:]
        P.append(("fill", lip, mouth_dark, 8)); P.append(("fill", ell(mx, my + 10 + mo * 14, 14, 5 + mo * 5), "d8606a", 0))
    elif m in ("happy", "proud", "love"): P.append(("line", q2((mx - 44, my - 8), (mx, my + 32), (mx + 42, my - 10)), 10, ink, False))
    elif m in ("smug", "sly", "wink", "cool"): P.append(("line", q2((mx - 46, my - 10), (mx - 10, my + 18), (mx + 42, my - 8)), 10, ink, False))
    elif m in ("sad", "cry", "angry", "worry"): P.append(("line", q2((mx - 34, my + 12), (mx, my - 12), (mx + 34, my + 10)), 10, ink, False))
    elif m == "puzzled": P.append(("line", [(mx - 30, my + 6), (mx + 30, my - 6)], 10, ink, False))
    elif m == "bored": P.append(("line", [(mx - 26, my + 2), (mx + 26, my + 2)], 10, ink, False))
    elif m == "determined": P.append(("line", [(mx - 32, my), (mx + 32, my - 2)], 10, ink, False))
    else: P.append(("line", q2((mx - 30, my), (mx, my + 8), (mx + 30, my - 2)), 10, ink, False))
    if tears or m == "cry":
        for x, y in ((178, 270), (334, 270)): P.append(("fill", q2((x, y), (x + 14, y + 40), (x, y + 52), 6) + q2((x, y + 52), (x - 14, y + 40), (x, y), 6)[1:], "7cc6f2", 5))
    if sweat: P.append(("fill", q2((400, 160), (420, 200), (400, 214), 6) + q2((400, 214), (380, 200), (400, 160), 6)[1:], "9fd3f5", 5))
    if freckles:
        for sx in (-1, 1):
            for dx, dy in ((-18, 0), (0, -7), (16, 4)):
                P.append(("dot", (256 + sx * 100 + dx, 286 + dy), 3.6, "b87a56"))
    if scar:
        P.append(("line", [(328, 175), (366, 290)], 7, "a85652", False))
        for sy in (202, 232, 262):
            P.append(("line", [(328 + (sy - 175) * 0.33 - 8, sy + 2), (328 + (sy - 175) * 0.33 + 8, sy - 2)], 4, "a85652", False))
    if eyelashes:
        for sx, ex in ((-1, 172), (1, 340)):
            P.append(("line", [(ex, 224), (ex + sx * 18, 210)], 6, ink, False))
            P.append(("line", [(ex + sx * 4, 234), (ex + sx * 20, 226)], 5, ink, False))
    if muttonchops:
        for side in (-1, 1):
            cx = 256 + side * 136
            chop = q2((cx, 250), (cx + side * 26, 330), (cx - side * 18, 405), 8) + q2((cx - side * 18, 405), (cx - side * 46, 365), (cx - side * 22, 275), 8)[1:]
            P.append(("fill", chop, facial_hair_color, 6))
    if mustache:
        must = (
            q2((256, 318), (210, 312), (170, 352), 8)
            + q2((170, 352), (215, 366), (256, 346), 8)[1:]
            + q2((256, 346), (297, 366), (342, 352), 8)[1:]
            + q2((342, 352), (302, 312), (256, 318), 8)[1:]
        )
        P.append(("fill", must, facial_hair_color, 6))
    return P
