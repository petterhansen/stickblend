"""Video-zu-Stickman Motion-Capture-Retargeter fuer stickblend (COCO-17 Keypoints -> character.pose_frame).

Unterstuetzt volle 360-Grad-Koerperorientierungen (Stehen, tiefes Vorbeugen, waagerechte Boden-Moves wie Worm,
Handstand/Breakdance kopfueber) ohne Zuckungen dank:
- L/R-Gelenk-Unswap & Median-Despike gegen YOLO-Ausreisser bei Drehungen/Ueberkopf-Moves
- zeitlich kontinuierlicher 3D-Torso-Quaternion-Sequenz (keine 180-Grad-Sprungstellen, Hemisphaeren-Kontinuitaet)
- 2-Bone-Bein-IK auf exakte Knoechelhoehe & Ganzkoerper-Boden-Grounding

Nutzung:
    from stickblend import mocap
    seq = mocap.load("pfad/zu/pose.json")
    rigw = mocap.rig_at(seq, spec, t, base_pos=(0, 0, 0), base_yaw=0.0)
"""
import json, math
import numpy as np
from mathutils import Vector, Quaternion, Euler, Matrix
from . import rig as rigmod

# COCO-17 Indizes
NOSE, L_EYE, R_EYE, L_EAR, R_EAR = 0, 1, 2, 3, 4
L_SH, R_SH, L_EL, R_EL, L_WR, R_WR = 5, 6, 7, 8, 9, 10
L_HP, R_HP, L_KN, R_KN, L_AN, R_AN = 11, 12, 13, 14, 15, 16
_LR_PAIRS = ((L_SH, R_SH), (L_EL, R_EL), (L_WR, R_WR), (L_HP, R_HP), (L_KN, R_KN), (L_AN, R_AN))


def _gauss_smooth(arr, sigma=1.8):
    if sigma <= 0.0 or len(arr) < 3:
        return arr.copy()
    r = max(1, int(math.ceil(3.0 * sigma)))
    x = np.arange(-r, r + 1, dtype=np.float64)
    k = np.exp(-0.5 * (x / sigma) ** 2)
    k /= k.sum()
    pad = np.pad(arr, [(r, r)] + [(0, 0)] * (arr.ndim - 1), mode="edge")
    out = np.zeros_like(arr, dtype=np.float64)
    for i in range(len(k)):
        out += k[i] * pad[i:i + len(arr)]
    return out


def _median_despike(xy, radius=2, thresh_px=80.0):
    """Ersetzt 1- bis 2-Frame-Ausreisser durch den lokalen Median, ohne echte schnelle Bewegungen abzuflachen."""
    n = len(xy)
    if n < 2 * radius + 1:
        return xy
    out = xy.copy()
    pad = np.pad(xy, [(radius, radius), (0, 0), (0, 0)], mode="edge")
    win = np.stack([pad[i:i + n] for i in range(2 * radius + 1)], axis=0)
    med = np.median(win, axis=0)
    dist = np.linalg.norm(xy - med, axis=2)
    bad = dist > thresh_px
    out[bad] = med[bad]
    return out


def _unswap_lr(xy, cf):
    """Korrigiert kurzzeitige Links/Rechts-Verwechslungen von YOLO bei Drehungen & Breakdance."""
    out = xy.copy()
    n = len(out)
    for f in range(1, n):
        for l_i, r_i in _LR_PAIRS:
            d_keep = (np.linalg.norm(out[f, l_i] - out[f - 1, l_i]) +
                      np.linalg.norm(out[f, r_i] - out[f - 1, r_i]))
            d_swap = (np.linalg.norm(out[f, r_i] - out[f - 1, l_i]) +
                      np.linalg.norm(out[f, l_i] - out[f - 1, r_i]))
            if d_swap + 20.0 < d_keep * 0.65:
                tmp = out[f, l_i].copy()
                out[f, l_i] = out[f, r_i]
                out[f, r_i] = tmp
    return out


def _interp_missing(xy, cf, min_conf=0.22):
    """Interpoliert unsichere/verdeckte Gelenke linear ueber die Zeit."""
    n = len(xy)
    out = xy.copy()
    ts = np.arange(n, dtype=np.float64)
    for j in range(xy.shape[1]):
        ok = cf[:, j] >= min_conf
        if ok.sum() >= 2:
            for c in (0, 1):
                out[:, j, c] = np.interp(ts, ts[ok], xy[ok, j, c])
        elif ok.sum() == 1:
            out[:, j, :] = xy[ok, j, :][0]
    return out


def _build_continuous_torso_quats(xy, sh_c, hp_c, torso_px_arr, ref_torso_px, yaw_arr, sigma_q):
    """Berechnet eine zeitlich glatte, sprungfreie 3D-Torso-Quaternion-Sequenz (N, 4) [w, x, y, z]."""
    n = len(xy)
    qs = np.zeros((n, 4), dtype=np.float64)
    prev_x = Vector((1.0, 0.0, 0.0))
    prev_q = Quaternion((1.0, 0.0, 0.0, 0.0))

    for f in range(n):
        t_scale = max(25.0, ref_torso_px)
        tx = (sh_c[f, 0] - hp_c[f, 0]) / t_scale
        ty = -(sh_c[f, 1] - hp_c[f, 1]) / t_scale
        t2 = math.hypot(tx, ty)
        yv = float(yaw_arr[f])
        ref_fwd = Vector((math.sin(yv), 0.0, math.cos(yv)))

        # Vorbeuge-Anteil in Z, wenn der Torso in 2D verkuerzt ist
        if t2 < 0.96:
            tz = math.sqrt(max(0.0, 1.0 - t2 * t2)) * 0.85
            up = Vector((tx, ty, 0.0)) + ref_fwd * tz
        else:
            up = Vector((tx, ty, 0.0))
        if up.length < 1e-4:
            up = Vector((0.0, 1.0, 0.0))
        else:
            up.normalize()

        # Stetige Seitenachse x_left: aus Schulter-Hinweis + vorherigem x_left (keine harten Branch-Flips!)
        sh_2d = Vector((xy[f, L_SH, 0] - xy[f, R_SH, 0], -(xy[f, L_SH, 1] - xy[f, R_SH, 1]), 0.0))
        x_yaw = up.cross(ref_fwd)
        x_prev_proj = prev_x - up * prev_x.dot(up)
        if x_prev_proj.length > 1e-4:
            x_prev_proj.normalize()
        else:
            x_prev_proj = Vector((1.0, 0.0, 0.0))

        # Gewichtete Mischung aus yaw-Kreuzprodukt und 2D-Schulterachse, immer auf gleicher Halbkugel wie prev_x
        x_hint = Vector((0.0, 0.0, 0.0))
        if x_yaw.length > 0.15:
            x_y = x_yaw.normalized()
            if x_y.dot(x_prev_proj) < 0.0 and up.y < 0.25:
                x_y = -x_y
            x_hint += x_y * (0.70 if up.y > 0.25 else 0.25)
        if sh_2d.length > 12.0:
            x_s = sh_2d - up * sh_2d.dot(up)
            if x_s.length > 1e-3:
                x_s.normalize()
                if x_s.dot(x_prev_proj) < -0.15:
                    x_s = -x_s
                x_hint += x_s * 0.45
        x_hint += x_prev_proj * 0.35

        x_left = x_hint - up * x_hint.dot(up)
        if x_left.length < 1e-4:
            x_left = x_prev_proj
        else:
            x_left.normalize()
        z_fwd = x_left.cross(up).normalized()
        x_left = up.cross(z_fwd).normalized()

        m = Matrix((
            (x_left.x, up.x, z_fwd.x),
            (x_left.y, up.y, z_fwd.y),
            (x_left.z, up.z, z_fwd.z),
        ))
        q = m.to_quaternion()
        # Hemisphaeren-Kontinuitaet erzwingen (verhindert 360-Grad-Sprung in Blender!)
        if f > 0 and q.dot(prev_q) < 0.0:
            q = -q
        qs[f] = (q.w, q.x, q.y, q.z)
        prev_q = q
        prev_x = x_left

    # Quaternion-Sequenz sanft glaetten und renormieren
    qs = _gauss_smooth(qs, sigma=sigma_q)
    norms = np.linalg.norm(qs, axis=1, keepdims=True)
    qs /= np.maximum(norms, 1e-8)
    for f in range(1, n):
        if np.dot(qs[f], qs[f - 1]) < 0.0:
            qs[f] = -qs[f]
    return qs


def load(json_path, smooth_sigma=None, yaw_sigma=None, smooth_sec=0.042, yaw_sec=0.14):
    """Laedt eine YOLO/COCO-17 Pose-JSON und bereitet despikte, geglaettete Gelenke & stetige Quaternions vor."""
    with open(json_path, "r", encoding="utf-8") as f:
        data = json.load(f)
    fps = float(data.get("fps", 30.0))
    W = float(data.get("w", 720))
    H = float(data.get("h", 1280))
    sig = smooth_sigma if smooth_sigma is not None else max(1.0, smooth_sec * fps)
    ysig = yaw_sigma if yaw_sigma is not None else max(2.5, yaw_sec * fps)

    fr = data["frames"]
    xy = np.array([x["xy"] for x in fr], dtype=np.float64)
    cf = np.array([x["cf"] for x in fr], dtype=np.float64)
    xy = _interp_missing(xy, cf, min_conf=0.22)
    xy = _unswap_lr(xy, cf)

    # Grobe Koerpergroesse fuer adaptiven Despike-Schwellenwert
    sh_raw = 0.5 * (xy[:, L_SH] + xy[:, R_SH])
    hp_raw = 0.5 * (xy[:, L_HP] + xy[:, R_HP])
    ref_t_raw = max(30.0, float(np.percentile(np.linalg.norm(sh_raw - hp_raw, axis=1), 85)))
    xy = _median_despike(xy, radius=max(1, int(round(fps / 30.0))), thresh_px=ref_t_raw * 0.45)
    xy = _gauss_smooth(xy, sigma=sig)

    # Eigene Referenzlaengen fuer Torso, Beine und Arme
    sh_c = 0.5 * (xy[:, L_SH] + xy[:, R_SH])
    hp_c = 0.5 * (xy[:, L_HP] + xy[:, R_HP])
    torso_px = np.linalg.norm(sh_c - hp_c, axis=1)
    leg_l_px = np.linalg.norm(xy[:, L_HP] - xy[:, L_KN], axis=1) + np.linalg.norm(xy[:, L_KN] - xy[:, L_AN], axis=1)
    leg_r_px = np.linalg.norm(xy[:, R_HP] - xy[:, R_KN], axis=1) + np.linalg.norm(xy[:, R_KN] - xy[:, R_AN], axis=1)
    leg_px = np.maximum(leg_l_px, leg_r_px)
    arm_l_px = np.linalg.norm(xy[:, L_SH] - xy[:, L_EL], axis=1) + np.linalg.norm(xy[:, L_EL] - xy[:, L_WR], axis=1)
    arm_r_px = np.linalg.norm(xy[:, R_SH] - xy[:, R_EL], axis=1) + np.linalg.norm(xy[:, R_EL] - xy[:, R_WR], axis=1)
    arm_px = np.maximum(arm_l_px, arm_r_px)

    body_px = _gauss_smooth(torso_px + 0.5 * leg_px, sigma=max(3.0, 0.2 * fps))
    body_px = np.maximum(body_px, 40.0)
    ref_body_px = float(np.percentile(body_px, 75))
    ref_torso_px = max(25.0, float(np.percentile(torso_px, 85)))
    ref_leg_px = max(40.0, float(np.percentile(leg_px, 82)))
    ref_arm_px = max(30.0, float(np.percentile(arm_px, 82)))

    # Bodenlinie aus tiefstem Punkt fuer echte Huepfer
    lowest_y = np.max(xy[:, [L_AN, R_AN, L_WR, R_WR, L_KN, R_KN], 1], axis=1)
    floor_y_px = _gauss_smooth(np.maximum(lowest_y, np.percentile(lowest_y, 70)), sigma=max(6.0, 0.35 * fps))

    # Stetiger Koerper-Yaw via atan2(sin_y, cos_y) + np.unwrap (keine 180-Grad-Spruenge mehr!)
    sh_dx = xy[:, L_SH, 0] - xy[:, R_SH, 0]
    max_sh = max(25.0, float(np.percentile(np.abs(sh_dx), 92)))
    cos_y = np.clip(sh_dx / max_sh, -1.0, 1.0)
    nose_dx = _gauss_smooth(xy[:, NOSE, 0] - sh_c[:, 0], sigma=max(2.5, 0.1 * fps))
    max_nose = max(12.0, float(np.percentile(np.abs(nose_dx), 90)))
    sin_y = np.clip(nose_dx / max_nose, -1.0, 1.0) * np.sqrt(np.maximum(0.0, 1.0 - cos_y * cos_y))
    raw_yaw = np.unwrap(np.arctan2(sin_y, cos_y))
    raw_yaw = np.where(np.abs(raw_yaw) < 0.28, raw_yaw * 0.40, raw_yaw)
    yaw = _gauss_smooth(raw_yaw, sigma=ysig)

    # Zeitlich kontinuierliche Torso-Quaternions fuer alle Frames vorberechnen
    torso_qs = _build_continuous_torso_quats(xy, sh_c, hp_c, torso_px, ref_torso_px, yaw, sigma_q=max(1.2, 0.055 * fps))

    hip_x_px = _gauss_smooth(hp_c[:, 0], sigma=max(2.0, 0.08 * fps))
    ref_x_px = float(np.median(hip_x_px))

    return dict(
        fps=fps, w=W, h=H, n=len(fr),
        xy=xy, cf=cf, sh_c=sh_c, hp_c=hp_c,
        body_px=body_px, ref_body_px=ref_body_px, ref_torso_px=ref_torso_px,
        ref_leg_px=ref_leg_px, ref_arm_px=ref_arm_px,
        floor_y_px=floor_y_px, lowest_y=lowest_y,
        yaw=yaw, torso_qs=torso_qs, hip_x_px=hip_x_px, ref_x_px=ref_x_px,
    )


def _limb_step(parent_3d, p_px, c_px, px_per_m, bone_len, z_bias=0.0, fwd_axis=None):
    """Berechnet das naechste Gelenk exakt im Abstand bone_len mit weicher 2.5D-Tiefenergaenzung."""
    dx = (c_px[0] - p_px[0]) / px_per_m
    dy = -(c_px[1] - p_px[1]) / px_per_m
    d2 = dx * dx + dy * dy
    max_l = bone_len * 0.995
    if d2 >= max_l * max_l:
        s = bone_len / math.sqrt(d2 + 1e-12)
        v = Vector((dx * s, dy * s, 0.0))
    else:
        dz = math.sqrt(max(0.0, bone_len * bone_len - d2)) * z_bias
        if fwd_axis is not None:
            v = Vector((dx, dy, 0.0)) + fwd_axis * dz
        else:
            v = Vector((dx, dy, dz))
        if v.length > 1e-6:
            v = v.normalized() * bone_len
        else:
            v = Vector((0.0, -bone_len, 0.0))
    return parent_3d + v


def _solve_arm_ik(sh3d, sh_px, el_px, wr_px, px_per_m, armLen, hipC, tq, torsoH, shW, fwd_body, right_body, side_sign):
    """2-Bone-IK fuer den Arm direkt auf die getrackte Handgelenk-Position (Haende landen exakt auf Brust-/Kopfhoehe!)."""
    dx = (wr_px[0] - sh_px[0]) / px_per_m
    dy = -(wr_px[1] - sh_px[1]) / px_per_m
    d2 = math.hypot(dx, dy)
    # Wenn der Arm nach vorne vor die Brust zeigt (2D verkuerzt), Hand nach vorne (+fwd_body) schieben
    foreshort = max(0.0, armLen * 0.96 - d2)
    rel = Vector((dx, dy, 0.0)) + fwd_body * (0.48 * foreshort + 0.06)
    ln = rel.length
    if ln < 1e-5:
        rel = fwd_body * (armLen * 0.4)
    elif ln > armLen * 0.995:
        rel = rel.normalized() * (armLen * 0.995)
    elif ln < armLen * 0.18:
        rel = rel.normalized() * (armLen * 0.18)
    target = _push_outside_torso(sh3d + rel, hipC, tq, torsoH, shW, side_sign, margin=0.036)
    # Ziel erneut in gueltigen Arm-Radius klemmen
    rel2 = target - sh3d
    if rel2.length > armLen * 0.995:
        target = sh3d + rel2.normalized() * (armLen * 0.995)
    # Ellbogen-Pole aus echter 2D-Ellbogenrichtung + leicht nach aussen & unten
    edx = (el_px[0] - sh_px[0]) / px_per_m
    edy = -(el_px[1] - sh_px[1]) / px_per_m
    pole = Vector((edx, edy, 0.0)) * 0.75 + right_body * (-0.38 * side_sign) + Vector((0.0, -0.25, 0.0))
    if pole.length < 1e-4:
        pole = right_body * (-side_sign) + Vector((0.0, -0.4, 0.0))
    el3d, wr3d = rigmod.ik2(sh3d, target, armLen * 0.5, armLen * 0.5, pole)
    el3d = _push_outside_torso(el3d, hipC, tq, torsoH, shW, side_sign, margin=0.028)
    return el3d, wr3d


def _solve_leg_ik(hp3d, hp_px, kn_px, an_px, px_per_m, legLen, fwd_body, right_body, side_sign):
    """2-Bone-IK fuer das Bein direkt auf die getrackte Knoechel-Position (exakte Hubhoehe & Schrittweite)."""
    dx = (an_px[0] - hp_px[0]) / px_per_m
    dy = -(an_px[1] - hp_px[1]) / px_per_m
    d2 = math.hypot(dx, dy)
    lift = max(0.0, legLen - d2)
    dz = -0.26 * lift
    rel = Vector((dx, dy, 0.0)) + fwd_body * dz
    ln = rel.length
    if ln < 1e-5:
        rel = Vector((0.0, -legLen * 0.5, 0.0))
    elif ln > legLen * 0.995:
        rel = rel.normalized() * (legLen * 0.995)
    elif ln < legLen * 0.22:
        rel = rel.normalized() * (legLen * 0.22)
    target = hp3d + rel
    kdx = (kn_px[0] - hp_px[0]) / px_per_m
    kdy = -(kn_px[1] - hp_px[1]) / px_per_m
    pole = Vector((kdx, kdy, 0.0)) * 0.65 + fwd_body * 0.75 + right_body * (-0.12 * side_sign)
    if pole.length < 1e-4:
        pole = fwd_body
    return rigmod.ik2(hp3d, target, legLen * 0.5, legLen * 0.5, pole)


def _push_outside_torso(pt, hipC, tq, torsoH, shW, side_sign, margin=0.032):
    """Stetiger radialer Torso-Kollisionsabweiser (keine harten Branch-Spruenge!)."""
    tqi = tq.inverted()
    loc = tqi @ (pt - hipC)
    if -0.05 <= loc.y <= torsoH + 0.05:
        rx = shW * 1.15 + margin
        rz = shW * 0.85 + margin
        nx = loc.x / rx
        nz = (loc.z + 0.03) / rz   # leichter Vorwaerts-Bias fuer Arme vor der Brust
        r = math.hypot(nx, nz)
        if r < 1.0:
            if r < 1e-4:
                nx, nz = 0.0, 1.0
            else:
                nx /= r; nz /= r
            loc.x = nx * rx
            loc.z = nz * rz
            return hipC + (tq @ loc)
    return pt


def rig_at(seq, spec, t, base_pos=(0.0, 0.0, 0.0), base_yaw=0.0, move_x=0.85, move_z=0.40):
    """Erzeugt ein komplettes, zuckungsfreies Welt-Rig fuer character.pose_frame() zur Zeit t (Sekunden)."""
    pr = rigmod.proportions(spec)
    legLen, armLen, torsoH, headR, shW, hipW = pr["legLen"], pr["armLen"], pr["torsoH"], pr["headR"], pr["shW"], pr["hipW"]

    f_flt = max(0.0, min(seq["n"] - 1.0, t * seq["fps"]))
    f0 = int(math.floor(f_flt))
    f1 = min(seq["n"] - 1, f0 + 1)
    a = f_flt - f0

    xy = seq["xy"][f0] * (1.0 - a) + seq["xy"][f1] * a
    body_px = seq["body_px"][f0] * (1.0 - a) + seq["body_px"][f1] * a
    yaw_val = float(seq["yaw"][f0] * (1.0 - a) + seq["yaw"][f1] * a)
    hip_x_px = float(seq["hip_x_px"][f0] * (1.0 - a) + seq["hip_x_px"][f1] * a)
    floor_y = float(seq["floor_y_px"][f0] * (1.0 - a) + seq["floor_y_px"][f1] * a)
    low_y = float(seq["lowest_y"][f0] * (1.0 - a) + seq["lowest_y"][f1] * a)

    # Stetiges SLERP zwischen vorberechneten Torso-Quaternions
    q0 = Quaternion(seq["torso_qs"][f0])
    q1 = Quaternion(seq["torso_qs"][f1])
    tq = Quaternion((0, 1, 0), base_yaw) @ q0.slerp(q1, a)
    yq = Quaternion((0, 1, 0), yaw_val + base_yaw)
    up_body = (tq @ Vector((0.0, 1.0, 0.0))).normalized()
    fwd_body = (tq @ Vector((0.0, 0.0, 1.0))).normalized()
    right_body = (tq @ Vector((-1.0, 0.0, 0.0))).normalized()

    # Eigene proportionsgenaue Skalen fuer Beine & Arme
    ref_px_per_m = max(30.0, seq["ref_body_px"] / (torsoH + 0.5 * legLen))
    scale_fac = max(0.75, min(1.35, body_px / seq["ref_body_px"]))
    leg_px_per_m = (seq["ref_leg_px"] * (0.75 + 0.25 * scale_fac)) / legLen
    arm_px_per_m = (seq["ref_arm_px"] * (0.75 + 0.25 * scale_fac)) / armLen

    wx = (hip_x_px - seq["ref_x_px"]) / ref_px_per_m * move_x
    depth_ratio = seq["ref_body_px"] / body_px
    wz = -max(-0.4, min(0.8, (depth_ratio - 1.0))) * 1.4 * move_z

    hipC = Vector((base_pos[0] + wx, legLen, base_pos[2] + wz))

    # Schulter- & Hueft-Anker im Torso-System
    shL = hipC + tq @ Vector(( shW * 1.04, torsoH * 0.84, 0.0))
    shR = hipC + tq @ Vector((-shW * 1.04, torsoH * 0.84, 0.0))
    hpL = hipC + tq @ Vector(( hipW * 1.08, 0.0, 0.0))
    hpR = hipC + tq @ Vector((-hipW * 1.08, 0.0, 0.0))
    neck = hipC + tq @ Vector((0.0, torsoH + headR * 0.82, 0.0))

    # Arme (2-Bone-IK direkt auf die Handgelenke + stetiger Torso-Kollisionsabweiser)
    elL, wrL = _solve_arm_ik(shL, xy[L_SH], xy[L_EL], xy[L_WR], arm_px_per_m, armLen, hipC, tq, torsoH, shW, fwd_body, right_body,  1.0)
    elR, wrR = _solve_arm_ik(shR, xy[R_SH], xy[R_EL], xy[R_WR], arm_px_per_m, armLen, hipC, tq, torsoH, shW, fwd_body, right_body, -1.0)

    # Beine (2-Bone-IK mit leg_px_per_m)
    knL, anL = _solve_leg_ik(hpL, xy[L_HP], xy[L_KN], xy[L_AN], leg_px_per_m, legLen, fwd_body, right_body,  1.0)
    knR, anR = _solve_leg_ik(hpR, xy[R_HP], xy[R_KN], xy[R_AN], leg_px_per_m, legLen, fwd_body, right_body, -1.0)

    # Kopf-Neigung: sanft & stetig
    edx = xy[L_EYE][0] - xy[R_EYE][0]
    edy = -(xy[L_EYE][1] - xy[R_EYE][1])
    upright_w = max(0.0, min(1.0, (up_body.y - 0.1) / 0.5))
    h_roll = max(-0.28, min(0.28, math.atan2(edy, abs(edx) + 8.0) * 0.50)) * upright_w
    lean_comp = max(0.0, 1.0 - max(0.0, up_body.y)) * 0.42 * upright_w
    hq = tq @ Euler((-lean_comp, 0.0, h_roll), "ZXY").to_quaternion()

    # Ganzkoerper-Boden-Grounding
    air_lift = max(0.0, min(0.35, (floor_y - low_y) / ref_px_per_m - 0.05))
    min_y = min(anL.y, anR.y, wrL.y, wrR.y, knL.y, knR.y, hipC.y - 0.06, neck.y - headR)
    dy_ground = (base_pos[1] + 0.035 + air_lift) - min_y
    g_off = Vector((0.0, dy_ground, 0.0))

    AL = {"sh": shL + g_off, "e": elL + g_off, "h": wrL + g_off}
    AR = {"sh": shR + g_off, "e": elR + g_off, "h": wrR + g_off}
    LL = {"hip": hpL + g_off, "knee": knL + g_off, "ankle": anL + g_off}
    LR = {"hip": hpR + g_off, "knee": knR + g_off, "ankle": anR + g_off}

    return dict(
        pr=pr, yq=yq,
        legs=[LL, LR], arms=[AL, AR],
        hipC=hipC + g_off, tq=tq, neck=neck + g_off, hq=hq,
        mouth=0.0,
    )
