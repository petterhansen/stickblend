"""Partikel und Volumen-Effekte fuer stickblend (Asche, Glut, Funken, Regen, Schnee, Rauch, Staub, Poof, Konfetti ...).

Grundidee: zustandslos und deterministisch. Jedes Bild berechnet die Partikel neu aus ihrer Geburtszeit
(numpy; analytischer Fast-Path ohne Schleife wo moeglich, sonst feste Teilschritte ab der Geburt).
Darum funktionieren Fortsetzen (RESUME), parallele Sets und Standbilder ohne Backen und ohne Cache.

    from stickblend import fx
    e = fx.Emitter("asche", count=4000, t0=0.0, t1=8.0, life=(3, 6),
                   spawn=fx.disc((0, 0, 50), 6.0, up=(0, 0, 25), spread=6),
                   gravity=(0, 0, -2), drag=0.6, wind=(4, 0, 0), turb=(6.0, 0.08, 0.7),
                   size=(0.4, 6.0), look=fx.billow("1f1c1a", density=1.2))
    fx.install()          # einmal nach dem Aufbau: Frame-Handler registrieren

Darstellung (`look`):
  - fx.billow(...)  : weiche Volumenwolke (Points to Volume + Noise) -> Asche-/Rauchsaeulen, Glutwolke, Staub
  - fx.puff(...)    : stilisierte Comic-Wolke (glatte Kugeln + Fresnel-Rim, kein EEVEE-Volumen-Blur) -> Poof, Staub, Rauch
  - fx.sprite(...)  : instanzierte Kleinteile (Kugel/Flocke/Brocken/Quad), optional mit Farbpalette pro Partikel
  - fx.streak(...)  : exakt in Flugrichtung gestreckt (Regen, Funken, Lavabomben-Schweif)
  - fx.flame(...)   : scharfe Comic-Flammen-Karte (zur Kamera gedreht)
Zeit: `t` in Sekunden = (frame - 1) / fps, wie in den Shot-Skripten (Bild 1 = 0,0 s). `time_fn` kann das ueberschreiben.
"""
import bpy, math
import numpy as np
from mathutils import Vector

FPS = 30
_EMITTERS = []
_EXTRAS = []       # weitere zeitabhaengige Effekte: fn(t), z. B. flackerndes Feuerlicht
_OWNED_OBJS = []   # von fx erzeugte Hilfsobjekte (z. B. Lichter) fuer clear(purge=True)
_TIME_FN = [None]


def lin(h):
    h = h.lstrip("#"); c = [int(h[i:i + 2], 16) / 255 for i in (0, 2, 4)]
    return tuple(x / 12.92 if x <= 0.04045 else ((x + 0.055) / 1.055) ** 2.4 for x in c) + (1.0,)


def _coll(name="fx"):
    c = bpy.data.collections.get(name)
    if c is None:
        c = bpy.data.collections.new(name); bpy.context.scene.collection.children.link(c)
    return c


# ------------------------------------------------------------------ Spawn-Formen (rng, n, birth) -> (p0, v0)
def _vec(v, n):
    return np.broadcast_to(np.asarray(v, dtype=np.float64), (n, 3)).copy()


def _eval_center(center, center_fn, birth, n):
    if center_fn is None:
        return _vec(center, n)
    # Schnelles Sampling + Interpolation bei vielen Partikeln, exakt bei wenigen
    if n > 256:
        bmin, bmax = float(birth.min()), float(birth.max())
        if bmax > bmin:
            ts = np.linspace(bmin, bmax, 256)
            cs = np.array([center_fn(float(t)) for t in ts], dtype=np.float64)
            return np.stack([np.interp(birth, ts, cs[:, i]) for i in range(3)], axis=1)
    return np.array([center_fn(float(t)) for t in birth], dtype=np.float64)


def disc(center, radius, up=(0, 0, 0), spread=0.0, center_fn=None):
    """Kreisscheibe (z. B. Krater). up = Grundgeschwindigkeit, spread = Zufallsanteil (m/s). center_fn(t) bewegt die Quelle."""
    def f(rng, n, birth):
        a = rng.uniform(0, 2 * math.pi, n); r = radius * np.sqrt(rng.uniform(0, 1, n))
        c = _eval_center(center, center_fn, birth, n)
        p = c + np.stack([r * np.cos(a), r * np.sin(a), np.zeros(n)], 1)
        v = _vec(up, n) + rng.normal(0, 1, (n, 3)) * spread
        return p, v
    return f


def box(center, size, vel=(0, 0, 0), spread=0.0, center_fn=None):
    """Quader (z. B. Regen-/Schneedecke ueber der Kamera)."""
    def f(rng, n, birth):
        c = _eval_center(center, center_fn, birth, n)
        p = c + (rng.uniform(-0.5, 0.5, (n, 3)) * np.asarray(size))
        v = _vec(vel, n) + rng.normal(0, 1, (n, 3)) * spread
        return p, v
    return f


def sphere(center, radius, speed=(0.0, 1.0), up_bias=0.0, center_fn=None):
    """Kugelexplosion: Richtung zufaellig, Tempo gleichverteilt in speed; up_bias hebt die Richtungen an."""
    def f(rng, n, birth):
        d = rng.normal(0, 1, (n, 3)); d[:, 2] += up_bias
        d /= np.linalg.norm(d, axis=1, keepdims=True) + 1e-9
        c = _eval_center(center, center_fn, birth, n)
        p = c + d * radius * rng.uniform(0, 1, (n, 1)) ** (1 / 3)
        v = d * rng.uniform(speed[0], speed[1], (n, 1))
        return p, v
    return f


def path(fn, radius=1.0, vel_fn=None, spread=0.0):
    """Quelle entlang einer Bahn fn(t) -> (x, y, z); vel_fn(t) gibt die Grundgeschwindigkeit (z. B. Glutwolke den Hang hinab)."""
    def f(rng, n, birth):
        c = _eval_center((0, 0, 0), fn, birth, n)
        p = c + rng.normal(0, 1, (n, 3)) * radius
        v = (_eval_center((0, 0, 0), vel_fn, birth, n) if vel_fn else np.zeros((n, 3))) + rng.normal(0, 1, (n, 3)) * spread
        return p, v
    return f


# ------------------------------------------------------------------ Turbulenz: vektorisiertes divergenzfreies Wirbelfeld (Curl)
_K = np.array([[0.93, 0.41, 0.27], [-0.35, 0.88, 0.52], [0.21, -0.47, 0.91], [0.61, 0.28, -0.74]], dtype=np.float64)
_PH = np.array([0.0, 1.7, 3.1, 4.6], dtype=np.float64)
_KK8, _KXA8, _PH8, _OCT8 = [], [], [], []
for _i, _k in enumerate(_K):
    _a = np.array([math.sin(_i + 1.3), math.cos(_i * 2.1), math.sin(_i * 0.7 + 2.0)], dtype=np.float64)
    for _oct, _amp in ((1.0, 1.0), (2.3, 0.45)):
        _ko = _k * _oct
        _KK8.append(_ko)
        _KXA8.append(np.cross(_ko, _a) * _amp)
        _PH8.append(_PH[_i])
        _OCT8.append(_oct)
_KK8_T = np.asarray(_KK8, dtype=np.float64).T   # (3, 8)
_KXA8 = np.asarray(_KXA8, dtype=np.float64)     # (8, 3)
_PH8 = np.asarray(_PH8, dtype=np.float64)       # (8,)
_OCT8 = np.asarray(_OCT8, dtype=np.float64)     # (8,)


def curl(p, t, scale, speed, seed=0.0):
    """Curl eines Vektorpotentials A = sum_i a_i * sin(k_i . p + w t + phi): glatte, quellfreie Wirbel (vektorisiert)."""
    t_arr = np.asarray(t, dtype=np.float64)
    t_term = (t_arr[:, None] if t_arr.ndim else t_arr) * (speed * _OCT8)
    ph = (p @ (_KK8_T * scale)) + t_term + (_PH8 + seed)
    return (np.cos(ph) @ _KXA8) * scale


# ------------------------------------------------------------------ Darstellungen
def _mat_sprite(name, col, col2=None, emit=0.0, emit_col=None, rough=0.7, cool=None, use_palette=False):
    """Material fuer Instanzen: Farbe aus Palette (Instancer-Attribut 'pcol') oder col -> col2 ueber Alter ('age')."""
    m = bpy.data.materials.new(name); m.use_nodes = True; nt = m.node_tree; N, L = nt.nodes, nt.links
    b = N["Principled BSDF"]; b.inputs["Roughness"].default_value = rough
    at = N.new("ShaderNodeAttribute"); at.attribute_type = "INSTANCER"; at.attribute_name = "age"
    if use_palette:
        pc = N.new("ShaderNodeAttribute"); pc.attribute_type = "INSTANCER"; pc.attribute_name = "pcol"
        L.new(pc.outputs["Color"], b.inputs["Base Color"])
    else:
        mx = N.new("ShaderNodeMix"); mx.data_type = "RGBA"
        mx.inputs[6].default_value = lin(col); mx.inputs[7].default_value = lin(col2 or col)
        L.new(at.outputs["Fac"], mx.inputs[0]); L.new(mx.outputs[2], b.inputs["Base Color"])
    if emit > 0:
        ec = N.new("ShaderNodeMix"); ec.data_type = "RGBA"
        ec.inputs[6].default_value = lin(emit_col or col); ec.inputs[7].default_value = lin(cool or "000000")
        L.new(at.outputs["Fac"], ec.inputs[0]); L.new(ec.outputs[2], b.inputs["Emission Color"])
        fo = N.new("ShaderNodeMath"); fo.operation = "SUBTRACT"; fo.inputs[0].default_value = 1.0
        L.new(at.outputs["Fac"], fo.inputs[1])
        st = N.new("ShaderNodeMath"); st.operation = "MULTIPLY"; st.inputs[1].default_value = emit
        L.new(fo.outputs[0], st.inputs[0]); L.new(st.outputs[0], b.inputs["Emission Strength"])
    return m


def _mat_puff(name, L_):
    """Stilisierter Comic-Wolken-Shader: weiche Grundfarbe (col -> col2 ueber Alter) + dezenter Fresnel-Rim."""
    m = bpy.data.materials.new(name); m.use_nodes = True; nt = m.node_tree; N, L = nt.nodes, nt.links
    b = N["Principled BSDF"]
    b.inputs["Roughness"].default_value = L_["rough"]
    if "Specular IOR Level" in b.inputs:
        b.inputs["Specular IOR Level"].default_value = 0.12
    at = N.new("ShaderNodeAttribute"); at.attribute_type = "INSTANCER"; at.attribute_name = "age"
    mx = N.new("ShaderNodeMix"); mx.data_type = "RGBA"
    mx.inputs[6].default_value = lin(L_["col"]); mx.inputs[7].default_value = lin(L_.get("col2") or L_["col"])
    L.new(at.outputs["Fac"], mx.inputs[0])
    if L_.get("rim_strength", 0.0) > 0:
        lw = N.new("ShaderNodeLayerWeight"); lw.inputs["Blend"].default_value = 0.35
        rm = N.new("ShaderNodeMix"); rm.data_type = "RGBA"
        fac = N.new("ShaderNodeMath"); fac.operation = "MULTIPLY"; fac.inputs[1].default_value = L_["rim_strength"]
        L.new(lw.outputs["Facing"], fac.inputs[0])
        L.new(fac.outputs[0], rm.inputs[0])
        L.new(mx.outputs[2], rm.inputs[6]); rm.inputs[7].default_value = lin(L_.get("rim", "ffffff"))
        L.new(rm.outputs[2], b.inputs["Base Color"])
    else:
        L.new(mx.outputs[2], b.inputs["Base Color"])
    return m


def sprite(col="ffffff", col2=None, emit=0.0, emit_col=None, cool=None, shape="ico", rough=0.7, palette=None):
    """Kleinteile: shape ico (Brocken/Asche), sphere, flake (Schneeflocke), quad (Konfetti/Blatt).
    palette = Liste aus Hex-Farben fuer zufaellige Farbe pro Partikel (ueberschreibt col/col2)."""
    return dict(kind="sprite", col=col, col2=col2, emit=emit, emit_col=emit_col, cool=cool,
                shape=shape, rough=rough, palette=tuple(palette) if palette else None)


def puff(col="f5f4f0", col2="d6d8dc", rim="ffffff", rim_strength=0.35, rough=0.88, shape="sphere", shadow=False):
    """Stilisierte 2.5D/Comic-Wolke (Poof, Staub, Comic-Rauch): instanzierte glatte Kugeln + Fresnel-Rim,
    kein EEVEE-Volumen-Blur und deutlich schneller als billow."""
    return dict(kind="puff", col=col, col2=col2, rim=rim, rim_strength=rim_strength,
                rough=rough, shape=shape, shadow=shadow)


def streak(col, emit=0.0, stretch=0.06, width=1.0, cool=None, rough=0.2):
    """Exakt in Flugrichtung gestreckt: Laenge = size * (1 + stretch * |v| * fps)."""
    return dict(kind="streak", col=col, emit=emit, stretch=stretch, width=width, cool=cool, rough=rough)


def flame(hot="ffdf4a", mid="ff5e00", cool="b81800", emit=1.9, width=0.62, sharp=0.035, scroll=2.2, noise=1.7, detail=1.2):
    """Scharfe Flammen-Karte: zur Kamera gedrehte Flaeche, Flammenform per Shader mit harter Kante (Comic-Look).
    hot/mid/cool = Farbe innen/mitte/Rand, sharp = Kantenbreite (klein = harte Kante), scroll = Aufwaertsbewegung der Zungen."""
    return dict(kind="flame", hot=hot, mid=mid, cool=cool, emit=emit, width=width, sharp=sharp, scroll=scroll, noise=noise, detail=detail)


def flame3d(hot="ffe84a", mid="ff7b00", cool="d92200", deep="6e0a00", emit=2.2, width=0.44, scroll=3.0, noise=2.4):
    """Stilisierte 3D-Flammentropfen (opak, keinerlei Alpha-Sortierfehler, 360-Grad-tauglich, sattes AgX-Feuer).
    Farbe laeuft ueber Hoehe, Fresnel-Rand und Alter von goldgelb -> orange -> tiefrot."""
    return dict(kind="flame3d", hot=hot, mid=mid, cool=cool, deep=deep, emit=emit, width=width, scroll=scroll, noise=noise)


def billow(col, density=1.0, emit=0.0, emit_col="ff6a1a", noise=1.6, detail=4.0, voxel=None, anisotropy=0.2, edge=0.55, stretch_z=1.0, soft=1.0):
    """Weiche Volumenwolke. density = Dichte im Kern, noise = Massstab der Ballen (1/m * Groesse), voxel = Voxelgroesse (m).
    emit > 0: gluehender Kern (nur im dichten Inneren der Wolke, aeusserer Rauch bleibt dunkel)."""
    return dict(kind="billow", col=col, density=density, emit=emit, emit_col=emit_col, noise=noise,
                detail=detail, voxel=voxel, aniso=anisotropy, edge=edge, sz=stretch_z, soft=soft)


def _shape_obj(name, shape, coll):
    import bmesh
    from mathutils import Matrix
    bm = bmesh.new()
    if shape == "ico":
        bmesh.ops.create_icosphere(bm, subdivisions=1, radius=0.5)
    elif shape == "sphere":
        bmesh.ops.create_icosphere(bm, subdivisions=2, radius=0.5)
    elif shape == "flake":
        for a in range(3):
            r = bmesh.ops.create_grid(bm, x_segments=1, y_segments=1, size=0.5)
            bmesh.ops.rotate(bm, verts=r["verts"], cent=(0, 0, 0),
                             matrix=Matrix.Rotation(a * math.pi / 3, 3, "Z") @ Matrix.Rotation(math.pi / 2, 3, "X"))
    elif shape == "quad":
        bmesh.ops.create_grid(bm, x_segments=1, y_segments=1, size=0.5)
    elif shape == "streak":
        bmesh.ops.create_cone(bm, cap_ends=True, segments=6, radius1=0.5, radius2=0.08, depth=1.0)
    elif shape == "card":
        bm.loops.layers.uv.new("UVMap")   # calc_uvs braucht eine vorhandene UV-Ebene
        bmesh.ops.create_grid(bm, x_segments=1, y_segments=1, size=0.5, calc_uvs=True)
        bmesh.ops.rotate(bm, verts=bm.verts, cent=(0, 0, 0), matrix=Matrix.Rotation(math.pi / 2, 3, "X"))   # XZ-Ebene, Normale -Y
        bmesh.ops.translate(bm, verts=bm.verts, vec=(0, 0, 0.5))                                             # Fuss am Partikel
    elif shape == "flame3d":
        bmesh.ops.create_uvsphere(bm, u_segments=14, v_segments=10, radius=0.5)
        for v in bm.verts:
            u = max(0.0, min(1.0, v.co.z + 0.5))              # 0 am Fuss, 1 an der Spitze
            # Tropfenform: unten rundlich-bauchig, nach oben schlank zu einer geschwungenen Spitze
            taper = (1.0 - u) ** 0.68 * (0.78 + 0.55 * math.sin(min(1.0, u * 1.45) * math.pi))
            r0 = math.hypot(v.co.x, v.co.y)
            if r0 > 1e-6:
                scale_r = 0.86 * taper / max(0.25, math.sin(u * math.pi) if 0.01 < u < 0.99 else 1.0)
                # Direktes Profil ueber Winkel, damit keine Einschnuerung entsteht
                ang = math.atan2(v.co.y, v.co.x)
                rad = 0.42 * math.sin(u * math.pi) * ((1.0 - u) ** 0.62) * 1.45
                v.co.x = rad * math.cos(ang) + 0.17 * (u ** 1.55) * math.sin(u * 5.2)
                v.co.y = rad * math.sin(ang) + 0.12 * (u ** 1.70) * math.cos(u * 4.1)
            else:
                v.co.x = 0.17 * (u ** 1.55) * math.sin(u * 5.2)
                v.co.y = 0.12 * (u ** 1.70) * math.cos(u * 4.1)
            v.co.z = u
    me = bpy.data.meshes.new(name); bm.to_mesh(me); bm.free()
    for p in me.polygons:
        p.use_smooth = shape in ("ico", "sphere", "streak", "flame3d")
    o = bpy.data.objects.new(name, me); coll.objects.link(o); o.hide_render = True; o.hide_viewport = True
    _OWNED_OBJS.append(o)
    return o


def _flame_mat(name, L_):
    """Flammen-Shader: Tropfenform (UV) + nach oben laufendes 4D-Rauschen -> harte Kante; Farbe nach Hitze, Groesse schrumpft mit dem Alter."""
    m = bpy.data.materials.new(name); m.use_nodes = True; nt = m.node_tree; N, L = nt.nodes, nt.links
    for n in list(N):
        if n.type != "OUTPUT_MATERIAL": N.remove(n)
    out = N["Material Output"]
    if hasattr(m, "surface_render_method"): m.surface_render_method = "DITHERED"
    if hasattr(m, "use_transparent_shadow"): m.use_transparent_shadow = False

    def M(op, a=None, b=None, va=None, vb=None):
        n = N.new("ShaderNodeMath"); n.operation = op
        if va is not None: n.inputs[0].default_value = va
        if vb is not None: n.inputs[1].default_value = vb
        if a is not None: L.new(a, n.inputs[0])
        if b is not None: L.new(b, n.inputs[1])
        return n.outputs[0]

    def IA(nm):
        a = N.new("ShaderNodeAttribute"); a.attribute_type = "INSTANCER"; a.attribute_name = nm
        return a.outputs["Fac"]

    uv = N.new("ShaderNodeTexCoord").outputs["UV"]; sp = N.new("ShaderNodeSeparateXYZ"); L.new(uv, sp.inputs[0])
    u, v = sp.outputs[0], sp.outputs[1]
    age, tsec, seed = IA("age"), IA("tsec"), IA("seed")
    du = M("SUBTRACT", u, None, vb=0.5)
    wid = M("ADD", M("MULTIPLY", v, None, vb=1.6), None, vb=1.0)
    dxs = M("MULTIPLY", M("MULTIPLY", du, None, vb=2.0), wid)
    dy = M("MULTIPLY", M("SUBTRACT", v, None, vb=0.28), None, vb=1.35)
    rad = M("SQRT", M("ADD", M("MULTIPLY", dxs, dxs), M("MULTIPLY", dy, dy)))
    base = M("SUBTRACT", None, rad, va=1.0)
    cv = N.new("ShaderNodeCombineXYZ"); L.new(M("MULTIPLY", u, None, vb=L_["noise"]), cv.inputs[0])
    L.new(M("SUBTRACT", M("MULTIPLY", v, None, vb=L_["noise"] * 1.3), M("MULTIPLY", tsec, None, vb=L_["scroll"])), cv.inputs[1])
    nz = N.new("ShaderNodeTexNoise"); nz.noise_dimensions = "4D"
    nz.inputs["Detail"].default_value = L_.get("detail", 1.2); nz.inputs["Roughness"].default_value = 0.5
    L.new(cv.outputs[0], nz.inputs["Vector"])
    L.new(M("ADD", M("MULTIPLY", seed, None, vb=17.0), M("MULTIPLY", tsec, None, vb=0.8)), nz.inputs["W"])
    val = M("ADD", base, M("MULTIPLY", M("SUBTRACT", nz.outputs["Fac"], None, vb=0.5), None, vb=0.95))
    thr = M("ADD", M("MULTIPLY", age, None, vb=0.42), None, vb=0.18)
    rel = M("SUBTRACT", val, thr)
    mask = N.new("ShaderNodeMapRange"); mask.inputs["From Min"].default_value = 0.0; mask.inputs["From Max"].default_value = L_["sharp"]
    L.new(rel, mask.inputs["Value"])
    cr = N.new("ShaderNodeValToRGB"); el = cr.color_ramp.elements
    el[0].position = 0.0; el[0].color = lin(L_["cool"]); el[1].position = 0.55; el[1].color = lin(L_["hot"])
    e2 = el.new(0.2); e2.color = lin(L_["mid"])
    L.new(M("MULTIPLY", rel, None, vb=1.8), cr.inputs["Fac"])
    em = N.new("ShaderNodeEmission"); L.new(cr.outputs["Color"], em.inputs["Color"])
    L.new(M("MULTIPLY", M("SUBTRACT", None, age, va=1.15), None, vb=L_["emit"]), em.inputs["Strength"])
    tr = N.new("ShaderNodeBsdfTransparent"); mx = N.new("ShaderNodeMixShader")
    L.new(mask.outputs["Result"], mx.inputs[0]); L.new(tr.outputs[0], mx.inputs[1]); L.new(em.outputs[0], mx.inputs[2])
    L.new(mx.outputs[0], out.inputs["Surface"])
    return m


def _mat_flame3d(name, L_):
    """Opaker 3D-Flammen-Shader: satte AgX-Farben ueber Hoehe (Generated.Z), Fresnel-Rand, Alter und 4D-Noise."""
    m = bpy.data.materials.new(name); m.use_nodes = True; nt = m.node_tree; N, L = nt.nodes, nt.links
    for n in list(N):
        if n.type != "OUTPUT_MATERIAL": N.remove(n)
    out = N["Material Output"]

    def M(op, a=None, b=None, va=None, vb=None, clamp=False):
        n = N.new("ShaderNodeMath"); n.operation = op; n.use_clamp = clamp
        if va is not None: n.inputs[0].default_value = va
        if vb is not None: n.inputs[1].default_value = vb
        if a is not None: L.new(a, n.inputs[0])
        if b is not None: L.new(b, n.inputs[1])
        return n.outputs[0]

    def IA(nm):
        a = N.new("ShaderNodeAttribute"); a.attribute_type = "INSTANCER"; a.attribute_name = nm
        return a.outputs["Fac"]

    tc = N.new("ShaderNodeTexCoord")
    sp = N.new("ShaderNodeSeparateXYZ"); L.new(tc.outputs["Generated"], sp.inputs[0])
    z = sp.outputs[2]
    lw = N.new("ShaderNodeLayerWeight"); lw.inputs["Blend"].default_value = 0.35
    facing = lw.outputs["Facing"]
    age, tsec, seed = IA("age"), IA("tsec"), IA("seed")

    # Nach oben laufendes 4D-Noise fuer lebendige Glut-Baender auf dem 3D-Tropfen
    sp_o = N.new("ShaderNodeSeparateXYZ"); L.new(tc.outputs["Object"], sp_o.inputs[0])
    cv = N.new("ShaderNodeCombineXYZ")
    L.new(sp_o.outputs[0], cv.inputs[0]); L.new(sp_o.outputs[1], cv.inputs[1])
    L.new(M("SUBTRACT", sp_o.outputs[2], M("MULTIPLY", tsec, None, vb=L_["scroll"])), cv.inputs[2])
    nz = N.new("ShaderNodeTexNoise"); nz.noise_dimensions = "4D"
    nz.inputs["Scale"].default_value = L_["noise"]; nz.inputs["Detail"].default_value = 2.0
    L.new(cv.outputs[0], nz.inputs["Vector"])
    L.new(M("ADD", M("MULTIPLY", seed, None, vb=13.0), M("MULTIPLY", tsec, None, vb=1.2)), nz.inputs["W"])

    # Hitze-Faktor: 1 = heisser goldgelber Kern unten innen, 0 = tiefroter Rand / Spitze / alt
    h1 = M("SUBTRACT", None, M("MULTIPLY", z, None, vb=0.78), va=1.28)
    h2 = M("SUBTRACT", h1, M("MULTIPLY", facing, None, vb=0.38))
    h3 = M("SUBTRACT", h2, M("MULTIPLY", age, None, vb=0.42))
    heat = M("ADD", h3, M("MULTIPLY", M("SUBTRACT", nz.outputs["Fac"], None, vb=0.5), None, vb=0.28), clamp=True)

    cr = N.new("ShaderNodeValToRGB"); el = cr.color_ramp.elements
    el[0].position = 0.0;  el[0].color = lin(L_["deep"])
    el[1].position = 0.78; el[1].color = lin(L_["hot"])
    e1 = el.new(0.24); e1.color = lin(L_["cool"])
    e2 = el.new(0.52); e2.color = lin(L_["mid"])
    L.new(heat, cr.inputs["Fac"])

    em = N.new("ShaderNodeEmission")
    L.new(cr.outputs["Color"], em.inputs["Color"])
    st = M("MULTIPLY", M("ADD", M("MULTIPLY", heat, None, vb=0.95), None, vb=0.55), None, vb=L_["emit"])
    L.new(st, em.inputs["Strength"])
    L.new(em.outputs[0], out.inputs["Surface"])
    return m


def _vol_mat(name, L_):
    """Volumen-Material: Dichte-Gitter * 4D-Ballen-Noise + optionales Kern-Gluehen (nur im dichten Inneren)."""
    m = bpy.data.materials.new(name); m.use_nodes = True; nt = m.node_tree; N, L = nt.nodes, nt.links
    for n in list(N):
        if n.type != "OUTPUT_MATERIAL": N.remove(n)
    out = N["Material Output"]; pv = N.new("ShaderNodeVolumePrincipled"); L.new(pv.outputs[0], out.inputs["Volume"])
    pv.inputs["Color"].default_value = lin(L_["col"]); pv.inputs["Anisotropy"].default_value = L_["aniso"]
    dg = N.new("ShaderNodeAttribute"); dg.attribute_name = "density"
    tc = N.new("ShaderNodeTexCoord")
    nz = N.new("ShaderNodeTexNoise"); nz.noise_dimensions = "4D"; nz.inputs["Scale"].default_value = L_["noise"]
    nz.inputs["Detail"].default_value = L_["detail"]; nz.inputs["Roughness"].default_value = 0.62
    vm = N.new("ShaderNodeVectorMath"); vm.operation = "MULTIPLY"; vm.inputs[1].default_value = (1.0, 1.0, 1.0 / L_.get("sz", 1.0))
    L.new(tc.outputs["Object"], vm.inputs[0]); L.new(vm.outputs[0], nz.inputs["Vector"])
    tw = N.new("ShaderNodeAttribute"); tw.attribute_type = "OBJECT"; tw.attribute_name = "fx_time"
    L.new(tw.outputs["Fac"], nz.inputs["W"])
    sf = L_.get("soft", 1.0)
    mr = N.new("ShaderNodeMapRange"); mr.inputs["From Min"].default_value = L_["edge"] - 0.25 * sf; mr.inputs["From Max"].default_value = L_["edge"] + 0.2 * sf
    L.new(nz.outputs["Fac"], mr.inputs["Value"])
    mul = N.new("ShaderNodeMath"); mul.operation = "MULTIPLY"; L.new(dg.outputs["Fac"], mul.inputs[0]); L.new(mr.outputs["Result"], mul.inputs[1])
    sc = N.new("ShaderNodeMath"); sc.operation = "MULTIPLY"; sc.inputs[1].default_value = L_["density"]; L.new(mul.outputs[0], sc.inputs[0])
    L.new(sc.outputs[0], pv.inputs["Density"])
    if L_["emit"] > 0:
        # Kern-Maske: nur dichte, heisse Bereiche gluehen; duenne Rauchraender bleiben dunkel
        core = N.new("ShaderNodeMapRange"); core.inputs["From Min"].default_value = 0.45; core.inputs["From Max"].default_value = 0.95
        L.new(mul.outputs[0], core.inputs["Value"])
        he = N.new("ShaderNodeMath"); he.operation = "MULTIPLY"; he.inputs[1].default_value = L_["emit"]
        L.new(core.outputs["Result"], he.inputs[0])
        pv.inputs["Emission Color"].default_value = lin(L_["emit_col"])
        L.new(he.outputs[0], pv.inputs["Emission Strength"])
    return m


def _gn_instances(name, inst_obj, mat, align_vel=False):
    ng = bpy.data.node_groups.new(name, "GeometryNodeTree")
    ng.interface.new_socket("Geometry", in_out="INPUT", socket_type="NodeSocketGeometry")
    ng.interface.new_socket("Geometry", in_out="OUTPUT", socket_type="NodeSocketGeometry")
    N, L = ng.nodes, ng.links; gi = N.new("NodeGroupInput"); go = N.new("NodeGroupOutput")
    oi = N.new("GeometryNodeObjectInfo"); oi.inputs["Object"].default_value = inst_obj
    mp = N.new("GeometryNodeMeshToPoints"); L.new(gi.outputs[0], mp.inputs["Mesh"])
    iop = N.new("GeometryNodeInstanceOnPoints"); L.new(mp.outputs[0], iop.inputs["Points"]); L.new(oi.outputs["Geometry"], iop.inputs["Instance"])
    sa = N.new("GeometryNodeInputNamedAttribute"); sa.data_type = "FLOAT_VECTOR"; sa.inputs["Name"].default_value = "scl"
    L.new(sa.outputs["Attribute"], iop.inputs["Scale"])
    if align_vel:
        va = N.new("GeometryNodeInputNamedAttribute"); va.data_type = "FLOAT_VECTOR"; va.inputs["Name"].default_value = "vel"
        al = N.new("FunctionNodeAlignRotationToVector"); al.axis = "Z"
        L.new(va.outputs["Attribute"], al.inputs["Vector"])
        L.new(al.outputs["Rotation"], iop.inputs["Rotation"])
    else:
        ra = N.new("GeometryNodeInputNamedAttribute"); ra.data_type = "FLOAT_VECTOR"; ra.inputs["Name"].default_value = "rot"
        e2r = N.new("FunctionNodeEulerToRotation"); L.new(ra.outputs["Attribute"], e2r.inputs[0])
        L.new(e2r.outputs[0], iop.inputs["Rotation"])
    sm = N.new("GeometryNodeSetMaterial"); sm.inputs["Material"].default_value = mat; L.new(iop.outputs[0], sm.inputs["Geometry"])
    L.new(sm.outputs[0], go.inputs[0])
    return ng


def _gn_volume(name, mat, voxel):
    ng = bpy.data.node_groups.new(name, "GeometryNodeTree")
    ng.interface.new_socket("Geometry", in_out="INPUT", socket_type="NodeSocketGeometry")
    ng.interface.new_socket("Geometry", in_out="OUTPUT", socket_type="NodeSocketGeometry")
    N, L = ng.nodes, ng.links; gi = N.new("NodeGroupInput"); go = N.new("NodeGroupOutput")
    mp = N.new("GeometryNodeMeshToPoints"); L.new(gi.outputs[0], mp.inputs["Mesh"])
    rad = N.new("GeometryNodeInputNamedAttribute"); rad.data_type = "FLOAT"; rad.inputs["Name"].default_value = "size"
    L.new(rad.outputs["Attribute"], mp.inputs["Radius"])
    pv = N.new("GeometryNodePointsToVolume"); pv.inputs["Density"].default_value = 1.0
    if "Resolution Mode" in pv.inputs: pv.inputs["Resolution Mode"].default_value = "Size"
    else:
        try: pv.resolution_mode = "VOXEL_SIZE"
        except Exception: pass
    pv.inputs["Voxel Size"].default_value = voxel
    L.new(mp.outputs[0], pv.inputs["Points"])
    r2 = N.new("GeometryNodeInputRadius"); L.new(r2.outputs[0], pv.inputs["Radius"])
    sm = N.new("GeometryNodeSetMaterial"); sm.inputs["Material"].default_value = mat; L.new(pv.outputs[0], sm.inputs["Geometry"])
    L.new(sm.outputs[0], go.inputs[0])
    return ng


# ------------------------------------------------------------------ Emitter
class Emitter:
    def __init__(self, name, count, t0, t1, spawn, life=(2.0, 4.0), gravity=(0, 0, -9.81), drag=0.0, wind=(0, 0, 0),
                 turb=(0.0, 0.1, 0.5), size=(0.1, 0.1), size_pow=1.0, look=None, seed=1, ground=None, bounce=0.0,
                 kill_on_ground=False, buoy=0.0, dt=1 / 15, coll=None, time_fn=None, start_full=False,
                 avoid_camera=0.0, cull_behind=False, fade_out=0.0):
        """count Partikel, gleichmaessig geboren zwischen t0 und t1. life = (min, max) Lebensdauer (s).
        drag: Annaeherung an wind + Turbulenz (1/s). turb = (Staerke m/s, Massstab 1/m, Tempo).
        size = (Start, Ende) Durchmesser (m) ueber das Alter; size_pow formt die Kurve (0.5 = schnell gross).
        buoy: Auftrieb, der mit dem Alter abnimmt (m/s^2, z. B. heisse Asche). ground: Hoehe (float) oder fn(x, y) -> z.
        start_full: Partikel schon zu Beginn ueber ihre ganze Lebenszeit verteilt (Regen, der schon faellt).
        cull_behind: Partikel hinter der Kamera verwerfen (spart ~50 % Geometrie bei Regen/Schnee/Laub).
        fade_out: Anteil am Lebensende (0..0.9), ueber den Partikel sauber auf 0 schrumpfen (z. B. 0.25 fuer Poof)."""
        self.name = name; self.n = int(count); self.t0, self.t1 = t0, t1; self.spawn = spawn
        self.g = np.asarray(gravity, dtype=np.float64); self.drag = float(drag); self.wind = np.asarray(wind, dtype=np.float64)
        self.turb = turb; self.size = size; self.size_pow = size_pow; self.ground = ground; self.bounce = float(bounce)
        self.kill = bool(kill_on_ground); self.buoy = float(buoy); self.dt = dt; self.time_fn = time_fn
        self.avoid = float(avoid_camera); self.cull_behind = bool(cull_behind); self.fade_out = float(fade_out)
        rng = np.random.default_rng(seed); self.seed = seed
        span = max(1e-6, t1 - t0)
        self.birth = t0 + span * (np.arange(self.n) + rng.uniform(0, 1, self.n)) / self.n
        self.life = rng.uniform(life[0], life[1], self.n)
        if start_full:
            self.birth -= self.life * rng.uniform(0, 1, self.n)
        self.p0, self.v0 = spawn(rng, self.n, self.birth)
        self.rnd = rng.uniform(0, 1, (self.n, 4))
        self.look = look or sprite("777777")
        self._palette_rgba = None
        if self.look.get("palette"):
            pal = np.array([lin(c) for c in self.look["palette"]], dtype=np.float32)
            pidx = np.floor(self.rnd[:, 3] * len(pal)).astype(np.int32) % len(pal)
            self._palette_rgba = pal[pidx]
        c = coll or _coll()
        me = bpy.data.meshes.new(name); self.obj = bpy.data.objects.new(name, me); c.objects.link(self.obj)
        L_ = self.look
        if L_["kind"] == "billow":
            # Voxel-Schutz fuer sehr grosse Wolken (verhindert RAM-Explosion in EEVEE)
            vox = L_["voxel"] or max(0.02, max(size) / 12.0)
            mat = _vol_mat(name + "_vol", L_); mod = self.obj.modifiers.new("fx", "NODES"); mod.node_group = _gn_volume(name + "_gn", mat, vox)
        elif L_["kind"] == "flame":
            inst = _shape_obj(name + "_shape", "card", c); mat = _flame_mat(name + "_mat", L_)
            mod = self.obj.modifiers.new("fx", "NODES"); mod.node_group = _gn_instances(name + "_gn", inst, mat)
        elif L_["kind"] == "flame3d":
            inst = _shape_obj(name + "_shape", "flame3d", c); mat = _mat_flame3d(name + "_mat", L_)
            mod = self.obj.modifiers.new("fx", "NODES"); mod.node_group = _gn_instances(name + "_gn", inst, mat)
        elif L_["kind"] == "puff":
            inst = _shape_obj(name + "_shape", L_.get("shape", "sphere"), c); mat = _mat_puff(name + "_mat", L_)
            mod = self.obj.modifiers.new("fx", "NODES"); mod.node_group = _gn_instances(name + "_gn", inst, mat)
        else:
            shape = "streak" if L_["kind"] == "streak" else L_["shape"]
            inst = _shape_obj(name + "_shape", shape, c)
            mat = _mat_sprite(name + "_mat", L_["col"], L_.get("col2"), L_["emit"], L_.get("emit_col"),
                              L_.get("rough", 0.7), L_.get("cool"), use_palette=bool(L_.get("palette")))
            mod = self.obj.modifiers.new("fx", "NODES")
            mod.node_group = _gn_instances(name + "_gn", inst, mat, align_vel=(L_["kind"] == "streak"))
        if L_["kind"] == "puff":
            self.obj.visible_shadow = bool(L_.get("shadow", False))
        else:
            self.obj.visible_shadow = L_["kind"] not in ("billow", "flame", "flame3d") and L_.get("emit", 0) == 0
        _EMITTERS.append(self)

    def state(self, t):
        """Positionen/Geschwindigkeiten aller lebenden Partikel zur Zeit t (deterministisch)."""
        age = t - self.birth; alive = (age >= 0) & (age < self.life)
        idx = np.nonzero(alive)[0]
        if idx.size == 0:
            return idx, np.zeros((0, 3)), np.zeros((0, 3)), np.zeros(0)
        p = self.p0[idx].copy(); v = self.v0[idx].copy(); a = age[idx]; b = self.birth[idx]
        amp, scl, spd = self.turb
        # Analytischer Fast-Path (kein Turbulenz-Feld, kein Auftrieb, kein Boden-Abprall)
        if amp == 0.0 and self.buoy == 0.0 and (self.ground is None or self.kill):
            if self.drag == 0.0:
                p = p + v * a[:, None] + 0.5 * self.g[None, :] * (a * a)[:, None]
                v = v + self.g[None, :] * a[:, None]
            else:
                vt = self.wind + self.g / self.drag
                e = np.exp(-self.drag * a)[:, None]
                dv = v - vt[None, :]
                v = vt[None, :] + dv * e
                p = p + vt[None, :] * a[:, None] + dv * ((1.0 - e) / self.drag)
            if self.ground is not None:
                gz = self.ground(p[:, 0], p[:, 1]) if callable(self.ground) else float(self.ground)
                keep = p[:, 2] >= gz
                return idx[keep], p[keep], v[keep], (a / self.life[idx])[keep]
            return idx, p, v, a / self.life[idx]

        # Allgemeiner Integrator mit Maskierung (nur aktive, lebende Partikel rechnen)
        steps = int(math.ceil(a.max() / self.dt))
        dead = np.zeros(len(idx), bool)
        for k in range(steps):
            h = np.clip(a - k * self.dt, 0.0, self.dt)
            act = (h > 0.0) & (~dead)
            if not act.any():
                break
            pa = p[act]; va = v[act]; ha = h[act]
            acc = np.broadcast_to(self.g, pa.shape).copy()
            if self.buoy:
                acc[:, 2] += self.buoy * math.exp(-(k * self.dt) / 2.5)
            if self.drag:
                if amp:
                    tka = b[act] + k * self.dt
                    target = self.wind[None, :] + curl(pa, tka, scl, spd, self.seed) * amp
                else:
                    target = self.wind[None, :]
                acc += self.drag * (target - va)
            va = va + acc * ha[:, None]
            pa = pa + va * ha[:, None]
            if self.ground is not None:
                gz = self.ground(pa[:, 0], pa[:, 1]) if callable(self.ground) else np.full(len(pa), float(self.ground))
                hit = pa[:, 2] < gz
                if hit.any():
                    pa[hit, 2] = gz[hit]
                    va[hit, 2] = -va[hit, 2] * self.bounce; va[hit, :2] *= 0.6
                    if self.kill:
                        act_idx = np.nonzero(act)[0]
                        dead[act_idx[hit]] = True
            p[act] = pa; v[act] = va
        keep = ~dead
        return idx[keep], p[keep], v[keep], (a / self.life[idx])[keep]

    def update(self, t):
        idx, p, v, an = self.state(t)
        cam = bpy.context.scene.camera
        if cam is not None and len(idx):
            c = np.asarray(cam.matrix_world.translation)
            if self.cull_behind:
                fwd = np.asarray(cam.matrix_world.to_3x3() @ Vector((0.0, 0.0, -1.0)))
                ok = ((p - c[None, :]) @ fwd) > -0.5
                idx, p, v, an = idx[ok], p[ok], v[ok], an[ok]
            if self.avoid and len(idx):
                ok = np.linalg.norm(p - c[None, :], axis=1) > self.avoid
                idx, p, v, an = idx[ok], p[ok], v[ok], an[ok]
        self.obj["fx_time"] = float(t) * 0.35
        me = self.obj.data; me.clear_geometry(); n = len(idx)
        if n == 0:
            me.update(); return
        me.vertices.add(n); me.vertices.foreach_set("co", p.astype(np.float32).ravel())
        s0, s1 = self.size; sz = s0 + (s1 - s0) * np.power(an, self.size_pow)
        sz = sz * (0.7 + 0.6 * self.rnd[idx, 0])
        if self.fade_out > 0.0:
            sz = sz * np.clip((1.0 - an) / self.fade_out, 0.0, 1.0)
        L_ = self.look

        def attr(nm, typ, data):
            at = me.attributes.get(nm) or me.attributes.new(nm, typ, "POINT")
            key = "vector" if typ == "FLOAT_VECTOR" else ("color" if typ == "FLOAT_COLOR" else "value")
            at.data.foreach_set(key, data.astype(np.float32).ravel())

        attr("age", "FLOAT", an)
        if self._palette_rgba is not None:
            attr("pcol", "FLOAT_COLOR", self._palette_rgba[idx])
        if L_["kind"] == "billow":
            win = 0.6 if L_["emit"] > 0 else 0.25
            fade = np.clip(np.minimum(an / 0.06, 1.0), 0, 1) * np.clip((1.0 - an) / win, 0, 1) ** 0.5
            attr("size", "FLOAT", sz * 0.5 * fade)
        elif L_["kind"] == "flame":
            attr("tsec", "FLOAT", an * self.life[idx]); attr("seed", "FLOAT", self.rnd[idx, 1])
            if cam is not None:
                c = np.asarray(cam.matrix_world.translation); d = c[None, :] - p
                ph = np.arctan2(d[:, 0], -d[:, 1])
            else:
                ph = np.zeros(n)
            rot = np.stack([np.zeros(n), np.zeros(n), ph], 1)
            scl = np.stack([sz * L_["width"], sz, sz], 1)
            attr("scl", "FLOAT_VECTOR", scl); attr("rot", "FLOAT_VECTOR", rot)
        elif L_["kind"] == "flame3d":
            attr("tsec", "FLOAT", an * self.life[idx]); attr("seed", "FLOAT", self.rnd[idx, 1])
            r = self.rnd[idx]
            # Lebendiges leichtes Wiegen + zufaellige Z-Drehung (360-Grad-3D-Tropfen)
            t_cur = an * self.life[idx]
            tilt_x = 0.16 * np.sin(t_cur * 7.5 + r[:, 1] * 6.28)
            tilt_y = 0.16 * np.cos(t_cur * 6.3 + r[:, 2] * 6.28)
            rot = np.stack([tilt_x, tilt_y, r[:, 3] * 6.28 + t_cur * 0.6], 1)
            w = sz * L_["width"]
            scl = np.stack([w, w, sz], 1)
            attr("scl", "FLOAT_VECTOR", scl); attr("rot", "FLOAT_VECTOR", rot)
        elif L_["kind"] == "streak":
            sp = np.linalg.norm(v, axis=1)
            w = sz * L_["width"]
            scl = np.stack([w, w, sz * (1.0 + L_["stretch"] * sp * FPS)], 1)
            attr("scl", "FLOAT_VECTOR", scl); attr("vel", "FLOAT_VECTOR", v)
        else:
            r = self.rnd[idx]; spin = (r[:, 1] - 0.5) * 6.0 * (an * self.life[idx])
            rot = np.stack([r[:, 2] * 6.28 + spin, r[:, 3] * 6.28, r[:, 1] * 6.28 + spin * 0.7], 1)
            scl = np.stack([sz, sz, sz], 1)
            attr("scl", "FLOAT_VECTOR", scl); attr("rot", "FLOAT_VECTOR", rot)
        me.update()


def _now(scene):
    if _TIME_FN[0]: return _TIME_FN[0](scene.frame_current)
    return (scene.frame_current - 1) / (scene.render.fps or FPS)


def _stickblend_fx_handler(scene, *_):
    t = _now(scene)
    for fn in _EXTRAS:
        try: fn(t)
        except ReferenceError: pass
    for e in _EMITTERS:
        try:
            if e.obj.name in bpy.data.objects:
                e.update(e.time_fn(t) if e.time_fn else t)
        except ReferenceError:
            pass


def install(time_fn=None):
    """Frame-Handler registrieren (einmal nach dem Aufbau der Szene). time_fn(frame) -> Sekunden, falls abweichend."""
    _TIME_FN[0] = time_fn
    hs = bpy.app.handlers.frame_change_pre
    for h in list(hs):
        if getattr(h, "__name__", "") in ("_stickblend_fx_handler", "_handler"):
            hs.remove(h)
    hs.append(_stickblend_fx_handler)
    _stickblend_fx_handler(bpy.context.scene)


def clear(purge=False):
    """Emitter- und Extra-Listen leeren und Frame-Handler abmelden. purge=True entfernt auch erzeugte Blender-Objekte."""
    hs = bpy.app.handlers.frame_change_pre
    for h in list(hs):
        if getattr(h, "__name__", "") == "_stickblend_fx_handler":
            hs.remove(h)
    if purge:
        for e in _EMITTERS:
            try:
                if e.obj and e.obj.name in bpy.data.objects:
                    bpy.data.objects.remove(e.obj, do_unlink=True)
            except ReferenceError:
                pass
        for o in _OWNED_OBJS:
            try:
                if o and o.name in bpy.data.objects:
                    bpy.data.objects.remove(o, do_unlink=True)
            except ReferenceError:
                pass
    _EMITTERS.clear(); _EXTRAS.clear(); _OWNED_OBJS.clear()


def volume_quality(scene=None, final=True, start=0.5, end=3000.0):
    """EEVEE-Volumen fuer Rauch/Asche: Eigenschatten an, feines Raster, Bereich passend zur Szene (m)."""
    sc = scene or bpy.context.scene; ee = sc.eevee
    ee.use_volumetric_shadows = True; ee.volumetric_shadow_samples = 32 if final else 16
    ee.volumetric_tile_size = "4" if final else "8"; ee.volumetric_samples = 128 if final else 64
    ee.volumetric_start = start; ee.volumetric_end = end
    if hasattr(ee, "volumetric_sample_distribution"): ee.volumetric_sample_distribution = 0.9


# ================================================================== Fertige Effekte (Presets)
# count in den Presets = Partikel GLEICHZEITIG im Bild; daraus die Gesamtzahl ueber t0..t1.
def _tot(count, t0, t1, life):
    return max(1, int(count * (t1 - t0) / (0.5 * (life[0] + life[1]))))


def _box_over_ground(center, size, z_offset, vel, spread, ground, center_fn=None):
    base = box((center[0], center[1], z_offset), size, vel=vel, spread=spread,
               center_fn=(lambda t: (*center_fn(t)[:2], z_offset)) if center_fn else None)
    if not callable(ground):
        return base
    def f(rng, n, birth):
        p, v = base(rng, n, birth)
        p[:, 2] += ground(p[:, 0], p[:, 1])
        return p, v
    return f


def rain(name, center, size=(30, 30), top=14.0, ground=0.0, count=14000, t0=-2.0, t1=60.0, wind=(1.5, 0, 0),
         speed=9.0, splash=True, col="cfe3ff", seed=11, center_fn=None):
    """Regen in einem Kasten um center (x, y) - am besten um die Kamera legen (center_fn(t) folgt ihr).
    Tropfen als duenne Striche, beim Aufprall kleine Spritzer (auch auf unebenem Gelaende ground=fn(x, y))."""
    g0 = 0.0 if callable(ground) else float(ground)
    zc = g0 + top * 0.5
    life = top / speed + 0.25
    drops = Emitter(name, count=_tot(count, t0, t1, (life * 0.9, life * 1.1)), t0=t0, t1=t1,
                    life=(life * 0.9, life * 1.1), start_full=True,
                    spawn=_box_over_ground(center, (size[0], size[1], top), zc, vel=(wind[0], wind[1], -speed),
                                           spread=0.3, ground=ground, center_fn=center_fn),
                    gravity=(0, 0, 0), size=(0.014, 0.014), ground=ground, kill_on_ground=True,
                    avoid_camera=1.6, cull_behind=True,
                    look=streak(col, emit=0.9, stretch=0.075, width=0.6, rough=0.1), seed=seed)
    out = [drops]
    if splash:
        n = int(count * 0.5)
        sp = Emitter(name + "_spritzer", count=_tot(n * 0.15, t0, t1, (0.12, 0.28)), t0=t0, t1=t1,
                     life=(0.12, 0.28), start_full=True,
                     spawn=_box_over_ground(center, (size[0], size[1], 0.0), g0 + 0.02, vel=(0, 0, 1.6),
                                            spread=0.7, ground=ground, center_fn=center_fn),
                     gravity=(0, 0, -9.81), size=(0.05, 0.02), avoid_camera=1.0, cull_behind=True,
                     look=sprite(col, emit=0.4, emit_col=col, shape="ico", rough=0.1), seed=seed + 1)
        out.append(sp)
    return out


def snow(name, center, size=(30, 30), top=12.0, ground=0.0, count=9000, t0=-2.0, t1=60.0, wind=(0.6, 0.2, 0),
         fall=1.1, flake=0.035, col="ffffff", seed=21, center_fn=None):
    """Schnee: langsam fallende, taumelnde Flocken (Wirbelfeld), leicht leuchtend, damit sie auch im Schatten lesbar sind."""
    g0 = 0.0 if callable(ground) else float(ground)
    zc = g0 + top * 0.5
    life = top / fall + 1.0
    return [Emitter(name, count=_tot(count, t0, t1, (life * 0.9, life * 1.1)), t0=t0, t1=t1,
                    life=(life * 0.9, life * 1.1), start_full=True,
                    spawn=_box_over_ground(center, (size[0], size[1], top), zc, vel=(wind[0], wind[1], -fall),
                                           spread=0.15, ground=ground, center_fn=center_fn),
                    gravity=(0, 0, 0), drag=1.5, wind=(wind[0], wind[1], -fall), turb=(0.7, 0.45, 0.6),
                    size=(flake, flake), ground=ground, kill_on_ground=True, avoid_camera=1.0, cull_behind=True,
                    look=sprite(col, emit=0.35, emit_col=col, shape="sphere", rough=0.9), seed=seed)]


def _realistic_fire_mat(name, radius, height, intensity=1.0):
    """Realistischer 3D-Volumen-Feuer-Shader (EEVEE): Domain-Warping per 4D-Turbulenz-Noise + physikalische Blackbody-Glut."""
    m = bpy.data.materials.new(name); m.use_nodes = True; nt = m.node_tree; N, L = nt.nodes, nt.links
    for n in list(N):
        if n.type != "OUTPUT_MATERIAL": N.remove(n)
    out = N["Material Output"]
    pv = N.new("ShaderNodeVolumePrincipled")
    pv.inputs["Color"].default_value = (0.04, 0.035, 0.03, 1.0)
    pv.inputs["Anisotropy"].default_value = 0.25
    L.new(pv.outputs[0], out.inputs["Volume"])

    def M(op, a=None, b=None, va=None, vb=None, clamp=False):
        n = N.new("ShaderNodeMath"); n.operation = op; n.use_clamp = clamp
        if va is not None: n.inputs[0].default_value = va
        if vb is not None: n.inputs[1].default_value = vb
        if a is not None: L.new(a, n.inputs[0])
        if b is not None: L.new(b, n.inputs[1])
        return n.outputs[0]

    tc = N.new("ShaderNodeTexCoord")
    # Objekt-Koordinaten: Domain ist ein Zylinder mit r=1, z in [0, 1] skaliert auf (radius*2.2, radius*2.2, height*1.65)
    sp = N.new("ShaderNodeSeparateXYZ"); L.new(tc.outputs["Object"], sp.inputs[0])
    ox, oy, oz = sp.outputs[0], sp.outputs[1], sp.outputs[2]
    tw = N.new("ShaderNodeAttribute"); tw.attribute_type = "OBJECT"; tw.attribute_name = "fx_time"
    t = tw.outputs["Fac"]

    # 1) Grosses aufsteigendes 4D-Wirbel-Noise (verformt die Flammenzungen organisch)
    c1 = N.new("ShaderNodeCombineXYZ")
    L.new(M("MULTIPLY", ox, None, vb=2.6), c1.inputs[0])
    L.new(M("MULTIPLY", oy, None, vb=2.6), c1.inputs[1])
    L.new(M("SUBTRACT", M("MULTIPLY", oz, None, vb=1.5), M("MULTIPLY", t, None, vb=3.4)), c1.inputs[2])
    n1 = N.new("ShaderNodeTexNoise"); n1.noise_dimensions = "4D"
    n1.inputs["Scale"].default_value = 1.95; n1.inputs["Detail"].default_value = 6.0
    n1.inputs["Roughness"].default_value = 0.64; n1.inputs["Distortion"].default_value = 1.15
    L.new(c1.outputs[0], n1.inputs["Vector"]); L.new(M("MULTIPLY", t, None, vb=1.1), n1.inputs["W"])

    # 2) Feines, schnelleres Filament-Noise fuer zarte Flammenspitzen
    c2 = N.new("ShaderNodeCombineXYZ")
    L.new(M("MULTIPLY", ox, None, vb=4.8), c2.inputs[0])
    L.new(M("MULTIPLY", oy, None, vb=4.8), c2.inputs[1])
    L.new(M("SUBTRACT", M("MULTIPLY", oz, None, vb=2.9), M("MULTIPLY", t, None, vb=5.5)), c2.inputs[2])
    n2 = N.new("ShaderNodeTexNoise"); n2.noise_dimensions = "4D"
    n2.inputs["Scale"].default_value = 2.4; n2.inputs["Detail"].default_value = 5.0
    n2.inputs["Roughness"].default_value = 0.60; n2.inputs["Distortion"].default_value = 0.45
    L.new(c2.outputs[0], n2.inputs["Vector"]); L.new(M("MULTIPLY", t, None, vb=1.8), n2.inputs["W"])

    # Domain-Warp: Flamme taenzelt nach oben hin staerker und teilt sich in einzelne Zungen
    sp_n1 = N.new("ShaderNodeSeparateColor"); L.new(n1.outputs["Color"], sp_n1.inputs[0])
    warp_amt = M("MULTIPLY", M("POWER", M("MAXIMUM", oz, None, vb=0.001), None, vb=0.68), None, vb=1.05)
    wx = M("ADD", ox, M("MULTIPLY", M("SUBTRACT", sp_n1.outputs[0], None, vb=0.5), warp_amt))
    wy = M("ADD", oy, M("MULTIPLY", M("SUBTRACT", sp_n1.outputs[1], None, vb=0.5), warp_amt))
    rad = M("SQRT", M("ADD", M("MULTIPLY", wx, wx), M("MULTIPLY", wy, wy)))

    # Kegel-Profil: unten breit (~0.52), oben spitz zulaufend (~0.08) + weicher Fuss-Einblendung
    cone_r = M("MAXIMUM", M("SUBTRACT", None, M("MULTIPLY", oz, None, vb=0.46), va=0.52), None, vb=0.08)
    dist = M("DIVIDE", rad, cone_r)
    base_fade = N.new("ShaderNodeMapRange")
    base_fade.inputs["From Min"].default_value = 0.0; base_fade.inputs["From Max"].default_value = 0.08
    L.new(oz, base_fade.inputs["Value"])
    top_fade = N.new("ShaderNodeMapRange")
    top_fade.inputs["From Min"].default_value = 0.96; top_fade.inputs["From Max"].default_value = 0.14
    L.new(oz, top_fade.inputs["Value"])

    # Temperaturfeld: Kombination aus Kegel-Kern + starkem Wirbel + feinen Filamenten
    shape = M("MULTIPLY", M("SUBTRACT", None, dist, va=1.0), top_fade.outputs["Result"])
    turb = M("ADD", M("MULTIPLY", M("SUBTRACT", n1.outputs["Fac"], None, vb=0.47), None, vb=1.25),
             M("MULTIPLY", M("SUBTRACT", n2.outputs["Fac"], None, vb=0.50), None, vb=0.55))
    temp = M("MULTIPLY", M("ADD", shape, turb, clamp=True), base_fade.outputs["Result"], clamp=True)

    # Flammendichte (weiche Rauch-Absorption um die Flamme)
    smk = N.new("ShaderNodeMapRange")
    smk.inputs["From Min"].default_value = 0.12; smk.inputs["From Max"].default_value = 0.50
    L.new(temp, smk.inputs["Value"])
    L.new(M("MULTIPLY", smk.outputs["Result"], None, vb=1.1 * intensity), pv.inputs["Density"])

    # Physikalische Blackbody-Farbe (950 K Tiefrot -> 1850 K sattes Orange -> 3100 K Goldgelb -> 3750 K Kern)
    t_pow = M("POWER", temp, None, vb=1.45)
    kelvin = M("ADD", M("MULTIPLY", t_pow, None, vb=2800.0), None, vb=950.0)
    bb = N.new("ShaderNodeBlackbody"); L.new(kelvin, bb.inputs["Temperature"])
    L.new(bb.outputs["Color"], pv.inputs["Emission Color"])

    # Scharfe, zarte Flammen-Maske fuer die Emission
    fmask = N.new("ShaderNodeMapRange")
    fmask.inputs["From Min"].default_value = 0.24; fmask.inputs["From Max"].default_value = 0.72
    L.new(temp, fmask.inputs["Value"])
    em_st = M("MULTIPLY", M("POWER", fmask.outputs["Result"], None, vb=1.85), None, vb=16.0 * intensity)
    L.new(em_st, pv.inputs["Emission Strength"])
    return m


def _realistic_fire_domain(name, center, radius, height, intensity, center_fn=None):
    import bmesh
    bm = bmesh.new()
    bmesh.ops.create_cone(bm, cap_ends=True, segments=24, radius1=1.0, radius2=0.85, depth=1.0)
    bmesh.ops.translate(bm, verts=bm.verts, vec=(0, 0, 0.5))
    me = bpy.data.meshes.new(name + "_dom"); bm.to_mesh(me); bm.free()
    o = bpy.data.objects.new(name + "_dom", me)
    _coll().objects.link(o); _OWNED_OBJS.append(o)
    o.location = center
    o.scale = (radius * 2.3, radius * 2.3, height * 1.55)
    o.visible_shadow = False
    o.data.materials.append(_realistic_fire_mat(name + "_rmat", radius, height, intensity))
    o["fx_time"] = 0.0

    def upd(t, obj=o):
        obj["fx_time"] = float(t)
        if center_fn:
            obj.location = center_fn(t)

    _EXTRAS.append(upd)
    return o


def fire(name, center, radius=0.5, height=1.6, t0=-3.0, t1=60.0, intensity=1.0, smoke=True, light=True, seed=31, center_fn=None, style="realistic", sparks=True):
    """Feuer in mehreren Schichten: Flammen, Funken, Rauch & flackerndes Licht.
    style: 'realistic' (Standard: prozedurales 3D-Volumenfeuer mit 4D-Turbulenz & Blackbody-Glut),
           '3d' (stilisierte Comic-3D-Tropfen), 'cards' (2D-Karten) oder 'volume' (Partikel-Volumen).
    radius = Grundflaeche (m), height = ungefaehre Flammenhoehe (m)."""
    k = height / 1.6; r = radius
    cf = (lambda t: center_fn(t)) if center_fn else None
    up = 2.2 * k
    if style == "realistic":
        dom = _realistic_fire_domain(name, center, r, height, intensity, center_fn=cf)
        out = [dom]
        if sparks:
            out.append(Emitter(name + "_funken", count=_tot(32 * intensity, t0, t1, (0.65, 1.5)), t0=t0, t1=t1, life=(0.65, 1.5), start_full=True,
                               spawn=disc((center[0], center[1], center[2] + height * 0.25), r * 0.55, up=(0, 0, 2.5 * k), spread=0.75 * k, center_fn=cf),
                               gravity=(0, 0, -0.9), drag=0.65, wind=(0.18, 0, 1.15 * k), turb=(1.35 * k, 1.6 / k, 2.6),
                               size=(0.026 * k, 0.010 * k), look=streak("ffb840", emit=18, stretch=0.055, width=0.32, cool="ff3000"), seed=seed + 7))
    elif style == "3d":
        out = [Emitter(name + "_zungen", count=_tot(20 * intensity, t0, t1, (0.42, 0.76)), t0=t0, t1=t1, life=(0.42, 0.76), start_full=True,
                       spawn=disc(center, r * 0.62, up=(0, 0, 1.05 * k), spread=0.16 * k, center_fn=cf),
                       gravity=(0, 0, 0), buoy=2.0 * k, drag=1.8, wind=(0, 0, 1.15 * k), turb=(0.35 * k, 1.4 / k, 2.4),
                       size=(height * 0.92, height * 0.22), size_pow=0.82, fade_out=0.28,
                       look=flame3d(hot="ffe84a", mid="ff7b00", cool="d92200", deep="6e0a00", emit=2.2, width=0.44), seed=seed),
               Emitter(name + "_kern", count=_tot(9 * intensity, t0, t1, (0.28, 0.48)), t0=t0, t1=t1, life=(0.28, 0.48), start_full=True,
                       spawn=disc(center, r * 0.32, up=(0, 0, 0.65 * k), spread=0.08 * k, center_fn=cf),
                       gravity=(0, 0, 0), drag=1.8, wind=(0, 0, 0.75 * k),
                       size=(height * 0.56, height * 0.16), size_pow=0.9, fade_out=0.25,
                       look=flame3d(hot="fff7b2", mid="ffd032", cool="ff7a00", deep="d93200", emit=3.6, width=0.52), seed=seed + 5)]
        if sparks:
            out.append(Emitter(name + "_funken", count=_tot(28 * intensity, t0, t1, (0.6, 1.4)), t0=t0, t1=t1, life=(0.6, 1.4), start_full=True,
                               spawn=disc((center[0], center[1], center[2] + height * 0.3), r * 0.6, up=(0, 0, 2.6 * k), spread=0.7 * k, center_fn=cf),
                               gravity=(0, 0, -1.0), drag=0.6, wind=(0.2, 0, 1.2 * k), turb=(1.2 * k, 1.5 / k, 2.5),
                               size=(0.03 * k, 0.012 * k), look=streak("ffc04a", emit=14, stretch=0.05, width=0.35, cool="ff3a00"), seed=seed + 7))
    elif style == "cards":
        out = [Emitter(name + "_zungen", count=_tot(16 * intensity, t0, t1, (0.5, 0.9)), t0=t0, t1=t1, life=(0.5, 0.9), start_full=True,
                       spawn=disc(center, r * 0.75, up=(0, 0, 0.5 * k), spread=0.12 * k, center_fn=cf),
                       gravity=(0, 0, 0), buoy=1.2 * k, drag=1.5, wind=(0, 0, 0.7 * k), turb=(0.25 * k, 1.2 / k, 2.0),
                       size=(height * 0.95, height * 0.55), size_pow=1.2, look=flame(), seed=seed),
               Emitter(name + "_kern", count=_tot(10 * intensity, t0, t1, (0.35, 0.6)), t0=t0, t1=t1, life=(0.35, 0.6), start_full=True,
                       spawn=disc(center, r * 0.45, up=(0, 0, 0.3 * k), spread=0.08 * k, center_fn=cf),
                       gravity=(0, 0, 0), drag=1.5, wind=(0, 0, 0.5 * k), size=(height * 0.55, height * 0.35),
                       look=flame(hot="fff4c0", mid="ffc83a", cool="ff7a14", emit=2.6, width=0.7), seed=seed + 5)]
        if sparks:
            out.append(Emitter(name + "_funken", count=_tot(25 * intensity, t0, t1, (0.6, 1.4)), t0=t0, t1=t1, life=(0.6, 1.4), start_full=True,
                               spawn=disc((center[0], center[1], center[2] + height * 0.3), r * 0.6, up=(0, 0, 2.6 * k), spread=0.7 * k, center_fn=cf),
                               gravity=(0, 0, -1.0), drag=0.6, wind=(0.2, 0, 1.2 * k), turb=(1.2 * k, 1.5 / k, 2.5),
                               size=(0.03 * k, 0.012 * k), look=streak("ffc04a", emit=14, stretch=0.05, width=0.35, cool="ff3a00"), seed=seed + 7))
    else:
        core = Emitter(name + "_kern", count=_tot(170 * intensity, t0, t1, (0.18, 0.36)), t0=t0, t1=t1, life=(0.18, 0.36),
                       spawn=disc(center, r * 0.6, up=(0, 0, up), spread=0.25 * k, center_fn=cf),
                       gravity=(0, 0, 0), buoy=4 * k, drag=2.0, wind=(0, 0, up), turb=(0.9 * k, 1.6 / k, 3.0),
                       size=(0.45 * r + 0.08, 0.2 * r + 0.04), look=billow("ffd36a", density=2.0, emit=30, emit_col="ffcc55",
                       noise=2.6 / k, detail=6, edge=0.45, anisotropy=0.0, stretch_z=2.4, soft=0.45), start_full=True, seed=seed)
        flm = Emitter(name + "_flamme", count=_tot(300 * intensity, t0, t1, (0.3, 0.62)), t0=t0, t1=t1, life=(0.3, 0.62),
                      spawn=disc(center, r, up=(0, 0, up), spread=0.35 * k, center_fn=cf),
                      gravity=(0, 0, 0), buoy=5 * k, drag=1.6, wind=(0, 0, up * 1.2), turb=(1.4 * k, 1.3 / k, 3.5),
                      size=(0.55 * r + 0.1, 0.12 * r + 0.03), size_pow=0.7, look=billow("ff6a1a", density=1.2, emit=18, emit_col="ff5212",
                      noise=2.2 / k, detail=6, edge=0.55, anisotropy=0.0, stretch_z=3.0, soft=0.3), start_full=True, seed=seed + 1)
        out = [core, flm]
    if smoke:
        def sm_spawn(rng, n, birth):
            p, v = disc(center, r * 0.7, up=(0, 0, up * 0.9), spread=0.3 * k, center_fn=cf)(rng, n, birth)
            p[:, 2] += height * 0.75; return p, v
        out.append(Emitter(name + "_rauch", count=_tot(120 * intensity, t0, t1, (2.5, 4.5)), t0=t0, t1=t1, life=(2.5, 4.5), spawn=sm_spawn,
                           gravity=(0, 0, 0), buoy=1.5 * k, drag=0.8, wind=(0.4, 0, 1.4 * k), turb=(0.8 * k, 0.8 / k, 0.8),
                           size=(0.6 * r + 0.2, 2.4 * r + 1.0), size_pow=0.6, start_full=True,
                           look=billow("1c1a19", density=0.35, noise=1.2 / k, detail=4, edge=0.55, anisotropy=0.6), seed=seed + 2))
    if light:
        ld = bpy.data.lights.new(name + "_licht", "POINT"); ld.color = (1.0, 0.55, 0.22); ld.shadow_soft_size = r * 0.8
        lo = bpy.data.objects.new(name + "_licht", ld); _coll().objects.link(lo); _OWNED_OBJS.append(lo)
        base = 900.0 * intensity * k * k
        def flick(t, lo=lo, ld=ld):
            c = center_fn(t) if center_fn else center
            lo.location = (c[0], c[1], c[2] + height * 0.4)
            f = 0.78 + 0.12 * math.sin(t * 13.1) + 0.07 * math.sin(t * 29.7 + 1.3) + 0.05 * math.sin(t * 51.3 + 0.4)
            ld.energy = base * f
        _EXTRAS.append(flick)
    return out


def poof(name, center, t0, radius=0.9, duration=0.55, count=26, col="f5f4f0", col2="d6d8dc", seed=41, center_fn=None):
    """Knackige Comic-POOF-Rauchwolke fuer Objekt-/Figurenwechsel (stylized puff, schnell & scharf in EEVEE)."""
    return [Emitter(name, count=count, t0=t0, t1=t0 + 0.06, life=(duration * 0.78, duration * 1.05),
                    spawn=sphere(center, radius * 0.35, speed=(radius * 1.4, radius * 3.4), up_bias=0.35, center_fn=center_fn),
                    gravity=(0, 0, 0.4), drag=4.2, wind=(0, 0, 0.35), turb=(0.0, 0.1, 0.5),
                    size=(radius * 0.28, radius * 0.92), size_pow=0.32, fade_out=0.38,
                    look=puff(col=col, col2=col2), seed=seed)]


def dust(name, center, t0, t1=None, count=18, radius=0.28, col="c8b294", col2="9e8a70", seed=51, center_fn=None):
    """Kleine Boden-Staubwoelkchen (Schritte, Landungen, Renn-Staub). t1=None -> einmaliger Burst ab t0."""
    burst = t1 is None
    t_end = (t0 + 0.08) if burst else t1
    n_tot = count if burst else _tot(count, t0, t_end, (0.45, 0.8))
    return [Emitter(name, count=n_tot, t0=t0, t1=t_end, life=(0.45, 0.8),
                    spawn=disc(center, radius, up=(0, 0, 0.85), spread=0.9, center_fn=center_fn),
                    gravity=(0, 0, -0.4), drag=3.2, wind=(0, 0, 0.25), turb=(0.0, 0.1, 0.5),
                    size=(radius * 0.35, radius * 1.15), size_pow=0.45, fade_out=0.42,
                    look=puff(col=col, col2=col2, rim_strength=0.18), seed=seed)]


def confetti(name, center, t0, t1=None, count=220, radius=0.45, speed=(2.8, 6.2),
             palette=("ff3b5c", "ffd23f", "2ec4b6", "3a86ff", "ff9f1c", "b5179e"),
             size=(0.08, 0.08), ground=0.0, life=(2.2, 3.8), seed=61, center_fn=None):
    """Buntes, taumelndes Konfetti (Palette pro Partikel). t1=None -> einmaliger Kanonen-Burst ab t0."""
    burst = t1 is None
    t_end = (t0 + 0.12) if burst else t1
    n_tot = count if burst else _tot(count, t0, t_end, life)
    return [Emitter(name, count=n_tot, t0=t0, t1=t_end, life=life,
                    spawn=sphere(center, radius, speed=speed, up_bias=1.1, center_fn=center_fn),
                    gravity=(0, 0, -4.5), drag=2.2, wind=(0.2, 0, -0.6), turb=(1.4, 0.9, 1.4),
                    size=size, ground=ground, bounce=0.05, fade_out=0.12,
                    look=sprite(shape="quad", palette=palette, rough=0.35), seed=seed)]


def leaves(name, center, size=(20, 20), top=10.0, ground=0.0, count=350, t0=-2.0, t1=60.0, wind=(1.2, 0.3, 0),
           fall=1.0, leaf_size=0.14, palette=("d97706", "b45309", "dc2626", "65a30d", "ca8a04"), seed=71, center_fn=None):
    """Treibende, wirbelnde Blaetter ueber dem Waldweg oder Park (Palette pro Blatt, Frustum-Culling aktiv)."""
    g0 = 0.0 if callable(ground) else float(ground)
    zc = g0 + top * 0.5
    life = top / fall + 1.2
    return [Emitter(name, count=_tot(count, t0, t1, (life * 0.9, life * 1.1)), t0=t0, t1=t1,
                    life=(life * 0.9, life * 1.1), start_full=True,
                    spawn=_box_over_ground(center, (size[0], size[1], top), zc, vel=(wind[0], wind[1], -fall),
                                           spread=0.35, ground=ground, center_fn=center_fn),
                    gravity=(0, 0, 0), drag=1.8, wind=(wind[0], wind[1], -fall), turb=(1.2, 0.45, 0.8),
                    size=(leaf_size, leaf_size), ground=ground, kill_on_ground=True, avoid_camera=1.0, cull_behind=True,
                    look=sprite(shape="quad", palette=palette, rough=0.65), seed=seed)]


# ================================================================== Mantaflow-Feuersimulation (Gas + Wavelet-Noise, gebacken)
def _fire_sim_mat(name, emit=5.2, smoke_density=0.45, smoke_color="1c1a18"):
    """Realistischer Mantaflow-Feuer/Rauch-Shader auf den OpenVDB-Gittern 'flame' und 'density'.
    AgX-kalibrierte Goldgelb-Orange-Farben mit scharfer Kante (wie echtes Lagerfeuer)."""
    m = bpy.data.materials.new(name); m.use_nodes = True; nt = m.node_tree; N, L = nt.nodes, nt.links
    for n in list(N):
        if n.type != "OUTPUT_MATERIAL": N.remove(n)
    out = N["Material Output"]
    pv = N.new("ShaderNodeVolumePrincipled")
    pv.inputs["Color"].default_value = lin(smoke_color)
    pv.inputs["Anisotropy"].default_value = 0.35
    L.new(pv.outputs[0], out.inputs["Volume"])

    # Rauchdichte aus 'density'
    dg = N.new("ShaderNodeAttribute"); dg.attribute_name = "density"
    sm = N.new("ShaderNodeMath"); sm.operation = "MULTIPLY"; sm.inputs[1].default_value = smoke_density
    L.new(dg.outputs["Fac"], sm.inputs[0])
    L.new(sm.outputs[0], pv.inputs["Density"])

    # Flamme aus 'flame': scharfe Kante + satter Goldgelb-Orange-Verlauf (AgX-sicher, kein weisses Ausbrennen)
    fg = N.new("ShaderNodeAttribute"); fg.attribute_name = "flame"
    mr = N.new("ShaderNodeMapRange")
    mr.inputs["From Min"].default_value = 0.14
    mr.inputs["From Max"].default_value = 0.85
    L.new(fg.outputs["Fac"], mr.inputs["Value"])

    cr = N.new("ShaderNodeValToRGB"); el = cr.color_ramp.elements
    el[0].position = 0.0;  el[0].color = lin("b81400")
    el[1].position = 0.96; el[1].color = lin("ffea58")
    e1 = el.new(0.28); e1.color = lin("ff4800")
    e2 = el.new(0.65); e2.color = lin("ffb808")
    L.new(mr.outputs["Result"], cr.inputs["Fac"])
    L.new(cr.outputs["Color"], pv.inputs["Emission Color"])

    # Scharfe Flammengrenze fuer Emission Strength (knackige Zungen statt milchiger Wolke)
    em_mask = N.new("ShaderNodeMapRange")
    em_mask.inputs["From Min"].default_value = 0.16
    em_mask.inputs["From Max"].default_value = 0.48
    L.new(fg.outputs["Fac"], em_mask.inputs["Value"])
    pw = N.new("ShaderNodeMath"); pw.operation = "POWER"; pw.inputs[1].default_value = 1.45
    L.new(em_mask.outputs["Result"], pw.inputs[0])
    st = N.new("ShaderNodeMath"); st.operation = "MULTIPLY"; st.inputs[1].default_value = emit
    L.new(pw.outputs[0], st.inputs[0])
    L.new(st.outputs[0], pv.inputs["Emission Strength"])
    return m


def fire_sim(name, domain_min, domain_max, f0, f1, cache_dir, sources=(), obstacles=(), res=64,
             noise=True, noise_scale=2, noise_strength=1.1, vorticity=0.35, reaction_speed=0.75,
             buoyancy_heat=1.35, dissolve_speed=18, flame_smoke=0.65, smoke_density=0.45, smoke_color="1c1a18",
             emit=5.2, sparks=True, light=True, bake=True, coll=None, open_top=True):
    """Echte Mantaflow-Feuer- & Rauchsimulation (GAS) mit Kollisions-Obstacles und OpenVDB-Fingerabdruck-Cache.
    sources     = Liste aus Blender-Objekten ODER dicts(pos=(x,y,z), radius=0.25, fuel=1.3, temp=2.0, smoke=0.2, vel=(0,0,0.6))
    obstacles   = Liste aus Blender-Objekten (Holzscheite, Waende, Figuren) -> echte FLUID EFFECTOR COLLISION.
    flame_smoke = Rauchmenge aus der Verbrennung (0.0 = kein Rauch, 0.65 = Lagerfeuer, 2.0+ = dichter Qualm).
    res         = Grundaufloesung (64 + noise_scale=2 -> effektive 128er Detailaufloesung).
    Gibt das Domain-Objekt zurueck."""
    import hashlib, json, os, shutil, time as _time
    c = coll or _coll("fx_fire_sim")
    dom = _box_obj(name, domain_min, domain_max, c)
    dom.visible_shadow = False
    md = dom.modifiers.new("Fluid", "FLUID"); md.fluid_type = "DOMAIN"; d = md.domain_settings
    d.domain_type = "GAS"
    d.resolution_max = int(res)
    d.use_adaptive_domain = True
    d.adapt_margin = 4
    d.vorticity = float(vorticity)
    d.alpha = -0.001
    d.beta = float(buoyancy_heat)
    d.burning_rate = float(reaction_speed)
    d.flame_smoke = float(flame_smoke)
    d.flame_vorticity = 0.65
    d.flame_ignition = 1.25
    d.flame_max_temp = 3.2
    d.use_dissolve_smoke = bool(dissolve_speed)
    if dissolve_speed:
        d.dissolve_speed = int(dissolve_speed)
        d.use_dissolve_smoke_log = True
    d.use_collision_border_top = not open_top
    d.use_collision_border_bottom = True
    for side in ("front", "back", "left", "right"):
        setattr(d, "use_collision_border_" + side, False)
    if noise:
        d.use_noise = True
        d.noise_scale = int(noise_scale)
        d.noise_strength = float(noise_strength)
        d.noise_pos_scale = 2.2
        d.noise_time_anim = 0.25
    d.cache_type = "ALL"
    d.cache_frame_start = int(f0); d.cache_frame_end = int(f1)
    d.cache_data_format = "OPENVDB"
    os.makedirs(cache_dir, exist_ok=True); d.cache_directory = cache_dir
    dom.data.materials.append(_fire_sim_mat(name + "_mat", emit=emit, smoke_density=smoke_density, smoke_color=smoke_color))
    _OWNED_OBJS.append(dom)

    src_desc = []
    src_centers = []
    for i, s in enumerate(sources):
        if isinstance(s, dict):
            pos = tuple(s.get("pos", (0, 0, 0)))
            rad = float(s.get("radius", 0.22))
            import bmesh
            bm = bmesh.new(); bmesh.ops.create_icosphere(bm, subdivisions=2, radius=rad)
            me = bpy.data.meshes.new(f"{name}_src{i}"); bm.to_mesh(me); bm.free()
            o = bpy.data.objects.new(f"{name}_src{i}", me); c.objects.link(o)
            o.location = pos; o.hide_render = True; o.display_type = "WIRE"
            _OWNED_OBJS.append(o)
            fuel = float(s.get("fuel", 1.35)); temp = float(s.get("temp", 2.0))
            smk = float(s.get("smoke", 0.22)); vel = tuple(s.get("vel", (0.0, 0.0, 0.7)))
        else:
            o = s; pos = tuple(round(x, 3) for x in o.matrix_world.translation); rad = 0.0
            fuel, temp, smk, vel = 1.35, 2.0, 0.22, (0.0, 0.0, 0.6)
        src_centers.append(pos)
        mf = o.modifiers.new("Fluid", "FLUID"); mf.fluid_type = "FLOW"; fs = mf.flow_settings
        fs.flow_type = "BOTH"
        fs.flow_behavior = "INFLOW"
        fs.flow_source = "MESH"
        fs.surface_distance = 1.0
        fs.fuel_amount = fuel
        fs.temperature = temp
        fs.density = smk
        if any(abs(x) > 1e-4 for x in vel):
            fs.use_initial_velocity = True
            fs.velocity_coord = vel
        src_desc.append((o.name, list(pos), rad, fuel, temp, smk, list(vel)))

    obs_desc = []
    for o in obstacles:
        mf = o.modifiers.get("Fluid") or o.modifiers.new("Fluid", "FLUID")
        mf.fluid_type = "EFFECTOR"
        es = mf.effector_settings
        es.effector_type = "COLLISION"
        es.surface_distance = 0.05
        obs_desc.append((o.name, [round(x, 3) for x in o.matrix_world.translation], [round(x, 3) for x in o.dimensions]))

    # Optionale Funken & flackerndes Licht im Zentrum der Quellen
    if src_centers:
        cx = sum(p[0] for p in src_centers) / len(src_centers)
        cy = sum(p[1] for p in src_centers) / len(src_centers)
        cz = sum(p[2] for p in src_centers) / len(src_centers)
    else:
        cx = 0.5 * (domain_min[0] + domain_max[0])
        cy = 0.5 * (domain_min[1] + domain_max[1])
        cz = domain_min[2] + 0.15
    h_dom = max(0.5, domain_max[2] - domain_min[2])
    r_dom = max(0.2, 0.25 * min(domain_max[0] - domain_min[0], domain_max[1] - domain_min[1]))
    fps = bpy.context.scene.render.fps or FPS
    if sparks:
        Emitter(name + "_funken", count=_tot(24, (f0 - 1) / fps - 2.0, f1 / fps + 1.0, (0.6, 1.5)),
                t0=(f0 - 1) / fps - 2.0, t1=f1 / fps + 1.0, life=(0.6, 1.5), start_full=True,
                spawn=disc((cx, cy, cz + 0.15), r_dom * 0.7, up=(0, 0, 2.2), spread=0.65),
                gravity=(0, 0, -0.8), drag=0.7, wind=(0.15, 0, 1.0), turb=(1.2, 1.5, 2.6),
                size=(0.022, 0.008), look=streak("ffbe42", emit=18, stretch=0.05, width=0.35, cool="ff2e00"), seed=47)
    if light:
        ld = bpy.data.lights.new(name + "_licht", "POINT"); ld.color = (1.0, 0.54, 0.16); ld.shadow_soft_size = max(0.35, r_dom * 0.9)
        lo = bpy.data.objects.new(name + "_licht", ld); c.objects.link(lo); _OWNED_OBJS.append(lo)
        base = 950.0 * (h_dom / 1.8) ** 1.5
        def flick(t, lo=lo, ld=ld):
            lo.location = (cx, cy, cz + h_dom * 0.34)
            f = 0.76 + 0.13 * math.sin(t * 14.3) + 0.08 * math.sin(t * 31.1 + 1.2) + 0.06 * math.sin(t * 53.7 + 0.5)
            ld.energy = base * f
        _EXTRAS.append(flick)

    key = json.dumps(dict(a=list(domain_min), b=list(domain_max), f=(f0, f1), r=res, n=noise, ns=noise_scale,
                          nst=noise_strength, v=vorticity, rs=reaction_speed, bh=buoyancy_heat, ds=dissolve_speed,
                          fs=flame_smoke, ot=open_top, src=src_desc, obs=obs_desc), sort_keys=True, default=str)
    fp = hashlib.sha1(key.encode()).hexdigest()[:12]; stamp = os.path.join(cache_dir, "fx_fire_stamp.txt")
    fresh = os.path.exists(stamp) and open(stamp).read().strip() == fp
    if bake and not fresh:
        for sub in ("data", "noise", "guiding"):
            shutil.rmtree(os.path.join(cache_dir, sub), ignore_errors=True)
        sc = bpy.context.scene; old = (sc.frame_start, sc.frame_end); sc.frame_start, sc.frame_end = f0, f1
        t0_b = _time.time()
        with bpy.context.temp_override(scene=sc, active_object=dom, object=dom, selected_objects=[dom], view_layer=bpy.context.view_layer):
            bpy.ops.fluid.bake_all()
        sc.frame_start, sc.frame_end = old
        open(stamp, "w").write(fp)
        print(f"FX_FIRE_BAKED {name} res={res}x{noise_scale if noise else 1} frames={f0}-{f1} {_time.time() - t0_b:.1f}s", flush=True)
    return dom


# ================================================================== Fluessigkeit (Mantaflow, wird einmal gebacken)
LIQUIDS = {
    # visc = Mantaflow viscosity_value (aktiv fuer Domains <= 4 m; bei riesigen Flutwellen > 4 m automatisch aus).
    # tension = Oberflaechenspannung (zieht Tropfen zu dicken Klumpen zusammen, ideal fuer Schleim/Lava).
    # time_scale = Standard-Fliessgeschwindigkeit (Wasser = 1.0, Schleim = 0.82, Lava = 0.58).
    "water":    dict(col="1c7ed6", rough=0.04, trans=0.75, alpha=0.42, ior=1.33, visc=0.0,   tension=0.0, time_scale=1.0,  smooth=2, emit=0.0,  coat=1.0),
    "molasses": dict(col="2a0e02", rough=0.28, trans=0.0,  alpha=1.0,  ior=1.45, visc=0.025, tension=0.3, time_scale=0.82, smooth=4, emit=0.0,  coat=0.15, spec=0.25),
    "mud":      dict(col="5a4028", rough=0.55, trans=0.0,  alpha=1.0,  ior=1.4,  visc=0.04,  tension=0.2, time_scale=0.76, smooth=2, emit=0.0,  coat=0.0,  spec=0.3),
    "lava":     dict(col="ff4a0a", rough=0.65, trans=0.0,  alpha=1.0,  ior=1.4,  visc=0.06,  tension=0.0, time_scale=0.68, smooth=1, emit=4.5,  crust=True),
    "slime":    dict(col="52d824", rough=0.12, trans=0.35, alpha=0.72, ior=1.4,  visc=0.008, tension=2.2, time_scale=0.95, smooth=5, emit=0.35, coat=0.9),
}


def _liquid_mat(name, look):
    m = bpy.data.materials.new(name); m.use_nodes = True; nt = m.node_tree; N, L = nt.nodes, nt.links
    b = N["Principled BSDF"]
    b.inputs["Roughness"].default_value = look["rough"]
    b.inputs["IOR"].default_value = look["ior"]
    b.inputs["Coat Weight"].default_value = look.get("coat", 0.6)
    b.inputs["Coat Roughness"].default_value = 0.04
    if "spec" in look:
        b.inputs["Specular IOR Level"].default_value = look["spec"]

    if look.get("crust"):
        # Realistische Lava: dunkle Basaltkruste + gluehende Magmarisse (kein flaches AgX-Ausbrennen!)
        tc = N.new("ShaderNodeTexCoord")
        nz = N.new("ShaderNodeTexNoise"); nz.inputs["Scale"].default_value = 4.2
        nz.inputs["Detail"].default_value = 6.0; nz.inputs["Roughness"].default_value = 0.62
        nz.inputs["Distortion"].default_value = 1.4
        L.new(tc.outputs["Object"], nz.inputs["Vector"])
        cr_col = N.new("ShaderNodeValToRGB"); el = cr_col.color_ramp.elements
        el[0].position = 0.32; el[0].color = lin("1a1210")   # dunkle Kruste
        el[1].position = 0.72; el[1].color = lin("ff6a00")   # heisses Magma
        e1 = el.new(0.50); e1.color = lin("8a1200")
        L.new(nz.outputs["Fac"], cr_col.inputs["Fac"])
        L.new(cr_col.outputs["Color"], b.inputs["Base Color"])

        cr_em = N.new("ShaderNodeValToRGB"); ee = cr_em.color_ramp.elements
        ee[0].position = 0.42; ee[0].color = lin("000000")
        ee[1].position = 0.80; ee[1].color = lin("ffdd38")
        e2 = ee.new(0.60); e2.color = lin("ff3c00")
        L.new(nz.outputs["Fac"], cr_em.inputs["Fac"])
        L.new(cr_em.outputs["Color"], b.inputs["Emission Color"])
        mr = N.new("ShaderNodeMapRange"); mr.inputs["From Min"].default_value = 0.42; mr.inputs["From Max"].default_value = 0.78
        L.new(nz.outputs["Fac"], mr.inputs["Value"])
        mul = N.new("ShaderNodeMath"); mul.operation = "MULTIPLY"; mul.inputs[1].default_value = look["emit"]
        L.new(mr.outputs["Result"], mul.inputs[0])
        L.new(mul.outputs[0], b.inputs["Emission Strength"])
    else:
        b.inputs["Base Color"].default_value = lin(look["col"])
        alpha = look.get("alpha", 1.0)
        if alpha < 0.99:
            # Klares EEVEE-Wasser/Schleim mit Fresnel-Kante (Figuren unter Wasser bleiben klar sichtbar!)
            if hasattr(m, "surface_render_method"):
                m.surface_render_method = "BLENDED"
            lw = N.new("ShaderNodeLayerWeight"); lw.inputs["Blend"].default_value = 0.25
            mr = N.new("ShaderNodeMapRange")
            mr.inputs["To Min"].default_value = alpha
            mr.inputs["To Max"].default_value = min(0.95, alpha + 0.42)
            L.new(lw.outputs["Fresnel"], mr.inputs["Value"])
            L.new(mr.outputs["Result"], b.inputs["Alpha"])
        if look["emit"] > 0:
            b.inputs["Emission Color"].default_value = lin(look["col"])
            b.inputs["Emission Strength"].default_value = look["emit"]
    return m


def _box_obj(name, mn, mx, coll):
    import bmesh
    mn, mx = Vector(mn), Vector(mx); c = (mn + mx) / 2; d = mx - mn
    me = bpy.data.meshes.new(name); bm = bmesh.new(); bmesh.ops.create_cube(bm, size=1.0); bm.to_mesh(me); bm.free()
    o = bpy.data.objects.new(name, me); coll.objects.link(o); o.location = c; o.scale = d
    return o


def liquid(name, domain_min, domain_max, f0, f1, cache_dir, res=128, blocks=(), inflows=(), obstacles=(), look="water",
           mesh_scale=2, smooth=None, time_scale=None, spray=False, bake=True, coll=None, open_sides=("front",)):
    """Mantaflow-Fluessigkeit in einem Kasten domain_min..domain_max (m), gebacken fuer die globalen Bilder f0..f1.
    blocks   = [(min, max)]                         Fluessigkeit, die ab f0 da ist (Tank, Welle, See)
    inflows  = [dict(min=, max=, vel=(x,y,z), on=(t0, t1))]  Quelle mit Anfangsgeschwindigkeit (Rohrbruch, Flutwelle)
    obstacles= [obj, ...]                            feste Hindernisse (Haeuser, Autos, Gelaende-Mesh)
    look     = Schluessel aus LIQUIDS oder eigenes dict (setzt automatisch passende Viskositaet, Oberflaechenspannung,
               Smoothness & time_scale fuer Wasser, Schleim, Lava, Schlamm, Melasse).
    res      = Aufloesung der laengsten Kante (64-88 Test, 128-200 final).
    Gebacken wird nur, wenn im cache_dir kein passender Stand liegt (Fingerabdruck der Parameter).
    Gibt das Domain-Objekt zurueck (traegt die Oberflaeche)."""
    import hashlib, json, os
    c = coll or _coll("fx_liquid")
    L_ = LIQUIDS[look] if isinstance(look, str) else look
    eff_smooth = L_.get("smooth", 2) if smooth is None else smooth
    eff_ts = L_.get("time_scale", 1.0) if time_scale is None else time_scale
    dom_extent = max(abs(domain_max[i] - domain_min[i]) for i in range(3))
    eff_visc = L_.get("visc", 0.0) if dom_extent <= 4.0 else 0.0
    eff_tens = L_.get("tension", 0.0) if dom_extent <= 4.0 else 0.0

    dom = _box_obj(name, domain_min, domain_max, c)
    md = dom.modifiers.new("Fluid", "FLUID"); md.fluid_type = "DOMAIN"; d = md.domain_settings
    d.domain_type = "LIQUID"; d.resolution_max = res; d.use_mesh = True; d.mesh_scale = mesh_scale
    d.mesh_smoothen_pos = eff_smooth; d.mesh_smoothen_neg = eff_smooth; d.time_scale = eff_ts
    d.use_spray_particles = spray; d.use_flip_particles = False
    for side in ("back", "bottom", "front", "left", "right", "top"):
        setattr(d, "use_collision_border_" + side, side not in open_sides and side != "top")
    if eff_visc and isinstance(eff_visc, (int, float)) and eff_visc > 0.0:
        d.use_viscosity = True
        if hasattr(d, "viscosity_value"):
            d.viscosity_value = float(eff_visc)
    elif isinstance(eff_visc, (tuple, list)):
        d.use_diffusion = True; d.viscosity_base, d.viscosity_exponent = eff_visc
    if eff_tens and eff_tens > 0.0:
        d.use_diffusion = True
        d.surface_tension = float(eff_tens)
    d.cache_type = "ALL"; d.cache_frame_start = f0; d.cache_frame_end = f1
    d.cache_data_format = "OPENVDB"; d.cache_mesh_format = "BOBJECT"
    os.makedirs(cache_dir, exist_ok=True); d.cache_directory = cache_dir
    dom.data.materials.append(_liquid_mat(name + "_mat", L_))
    ng = bpy.data.node_groups.new(name + "_smooth", "GeometryNodeTree")
    ng.interface.new_socket("Geometry", in_out="INPUT", socket_type="NodeSocketGeometry")
    ng.interface.new_socket("Geometry", in_out="OUTPUT", socket_type="NodeSocketGeometry")
    gi = ng.nodes.new("NodeGroupInput"); go = ng.nodes.new("NodeGroupOutput"); ss = ng.nodes.new("GeometryNodeSetShadeSmooth")
    ng.links.new(gi.outputs[0], ss.inputs["Geometry"]); ng.links.new(ss.outputs[0], go.inputs[0])
    dom.modifiers.new("smooth", "NODES").node_group = ng
    for i, (mn, mx) in enumerate(blocks):
        o = _box_obj(f"{name}_block{i}", mn, mx, c); o.hide_render = True; o.display_type = "WIRE"
        mf = o.modifiers.new("Fluid", "FLUID"); mf.fluid_type = "FLOW"; fs = mf.flow_settings
        fs.flow_type = "LIQUID"; fs.flow_behavior = "GEOMETRY"; fs.flow_source = "MESH"
    for i, inf in enumerate(inflows):
        o = _box_obj(f"{name}_inflow{i}", inf["min"], inf["max"], c); o.hide_render = True; o.display_type = "WIRE"
        mf = o.modifiers.new("Fluid", "FLUID"); mf.fluid_type = "FLOW"; fs = mf.flow_settings
        fs.flow_type = "LIQUID"; fs.flow_behavior = "INFLOW"; fs.flow_source = "MESH"
        fs.use_initial_velocity = True; fs.velocity_coord = inf.get("vel", (0, 0, 0))
        on = inf.get("on")
        if on:
            fps = bpy.context.scene.render.fps or FPS
            for fr, val in ((f0, False), (int(on[0] * fps) + 1, True), (int(on[1] * fps) + 1, False)):
                fs.use_inflow = val; fs.keyframe_insert("use_inflow", frame=max(f0, fr))
    for o in obstacles:
        mf = o.modifiers.new("Fluid", "FLUID"); mf.fluid_type = "EFFECTOR"; mf.effector_settings.effector_type = "COLLISION"
    key = json.dumps(dict(a=list(domain_min), b=list(domain_max), f=(f0, f1), r=res, bl=[(list(a), list(b)) for a, b in blocks],
                          inf=[{k: (list(v) if isinstance(v, (tuple, list)) else v) for k, v in x.items()} for x in inflows],
                          obs=[(o.name, [round(x, 3) for x in o.matrix_world.translation], [round(x, 3) for x in o.dimensions]) for o in obstacles],
                          v=eff_visc, tn=eff_tens, os=list(open_sides), ms=mesh_scale, sm=eff_smooth, ts=eff_ts, sp=spray),
                     sort_keys=True, default=str)
    fp = hashlib.sha1(key.encode()).hexdigest()[:12]; stamp = os.path.join(cache_dir, "fx_stamp.txt")
    fresh = os.path.exists(stamp) and open(stamp).read().strip() == fp
    if bake and not fresh:
        import shutil
        for sub in ("data", "mesh", "particles", "noise", "guiding"):
            shutil.rmtree(os.path.join(cache_dir, sub), ignore_errors=True)
        sc = bpy.context.scene; old = (sc.frame_start, sc.frame_end); sc.frame_start, sc.frame_end = f0, f1
        import time as _time
        t0 = _time.time()
        with bpy.context.temp_override(scene=sc, active_object=dom, object=dom, selected_objects=[dom], view_layer=bpy.context.view_layer):
            bpy.ops.fluid.bake_all()
        sc.frame_start, sc.frame_end = old
        open(stamp, "w").write(fp)
        print(f"FX_LIQUID_BAKED {name} res={res} frames={f0}-{f1} {_time.time() - t0:.1f}s", flush=True)
    return dom
