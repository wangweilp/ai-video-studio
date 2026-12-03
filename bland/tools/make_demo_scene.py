import json
import os
import bpy

bpy.ops.wm.read_factory_settings(use_empty=True)
scene = bpy.context.scene

bpy.ops.mesh.primitive_plane_add(size=20, location=(0, 0, 0))
plane = bpy.context.active_object
mat = bpy.data.materials.new("Ground")
mat.use_nodes = True
bsdf = mat.node_tree.nodes["Principled BSDF"]
bsdf.inputs["Base Color"].default_value = (0.55, 0.57, 0.62, 1)
bsdf.inputs["Roughness"].default_value = 0.35
plane.data.materials.append(mat)

bpy.ops.mesh.primitive_uv_sphere_add(radius=1.2, segments=64, ring_count=32, location=(0, 0, 1.3))
sphere = bpy.context.active_object
bpy.ops.object.shade_smooth()
mat2 = bpy.data.materials.new("Copper")
mat2.use_nodes = True
b = mat2.node_tree.nodes["Principled BSDF"]
b.inputs["Base Color"].default_value = (0.95, 0.55, 0.2, 1)
b.inputs["Metallic"].default_value = 1.0
b.inputs["Roughness"].default_value = 0.15
sphere.data.materials.append(mat2)

bpy.ops.object.light_add(type='AREA', location=(4, -4, 6))
key = bpy.context.active_object
key.data.energy = 900
key.data.size = 4
key.rotation_euler = (0.7, 0, 0.785)

bpy.ops.object.light_add(type='SUN', location=(-6, -2, 8))
sun = bpy.context.active_object
sun.data.energy = 2.0
sun.rotation_euler = (0.6, 0.2, 0.4)

bpy.ops.object.empty_add(location=(0, 0, 0))
rig = bpy.context.active_object
rig.name = "CameraOrbit"

bpy.ops.object.camera_add(location=(5.6, -5.6, 3.6))
cam = bpy.context.active_object
cam.rotation_euler = (1.14, 0, 0.785)
cam.parent = rig
scene.camera = cam

rig.rotation_euler = (0, 0, 0)
bpy.context.preferences.edit.keyframe_new_interpolation_type = 'LINEAR'
rig.keyframe_insert("rotation_euler", frame=1)
rig.rotation_euler = (0, 0, 6.28318)
rig.keyframe_insert("rotation_euler", frame=48)

scene.frame_start = 1
scene.frame_end = 48

world = bpy.data.worlds.new("World")
scene.world = world
world.use_nodes = True
world.node_tree.nodes["Background"].inputs[0].default_value = (0.04, 0.05, 0.08, 1)
world.node_tree.nodes["Background"].inputs[1].default_value = 1.0

out = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "assets", "demo_scene.blend")
os.makedirs(os.path.dirname(out), exist_ok=True)
bpy.ops.wm.save_as_mainfile(filepath=out)
print("@@JSON@@" + json.dumps({"ok": True, "blend": out}))
