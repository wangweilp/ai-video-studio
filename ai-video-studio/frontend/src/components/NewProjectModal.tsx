import { useState } from "react";
import { api } from "../api";
import type { BudgetMode, Provider } from "../types";

interface Props {
  providers: Provider[];
  onClose: () => void;
  onSettings: () => void;
  onCreated: (project: { id: string; title: string }) => void;
  onToast: (message: string) => void;
}

export default function NewProjectModal({ providers, onClose, onSettings, onCreated, onToast }: Props) {
  const [title, setTitle] = useState("");
  const [idea, setIdea] = useState("");
  const [duration, setDuration] = useState(30);
  const [aspect, setAspect] = useState("16:9");
  const [budgetMode, setBudgetMode] = useState<Exclude<BudgetMode, "legacy_unlimited"> | "">("");
  const [budget, setBudget] = useState(50);
  const [style, setStyle] = useState("");
  const [director, setDirector] = useState("auto");
  const [videoProvider, setVideoProvider] = useState("");
  const [fps, setFps] = useState<number | "">("");
  const [fit, setFit] = useState("pad");
  const [language, setLanguage] = useState("zh");
  const selectedProvider = providers.find((provider) => provider.id === videoProvider);
  const [busy, setBusy] = useState(false);

  async function submit(event: React.FormEvent) {
    event.preventDefault();
    if (!title.trim()) {
      onToast("片名不能为空");
      return;
    }
    const meta = providers.find((item) => item.id === videoProvider);
    if (meta && meta.available === false) {
      const ok = window.confirm(`${meta.name} 当前不可用：${meta.status_message || ""}\n仍然创建吗？`);
      if (!ok) return;
    }
    setBusy(true);
    try {
      const data = await api<{ project: { id: string; title: string } }>("/api/projects", {
        method: "POST",
        body: JSON.stringify({
          title: title.trim(),
          idea,
          duration,
          aspect,
          budget: budgetMode === "limited" ? budget : 0,
          budget_mode: budgetMode,
          style,
          director_provider: director,
          video_provider: videoProvider || null,
          fps: fps || undefined, fit, language,
        }),
      });
      onCreated(data.project);
    } catch (error) {
      onToast((error as Error).message);
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="modal" onClick={onClose}>
      <div className="modal-card" onClick={(event) => event.stopPropagation()}>
        <div className="panel-head">
          <h3>新建项目</h3>
          <button className="icon-btn" type="button" onClick={onClose} aria-label="关闭">
            ×
          </button>
        </div>
        <form onSubmit={submit}>
          <label className="field-label" htmlFor="new-project-title">片名</label>
          <input id="new-project-title" value={title} onChange={(event) => setTitle(event.target.value)} placeholder="例如：深空远望" />

          <label className="field-label" htmlFor="new-project-idea">最初的想法</label>
          <textarea
            id="new-project-idea"
            rows={3}
            value={idea}
            onChange={(event) => setIdea(event.target.value)}
            placeholder="一句话，或者一段初步剧情。"
          />

          <div className="form-row">
            <div>
              <label className="field-label">片长（秒）</label>
              <input type="number" min={3} value={duration} onChange={(event) => setDuration(Number(event.target.value))} />
            </div>
            <div>
              <label className="field-label">画幅</label>
              <select value={aspect} onChange={(event) => setAspect(event.target.value)}>
                <option>16:9</option>
                <option>9:16</option>
                <option>1:1</option>
                <option>4:3</option>
                <option>3:4</option>
                <option>21:9</option>
              </select>
            </div>
            <label>视频预算方式
              <select required value={budgetMode} onChange={(e) => setBudgetMode(e.target.value as typeof budgetMode)}>
                <option value="">选择预算方式</option><option value="free_only">仅免费模型</option>
                <option value="limited">指定预算</option><option value="unlimited">不设上限</option>
              </select>
            </label>
            {budgetMode === "limited" && <label>预算金额（元）
              <input type="number" min={0.01} step={0.01} required value={budget} onChange={(e) => setBudget(Number(e.target.value))} />
            </label>}
          </div>

          <div className="form-row">
            <label>帧率<input type="number" min={1} max={120} placeholder="项目默认" value={fps} onChange={(e) => setFps(e.target.value ? Number(e.target.value) : "")} /></label>
            <label>裁切方式<select value={fit} onChange={(e) => setFit(e.target.value)}><option value="pad">保留画面，加黑边</option><option value="crop">铺满画面，裁切</option></select></label>
            <label>口播语言<select value={language} onChange={(e) => setLanguage(e.target.value)}><option value="zh">中文</option><option value="en">英语</option><option value="ja">日语</option><option value="auto">自动识别</option></select></label>
          </div>

          <label className="field-label">画风偏好（可选）</label>
          <input value={style} onChange={(event) => setStyle(event.target.value)} placeholder="例如：低饱和写实科幻" />

          <label className="field-label">导演通道</label>
          <select value={director} onChange={(event) => setDirector(event.target.value)}>
            <option value="auto">自动（Claude 优先，GPT-6 备用）</option>
            <option value="claude">Claude Code</option>
            <option value="kedaya">GPT-6 备用</option>
          </select>

          <label className="field-label" htmlFor="new-project-provider">视频模型</label>
          <select id="new-project-provider" value={videoProvider} onChange={(event) => setVideoProvider(event.target.value)}>
            <option value="">稍后选择模型</option>
            {providers.map((provider) => (
              <option key={provider.id} value={provider.id}>
                {provider.name} · {provider.cost_label || ""}{provider.available === false ? "（未连接）" : ""}
              </option>
            ))}
          </select>

          {selectedProvider && !selectedProvider.available && (
            <div className="callout warn">{selectedProvider.status_message || "模型当前不可用"}
              <button className="btn small" type="button" onClick={onSettings}>去设置</button>
            </div>
          )}

          <div className="modal-actions">
            <button className="btn" type="button" onClick={onClose}>
              取消
            </button>
            <button className="btn primary" type="submit" disabled={busy}>
              {busy ? "创建中…" : "创建项目"}
            </button>
          </div>
        </form>
      </div>
    </div>
  );
}
