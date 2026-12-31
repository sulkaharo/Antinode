"""The film's figure: the skin of a human body as triangles, each corner tied to the bones that move it.
blender --disable-autoexec -b human_base_meshes_bundle.blend -P body.py -- src/skin.bin
The body is GEO-body_male_realistic from Blender's Human Base Meshes bundle v1.4.1 (CC0, blender.org).
Two counts (u32), then for each corner position and normal (6 f32; metres, z up, facing +y), four bones (u8) and
their weights (u8), then three corners (u32) for each triangle, then `worn` (2 f32) for each corner."""
import bpy, sys, struct
import numpy as np

OUT = sys.argv[sys.argv.index("--") + 1]
# name: parent, start, end, on the bundle's body, which faces -y. body.rs lists the same bones in this order.
BONES = {"pelvis": (None, (0, 0, .90), (0, 0, 1.03)), "spine": ("pelvis", (0, 0, 1.03), (0, 0, 1.19)), "chest": ("spine", (0, 0, 1.19), (0, .03, 1.39)),
         "neck": ("chest", (0, .03, 1.39), (0, -.015, 1.49)), "head": ("neck", (0, -.015, 1.49), (0, -.03, 1.68))}
for n, s in (("L", 1), ("R", -1)):
    p = lambda x, y, z: (s * x, y, z)
    BONES |= {"arm" + n: ("chest", p(.175, .02, 1.345), p(.30, .02, 1.09)), "fore" + n: ("arm" + n, p(.30, .02, 1.09), p(.3825, -.068, .861)), "hand" + n: ("fore" + n, p(.3825, -.068, .861), p(.43, -.13, .74)),
              "thigh" + n: ("pelvis", p(.095, 0, .90), p(.14, .005, .475)), "shin" + n: ("thigh" + n, p(.14, .005, .475), p(.165, .055, .085)), "foot" + n: ("shin" + n, p(.165, .055, .085), p(.225, -.07, .02))}

src = bpy.data.objects["GEO-body_male_realistic"]
src.modifiers[0].levels = 1
src.location = (0, 0, 0)
for o in list(bpy.data.objects):
    if o is not src: bpy.data.objects.remove(o)
sc = bpy.context.scene
if src.name not in sc.collection.all_objects: sc.collection.objects.link(src)
src.asset_clear()
bpy.context.view_layer.objects.active = src
src.select_set(True)
bpy.context.view_layer.update()
me = bpy.data.meshes.new_from_object(src.evaluated_get(bpy.context.evaluated_depsgraph_get()))
body = bpy.data.objects.new("body", me); sc.collection.objects.link(body)
src.select_set(False); src.hide_set(True)
bpy.context.view_layer.objects.active = body; body.select_set(True)
# one closed skin, without the inside of the mouth
m = body.modifiers.new("skin", "REMESH"); m.mode = "VOXEL"; m.voxel_size = .007
bpy.ops.object.modifier_apply(modifier="skin")
bpy.ops.object.mode_set(mode="EDIT"); bpy.ops.mesh.select_all(action="SELECT"); bpy.ops.mesh.separate(type="LOOSE"); bpy.ops.object.mode_set(mode="OBJECT")
parts = sorted([o for o in bpy.context.selected_objects if o.type == "MESH"], key=lambda o: -len(o.data.vertices))
for o in parts[1:]: bpy.data.objects.remove(o)
body = parts[0]; bpy.context.view_layer.objects.active = body
# a mannequin, not a portrait: the features are smoothed away
g = body.vertex_groups.new(name="soft")
step = lambda a, b, x: max(0., min(1., (x - a) / (b - a)))
for v in body.data.vertices:
    x, y, z = v.co
    face = step(1.42, 1.46, z) * step(-.01, -.06, y)
    trunk = .8 * step(.76, .80, z) * step(1.40, 1.30, z) * step(.17, .13, abs(x))
    g.add([v.index], max(face, trunk, .12), "REPLACE")
m = body.modifiers.new("soft", "SMOOTH"); m.factor = .5; m.iterations = 60; m.vertex_group = "soft"
bpy.ops.object.modifier_apply(modifier="soft")
m = body.modifiers.new("few", "DECIMATE"); m.ratio = min(1, 40000 / (2 * len(body.data.polygons)))
bpy.ops.object.modifier_apply(modifier="few")
body.vertex_groups.clear()

def worn(p):
    """Metres inside the T-shirt's edge, and above the trousers' cuff (2 for an arm). Negative is outside."""
    x, y, z = abs(p[0]), p[1], p[2]
    neck = 1.43 + .3 * y - z
    if z < 1.33 and x > .175 + (1.345 - z) * .49 - .075 and x > .15:
        return min(.20 - ((x - .175) * .125 + (1.345 - z) * .255) / .284, neck), 2.
    return min(z - .85, neck), z - .085

# clothes hide the muscles and the toes: smooth what they cover, then let them hang a little away from it
g = body.vertex_groups.new(name="cloth")
for v in body.data.vertices:
    shirt, cuff = worn(v.co)
    legs = step(0, .03, cuff) * step(1.0, .95, v.co.z) if cuff < 1.5 else 0.
    g.add([v.index], max(step(0, .03, shirt), legs, .35 * step(.10, .07, v.co.z)), "REPLACE")
m = body.modifiers.new("cloth", "SMOOTH"); m.factor = .5; m.iterations = 160; m.vertex_group = "cloth"
bpy.ops.object.modifier_apply(modifier="cloth")
body.vertex_groups.clear()
move = []
for v in body.data.vertices:
    shirt, cuff = worn(v.co); z = v.co.z
    d = 0.
    if cuff < 1.5 and z < 1.0: d = step(-.010, .006, cuff) * (.012 + .014 * step(.55, .10, z))
    d = max(d, step(-.010, .006, shirt) * (.020 + .012 * step(1.15, .86, z)))
    if z < .08: d = max(d, .012 * step(0, .03, z))
    move.append(v.normal * d)
for v, d in zip(body.data.vertices, move): v.co += d
g = body.vertex_groups.new(name="hem")
for v in body.data.vertices:
    shirt, cuff = worn(v.co)
    g.add([v.index], max(step(.03, .01, abs(shirt)), step(.03, .01, abs(cuff))), "REPLACE")
m = body.modifiers.new("hem", "SMOOTH"); m.factor = .5; m.iterations = 6; m.vertex_group = "hem"
bpy.ops.object.modifier_apply(modifier="hem")
body.vertex_groups.clear()

arm = bpy.data.objects.new("rig", bpy.data.armatures.new("rig")); sc.collection.objects.link(arm)
bpy.context.view_layer.objects.active = arm
bpy.ops.object.mode_set(mode="EDIT")
for n, (parent, a, b) in BONES.items():
    e = arm.data.edit_bones.new(n); e.head, e.tail = a, b
    if parent: e.parent = arm.data.edit_bones[parent]
bpy.ops.object.mode_set(mode="OBJECT")
body.select_set(True); arm.select_set(True)
bpy.ops.object.parent_set(type="ARMATURE_AUTO")

me = body.data
names = list(BONES); group = {g.index: names.index(g.name) for g in body.vertex_groups}
W = np.zeros((len(me.vertices), len(names)))
for v in me.vertices:
    for q in v.groups: W[v.index, group[q.group]] = q.weight
print("BODY", len(me.vertices), "vertices, without a bone:", int((W.sum(1) < .01).sum()))
P = np.array([v.co for v in me.vertices]); N = np.array([v.normal for v in me.vertices])
me.calc_loop_triangles()
T = np.array([t.vertices for t in me.loop_triangles])
with open(OUT, "wb") as f:
    f.write(struct.pack("<2I", len(P), len(T)))
    for i in range(len(P)):
        top = np.argsort(-W[i])[:4]; k = W[i][top]; k = np.round(k / k.sum() * 255).astype(int); k[0] += 255 - k.sum()
        q, m = P[i], N[i] / np.linalg.norm(N[i])
        f.write(struct.pack("<6f4B4B", -q[0], -q[1], q[2], -m[0], -m[1], m[2], *top.tolist(), *k.tolist()))
    f.write(T.astype("<u4").tobytes())
    f.write(np.array([worn(p) for p in P]).astype("<f4").tobytes())
print("BODY", len(P), "vertices", len(T), "triangles")
