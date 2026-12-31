"""The film's set, rendered with Cycles: still views of a living room at dusk, how far away everything
in them is. explain.rs draws the people and the sound on top.
blender -b -P studio.py -- OUTDIR VIEW [WIDTH] [SAMPLES]      VIEW: see the bottom of this file
Leaves OUTDIR/VIEW.rgba (8-bit, top row first), VIEW.f32 (metres from the camera) and VIEW.json."""
import bpy, json, math, random, sys
import numpy as np
from mathutils import Vector
out, shot, *rest = sys.argv[sys.argv.index("--") + 1:]
W = int(rest[0]) if rest else 1920
SPP = int(rest[1]) if len(rest) > 1 else 160
random.seed(4)
bpy.ops.wm.read_factory_settings(use_empty=True)
S = bpy.context.scene
C = bpy.context.collection

def srgb(h): return tuple((((h >> s) & 255) / 255) ** 2.2 for s in (16, 8, 0)) + (1,)
def mat(name, col, rough=.6, metal=0, emit=0, bump=None, sheen=0, sss=0, coat=0, trans=0, alpha=1):
    m = bpy.data.materials.new(name); m.use_nodes = True
    n, l = m.node_tree.nodes, m.node_tree.links
    p = n["Principled BSDF"]
    c = srgb(col) if isinstance(col, int) else col
    def put(k, v):
        if k in p.inputs: p.inputs[k].default_value = v
    put("Base Color", c); put("Roughness", rough); put("Metallic", metal); put("Sheen Weight", sheen); put("Subsurface Weight", sss)
    put("Coat Weight", coat); put("Transmission Weight", trans); put("Alpha", alpha)
    if sss: put("Subsurface Radius", (.012, .005, .003)); put("Subsurface Scale", 1)
    if emit: put("Emission Color", c); put("Emission Strength", emit)
    if bump:
        kind, scale, k = bump
        co = n.new("ShaderNodeTexCoord"); b = n.new("ShaderNodeBump"); b.inputs["Strength"].default_value = k; b.inputs["Distance"].default_value = .01
        if kind == "knit":
            t = n.new("ShaderNodeTexWave"); t.inputs["Scale"].default_value = scale; t.inputs["Distortion"].default_value = 1.5; t.inputs["Detail Scale"].default_value = 3
        elif kind == "weave":
            t = n.new("ShaderNodeTexVoronoi"); t.inputs["Scale"].default_value = scale
        else:
            t = n.new("ShaderNodeTexNoise"); t.inputs["Scale"].default_value = scale; t.inputs["Detail"].default_value = 8
        l.new(co.outputs["Object"], t.inputs["Vector"]); l.new(t.outputs[0], b.inputs["Height"]); l.new(b.outputs[0], p.inputs["Normal"])
    return m
def oak():
    m = mat("oak", 0x8a6242, .38, coat=.15); n, l = m.node_tree.nodes, m.node_tree.links; p = n["Principled BSDF"]
    co = n.new("ShaderNodeTexCoord")
    br = n.new("ShaderNodeTexBrick"); br.inputs["Scale"].default_value = 1; br.inputs["Brick Width"].default_value = 1.9; br.inputs["Row Height"].default_value = .16
    br.inputs["Mortar Size"].default_value = .0018; br.inputs["Color1"].default_value = srgb(0x9c7350); br.inputs["Color2"].default_value = srgb(0x74502f); br.inputs["Mortar"].default_value = srgb(0x2a1a10); br.offset = .37
    mp = n.new("ShaderNodeMapping"); mp.inputs["Scale"].default_value = (1.3, 22, 1)
    no = n.new("ShaderNodeTexNoise"); no.inputs["Scale"].default_value = 3.5; no.inputs["Detail"].default_value = 10; no.inputs["Distortion"].default_value = .7
    r = n.new("ShaderNodeValToRGB"); r.color_ramp.elements[0].color = (.42, .42, .42, 1); r.color_ramp.elements[0].position = .32; r.color_ramp.elements[1].color = (1.15, 1.1, 1.05, 1); r.color_ramp.elements[1].position = .68
    mx = n.new("ShaderNodeMixRGB"); mx.blend_type = "MULTIPLY"; mx.inputs[0].default_value = .85
    b = n.new("ShaderNodeBump"); b.inputs["Strength"].default_value = .18; b.inputs["Distance"].default_value = .004
    l.new(co.outputs["Object"], br.inputs["Vector"]); l.new(co.outputs["Object"], mp.inputs[0]); l.new(mp.outputs[0], no.inputs["Vector"]); l.new(no.outputs[0], r.inputs[0])
    l.new(br.outputs["Color"], mx.inputs[1]); l.new(r.outputs[0], mx.inputs[2]); l.new(mx.outputs[0], p.inputs["Base Color"]); l.new(no.outputs[0], b.inputs["Height"]); l.new(b.outputs[0], p.inputs["Normal"])
    return m
OAK = oak()
WALL = mat("plaster", 0x59605c, .9, bump=("noise", 14, .12))
SLAT = mat("walnut", 0x4a2f20, .5, bump=("noise", 30, .1)); BLACK = mat("black", 0x0d0e10, .45); SATIN = mat("satin", 0x17191c, .28, coat=.4)
CLOTH = mat("sofa", 0xb9ae9a, .95, sheen=.4, bump=("weave", 260, .35)); CUSH = mat("cushion", 0xb0683a, .95, sheen=.4, bump=("weave", 300, .35)); CUSH2 = mat("cushion2", 0x2f4a4c, .95, sheen=.4, bump=("weave", 300, .35))
RUG = mat("rug", 0xa79c8a, 1, sheen=.3, bump=("weave", 90, .8)); BRASS = mat("brass", 0xb98b4a, .28, 1); CONE = mat("cone", 0x24272a, .55); RING = mat("ring", 0x9aa0a4, .25, 1)
LINEN = mat("linen", 0xcbbfae, .9, trans=.0, bump=("weave", 200, .2))
LEAF = mat("leaf", 0x2f5a35, .45); POT = mat("pot", 0xcfc6b8, .7); PAPER = mat("paper", 0xe6dfd2, .9)

def add(o, m, smooth=True):
    if m: o.data.materials.append(m)
    if smooth and o.type == "MESH":
        for f in o.data.polygons: f.use_smooth = True
    return o
def box(c, s, m, bev=.012, seg=3):
    bpy.ops.mesh.primitive_cube_add(location=c); o = bpy.context.object; o.scale = [x / 2 for x in s]; bpy.ops.object.transform_apply(location=False, rotation=False)
    if bev: b = o.modifiers.new("b", "BEVEL"); b.width = min(bev, min(s) * .49); b.segments = seg
    return add(o, m, bool(bev))
def soft(c, s, m, puff=.35, rot=(0, 0, 0)):
    """An upholstered block: a cube smoothed until its faces swell."""
    bpy.ops.mesh.primitive_cube_add(location=c, rotation=rot); o = bpy.context.object; o.scale = [x / 2 for x in s]; bpy.ops.object.transform_apply(location=False, rotation=False)
    b = o.modifiers.new("b", "BEVEL"); b.width = min(s) * puff; b.segments = 2
    q = o.modifiers.new("s", "SUBSURF"); q.levels = q.render_levels = 3
    t = bpy.data.textures.new("n", "CLOUDS"); t.noise_scale = .22; d = o.modifiers.new("d", "DISPLACE"); d.texture = t; d.strength = .022; d.mid_level = .5
    return add(o, m)
def cyl(c, r, h, m, rot=(0, 0, 0), r2=None, v=64, bev=0):
    bpy.ops.mesh.primitive_cone_add(vertices=v, radius1=r, radius2=r if r2 is None else r2, depth=h, location=c, rotation=rot); o = bpy.context.object
    b = o.modifiers.new("b", "BEVEL"); b.width = bev or .002; b.segments = 3; b.limit_method = "ANGLE"
    return add(o, m)
def torus(c, R, r, m, rot=(math.pi / 2, 0, 0)):
    bpy.ops.mesh.primitive_torus_add(location=c, rotation=rot, major_radius=R, minor_radius=r, major_segments=96, minor_segments=16); return add(bpy.context.object, m)
def light(kind, c, e, col, size=1, aim=None, sy=None):
    d = bpy.data.lights.new("l", kind); d.energy = e; d.color = srgb(col)[:3]
    if kind == "AREA": d.size = size; d.shape = "RECTANGLE" if sy else "SQUARE"; d.size_y = sy or size
    else: d.shadow_soft_size = size
    o = bpy.data.objects.new("l", d); C.objects.link(o); o.location = c
    if aim: o.rotation_euler = (Vector(aim) - Vector(c)).to_track_quat("-Z", "Y").to_euler()
    return o

def speaker(p, toe=None):
    if toe is None: toe = math.atan2(EARS[0] - p[0], p[1] - EARS[1])
    x, y = p; par = bpy.data.objects.new("spk", None); C.objects.link(par); n0 = set(bpy.data.objects)
    box((0, 0, .56), (.24, .32, 1.04), SATIN, .02, 5); box((0, 0, .02), (.32, .4, .035), BLACK, .006)
    f = -.161
    for z, r in ((.86, .083), (.66, .083), (.40, .083)):
        torus((0, f, z), r, .007, RING); cyl((0, f + .012, z), r * .97, .05, CONE, (math.pi / 2, 0, 0), r * .30); torus((0, f - .001, z), r * .86, .010, BLACK)
        bpy.ops.mesh.primitive_uv_sphere_add(location=(0, f + .018, z), radius=r * .32, segments=48, ring_count=24); add(bpy.context.object, BLACK)
    torus((0, f, 1.0), .032, .005, RING); bpy.ops.mesh.primitive_uv_sphere_add(location=(0, f + .012, 1.0), radius=.022, segments=32, ring_count=16); add(bpy.context.object, BRASS)
    for o in set(bpy.data.objects) - n0: o.parent = par
    par.location = (x, y, 0); par.rotation_euler = (0, 0, toe)
def leafy(c, n, h, spread):
    cyl((c[0], c[1], .17), .15, .34, POT, r2=.19, bev=.01); cyl((c[0], c[1], .335), .175, .02, BLACK)
    import bmesh
    for i in range(n):
        a = i * 2.4; t = random.uniform(.5, 1); me = bpy.data.meshes.new("lf"); bm = bmesh.new(); rows = []
        ln, wd = random.uniform(.35, .5), random.uniform(.10, .15); base = Vector((c[0], c[1], .34)); tip = Vector((math.cos(a) * spread * t, math.sin(a) * spread * t, h * random.uniform(.5, 1)))
        side = Vector((-math.sin(a), math.cos(a), 0)); fwd = Vector((math.cos(a), math.sin(a), 0))
        for j in range(9):
            u = j / 8; w = wd * math.sin(math.pi * min(1, u * .96 + .03)) ** .8; p = base + tip + fwd * ln * u + Vector((0, 0, .16 * u - .42 * u * u))
            rows.append([bm.verts.new(p - side * w + Vector((0, 0, .03 * w / wd))), bm.verts.new(p), bm.verts.new(p + side * w + Vector((0, 0, .03 * w / wd)))])
        for j in range(8):
            for k in range(2): bm.faces.new((rows[j][k], rows[j][k + 1], rows[j + 1][k + 1], rows[j + 1][k]))
        bm.to_mesh(me); o = bpy.data.objects.new("lf", me); C.objects.link(o); add(o, LEAF); s = o.modifiers.new("s", "SUBSURF"); s.levels = s.render_levels = 2
        cu = bpy.data.curves.new("st", "CURVE"); cu.dimensions = "3D"; cu.bevel_depth = .006; sp = cu.splines.new("BEZIER"); sp.bezier_points.add(1)
        for bp, q, hd in ((sp.bezier_points[0], base, Vector((0, 0, .2))), (sp.bezier_points[1], base + tip, fwd * .1)): bp.co = q; bp.handle_left = q - hd; bp.handle_right = q + hd
        o = bpy.data.objects.new("st", cu); C.objects.link(o); cu.materials.append(LEAF)
def sofa(y):
    for sx in (-1, 1): soft((sx * 1.08, y, .36), (.24, .92, .56), CLOTH, .42)
    soft((0, y - .36, .47), (2.1, .26, .74), CLOTH, .42)
    box((0, y, .17), (2.1, .84, .16), CLOTH, .04)
    for sx in (-.5, .5): soft((sx, y + .06, .34), (.98, .78, .22), CLOTH, .42); soft((sx, y - .2, .63), (.94, .22, .48), CLOTH, .45, (-.14, 0, 0))
    soft((-.80, y + .02, .60), (.44, .17, .42), CUSH, .48, (-.25, .15, .5)); soft((.84, y + .02, .59), (.42, .16, .40), CUSH2, .48, (-.25, -.2, -.5))
    for sx in (-1, 1):
        for sy in (-.38, .38): cyl((sx * 1.05, y + sy, .045), .018, .09, BLACK)
VELVET = mat("velvet", 0x2c6f7a, .95, sheen=.7)
PLASTER2 = mat("plaster2", 0x8b8f8a, .9, bump=("noise", 9, .15)); TEALGLOW = mat("tealglow", 0x33C7BC, .5, emit=6)
L, D, Hh = 5.6, 4.6, 2.7
EARS = (0, -3.05, 1.26); SY = EARS[1]
view = shot
FROM_ABOVE = view in ("pair", "sur", "sur2")
def drape(p0, p1, top, m, waves=62, deep=.045):
    """A hanging curtain from p0 to p1 on the floor plan."""
    import bmesh
    me = bpy.data.meshes.new("d"); bm = bmesh.new(); g = []; n, k = 200, 24
    a, b = Vector((*p0, 0)), Vector((*p1, 0)); u_ = (b - a).normalized(); nrm = Vector((-u_.y, u_.x, 0))
    for j in range(k + 1):
        v = j / k
        g.append([bm.verts.new(a + (b - a) * (i / n) + nrm * (deep * (1 - .25 * v) * math.sin(i / n * waves + .6 * math.sin(v * 3 + i / n * 9)) + .012 * math.sin(i / n * 137 + v * 4)) + Vector((0, 0, top - (top - .02) * v))) for i in range(n + 1)])
    for j in range(k):
        for i in range(n): bm.faces.new((g[j][i], g[j][i + 1], g[j + 1][i + 1], g[j + 1][i]))
    bm.to_mesh(me); o = bpy.data.objects.new("d", me); C.objects.link(o); add(o, m)
def group(f, loc, rot=0, scale=1):
    n0 = set(bpy.data.objects); f(); par = bpy.data.objects.new("g", None); C.objects.link(par)
    for o in set(bpy.data.objects) - n0 - {par}:
        if o.parent is None: o.parent = par
    par.location = loc; par.rotation_euler = (0, 0, rot); par.scale = (scale,) * 3

SPEAKERS = {"pair": [(-1.5, -1.45), (1.65, -.65)]}.get(view, [(-1.65, -.65), (1.65, -.65)])
def room(table=True):
    """x across, y away from the camera, z up. Speakers stand at the far wall, y = 0."""
    back = 4.2 if FROM_ABOVE else 0
    box((0, -D / 2 - back / 2, -.05), (L, D + 3 + back, .1), OAK, 0)
    box((0, .06, Hh / 2), (L, .12, Hh), WALL, 0); box((L / 2 + .06, -D / 2 - .5, Hh / 2), (.12, D + 3, Hh), WALL, 0)
    if not FROM_ABOVE: box((0, -D / 2, Hh + .05), (L, D + 3, .1), mat("ceiling", 0x8b8b86, .95), 0)
    x = -L / 2 - .06
    box((x, -.35, Hh / 2), (.12, .7, Hh), WALL, 0); box((x, -4.5, Hh / 2), (.12, 3.8, Hh), WALL, 0); box((x, -1.65, 2.55), (.12, 1.9, .3), WALL, 0); box((x, -1.65, .1), (.12, 1.9, .2), WALL, 0)
    for yy in (-.72, -1.65, -2.58): box((x, yy, 1.3), (.06, .045, 2.3), BLACK, .004)
    if not FROM_ABOVE:
        sky = bpy.data.materials.new("sky"); sky.use_nodes = True; n = sky.node_tree.nodes; n.clear(); lk = sky.node_tree.links
        g = n.new("ShaderNodeNewGeometry"); sx_ = n.new("ShaderNodeSeparateXYZ"); mr = n.new("ShaderNodeMapRange"); mr.inputs[1].default_value = -1; mr.inputs[2].default_value = 9; cr = n.new("ShaderNodeValToRGB"); em = n.new("ShaderNodeEmission"); em.inputs[1].default_value = 1.0; ou = n.new("ShaderNodeOutputMaterial")
        for i, (q, c) in enumerate([(0, 0xe08a52), (.22, 0xc07f7c), (.45, 0x55679a), (1, 0x16264a)]): el = cr.color_ramp.elements[i] if i < 2 else cr.color_ramp.elements.new(q); el.position = q; el.color = srgb(c)
        lk.new(g.outputs["Position"], sx_.inputs[0]); lk.new(sx_.outputs[2], mr.inputs[0]); lk.new(mr.outputs[0], cr.inputs[0]); lk.new(cr.outputs[0], em.inputs[0]); lk.new(em.outputs[0], ou.inputs[0])
        box((-19, 2, 6), (.02, 60, 24), sky, 0)
        town = mat("town", 0x39415a, 1, emit=.16); glow = mat("glow", 0xffb465, 1, emit=9)
        for i in range(26):
            hy, hz, wy = -16 + i * 1.2 + random.uniform(-.4, .4), random.uniform(.2, 1.7), random.uniform(1.3, 2.1)
            box((-15 + random.uniform(-1.5, 1.5), hy, hz / 2 - 6), (.8, wy, hz + 12), town, 0)
            for k in range(5): box((-13.0, hy + random.uniform(-.5, .5) * wy, random.uniform(-2.5, hz - .3)), (.02, .055, .075), glow, 0)
    light("AREA", (x - .3, -1.65, 1.5), 85, 0x7fa6e8, 1.8, (1, -2, .6), 2.2)
    drape((-L / 2 + .12, -.12), (-L / 2 + .12, -.8), 2.55, LINEN); drape((-L / 2 + .12, -2.5), (-L / 2 + .12, -3.2), 2.55, LINEN)
    cyl((-L / 2 + .12, -1.65, 2.58), .012, 3.3, BRASS, (math.pi / 2, 0, 0))
    for i in range(46): box((-1.03 + i * .046, -.018, Hh / 2), (.026, .036, Hh), SLAT, .003)
    box((0, -.27, .27), (1.9, .42, .3), SLAT, .008); box((0, -.27, .08), (1.6, .3, .08), BLACK, .004)
    for i, (w_, h_, m) in enumerate([(.035, .24, PAPER), (.03, .22, CUSH2), (.045, .25, CUSH), (.03, .21, PAPER), (.04, .23, BLACK)]): box((-.75 + i * .045, -.27, .42 + h_ / 2), (w_, .17, h_), m, .003)
    cyl((.55, -.27, .5), .07, .16, POT, bev=.02, r2=.055)
    if view in ("sur", "sur2"): centre_and_sub()
    else: box((.1, -.29, .455), (.44, .3, .07), SATIN, .008)
    for q in SPEAKERS: speaker(q)
    leafy((2.38, -.45), 17, .95, .22)
    box((0, -2.15, .006), (3.1, 1.9, .016), RUG, .006)
    if table:
        cyl((.0, -1.95, .33), .42, .035, SLAT, bev=.008); [cyl((.28 * math.cos(a), -1.95 + .28 * math.sin(a), .16), .014, .32, BLACK) for a in (.5, 2.6, 4.7)]
        box((-.1, -1.9, .36), (.26, .19, .025), PAPER, .003); cyl((.18, -2.02, .39), .04, .085, POT, bev=.006)
    ly = -1.75 if FROM_ABOVE else -2.6
    cyl((2.25, ly, .015), .15, .03, BRASS, bev=.006); cyl((2.25, ly, .8), .011, 1.6, BRASS)
    sh = cyl((2.25, ly, 1.66), .21, .30, mat("shade", 0xf1d3a2, .9, emit=2.6), r2=.15); sh.visible_shadow = False
    light("POINT", (2.25, ly, 1.62), 62, 0xffb469, .1)
    light("AREA", (0, -.05, 2.55), 9, 0xffbd7a, 2.0, (0, -.2, 0), .08); light("AREA", (1.6, -5.4, 2.5), 34, 0xffcf9c, 1.4, (0, -3, .6))
    cyl((1.55, -.01, 1.72), .30, .018, BRASS, (math.pi / 2, 0, 0))
    sofa(SY)
def centre_and_sub():
    box((0, -.36, .53), (.52, .2, .17), SATIN, .012)
    for sx in (-1, 1): torus((sx * .15, -.462, .53), .06, .005, RING); cyl((sx * .15, -.45, .53), .058, .04, CONE, (math.pi / 2, 0, 0), .02)
    box((-1.21, -.32, .23), (.36, .38, .40), SATIN, .02, 5); torus((-1.21, -.512, .24), .135, .008, RING); cyl((-1.21, -.50, .24), .13, .05, CONE, (math.pi / 2, 0, 0), .05)
    bpy.ops.mesh.primitive_uv_sphere_add(location=(-1.21, -.50, .24), radius=.045); add(bpy.context.object, BLACK)
if view in ("sur", "sur2"): SPEAKERS += [(2.3, -3.15), (1.45, -4.95), (-1.45, -4.95), (-2.3, -3.15)]

def stage(ppm, floor, x0, x1, deep=1.5, front=2.6, high=3.2):
    """A side-on set. ppm pixels a metre in the plane y = 0, whose floor is at that pixel row."""
    global cam_
    dist_, cz = 9, 1.3
    cam_ = dict(eye=(0, -dist_, cz), at=(0, 0, cz), lens=36 * dist_ / (1920 / ppm), shift=-(540 + cz * ppm - floor) / 1920)
    box(((x0 + x1) / 2, (deep - front) / 2, -.06), (x1 - x0, deep + front, .12), OAK, .004)
    box(((x0 + x1) / 2, deep + .06, high / 2), (x1 - x0, .12, high), WALL, 0)
def endwall(x, side, h=3.1, deep=1.5, m=None): box((x + side * .09, (deep - .3) / 2, h / 2), (.18, deep + .3, h), m or PLASTER2, .006)
def pools(xs, z=2.9, e=26): # warm light washing down the back wall
    for q in xs: light("AREA", (q, .95, z), e, 0xffbf80, .3, (q, 1.45, .6))
def small_speaker(): 
    box((0, 0, .17), (.2, .22, .34), SATIN, .012, 5); f = -.112
    for zz, r in ((.12, .07), (.25, .032)): torus((0, f, zz), r, .005, RING); cyl((0, f + .01, zz), r * .96, .03, CONE, (math.pi / 2, 0, 0), r * .35)
    bpy.ops.mesh.primitive_uv_sphere_add(location=(0, f + .01, .12), radius=.024); add(bpy.context.object, BLACK)
def armchair():
    soft((0, 0, .30), (.72, .74, .30), CLOTH, .4); soft((0, -.32, .56), (.72, .2, .62), CLOTH, .45)
    for sx in (-1, 1): soft((sx * .37, 0, .40), (.16, .74, .40), CLOTH, .45)
    soft((.05, -.16, .58), (.4, .15, .36), CUSH, .48, (-.25, .1, 0))
def picture(x, z, w, h, deep=1.5, m=None):
    box((x, deep - .015, z), (w, .03, h), BLACK, .004); box((x, deep - .034, z), (w - .05, .01, h - .05), PAPER, 0); box((x, deep - .042, z), (w * .5, .01, h * .5), m or CUSH, 0)
cams = {"title": ((.62, -5.5, 1.42), (-.12, -1.2, .82), 30), "leave": ((1.35, -4.7, 2.35), (-.45, -1.25, .55), 24), "walk": ((0, -5.7, 2.45), (0, -1.7, .1), 24),
        "dusk": ((.3, -4.2, 1.3), (-.5, -.4, 1.15), 34), "mic": ((.75, -4.75, 1.55), (-.10, -2.6, 1.10), 40), "pair": ((0, -6.7, 3.9), (0, -2.0, .35), 25),
        "sur": ((0, -7.9, 4.3), (0, -2.45, .3), 24), "sur2": ((-1.5, -8.2, 4.2), (.1, -2.6, .3), 24)}
fstop, focus = 5.6, 3.6
if view in cams:
    room(view != "walk"); cam_ = dict(zip(("eye", "at", "lens"), cams[view]), shift=0)
    if view == "dusk": fstop, focus = .8, .9
    if FROM_ABOVE: focus = 6.2
    if view == "mic":
        fstop, focus = 1.6, 1.85; m = (0, -3.0)
        cyl((*m, .80), .008, .62, RING); cyl((*m, .47), .11, .02, BLACK, bev=.005); cyl((*m, 1.20), .011, .22, RING); cyl((*m, 1.335), .009, .05, SATIN); torus((*m, 1.11), .014, .004, BLACK, (0, 0, 0))
elif view in ("voice", "curtain"):
    stage(200, 770, -6, 2.18); endwall(2.0, 1); pools((-3.6, -1.1, 1.0)); picture(-3.5, 1.65, .7, .9); picture(-2.6, 1.7, .5, .65, m=CUSH2)
    if view == "curtain": drape((1.90, -.28), (1.90, 1.48), 3.0, VELVET, 60, .06); cyl((1.9, .6, 3.02), .015, 1.8, BRASS, (math.pi / 2, 0, 0))
elif view == "claps":
    stage(200, 690, -3.98, 3.98, 1.6, .5, 2.1)
    for k, x0 in enumerate((-3.8, .5)):
        for xx in (x0 - .09, x0 + 3.39): box((xx, .6, 1.074), (.18, 2.0, 2.148), PLASTER2, .004)
        box((x0 + 1.65, .6, 2.24), (3.66, 2.0, .18), PLASTER2, .004)
        light("AREA", (x0 + 1.65, .3, 2.12), 20, (0xffe2c0, 0xffbd7a)[k], .8, (x0 + 1.65, .5, 0))
    drape((.62, 1.5), (1.55, 1.5), 2.1, VELVET, 50); drape((2.9, 1.5), (3.7, 1.5), 2.1, VELVET, 46); box((2.2, .4, .012), (2.2, 1.6, .03), RUG, .008); group(armchair, (3.2, .55, 0), math.radians(70)); picture(2.25, 1.45, .8, .6, 1.6)
elif view == "one":
    stage(180, 440, -4.4, 3.74, 1.5, .55); endwall(3.556, 1, 2.35); pools((-2.6, .2, 2.4), 2.3, 18); picture(-1.2, 1.55, .9, .6); picture(.2, 1.55, .6, .6, m=CUSH2)
    EARS = (9, 0, 0); speaker((-3.39, 0), math.pi / 2 - .15)
elif view == "two":
    stage(200, 770, -2.78, 2.78); endwall(-2.6, -1); endwall(2.6, 1); pools((-1.3, 1.3), 2.9, 20)
elif view == "chain":
    cam_ = dict(eye=(0, -3, .42), at=(0, 0, .42), lens=45, shift=-(540 + .42 * 800 - 640) / 1920); fstop, focus = 4, 3
    box((0, 0, -.03), (4, .7, .06), OAK, .006); box((0, .5, .6), (4, .06, 3), WALL, 0)
    for i in range(80): box((-1.9 + i * .048, .455, .6), (.026, .036, 3), SLAT, .003)
    p_ = box((-.75, 0, .085), (.078, .009, .162), BLACK, .008); p_.rotation_euler = (-.25, 0, .25); q_ = box((-.7488, -.0058, .0845), (.070, .003, .150), mat("screen", 0x3c6fae, .3, emit=1.4), .002); q_.rotation_euler = (-.25, 0, .25); cyl((-.75, .02, .006), .04, .012, SATIN)
    box((0, 0, .05), (.26, .18, .085), SATIN, .012, 5); box((0, -.0905, .052), (.13, .003, .008), TEALGLOW, .001)
    for sx in (-.1, .1): cyl((sx, 0, .004), .012, .008, BLACK)
    group(small_speaker, (.75, 0, 0), -.25); light("AREA", (-.9, -1.2, 1.6), 14, 0xffcf9c, .6, (0, 0, 0)); light("AREA", (0, .1, 1.7), 10, 0xffbd7a, 1.6, (0, .4, .4), .1); light("AREA", (2, -1, .8), 7, 0x7fa6e8, .8, (.5, 0, .2))
if view in ("voice", "curtain", "one", "two", "claps"):
    light("AREA", (-2.5, -5, 4), 90, 0xffd9b0, 2, (0, 0, .8)); light("AREA", (4.5, -4, 3), 45, 0x86a8e0, 2, (.5, 0, .8)); focus = 9; fstop = 11

cd = bpy.data.cameras.new("c"); cd.lens = cam_["lens"]; cd.shift_y = cam_["shift"]; cam = bpy.data.objects.new("c", cd); C.objects.link(cam); cam.location = cam_["eye"]; cam.rotation_euler = (Vector(cam_["at"]) - Vector(cam_["eye"])).to_track_quat("-Z", "Y").to_euler()
cd.dof.use_dof = True; cd.dof.focus_distance = focus; cd.dof.aperture_fstop = fstop; S.camera = cam; cd.clip_start = .05
wd = bpy.data.worlds.new("w"); S.world = wd; wd.use_nodes = True; bg = wd.node_tree.nodes["Background"]; bg.inputs[0].default_value = srgb(0x27405f); bg.inputs[1].default_value = .12
S.render.engine = "CYCLES"; p = bpy.context.preferences.addons["cycles"].preferences; p.compute_device_type = "METAL"; p.get_devices()
for d in p.devices: d.use = d.type == "METAL"
S.cycles.device = "GPU"; S.cycles.samples = SPP; S.cycles.use_denoising = True; S.cycles.max_bounces = 8; S.cycles.sample_clamp_indirect = 6; S.cycles.use_adaptive_sampling = True
S.render.resolution_x = W; S.render.resolution_y = W * 9 // 16; S.view_settings.view_transform = "AgX"; S.view_settings.look = "AgX - Medium High Contrast"; S.view_settings.exposure = .35
def pixels(path):
    im = bpy.data.images.load(path); im.colorspace_settings.name = "Non-Color"; im.alpha_mode = "CHANNEL_PACKED"; w, h = im.size; a = np.empty(w * h * 4, np.float32); im.pixels.foreach_get(a); bpy.data.images.remove(im); return a.reshape(h, w, 4)[::-1]
def shoot(path): S.render.filepath = path; bpy.ops.render.render(write_still=True)
shoot(f"{out}/{view}.png"); (pixels(f"{out}/{view}.png") * 255 + .5).astype(np.uint8).tofile(f"{out}/{view}.rgba")
json.dump(dict(cam_, layers=1), open(f"{out}/{view}.json", "w"))
if view in cams and view not in ("dusk", "mic"):
    m = bpy.data.materials.new("depth"); m.use_nodes = True; n = m.node_tree.nodes; n.clear(); q = n.new("ShaderNodeCameraData"); e = n.new("ShaderNodeEmission"); o = n.new("ShaderNodeOutputMaterial"); m.node_tree.links.new(q.outputs["View Z Depth"], e.inputs[0]); m.node_tree.links.new(e.outputs[0], o.inputs[0])
    bpy.context.view_layer.material_override = m; bg.inputs[1].default_value = 0; S.cycles.samples = 1; S.cycles.use_denoising = False; S.cycles.max_bounces = 0; S.cycles.pixel_filter_type = "BOX"; S.cycles.filter_width = .01; cd.dof.use_dof = False; S.cycles.sample_clamp_direct = 0
    for o in bpy.data.objects:
        if o.type == "LIGHT": o.hide_render = True
    S.view_settings.view_transform = "Raw"; S.view_settings.look = "None"; S.view_settings.exposure = 0; S.render.image_settings.file_format = "OPEN_EXR"; S.render.image_settings.color_depth = "32"
    shoot(f"{out}/_{view}.exr"); a = pixels(f"{out}/_{view}.exr")[:, :, 0].copy(); a[a <= 0] = 1e3; a.astype(np.float32).tofile(f"{out}/{view}.f32"); print("DEPTH", a.min(), np.median(a))
