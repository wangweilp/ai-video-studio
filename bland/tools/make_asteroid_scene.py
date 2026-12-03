import bpy
import json
import random

random.seed(20261201)

OUT = r"D:\dma\ai学习\bland\assets\asteroid_field.blend"

bpy.ops.wm.read_factory_settings(use_empty=True)
scene = bpy.context.scene
try:
    scene.render.engine = "BLENDER_EEVEE_NEXT"
except Exception:
    scene.render.engine = "BLENDER_EEVEE"
scene.render.resolution_x = 1920
scene.render.resolution_y = 1080
scene.render.resolution_percentage = 100
scene.render.fps = 30
scene.frame_start = 1
scene.frame_end = 150
scene.render.image_settings.file_format = "PNG"
scene.render.film_transparent = False
try:
    scene.eevee.taa_render_samples = 64
    scene.eevee.use_raytracing = True
    scene.eevee.use_soft_shadows = True
except Exception:
    pass
try:
    scene.view_settings.view_transform = "AgX"
    scene.view_settings.look = "AgX - High Contrast"
except Exception:
    try:
        scene.view_settings.look = "AgX - Medium High Contrast"
    except Exception:
        pass
try:
    scene.view_settings.exposure = -0.35
except Exception:
    pass

world = bpy.data.worlds.new("DeepSpace")
scene.world = world
world.use_nodes = True
bg = world.node_tree.nodes.get("Background")
bg.inputs[0].default_value = (0.0018, 0.0025, 0.005, 1)
bg.inputs[1].default_value = 0.25

COL = bpy.data.collections.new("AsteroidField")
scene.collection.children.link(COL)


def link(obj):
    COL.objects.link(obj)
    return obj


def mat_rock():
    mat = bpy.data.materials.new("RockMatte")
    mat.use_nodes = True
    nt = mat.node_tree
    nodes, links = nt.nodes, nt.links
    bsdf = nodes.get("Principled BSDF")
    bsdf.inputs["Roughness"].default_value = 0.96
    bsdf.inputs["Metallic"].default_value = 0.0
    tex = nodes.new("ShaderNodeTexNoise")
    tex.inputs["Scale"].default_value = 11.0
    tex.inputs["Detail"].default_value = 10.0
    tex.inputs["Roughness"].default_value = 0.72
    ramp = nodes.new("ShaderNodeValToRGB")
    ramp.color_ramp.elements[0].position = 0.28
    ramp.color_ramp.elements[0].color = (0.022, 0.020, 0.018, 1)
    ramp.color_ramp.elements[1].position = 0.78
    ramp.color_ramp.elements[1].color = (0.125, 0.110, 0.095, 1)
    links.new(tex.outputs["Fac"], ramp.inputs["Fac"])
    links.new(ramp.outputs["Color"], bsdf.inputs["Base Color"])
    bump = nodes.new("ShaderNodeBump")
    bump.inputs["Strength"].default_value = 0.55
    bump.inputs["Distance"].default_value = 0.06
    links.new(tex.outputs["Fac"], bump.inputs["Height"])
    links.new(bump.outputs["Normal"], bsdf.inputs["Normal"])
    return mat


ROCK_MAT = mat_rock()


def make_base_rock(name, seed):
    bpy.ops.mesh.primitive_ico_sphere_add(subdivisions=3, radius=1.0)
    obj = bpy.context.active_object
    obj.name = name
    tex = bpy.data.textures.new(name + "_noise", type="CLOUDS")
    tex.noise_scale = 0.55 + seed * 0.07
    tex.noise_depth = 4
    mod = obj.modifiers.new("Displace", "DISPLACE")
    mod.texture = tex
    mod.strength = 0.48
    mod.mid_level = 0.5
    bpy.context.view_layer.objects.active = obj
    bpy.ops.object.modifier_apply(modifier=mod.name)

    tex2 = bpy.data.textures.new(name + "_detail", type="CLOUDS")
    tex2.noise_scale = 0.18
    tex2.noise_depth = 2
    mod2 = obj.modifiers.new("Detail", "DISPLACE")
    mod2.texture = tex2
    mod2.strength = 0.13
    mod2.mid_level = 0.5
    bpy.ops.object.modifier_apply(modifier=mod2.name)

    obj.scale = (1.0 + seed * 0.14, 0.72 + seed * 0.10, 0.86 + seed * 0.08)
    bpy.ops.object.transform_apply(location=False, rotation=False, scale=True)
    bpy.ops.object.shade_flat()
    obj.data.materials.append(ROCK_MAT)
    return obj.data


base_meshes = [make_base_rock(f"BaseRock{i}", i) for i in range(6)]
for obj in list(bpy.context.selected_objects):
    bpy.data.objects.remove(obj, do_unlink=True)


def add_rock(mesh, loc, scale, rot):
    obj = bpy.data.objects.new(f"Rock_{len(COL.objects)}", mesh)
    obj.location = loc
    obj.rotation_euler = rot
    obj.scale = (scale, scale * random.uniform(0.72, 1.28), scale * random.uniform(0.78, 1.22))
    link(obj)
    return obj


def in_corridor(x, y, z):
    return abs(x) < 4.0 and -14.0 < y < 50.0 and -3.0 < z < 7.5


# foreground framing rocks, kept to the sides
for i in range(24):
    side = -1 if i % 2 == 0 else 1
    x = side * random.uniform(7.0, 16.0)
    y = random.uniform(-18.0, -3.0)
    z = random.uniform(-3.0, 7.0)
    add_rock(random.choice(base_meshes), (x, y, z),
             random.uniform(2.0, 4.6),
             (random.uniform(0, 6.28), random.uniform(0, 6.28), random.uniform(0, 6.28)))

# midground corridor walls
for i in range(120):
    x = random.uniform(-20.0, 20.0)
    y = random.uniform(2.0, 50.0)
    if in_corridor(x, y, 1.0) and random.random() < 0.92:
        x += 5.2 if x >= 0 else -5.2
    if abs(x) < 4.2:
        continue
    z = random.uniform(-4.0, 8.0)
    add_rock(random.choice(base_meshes), (x, y, z),
             random.uniform(0.55, 2.3),
             (random.uniform(0, 6.28), random.uniform(0, 6.28), random.uniform(0, 6.28)))

# distant debris belt
for i in range(220):
    x = random.uniform(-42.0, 42.0)
    y = random.uniform(48.0, 145.0)
    z = random.uniform(-12.0, 22.0)
    add_rock(random.choice(base_meshes), (x, y, z),
             random.uniform(0.14, 0.75),
             (random.uniform(0, 6.28), random.uniform(0, 6.28), random.uniform(0, 6.28)))

# giant planet, far upper right: only a limb should be visible
bpy.ops.mesh.primitive_uv_sphere_add(segments=128, ring_count=64, radius=30.0, location=(52.0, 120.0, 32.0))
planet = bpy.context.active_object
planet.name = "GiantPlanet"
bpy.ops.object.shade_smooth()
pm = bpy.data.materials.new("PlanetClouds")
pm.use_nodes = True
pn = pm.node_tree.nodes
pl = pm.node_tree.links
pb = pn.get("Principled BSDF")
pb.inputs["Roughness"].default_value = 0.76
pb.inputs["Metallic"].default_value = 0.0

wave = pn.new("ShaderNodeTexWave")
wave.wave_type = "BANDS"
wave.bands_direction = "Z"
wave.inputs["Scale"].default_value = 1.8
wave.inputs["Distortion"].default_value = 4.0
wave.inputs["Detail"].default_value = 4.0
wave.inputs["Detail Scale"].default_value = 1.8

noise = pn.new("ShaderNodeTexNoise")
noise.inputs["Scale"].default_value = 4.0
noise.inputs["Detail"].default_value = 6.0
noise.inputs["Roughness"].default_value = 0.62
noise.inputs["Distortion"].default_value = 0.2

mix = pn.new("ShaderNodeMixRGB")
mix.blend_type = "MIX"
mix.inputs["Fac"].default_value = 0.42
pl.new(wave.outputs["Color"], mix.inputs["Color1"])
pl.new(noise.outputs["Fac"], mix.inputs["Color2"])

ramp = pn.new("ShaderNodeValToRGB")
ramp.color_ramp.elements[0].position = 0.22
ramp.color_ramp.elements[0].color = (0.022, 0.035, 0.055, 1)
ramp.color_ramp.elements[1].position = 0.82
ramp.color_ramp.elements[1].color = (0.14, 0.21, 0.29, 1)
pl.new(mix.outputs["Color"], ramp.inputs["Fac"])
pl.new(ramp.outputs["Color"], pb.inputs["Base Color"])

bump = pn.new("ShaderNodeBump")
bump.inputs["Strength"].default_value = 0.10
bump.inputs["Distance"].default_value = 0.2
pl.new(noise.outputs["Fac"], bump.inputs["Height"])
pl.new(bump.outputs["Normal"], pb.inputs["Normal"])
planet.data.materials.append(pm)

# a few rocks in front of the planet's lower limb, for occlusion
for loc, sc in [
    ((22.0, 96.0, 17.0), 4.2),
    ((30.0, 101.0, 12.0), 3.4),
    ((39.0, 106.0, 19.0), 5.0),
    ((16.0, 90.0, 12.0), 2.8),
]:
    add_rock(random.choice(base_meshes), loc, sc,
             (random.uniform(0, 6.28), random.uniform(0, 6.28), random.uniform(0, 6.28)))

# distant star, upper left
bpy.ops.mesh.primitive_uv_sphere_add(segments=32, ring_count=16, radius=1.0, location=(-50.0, 55.0, 45.0))
star = bpy.context.active_object
star.name = "DistantStar"
sm = bpy.data.materials.new("StarEmission")
sm.use_nodes = True
sb = sm.node_tree.nodes.get("Principled BSDF")
sb.inputs["Base Color"].default_value = (1.0, 0.92, 0.78, 1)
sb.inputs["Emission Color"].default_value = (1.0, 0.86, 0.66, 1)
sb.inputs["Emission Strength"].default_value = 45.0
star.data.materials.append(sm)
star.scale = (1.6, 1.6, 1.6)

# subtle background stars
star_mesh = None
bpy.ops.mesh.primitive_ico_sphere_add(subdivisions=1, radius=1.0)
tmp = bpy.context.active_object
star_mesh = tmp.data
bpy.data.objects.remove(tmp, do_unlink=True)
star_mat = bpy.data.materials.new("StarDots")
star_mat.use_nodes = True
stb = star_mat.node_tree.nodes.get("Principled BSDF")
stb.inputs["Base Color"].default_value = (0.8, 0.9, 1.0, 1)
stb.inputs["Emission Color"].default_value = (0.8, 0.9, 1.0, 1)
stb.inputs["Emission Strength"].default_value = 4.0
star_mesh.materials.append(star_mat)
for i in range(80):
    o = bpy.data.objects.new(f"Star_{i}", star_mesh)
    o.location = (random.uniform(-80, 80), random.uniform(80, 220), random.uniform(-25, 60))
    s = random.uniform(0.08, 0.28)
    o.scale = (s, s, s)
    link(o)

# tiny spacecraft
ship_root = bpy.data.objects.new("ShipRoot", None)
link(ship_root)
ship_root.location = (-1.8, 18.0, 3.0)
ship_root.scale = (2.3, 2.3, 2.3)

ship_mat = bpy.data.materials.new("ShipHull")
ship_mat.use_nodes = True
shb = ship_mat.node_tree.nodes.get("Principled BSDF")
shb.inputs["Base Color"].default_value = (0.070, 0.078, 0.088, 1)
shb.inputs["Metallic"].default_value = 0.45
shb.inputs["Roughness"].default_value = 0.36

edge_mat = bpy.data.materials.new("ShipEdge")
edge_mat.use_nodes = True
edb = edge_mat.node_tree.nodes.get("Principled BSDF")
edb.inputs["Base Color"].default_value = (0.16, 0.18, 0.21, 1)
edb.inputs["Metallic"].default_value = 0.75
edb.inputs["Roughness"].default_value = 0.28

eng_mat = bpy.data.materials.new("EngineBlue")
eng_mat.use_nodes = True
eb = eng_mat.node_tree.nodes.get("Principled BSDF")
eb.inputs["Base Color"].default_value = (0.02, 0.12, 0.25, 1)
eb.inputs["Emission Color"].default_value = (0.10, 0.55, 1.0, 1)
eb.inputs["Emission Strength"].default_value = 28.0


def ship_part(name, loc, scale, mat, rot=(0, 0, 0)):
    bpy.ops.mesh.primitive_cube_add(size=1, location=loc)
    o = bpy.context.active_object
    o.name = name
    o.scale = scale
    o.rotation_euler = rot
    o.data.materials.append(mat)
    o.parent = ship_root
    return o


ship_part("Hull", (0, 0, 0), (0.30, 1.0, 0.20), ship_mat)
ship_part("Nose", (0, 0.82, 0), (0.18, 0.32, 0.12), ship_mat)
ship_part("FinL", (-0.34, -0.15, 0), (0.34, 0.22, 0.045), ship_mat, (0, 0, 0.22))
ship_part("FinR", (0.34, -0.15, 0), (0.34, 0.22, 0.045), ship_mat, (0, 0, -0.22))
ship_part("Engine", (0, -0.93, 0), (0.12, 0.12, 0.12), eng_mat)
ship_part("TopEdge", (0, 0.05, 0.105), (0.045, 0.82, 0.012), edge_mat)

# short restrained engine trail
bpy.ops.mesh.primitive_cone_add(vertices=16, radius1=0.10, radius2=0.02, depth=1.5,
                                location=(0, -1.75, 0))
trail = bpy.context.active_object
trail.name = "EngineTrail"
trail.rotation_euler = (-1.5708, 0, 0)
trail_mat = bpy.data.materials.new("TrailBlue")
trail_mat.use_nodes = True
tb = trail_mat.node_tree.nodes.get("Principled BSDF")
tb.inputs["Base Color"].default_value = (0.02, 0.08, 0.16, 1)
tb.inputs["Emission Color"].default_value = (0.08, 0.42, 0.9, 1)
tb.inputs["Emission Strength"].default_value = 10.0
trail.data.materials.append(trail_mat)
trail.parent = ship_root

engine_light = bpy.data.lights.new("EngineLight", "POINT")
engine_light.color = (0.12, 0.5, 1.0)
engine_light.energy = 130
engine_light.shadow_soft_size = 0.8
engine_obj = bpy.data.objects.new("EngineLight", engine_light)
link(engine_obj)
engine_obj.parent = ship_root
engine_obj.location = (0, -1.05, 0)

ship_rim = bpy.data.lights.new("ShipRim", "POINT")
ship_rim.color = (0.72, 0.86, 1.0)
ship_rim.energy = 120
ship_rim.shadow_soft_size = 1.0
ship_rim_obj = bpy.data.objects.new("ShipRim", ship_rim)
link(ship_rim_obj)
ship_rim_obj.parent = ship_root
ship_rim_obj.location = (0, 0.5, 1.5)

# key sun from upper-left, slightly in front of the field
sun_data = bpy.data.lights.new("KeySun", "SUN")
sun_data.energy = 4.2
sun_data.angle = 0.03
sun_data.color = (0.82, 0.90, 1.0)
sun = bpy.data.objects.new("KeySun", sun_data)
link(sun)
sun.location = (-45, 30, 48)
sun_target = bpy.data.objects.new("SunTarget", None)
link(sun_target)
sun_target.location = (0, 25, 0)
sun_con = sun.constraints.new("TRACK_TO")
sun_con.target = sun_target
sun_con.track_axis = "TRACK_NEGATIVE_Z"
sun_con.up_axis = "UP_Y"

fill_data = bpy.data.lights.new("BlueFill", "AREA")
fill_data.energy = 140
fill_data.shape = "DISK"
fill_data.size = 28
fill_data.color = (0.22, 0.36, 0.58)
fill = bpy.data.objects.new("BlueFill", fill_data)
link(fill)
fill.location = (25, -12, 18)
fill.rotation_euler = (1.1, 0.0, 2.2)

rim_data = bpy.data.lights.new("BlueRim", "AREA")
rim_data.energy = 180
rim_data.shape = "DISK"
rim_data.size = 22
rim_data.color = (0.45, 0.62, 0.92)
rim = bpy.data.objects.new("BlueRim", rim_data)
link(rim)
rim.location = (38, 22, 26)
rim_target = bpy.data.objects.new("RimTarget", None)
link(rim_target)
rim_target.location = (0, 22, 2)
rim_con = rim.constraints.new("TRACK_TO")
rim_con.target = rim_target
rim_con.track_axis = "TRACK_NEGATIVE_Z"
rim_con.up_axis = "UP_Y"

left_data = bpy.data.lights.new("LeftRim", "AREA")
left_data.energy = 120
left_data.shape = "DISK"
left_data.size = 20
left_data.color = (0.35, 0.50, 0.80)
left = bpy.data.objects.new("LeftRim", left_data)
link(left)
left.location = (-30, -8, 18)
left_target = bpy.data.objects.new("LeftTarget", None)
link(left_target)
left_target.location = (0, 12, 2)
left_con = left.constraints.new("TRACK_TO")
left_con.target = left_target
left_con.track_axis = "TRACK_NEGATIVE_Z"
left_con.up_axis = "UP_Y"

# camera
target = bpy.data.objects.new("CameraTarget", None)
link(target)
target.location = (0, 42.0, 2.2)
bpy.ops.object.camera_add(location=(0, -22.0, 6.5))
cam = bpy.context.active_object
cam.name = "MainCamera"
cam.data.lens = 26
cam.data.sensor_width = 36
cam.data.dof.use_dof = True
cam.data.dof.focus_object = ship_root
cam.data.dof.aperture_fstop = 8.0
con = cam.constraints.new("TRACK_TO")
con.target = target
con.track_axis = "TRACK_NEGATIVE_Z"
con.up_axis = "UP_Y"
scene.camera = cam

# gentle forward camera move + ship drift for the full video
cam.location = (0, -22.0, 6.5)
cam.keyframe_insert("location", frame=1)
cam.location = (0, -16.0, 7.2)
cam.keyframe_insert("location", frame=150)
ship_root.location = (-1.8, 18.0, 3.0)
ship_root.keyframe_insert("location", frame=1)
ship_root.location = (-1.8, 23.0, 3.1)
ship_root.keyframe_insert("location", frame=150)

scene.frame_set(1)
bpy.ops.wm.save_as_mainfile(filepath=OUT)
print("@@JSON@@" + json.dumps({"ok": True, "blend": OUT, "objects": len(COL.objects)}))
