import type { Provider } from "./types";

export const FALLBACK_PROVIDERS: Provider[] = [
  { id: "hybrid_c", name: "方案 C · 混合（H3 + Blender 2.5D）", cost_label: "¥0", available: true },
  { id: "comfyui_local", name: "ComfyUI 本地（MiniMax H3）", cost_label: "¥0", available: true },
  { id: "minimax_local", name: "MiniMax H3 本地", cost_label: "¥0", available: false },
  { id: "blender", name: "Blender 5.3 渲染", cost_label: "¥0", available: true },
  { id: "still_motion", name: "静帧动效（ffmpeg）", cost_label: "¥0", available: true },
  { id: "seedance", name: "Seedance 2.5 云端", cost_label: "¥1.5/秒", available: true },
];

