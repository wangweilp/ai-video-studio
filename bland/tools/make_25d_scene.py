#!/usr/bin/env python3
"""用一张参考图搭建 2.5D 相机运动场景（方案 C 专用）。

用法：
  blender -b -P tools/make_25d_scene.py -- \
      --image 首帧.png --out assets/_hybrid/S01.blend \
      --frames 180 --fps 30 --res 1920x1080 --move push_in \
      [--depth 深度.png]

说明：
- 参考图贴在一个正对相机的平面上，Emission 材质保持原图颜色。
- 传入深度图时，平面会细分并按深度做位移；横向移动相机可产生视差。
- 只生成新的 .blend，不会改动 assets 里已有的场景。
"""

import argparse
import json
import os
import sys

import bpy


def _parse_args():
    argv = sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else []
    parser = argparse.ArgumentParser()
    parser.add_argument("--image", required=True)
    parser.add_argument("--out", required=True)
    parser.add_argument("--depth", default="")
    parser.add_argument("--frames", type=int, default=180)
    parser.add_argument("--fps", type=int, default=30)
    parser.add_argument("--res", default="1920x1080")
    parser.add_argument("--move", default="push_in",
                        choices=["push_in", "pull_out", "pan_left", "pan_right", "pan_up", "pan_down"])
    parser.add_argument("--progress-json", action="store_true")
    parser.add_argument("--pack-resources", action="store_true")
    return parser.parse_args(argv)


def _res_pair(value):
    try:
        w, h = str(value).lower().split("x")
        return int(w), int(h)
    except Exception:
        return 1920, 1080


def _report(record):
    print("@@JSON@@" + json.dumps(record, ensure_ascii=True), flush=True)


def main():
    args = _parse_args()
    bpy.ops.wm.read_factory_settings(use_empty=True)
    scene = bpy.context.scene

    rw, rh = _res_pair(args.res)
    frame_aspect = rw / max(1, rh)

    image = bpy.data.images.load(args.image, check_existing=False)
    image.colorspace_settings.name = "sRGB"
    iw, ih = image.size
    if args.progress_json:
        _report({"event": "reference_loaded", "width": iw, "height": ih})
    img_aspect = (iw / ih) if ih else frame_aspect

    frame_h = 10.0
    frame_w = frame_h * frame_aspect
    if img_aspect >= frame_aspect:
        plane_w = frame_h * img_aspect
        plane_h = frame_h
    else:
        plane_w = frame_w
        plane_h = frame_w / max(0.01, img_aspect)

    pan_mode = args.move in ("pan_left", "pan_right", "pan_up", "pan_down")
    if pan_mode:
        plane_w *= 1.12
        plane_h *= 1.12

    subdiv_x = 200 if args.depth else 1
    subdiv_y = max(1, int(round(subdiv_x / max(0.1, img_aspect))))
    bpy.ops.mesh.primitive_grid_add(
        x_subdivisions=subdiv_x, y_subdivisions=subdiv_y,
        size=1.0, location=(0.0, 0.0, 0.0),
    )
    plane = bpy.context.active_object
    plane.name = "ReferencePlane"
    plane.dimensions = (plane_w, plane_h, 1.0)
    bpy.ops.object.transform_apply(location=False, rotation=False, scale=True)
    try:
        bpy.ops.object.shade_smooth()
    except Exception:
        pass

    material = bpy.data.materials.new("ReferenceImage")
    material.use_nodes = True
    nt = material.node_tree
    nt.nodes.clear()
    tex = nt.nodes.new("ShaderNodeTexImage")
    tex.image = image
    emission = nt.nodes.new("ShaderNodeEmission")
    emission.inputs["Strength"].default_value = 1.0
    output = nt.nodes.new("ShaderNodeOutputMaterial")
    nt.links.new(tex.outputs["Color"], emission.inputs["Color"])
    nt.links.new(emission.outputs["Emission"], output.inputs["Surface"])
    plane.data.materials.append(material)

    depth_used = False
    if args.depth and os.path.isfile(args.depth):
        depth = bpy.data.images.load(args.depth, check_existing=False)
        depth.colorspace_settings.name = "Non-Color"
        depth_tex = bpy.data.textures.new("ReferenceDepth", type="IMAGE")
        depth_tex.image = depth
        depth_tex.extension = "EXTEND"
        displace = plane.modifiers.new("DepthDisplace", "DISPLACE")
        displace.texture = depth_tex
        displace.texture_coords = "UV"
        displace.direction = "Z"
        displace.mid_level = 0.0
        displace.strength = plane_h * 0.045
        depth_used = True

    if args.progress_json:
        _report({"event": "surface_built", "depth": depth_used})

    cam_data = bpy.data.cameras.new("Camera25D")
    cam_data.type = "ORTHO"
    cam_data.ortho_scale = frame_w
    cam = bpy.data.objects.new("Camera25D", cam_data)
    scene.collection.objects.link(cam)
    cam.location = (0.0, 0.0, 30.0)
    cam.rotation_euler = (0.0, 0.0, 0.0)
    scene.camera = cam

    world = bpy.data.worlds.new("BlackWorld")
    scene.world = world
    world.use_nodes = True
    bg = world.node_tree.nodes.get("Background")
    if bg:
        bg.inputs[0].default_value = (0.0, 0.0, 0.0, 1.0)
        bg.inputs[1].default_value = 0.0

    try:
        scene.render.engine = "BLENDER_EEVEE_NEXT"
    except Exception:
        scene.render.engine = "BLENDER_EEVEE"
    scene.render.resolution_x = rw
    scene.render.resolution_y = rh
    scene.render.resolution_percentage = 100
    scene.render.fps = max(1, int(args.fps))
    scene.render.image_settings.file_format = "PNG"
    scene.render.film_transparent = False
    scene.frame_start = 1
    scene.frame_end = max(2, int(args.frames))
    try:
        scene.eevee.taa_render_samples = 32
        scene.eevee.use_raytracing = False
    except Exception:
        pass
    try:
        scene.view_settings.view_transform = "Standard"
        scene.view_settings.look = "None"
        scene.view_settings.exposure = 0.0
        scene.view_settings.gamma = 1.0
    except Exception:
        pass

    start_scale = frame_w
    end_scale = frame_w
    start_loc = [0.0, 0.0, 30.0]
    end_loc = [0.0, 0.0, 30.0]
    if args.move == "push_in":
        end_scale = frame_w * 0.90
    elif args.move == "pull_out":
        start_scale = frame_w * 0.90
    elif args.move == "pan_left":
        start_scale = end_scale = frame_w * 1.06
        start_loc[0] = frame_w * 0.03
        end_loc[0] = -frame_w * 0.03
    elif args.move == "pan_right":
        start_scale = end_scale = frame_w * 1.06
        start_loc[0] = -frame_w * 0.03
        end_loc[0] = frame_w * 0.03
    elif args.move == "pan_up":
        start_scale = end_scale = frame_w * 1.06
        start_loc[1] = -frame_h * 0.03
        end_loc[1] = frame_h * 0.03
    elif args.move == "pan_down":
        start_scale = end_scale = frame_w * 1.06
        start_loc[1] = frame_h * 0.03
        end_loc[1] = -frame_h * 0.03

    try:
        bpy.context.preferences.edit.keyframe_new_interpolation_type = "LINEAR"
    except Exception:
        pass

    last = max(2, int(args.frames))
    cam.location = tuple(start_loc)
    cam_data.ortho_scale = start_scale
    cam.keyframe_insert("location", frame=1)
    cam_data.keyframe_insert("ortho_scale", frame=1)
    cam.location = tuple(end_loc)
    cam_data.ortho_scale = end_scale
    cam.keyframe_insert("location", frame=last)
    cam_data.keyframe_insert("ortho_scale", frame=last)

    scene.frame_set(1)
    out = os.path.abspath(args.out)
    os.makedirs(os.path.dirname(out), exist_ok=True)
    if args.pack_resources:
        image.pack()
        if depth_used:
            depth.pack()
    if "FINISHED" not in bpy.ops.wm.save_as_mainfile(filepath=out):
        raise RuntimeError("Blender did not save the generated scene")
    _report({
        "ok": True,
        "blend": out,
        "image": os.path.abspath(args.image),
        "image_size": [iw, ih],
        "move": args.move,
        "frames": last,
        "fps": int(args.fps),
        "res": [rw, rh],
        "depth": depth_used,
    })


if __name__ == "__main__":
    main()
