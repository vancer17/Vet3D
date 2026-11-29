# 文件信息：Blender 本地机械检查脚本。
# 用途：创建简单几何、以 CPU 渲染，并在独立进程重开工程和图片。
# 边界：仅证明所测文件与 Blender 基础链路，不证明动物质量、Agent 能力或隔离。
"""由 Blender 显式执行的本地创建与回读检查。"""

from __future__ import annotations

import argparse
import json
import math
from pathlib import Path
import platform
import sys

import bpy
from mathutils import Vector


IMAGE_SIZE = 96


def _material(name: str, color: tuple[float, float, float, float]) -> bpy.types.Material:
    """创建检查场景使用的节点材质。

    :param name: 材质名称，供工程回读核对。
    :param color: 线性 RGBA 基色。
    :return: 具有 Principled 着色节点的材质。
    :raises RuntimeError: Blender 未创建预期的节点树或着色节点。
    """
    material = bpy.data.materials.new(name)
    material.use_nodes = True
    if material.node_tree is None:
        raise RuntimeError("检查材质缺少节点树")
    shader = material.node_tree.nodes.get("Principled BSDF")
    if shader is None:
        raise RuntimeError("检查材质缺少 Principled BSDF 节点")
    shader.inputs["Base Color"].default_value = color
    shader.inputs["Roughness"].default_value = 0.55
    return material


def create_probe(output_dir: Path) -> None:
    """创建非动物场景并写出 CPU 渲染图和 Blender 工程。

    :param output_dir: 本次检查的独立输出目录。
    :raises FileExistsError: 目录内已存在本脚本的目标文件。
    :raises RuntimeError: Blender 未生成活动对象或输出文件。
    """
    output_dir.mkdir(parents=True, exist_ok=True)
    for name in ("probe.blend", "probe.png", "probe.json"):
        if (output_dir / name).exists():
            raise FileExistsError(f"检查输出已存在：{name}")
    bpy.ops.wm.read_factory_settings(use_empty=True)
    scene = bpy.context.scene
    scene.render.engine = "CYCLES"
    scene.cycles.device = "CPU"
    scene.cycles.samples = 8
    scene.cycles.use_denoising = False
    scene.render.threads_mode = "FIXED"
    scene.render.threads = 2
    scene.render.resolution_x = IMAGE_SIZE
    scene.render.resolution_y = IMAGE_SIZE
    scene.render.resolution_percentage = 100
    scene.render.image_settings.file_format = "PNG"
    scene.render.image_settings.color_mode = "RGBA"
    scene.render.image_settings.color_depth = "8"
    scene.render.filepath = str(output_dir / "probe.png")

    bpy.ops.mesh.primitive_cube_add(size=1.5, location=(0.0, 0.0, 0.75))
    cube = bpy.context.active_object
    if cube is None:
        raise RuntimeError("未创建检查方块")
    cube.name = "ProbeCube"
    cube.data.materials.append(_material("ProbeOrange", (0.8, 0.16, 0.03, 1.0)))
    bpy.ops.mesh.primitive_plane_add(size=200.0)
    floor = bpy.context.active_object
    if floor is None:
        raise RuntimeError("未创建检查平面")
    floor.name = "ProbeFloor"
    floor.data.materials.append(_material("ProbeGray", (0.12, 0.15, 0.18, 1.0)))

    camera_data = bpy.data.cameras.new("ProbeCamera")
    camera = bpy.data.objects.new("ProbeCamera", camera_data)
    scene.collection.objects.link(camera)
    camera.location = (4.0, -6.0, 4.0)
    camera.rotation_euler = (Vector((0.0, 0.0, 0.6)) - camera.location).to_track_quat("-Z", "Y").to_euler()
    scene.camera = camera
    light_data = bpy.data.lights.new("ProbeLight", type="AREA")
    light_data.energy = 800.0
    light_data.size = 5.0
    light = bpy.data.objects.new("ProbeLight", light_data)
    scene.collection.objects.link(light)
    light.location = (2.0, -3.0, 5.0)
    light.rotation_euler = (Vector((0.0, 0.0, 0.5)) - light.location).to_track_quat("-Z", "Y").to_euler()
    scene.world = bpy.data.worlds.new("ProbeWorld")
    scene.world.color = (0.15, 0.15, 0.15)
    bpy.ops.render.render(write_still=True)
    bpy.ops.wm.save_as_mainfile(filepath=str(output_dir / "probe.blend"))
    for name in ("probe.blend", "probe.png"):
        if not (output_dir / name).is_file() or (output_dir / name).stat().st_size == 0:
            raise RuntimeError(f"检查输出缺失或为空：{name}")


def reopen_probe(output_dir: Path) -> None:
    """重开实际工程和 PNG，验证基础数据后写出小型证据文件。

    :param output_dir: 前一次 create 调用生成文件的目录。
    :raises FileNotFoundError: 工程或图片不存在。
    :raises FileExistsError: 证据文件已存在，避免覆盖前次检查。
    :raises RuntimeError: 回读的场景或图片不满足机械检查条件。
    """
    blend_path = output_dir / "probe.blend"
    image_path = output_dir / "probe.png"
    evidence_path = output_dir / "probe.json"
    for path in (blend_path, image_path):
        if not path.is_file():
            raise FileNotFoundError(path)
    if evidence_path.exists():
        raise FileExistsError(evidence_path)
    bpy.ops.wm.open_mainfile(filepath=str(blend_path), load_ui=False, use_scripts=False)
    scene = bpy.context.scene
    cube = scene.objects.get("ProbeCube")
    if cube is None or cube.type != "MESH" or len(cube.data.polygons) != 6:
        raise RuntimeError("回读工程缺少完整检查方块")
    if scene.camera is None or scene.camera.name != "ProbeCamera" or scene.camera.type != "CAMERA":
        raise RuntimeError("回读工程缺少检查相机")
    if not cube.data.materials or cube.data.materials[0] is None:
        raise RuntimeError("回读工程缺少检查材质")
    material = cube.data.materials[0]
    if material.name != "ProbeOrange" or material.node_tree is None:
        raise RuntimeError("回读材质名称或节点树不匹配")
    if material.node_tree.nodes.get("Principled BSDF") is None:
        raise RuntimeError("回读材质缺少着色节点")
    if scene.render.engine != "CYCLES" or scene.cycles.device != "CPU":
        raise RuntimeError("回读工程不是预期的 CPU 渲染配置")
    if (scene.render.resolution_x, scene.render.resolution_y, scene.render.resolution_percentage) != (IMAGE_SIZE, IMAGE_SIZE, 100):
        raise RuntimeError("回读工程的渲染尺寸不匹配")

    image = bpy.data.images.load(str(image_path), check_existing=False)
    try:
        width, height = image.size
        pixels = list(image.pixels[:])
        if (width, height) != (IMAGE_SIZE, IMAGE_SIZE) or len(pixels) != width * height * 4:
            raise RuntimeError("PNG 的实际尺寸或像素数不匹配")
        if not all(math.isfinite(value) and 0.0 <= value <= 1.0 for value in pixels):
            raise RuntimeError("PNG 包含无效像素")
        colors = [value for index, value in enumerate(pixels) if index % 4 != 3]
        minimum, maximum = min(colors), max(colors)
        if maximum - minimum <= 0.01:
            raise RuntimeError("PNG 未呈现可区分的渲染内容")
    finally:
        bpy.data.images.remove(image)

    evidence: dict[str, object] = {
        "scope": "Blender 本地机械检查，不代表动物质量、Agent 能力或隔离验收",
        "blender_version": bpy.app.version_string,
        "python_version": platform.python_version(),
        "render_engine": scene.render.engine,
        "render_device": scene.cycles.device,
        "image_size": [width, height],
        "pixel_min": minimum,
        "pixel_max": maximum,
        "checks": {"scene_reopened": True, "mesh": True, "camera": True, "material": True, "png_decoded": True, "pixels_valid": True},
    }
    with evidence_path.open("x", encoding="utf-8", newline="\n") as stream:
        json.dump(evidence, stream, ensure_ascii=False, indent=2, allow_nan=False)
        stream.write("\n")


def main() -> None:
    """解析 Blender 分隔符后的参数并执行选定的机械检查。

    :raises ValueError: 命令未提供 Blender 参数分隔符。
    """
    parser = argparse.ArgumentParser(description="创建或重开 Blender 本地机械检查产物。")
    parser.add_argument("output_dir", type=Path)
    parser.add_argument("action", choices=("create", "reopen"))
    args = parser.parse_args(sys.argv[sys.argv.index("--") + 1:])
    output_dir = args.output_dir.resolve()
    if args.action == "create":
        create_probe(output_dir)
    else:
        reopen_probe(output_dir)


if __name__ == "__main__":
    main()
