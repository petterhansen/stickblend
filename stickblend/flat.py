"""2.5D-Ausschnitte: die 3D-Figur dient nur als unsichtbare Vorlage (Pose, Drehung, Schatten).
Pro gezeichnetem Bild wird jede Figur orthografisch auf eine kamerazugewandte Ebene projiziert:
flache Fuellungen mit weicher einseitiger Schattenzone, gleich breite Tuschelinien im Bildraum,
Teile als feste Ebenen hintereinander (Cut-out). Details sitzen immer auf ihrem Traeger (Torso/Kopf) -> kein Aufploppen.
"""
import bpy, math
from mathutils import Vector
from . import mats

LW_PX = 4.4              # Linienbreite in Pixeln (bei 1080x1920), Referenz ~4-5 px
LIGHT = (-0.55, 0.6, 0.6) # Lichtrichtung relativ zur Kamera (rechts, oben, zur Kamera) fuer die Schattenzone
SOFT = (-0.15, 0.25)
HAND_FRONT = 0.12         # Haende so weit vor ihre tatsaechliche Tiefe (m), damit sie Gehaltenes ueberdecken
STICK_COLOR = None        # optional: hellere Strichfarbe fuer Arme/Beine (Nachtszenen, sonst verschwinden sie vor dunklem Hintergrund)
LIGHT_POS = None          # optional: Weltposition einer Lichtquelle (z. B. Feuer) -> Schattenzone auf der abgewandten Seite       # weicher Uebergang (dot-Bereich)

def _src(mat):
    if mat is None: return dict(hex="888888", alpha=1.0, pattern=None, pcol=None)
    return dict(hex=mat.get("sb_hex", "888888"), alpha=mat.get("sb_alpha", 1.0), pattern=mat.get("sb_pattern"), pcol=mat.get("sb_pcol"))

def _cam_basis(cam, anchor):
    cp = cam.matrix_world.translation; n = (cp - anchor).normalized()
    cr = cam.matrix_world.to_3x3() @ Vector((1, 0, 0))
    R = (cr - n * cr.dot(n)).normalized(); U = n.cross(R).normalized()
    return cp, n, R, U

def _px_to_world(cam, dist):
    h = bpy.context.scene.render.resolution_y
    return dist / (cam.data.lens / cam.data.sensor_height * h)

def make_proxy(ch):
    """Vorlage unsichtbar fuer die Kamera, wirft aber weiter Schatten."""
    for o in ch.coll.all_objects:
        o.visible_camera = False; o.lineart.usage = "EXCLUDE"

def _smooth(a, b, x):
    k = max(0.0, min(1.0, (x - a) / (b - a))); return k * k * (3 - 2 * k)

# Feste Stapelreihenfolge der Details auf ihrem Traeger (wie Ebenen einer Cut-out-Puppe).
# Nie nach Tiefe sortieren: Teile auf gleicher Hoehe (Guertel/Taschen/Schnalle) tauschen sonst von Bild zu Bild die Reihenfolge.
LAYERS = {"cape": -2, "skirt": 0, "panel": 0, "pack": 0, "bedroll": 1, "lapel": 1, "patch": 1, "pocket": 1, "apron": 2, "apronbelt": 3, "apronpocket": 4, "apronstrap": 4, "placket": 2, "susp": 3, "belt": 3, "tieknot": 4, "tiebody": 4, "button": 4, "buckle": 5, "pouch": 5,
          "ribbon": 5, "star": 5, "strap": 6, "camstrap": 6, "packstrap": 6, "tab": 7, "collar": 7, "ep": 7, "capeclasp": 8, "hood": -1, "string": 5, "scarf": 8, "scarftail": 8, "camera": 8, "bow": 8, "lens": 9,
          "hair": 1, "hairlong": 1, "hairbun": 1, "curl": 2, "mohawk": 2, "flap": 2, "crown": 2, "beanie": 2, "capdome": 2, "tophatcrown": 3, "fedoracrown": 3, "bowlerdome": 3, "beret": 3, "crownbase": 3, "crownpt": 3, "helm_dome": 3, "helm_spike": 3,
          "tophatbrim": 4, "fedorabrim": 4, "bowlerbrim": 4, "beretstem": 4, "headband": 4, "visor": 4, "capvisor": 4, "band": 5, "crownjewel": 5, "badge": 5, "bridge": 6, "monocle": 6, "helmring": 6, "helmet": 8, "glint": 9}
def _base(o): return o.name.split(".")[0]   # Blender haengt ".001" an, wenn der Name schon vergeben ist (Empty "x_torso" vs. Mesh "x_torso")
def _layer(o, ch):
    key = _base(o)[len(ch.name) + 1:].rstrip("0123456789-")
    return LAYERS.get(key, 3)

def _closed(me):
    cnt = {}
    for e in me.edges: cnt[e.key] = 0
    for p in me.polygons:
        for k in p.edge_keys: cnt[k] = cnt.get(k, 0) + 1
    return all(c == 2 for c in cnt.values())

def _classify(o, ch):
    if "_face_" in o.name: return "face"
    if "_arm" in o.name and "_stick" in o.name: return "armstick"   # Arme kommen mit den Haenden nach vorne
    if "_stick" in o.name: return "stick"
    if _base(o) == ch.name + "_head": return "head"
    if _base(o) == ch.name + "_torso": return "torso"
    if o.parent == ch.E_head: return "headpart"
    if o.parent == ch.E_torso: return "torsopart"
    if "_hand" in o.name: return "hand"
    return "body"

def flatten(chars, cam, frames, step=2, start=1, lw_px=LW_PX, pov=None, pov_hands=True):
    """Project characters onto camera-facing 2.5D cutouts.

    `pov` can be None, a Char, or a callable `f -> Char | None` for first-person POV shots:
    the active POV character is omitted from 2.5D cutouts on its POV frames (while still
    casting 3D shadows), and if `pov_hands=True` its 3D arms/hands remain camera-visible.
    """
    sc = bpy.context.scene; ink = mats.STYLE["ink"]
    coll = bpy.data.collections.new("flat")
    for ch in chars: make_proxy(ch)
    # Waehrend des Flattens nur Kamera, Figuren und deren Eltern-Sammlungen auswerten (vermeidet O(N^2)-Depsgraph-Kosten und Partikel/Welt-Updates)
    keep_colls = set()
    def _mark_obj(obj):
        while obj is not None:
            for c_ in obj.users_collection: keep_colls.add(c_)
            obj = obj.parent
    _mark_obj(cam)
    for ch in chars:
        keep_colls.add(ch.coll)
        for o_ in ch.coll.all_objects: _mark_obj(o_)
    def _has_keep(c_):
        if c_ in keep_colls: return True
        return any(_has_keep(ch_c) for ch_c in c_.children)
    excluded = []
    for lc in bpy.context.view_layer.layer_collection.children:
        if not lc.exclude and not _has_keep(lc.collection):
            lc.exclude = True; excluded.append(lc)
    _closed_cache = {}
    def _is_closed(me_):
        cid = me_.as_pointer()
        v = _closed_cache.get(cid)
        if v is None: v = _closed(me_); _closed_cache[cid] = v
        return v
    try:
      asp = sc.render.resolution_x / max(1.0, sc.render.resolution_y)
      for f in range(start, start + frames, step):
        sc.frame_set(f); dg = bpy.context.evaluated_depsgraph_get()
        active_pov = pov(f) if callable(pov) else pov
        cam_inv = cam.matrix_world.inverted()
        tan_v = (cam.data.sensor_height * 0.5) / max(1.0, cam.data.lens)
        for ch in chars:
            if pov is not None and pov_hands:
                is_pov = (ch is active_pov)
                for o in ch.coll.all_objects:
                    if o.type == "MESH" and ("_arm" in o.name or "_hand" in o.name):
                        o.visible_camera = is_pov
                        o.keyframe_insert("visible_camera", frame=f)
            if ch is active_pov:
                continue
            anchor = ch.E_torso.matrix_world.translation.copy()
            # Frustum-Culling: Figuren weit ausserhalb des Bildfelds / hinter der Kamera / >320m ueberspringen
            lc_pt = cam_inv @ anchor
            if lc_pt.z >= 1.5: continue
            depth_c = max(0.1, -lc_pt.z)
            if depth_c > 320.0: continue
            if abs(lc_pt.y) > depth_c * tan_v + 2.8 or abs(lc_pt.x) > depth_c * tan_v * asp + 2.8: continue
            cp, n, R, U = _cam_basis(cam, anchor)
            Lw = (Vector(LIGHT_POS) - anchor).normalized() if LIGHT_POS is not None else (R * LIGHT[0] + U * LIGHT[1] + n * LIGHT[2]).normalized()
            lw = lw_px * _px_to_world(cam, (cp - anchor).length) / 2
            proj = lambda v: (R.dot(v - anchor), U.dot(v - anchor), n.dot(v - anchor))
            hc = ch.E_head.matrix_world.translation
            tc = ch.E_torso.matrix_world @ Vector((0, 0, ch.pr["torsoH"] * 0.5)); ax = (ch.E_torso.matrix_world.to_3x3() @ Vector((0, 0, 1))).normalized()
            parts = []; base = {}
            for o in ch.coll.all_objects:
                if o.type != "MESH" or o.name.endswith("_ink") or o.hide_render: continue
                kind = _classify(o, ch)
                use_eval = bool(o.modifiers)
                if use_eval:
                    eo = o.evaluated_get(dg); me = eo.to_mesh(); M = eo.matrix_world
                else:
                    eo = None; me = o.data; M = o.matrix_world
                N3 = M.to_3x3().inverted_safe().transposed()
                P = [proj(M @ v.co) for v in me.vertices]
                VN = [(N3 @ v.normal).normalized() for v in me.vertices]
                if kind == "face":   # Baender auf der Kopfkugel: sichtbar, wenn die Kugelstelle zur Kamera zeigt
                    sel = [p for p in me.polygons if ((M @ p.center) - hc).normalized().dot(n) > 0.12]
                elif kind == "torsopart":   # Kontur ueber Normalen; offene Ringe (Guertel) haben nach innen zeigende Normalen -> beidseitig zulassen, Seite entscheidet unten
                    sel = [p for p in me.polygons if (N3 @ p.normal).dot(n) > 0.0] if _is_closed(me) else list(me.polygons)
                else:
                    sel = [p for p in me.polygons if (N3 @ p.normal).dot(n) > 0.0]
                if not sel:
                    if use_eval: eo.to_mesh_clear()
                    continue
                groups = [(kind, sel)]
                if kind in ("headpart", "torsopart"):   # vor / hinter dem Traeger trennen
                    if kind == "headpart":   # Kopf = Kugel: Richtung vom Mittelpunkt
                        side = lambda q: (q - hc).dot(n)
                    else:                    # Torso = stehender Koerper: Richtung von der Hochachse (Hoehe darf nicht mitzaehlen)
                        side = lambda q: ((q - tc) - ax * (q - tc).dot(ax)).dot(n)
                    fr = [p for p in sel if side(M @ p.center) >= 0]; bk = [p for p in sel if side(M @ p.center) < 0]
                    if kind == "headpart":   # Nur echte Rueckseiten-Polygone, die wirklich hinter der Kopfkugel liegen, nach hinten
                        rH = ch.pr["headR"] * 1.01
                        def hidden_by_head(q):
                            d = q - hc; al = d.dot(n); pp = (d - n * al).length
                            return pp < rH and al < math.sqrt(max(0.0, rH * rH - pp * pp))
                        # Hats/crowns: front hemisphere (al >= 0) always stays in front of head; only back polygons occluded by head go to headpart_back
                        is_hat = _layer(o, ch) >= 3
                        if is_hat:
                            def hat_behind(q):
                                d = q - hc; al = d.dot(n); pp = (d - n * al).length
                                return al < 0.0 and pp < rH
                            bk = [p for p in sel if hat_behind(M @ p.center)]
                            fr = [p for p in sel if not hat_behind(M @ p.center)]
                        else:
                            hid = [p for p in fr if hidden_by_head(M @ p.center)]
                            if hid: fr = [p for p in fr if p not in hid]; bk = bk + hid
                    groups = [g for g in ((kind, fr), (kind + "_back", bk)) if g[1]]
                for gk, polys in groups:
                    fills = {}; ecount = {}
                    shade = gk not in ("face", "stick", "armstick")
                    for p in polys:
                        src = _src(me.materials[p.material_index] if me.materials else None)
                        k = (src["hex"], src["alpha"], src["pattern"], src["pcol"])
                        if STICK_COLOR and gk in ("stick", "armstick"): k = (STICK_COLOR, 1.0, None, None)
                        corners = [(P[i], _smooth(SOFT[0], SOFT[1], VN[i].dot(Lw)) if shade else 1.0) for i in p.vertices]
                        fills.setdefault(k, []).append(corners)
                        vs = list(p.vertices)
                        for a_, b_ in zip(vs, vs[1:] + vs[:1]): kk = (min(a_, b_), max(a_, b_)); ecount[kk] = ecount.get(kk, 0) + 1
                    depth = sum(P[i][2] for p in polys for i in p.vertices) / sum(len(p.vertices) for p in polys)
                    bound = [(P[a_], P[b_]) for (a_, b_), c in ecount.items() if c == 1] if gk not in ("face", "stick", "armstick") else []
                    parts.append(dict(kind=gk, depth=depth, fills=fills, bound=bound, layer=_layer(o, ch), name=o.name))
                    if gk in ("head", "torso"): base[gk] = depth
                if use_eval: eo.to_mesh_clear()
            # Pruefe pro Seite (armL/armR), ob die Hand direkt vor dem Gesicht liegt (z. B. facepalm, whisper)
            rH_face = ch.pr["headR"]
            face_arms = set()
            for side_n in ("armL", "armR"):
                if side_n in ch.joints:
                    hpos = ch.joints[side_n][3][2].matrix_world.translation
                    dh = hpos - hc
                    if dh.dot(n) > rH_face * 0.35 and abs(dh.dot(R)) < rH_face * 0.75 and (-rH_face * 1.15 < dh.dot(U) < rH_face * 0.72):
                        face_arms.add(side_n)
            # feste Ebenen relativ zum Traeger: Gesicht auf Kopf, Kopfteile davor/dahinter, Torso-Details davor/dahinter
            hd, td = base.get("head"), base.get("torso")
            for p in parts:
                if hd is not None:
                    if p["kind"] == "face": p["depth"] = hd + 0.002
                    elif p["kind"] == "headpart": p["depth"] = hd + 0.004 + p["layer"] * 6e-4
                    elif p["kind"] == "headpart_back": p["depth"] = hd - 0.012 + p["layer"] * 6e-4
                if td is not None:
                    if p["kind"] == "torsopart": p["depth"] = td + 0.003 + p["layer"] * 6e-4
                    elif p["kind"] == "torsopart_back": p["depth"] = td - 0.014 + p["layer"] * 6e-4
            # Kopf liegt immer ueber dem Torso und ueber normalen Armen (Platz fuer vordere Arme/Haende dazwischen)
            tgrp = [p["depth"] for p in parts if p["kind"] in ("torso", "torsopart")]
            if hd is not None and tgrp and hd <= max(tgrp) + 0.026:
                dlt = max(tgrp) + 0.028 - hd
                for p in parts:
                    if p["kind"] in ("head", "face", "headpart", "headpart_back"): p["depth"] += dlt
                hd += dlt
            # Arme und Haende: vordere Arme vor Torso aber hinter Kopf (ausser Hand direkt vor dem Gesicht); Haende IMMER vor Armstrich
            t_top = max(tgrp) if tgrp else (td or 0.0)
            for p in parts:
                if p["kind"] in ("armstick", "hand"):
                    side_n = "armL" if "_armL_" in p["name"] else ("armR" if "_armR_" in p["name"] else "")
                    is_hand = p["kind"] == "hand"
                    if side_n in face_arms and hd is not None:
                        p["depth"] = hd + (0.026 if is_hand else 0.020)
                    elif td is not None and p["depth"] >= td - 0.03:
                        p["depth"] = t_top + (0.012 if is_hand else 0.007)
                    else:
                        if is_hand: p["depth"] += 0.008
            parts.sort(key=lambda p: p["depth"])
            verts, uvs2d, faces, fmat, fshade, mlist = [], [], [], [], [], []
            def mid(k, shaded=True):
                m = mats.flat2d(k[0], k[1], k[2], k[3], shaded)
                if m not in mlist: mlist.append(m)
                return mlist.index(m)
            def W(x, y, d): return anchor + R * x + U * y + n * d
            def poly(pts, layer, mi, shades=None):
                i0 = len(verts)
                verts.extend(W(q[0], q[1], layer) for q in pts)
                uvs2d.extend((q[0], q[1]) for q in pts)
                faces.append(list(range(i0, len(verts)))); fmat.append(mi)
                fshade.append(shades or [1.0] * len(pts))
            for li, p in enumerate(parts):
                Lr = p["depth"]; shaded = p["kind"] not in ("face", "stick", "armstick")
                for k, polys in p["fills"].items():
                    mi = mid(k, shaded)
                    for cs in polys: poly([c[0] for c in cs], Lr, mi, [c[1] for c in cs])
                if p["bound"]:
                    mi = mid((ink, 1.0, None, None), False); pts = set()
                    for a, b in p["bound"]:
                        A, B = Vector((a[0], a[1])), Vector((b[0], b[1])); d = B - A
                        if d.length < 1e-7: continue
                        s = Vector((-d.y, d.x)).normalized() * lw
                        poly([(v.x, v.y) for v in (A + s, A - s, B - s, B + s)], Lr + 0.0003, mi)
                        pts.add((round(a[0], 5), round(a[1], 5))); pts.add((round(b[0], 5), round(b[1], 5)))
                    for x, y in pts:
                        poly([(x + math.cos(2 * math.pi * k / 8) * lw, y + math.sin(2 * math.pi * k / 8) * lw) for k in range(8)], Lr + 0.0003, mi)
            bias = getattr(ch, "flat_bias", 0.0); bias = bias(f) if callable(bias) else bias   # Ebene zur Kamera ruecken (vor Waende), Bildgroesse bleibt gleich
            dist = (cp - anchor).length; kb = max(0.05, (dist - bias) / dist) if bias else 1.0
            me = bpy.data.meshes.new(f"flat_{ch.name}_{f:04d}")
            me.from_pydata([tuple(cp + (v - cp) * kb) for v in verts] if bias else [tuple(v) for v in verts], [], faces)
            for m in mlist: me.materials.append(m)
            ca = me.color_attributes.new("shade", "BYTE_COLOR", "CORNER"); uvl = me.uv_layers.new(name="puppet")
            sh0, sh1, sh2 = mats.SHADE[0], mats.SHADE[1], mats.SHADE[2]
            if fmat: me.polygons.foreach_set("material_index", fmat)
            ca_flat = []
            for shs in fshade:
                for s_ in shs:
                    ca_flat.extend((sh0 + (1.0 - sh0) * s_, sh1 + (1.0 - sh1) * s_, sh2 + (1.0 - sh2) * s_, 1.0))
            if ca_flat: ca.data.foreach_set("color", ca_flat)
            uv_flat = []
            for fc in faces:
                for vi in fc:
                    uv_flat.extend(uvs2d[vi])
            if uv_flat: uvl.data.foreach_set("uv", uv_flat)
            ob = bpy.data.objects.new(me.name, me); coll.objects.link(ob); ob.visible_shadow = False; ob.lineart.usage = "EXCLUDE"
            keys = ([(start, True)] if f > start else ([(start - 1, True)] if start > 1 else [])) + [(f, False), (f + step, True)]   # vor dem eigenen Frame unsichtbar (Einzelbilder!)
            for kf, hide in keys: ob.hide_render = hide; ob.keyframe_insert("hide_render", frame=kf)
    finally:
        for lc in excluded: lc.exclude = False
        sc.collection.children.link(coll)
    sc.frame_set(start)
    return coll


def flat_pt(p, rig_world, ch, cam_pos, extra=0.0):
    """Weltpunkt `p` (z. B. eine Hand aus dem 3D-Rig) so verschieben, wie `flatten` die Figur abbildet:
    orthografisch auf die kamerazugewandte Ebene durch die Huefte, dann `flat_bias` (+extra) Richtung Kamera.
    Damit sitzen gehaltene Requisiten (Becher, Klemmbrett, Stempel) exakt in der 2.5D-Hand statt daneben.
    rig_world: Rueckgabe von rig.to_world(...); cam_pos: Kameraposition (Blender) im selben Frame."""
    from .geo import tb
    a = Vector(tb(tuple(rig_world["hipC"]))); cp = Vector(cam_pos); n = (cp - a).normalized()
    q = Vector(p) - n * n.dot(Vector(p) - a)
    b = (getattr(ch, "flat_bias", 0.0) or 0.0) + extra; d = (cp - a).length
    return cp + (q - cp) * max(0.05, (d - b) / d) if b else q


def attach(root, offset_at_frame):
    """2.5D-Cutouts an ein bewegtes Objekt haengen (fahrende Kabine, Fahrzeug, Plattform).
    Figuren laufen auf Zweiern (step=2); ohne attach springen sie auf den Zwischenbildern relativ zur
    bewegten Umgebung. offset_at_frame(f) -> Matrix: Weltmatrix von `root` im Bild f.
    Billiger als step=1 (flatten kostet ~0.35 s pro geflattetem Bild)."""
    import re
    for o in bpy.data.objects:
        m = re.match(r"flat_.+_(\d{4})$", o.name)
        if not m or o.parent is not None: continue
        o.parent = root; o.matrix_parent_inverse = offset_at_frame(int(m.group(1))).inverted()
