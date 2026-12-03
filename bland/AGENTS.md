# Blender 视频工作台集成

## 环境
- Blender 5.3：D:\SteamLibrary\steamapps\common\Blender\blender.exe（已设 BLENDER_EXE）
- 项目根：D:\dma\ai学习\bland
- 技能：28 个 blender-* 技能，位于 ~/.codex/skills 与 ~/.agents/skills

## 建模 / 材质 / 绑定 / 动画
- 任何 Blender 任务先读 blender-core，再按其路由调用对应技能
  （blender-hardsurface-modeling、blender-pbr-materials、blender-animation 等）
- Blender GUI 开着时优先用 MCP blender 工具（execute_blender_code、视口截图回传）；
  MCP 不可用或报连接错误时，自动退回无头模式
- 无头执行技能脚本：
  python vendor/blender-skills/skills/blender-core/scripts/run_in_blender.py <script.py>
- 几何/资产完成后必须过 blender-asset-qa（数值检查 + 截图视觉检查）
- 遵循 Blender 5.x API：Action 用 slotted/channelbag 结构；EEVEE 金属材质需开光追

## 渲染（统一入口，禁止绕过）
- 所有渲染一律通过：python tools/render_blend.py --blend <file.blend> --out <path> [参数]
- 静帧：--out 指向文件；动画：--out 指向目录，帧命名 frame_%04d.png
- 引擎选择：cycles（金属/产品/最终镜头默认）、eevee（快速预览）、workbench（白模/线框）
- 最终动画序列必须 --step 1（保证帧号连续，供 ffmpeg 合成）
- 读取工具 stdout 的一行 JSON；ok=false 时按 error / stderr_tail 修复脚本后重试，不得修改工具本身

## 交付约定
- 工程文件放 assets/，渲染产物放 output/，可复用脚本放 tools/
- 保存场景用相对路径：bpy.ops.wm.save_as_mainfile(filepath=..., relative_remap=True)
- 每个任务结束汇报：产物路径清单 + 引擎/设备/采样 + 渲染耗时
