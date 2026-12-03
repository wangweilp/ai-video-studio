import { useEffect, useRef, useState, type FormEvent } from "react";
import { api, ApiError, fileUrl } from "../api";
import BillingOrders from "../components/BillingOrders";
import DraftConflict from "../components/DraftConflict";
import { confirmSubmission, conflictFields, draftPatch, editField, fieldValue, rebaseDraft, useDraft,
  type Draft, type FieldValues } from "../drafts";
import JobProgress, { isActiveJob } from "../components/JobProgress";
import { useJobMonitor } from "../jobMonitor";
import { FALLBACK_PROVIDERS } from "../providers";
import { useResource } from "../resource";
import type { Health, Job, ProjectData, ProjectNavigate, SeedanceQuote } from "../types";

type Value = string | number | boolean;
type Field = [key: string, label: string, type?: "number" | "checkbox" | [string, string][]];

interface Secret {
  name: string;
  masked: string;
  source: string;
  set: boolean;
}

interface Settings {
  _rev: number;
  secrets: Secret[];
  [key: string]: unknown;
}


const GROUPS: { name: string; fields: Field[] }[] = [
  { name: "工作台", fields: [
    ["expert_mode", "专家模式", "checkbox"],
    ["tts_provider", "语音引擎", [["sapi", "Windows SAPI（本地）"], ["edge", "edge-tts（在线）"]]],
  ] },
  { name: "MiniMax 本地服务", fields: [["minimax_base_url", "服务地址"], ["minimax_model", "模型名"]] },
  { name: "ComfyUI", fields: [
    ["comfyui_base_url", "服务地址"], ["comfyui_autostart", "自动启动", "checkbox"],
    ["comfyui_home", "安装目录"], ["comfyui_python", "Python 路径"], ["comfyui_models_dir", "模型目录"],
    ["comfyui_width", "宽度", "number"], ["comfyui_height", "高度", "number"], ["comfyui_fps", "输出帧率", "number"],
    ["comfyui_length_step", "帧数步长", "number"], ["comfyui_length_offset", "帧数偏移", "number"],
    ["comfyui_min_length", "最少帧数", "number"], ["comfyui_max_length", "最多帧数", "number"],
    ["comfyui_timeout", "超时（秒）", "number"],
  ] },
  { name: "方案 C · 混合", fields: [
    ["hybrid_route", "镜头路由", [["auto", "自动"], ["h3", "H3"], ["blender25d", "Blender 2.5D"]]],
    ["hybrid_upscale", "提高清晰度", "checkbox"], ["hybrid_use_depth", "使用可用的深度图", "checkbox"],
  ] },
  { name: "Blender", fields: [
    ["blender_exe", "可执行文件"], ["blender_project", "资产根目录"], ["blender_blend", "默认 .blend"],
    ["blender_engine", "渲染引擎", [["cycles", "Cycles"], ["eevee", "EEVEE"], ["workbench", "Workbench"]]],
    ["blender_samples", "采样数", "number"], ["blender_res", "分辨率"], ["blender_fps", "帧率", "number"],
    ["blender_start", "起始帧", "number"], ["blender_frames_dir", "默认帧目录"], ["blender_camera", "默认相机"],
  ] },
];

const PROJECT_FIELDS: Field[] = [
  ["aspect", "画幅", ["16:9", "9:16", "1:1", "4:3", "3:4", "21:9"].map((value) => [value, value])],
  ["fps", "帧率", "number"],
  ["budget_mode", "视频预算方式", [["free_only", "仅免费模型"], ["limited", "指定预算"], ["unlimited", "不设上限"]]],
  ["budget", "视频预算（元）", "number"],
  ["fit", "裁切", [["pad", "保留画面，加黑边"], ["crop", "铺满画面，裁切"]]],
  ["language", "口播转写语言", [["auto", "自动识别"], ["zh", "中文"], ["en", "英语"], ["ja", "日语"]]],
  ["av_policy", "口播比画面长时", [["video", "询问处理方式"], ["extend", "延长最后一镜"], ["truncate", "截断口播"]]],
  ["mix_voice", "口播音量", "number"], ["mix_music", "配乐音量", "number"], ["mix_sfx", "音效音量", "number"],
  ["mix_ducking", "口播时降低配乐", "checkbox"],
];

function FieldInput({ field, value, onChange }: { field: Field; value: unknown; onChange: (value: Value) => void }) {
  const [key, label, type] = field;
  if (type === "checkbox") return <label className="settings-check">
    <input type="checkbox" name={key} checked={value === true} onChange={(event) => onChange(event.target.checked)} /> {label}
  </label>;
  if (Array.isArray(type)) return <label>{label}
    <select name={key} value={String(value ?? "")} onChange={(event) => onChange(event.target.value)}>
      {value == null && <option value="">按默认值</option>}
      {value != null && !type.some(([entry]) => entry === value) && <option value={String(value)} disabled={value === "legacy_unlimited"}>
        {value === "legacy_unlimited" ? "历史零预算（沿用无上限）" : String(value)}</option>}
      {type.map(([id, name]) => <option key={id} value={id}>{name}</option>)}
    </select>
  </label>;
  const decimal = key.startsWith("mix_") || key === "budget";
  return <label>{label}<input name={key} type={type === "number" ? "number" : "text"}
    step={decimal ? "0.01" : 1} min={key === "budget" ? 0.01 : undefined} required={type === "number" && value != null} placeholder={value == null ? "按默认值" : undefined}
    value={typeof value === "number" || typeof value === "string" ? value : ""}
    onChange={(event) => onChange(type === "number" && event.target.value !== "" ? event.target.valueAsNumber : event.target.value)} /></label>;
}

const LABELS = Object.fromEntries([...PROJECT_FIELDS, ...GROUPS.flatMap((group) => group.fields)]
  .map(([key, label]) => [key, label]));

function fieldSnapshot(data: Record<string, unknown>): FieldValues {
  return Object.fromEntries(Object.entries(data).map(([key, value]) => [key, fieldValue(value)]));
}

function SecretInput({ secret, afterSave, onToast }: {
  secret: Secret; afterSave: () => void; onToast: (message: string) => void;
}) {
  const [value, setValue] = useState("");
  const [busy, setBusy] = useState(false);

  async function save(event: FormEvent) {
    event.preventDefault();
    setBusy(true);
    try {
      const sent = value.trim();
      await api(`/api/secrets/${encodeURIComponent(secret.name)}`, {
        method: "PUT", body: JSON.stringify({ value: sent }),
      });
      setValue((current) => current.trim() === sent ? "" : current);
      afterSave();
      onToast("凭据已保存");
    } catch (error) {
      onToast((error as Error).message);
    } finally {
      setBusy(false);
    }
  }

  return <form className="secret-row" onSubmit={save}>
    <label><strong>{secret.name}</strong><span className="hint">{secret.masked || "未配置"} · {secret.source || "无"}</span>
      <input aria-label={`新 ${secret.name}`} type="password" autoComplete="new-password" placeholder="输入新密钥"
        value={value} onChange={(event) => setValue(event.target.value)} />
    </label>
    <button className="btn small" type="submit" disabled={!value.trim() || busy}>更新密钥</button>
  </form>;
}

interface TestResponse {
  status?: { available?: boolean; reachable?: boolean; message?: string };
  claude?: { available?: boolean; message?: string };
  result?: { ok?: boolean; error?: string };
  mcp?: { reachable?: boolean; message?: string };
}

export default function SettingsPage({ projectId, data, health, refreshKey, onRefresh, onToast, onNavigate, focusSection }: {
  projectId: string;
  data?: ProjectData;
  health: Health | null;
  refreshKey: number;
  onRefresh: () => void;
  onToast: (message: string) => void;
  onNavigate: ProjectNavigate;
  focusSection?: string;
}) {
  const [reload, setReload] = useState(0);
  const [saved, setSaved] = useState<Settings>();
  const { value, error } = useResource<Settings>("/api/settings", `${refreshKey}:${reload}`);
  const settings = saved && (!value || saved._rev > value._rev) ? saved : value;
  const { draft, update: updateDraft } = useDraft("settings");
  const { draft: projectDraft, update: updateProjectDraft } = useDraft(`project:${projectId}`);
  const submitting = useRef<Draft>(null);
  const submittingProject = useRef<Draft>(null);
  const [savedProject, setSavedProject] = useState<ProjectData["project"] & { rev: number }>();
  const [busy, setBusy] = useState("");
  const [seedanceQuote, setSeedanceQuote] = useState<SeedanceQuote>();
  const [acceptSeedanceUnresolved, setAcceptSeedanceUnresolved] = useState(false);
  const { job: seedance, setJob: setSeedance } = useJobMonitor(onToast);
  const providers = health?.video_providers?.length ? health.video_providers : FALLBACK_PROVIDERS;
  const base = `/api/projects/${encodeURIComponent(projectId)}`;
  const project = savedProject && savedProject.rev > (data?.rev || 0) ? savedProject : data?.project;
  const projectRev = Math.max(savedProject?.rev || 0, data?.rev || 0);
  const settingsValues = fieldSnapshot(settings || {});
  const projectValues = project ? fieldSnapshot({
    ...project, budget_mode: project.budget_mode || data?.billing?.mode,
    mix_voice: project.mix?.voice, mix_music: project.mix?.music,
    mix_sfx: project.mix?.sfx, mix_ducking: project.mix?.ducking,
  }) : {};
  const localConflict = settings ? conflictFields(draft, settingsValues) : [];
  const projectConflict = project ? conflictFields(projectDraft, projectValues) : [];
  const localEdits = draftPatch(draft);
  const projectEdits = draftPatch(projectDraft);
  const budgetMode = projectEdits.budget_mode ?? projectValues.budget_mode;
  const testProject = seedance?.project_id || seedanceQuote?.project_id;
  const testUnresolved = seedanceQuote?.unresolved_order_ids || [];
  const testRecovery = seedanceQuote?.recovery_order_ids || [];

  useEffect(() => {
    if (focusSection) document.getElementById(focusSection)?.scrollIntoView({ block: "start" });
  }, [focusSection, projectId]);

  useEffect(() => {
    const timer = window.setInterval(onRefresh, 30000);
    return () => window.clearInterval(timer);
  }, [onRefresh]);

  function requestRefresh() {
    setReload((value) => value + 1);
    onRefresh();
  }

  async function save(event: FormEvent) {
    event.preventDefault();
    if (!draft || !settings || localConflict.length || busy) return;
    const sent = rebaseDraft(draft, settings._rev, settingsValues);
    if (!sent) {
      updateDraft(() => undefined);
      return;
    }
    submitting.current = sent;
    setBusy("save");
    try {
      const result = await api<Settings>("/api/settings", { method: "PATCH",
        body: JSON.stringify({ ...draftPatch(sent), expected_rev: sent.rev }) });
      setSaved(result);
      updateDraft((current) => confirmSubmission(current, sent, result._rev, fieldSnapshot(result)));
      onToast("工作台设置已保存");
    } catch (error) {
      onToast(`保存失败，草稿已保留。 ${(error as Error).message}`);
    } finally {
      submitting.current = null;
      setBusy("");
      requestRefresh();
    }
  }

  async function saveProject(event: FormEvent) {
    event.preventDefault();
    if (!projectDraft || !project || projectConflict.length || busy) return;
    const submittedFields = { ...projectDraft.edits };
    if (budgetMode !== "limited") delete submittedFields.budget;
    const sent = rebaseDraft({ ...projectDraft, edits: submittedFields }, projectRev, projectValues);
    if (!sent) {
      updateProjectDraft((current) => rebaseDraft(current, projectRev, projectValues));
      return;
    }
    const entries = Object.entries(draftPatch(sent));
    const fields = Object.fromEntries(entries.filter(([key]) => !key.startsWith("mix_")));
    const mix = Object.fromEntries(entries.filter(([key]) => key.startsWith("mix_")).map(([key, value]) => [key.slice(4), value]));
    submittingProject.current = sent;
    setBusy("project");
    try {
      const result = await api<{ project: ProjectData["project"] & { rev: number } }>(base, {
        method: "PATCH", body: JSON.stringify({ ...fields, rev: sent.rev, ...(Object.keys(mix).length ? { mix } : {}) }),
      });
      setSavedProject(result.project);
      updateProjectDraft((current) => confirmSubmission(current, sent, result.project.rev));
      onToast("项目设置已保存");
    } catch (error) {
      onToast(`保存失败，草稿已保留。 ${(error as Error).message}`);
    } finally {
      submittingProject.current = null;
      setBusy("");
      onRefresh();
    }
  }

  async function post(path: string, body?: object) {
    setBusy(path);
    try {
      const result = await api<TestResponse>(path, { method: "POST", body: body && JSON.stringify(body) });
      const status = result.status || result.claude || result.mcp;
      const success = result.result?.ok ?? result.status?.available ?? result.status?.reachable ?? result.claude?.available ?? result.mcp?.reachable;
      onToast(status?.message || result.result?.error || (success == null ? "操作完成" : success ? "测试成功" : "测试失败"));
      requestRefresh();
    } catch (error) {
      onToast((error as Error).message);
    } finally {
      setBusy("");
    }
  }

  async function quoteSeedance(confirm: boolean) {
    if (confirm && (!seedanceQuote?.quote_id || !window.confirm("提交 Seedance 测试视频会产生费用。是否继续？"))) return;
    setBusy("seedance");
    try {
      const value = await api<{ quote?: SeedanceQuote; job?: Job }>("/api/test/seedance", {
        method: "POST", body: JSON.stringify({ confirm, duration: 5,
          quote_id: confirm ? seedanceQuote?.quote_id : undefined, accept_unresolved: acceptSeedanceUnresolved }),
      });
      if (value.quote) {
        setSeedanceQuote(value.quote);
        setAcceptSeedanceUnresolved(false);
      }
      if (value.job) {
        setSeedance(value.job);
        setSeedanceQuote(undefined);
        setAcceptSeedanceUnresolved(false);
      }
    } catch (error) {
      const quote = error instanceof ApiError ? error.data?.quote : undefined;
      if (quote && "estimated_cost" in quote) {
        setSeedanceQuote(quote);
        setAcceptSeedanceUnresolved(false);
      }
      onToast((error as Error).message);
    } finally {
      setBusy("");
    }
  }

  async function cleanup() {
    setBusy("cleanup");
    try {
      const result = await api<{ reclaimed_bytes: number }>("/api/cleanup", { method: "POST" });
      const bytes = result.reclaimed_bytes;
      onToast(`清理完成，已释放 ${new Intl.NumberFormat("zh-CN").format(bytes)} 字节`);
      onRefresh();
    } catch (error) {
      onToast((error as Error).message);
    } finally {
      setBusy("");
    }
  }

  return (
    <section>
      <div className="section-head"><h2>设置与状态</h2><div className="row">
        <button className="btn" type="button" onClick={requestRefresh}>重新读取</button>
        <button className="btn" type="button" disabled={!!busy} onClick={() => void cleanup()}>立即清理</button>
      </div></div>
      {error && <p className="callout warn" role="alert">{error}</p>}
      {health?.warnings?.map((message) => <p key={message} className="callout warn">{message}</p>)}
      <div className="health-grid">
        <div className="health-card"><h4>Claude Code</h4><p>{health?.claude?.message || (health?.claude?.available ? "可用" : "待手动检测")}</p>
          <button className="btn small" type="button" disabled={!!busy} onClick={() => void post("/api/health/claude-test")}>测试连接</button></div>
        <div className="health-card"><h4>GPT-6 备用导演</h4><p>{health?.has_chat_key ? health.chat_model || "已配置" : "未配置"}</p></div>
        <div className="health-card"><h4>Codex 出图</h4><p>{health?.codex?.quota_blocked ? health.codex.quota_message || "额度受限" : health?.codex?.exists ? "可用" : "待检测"}</p>
          <button className="btn small" type="button" disabled={!!busy} onClick={() => void post("/api/codex/clear-quota")}>清除额度限制</button></div>
        <div className="health-card"><h4>媒体工具</h4><p>ffmpeg {health?.ffmpeg?.available ? "可用" : "待检测"} · Whisper {health?.whisper?.installed ? "可用" : "待检测"}</p></div>
      </div>

      {data && <div className="panel settings-section" id="project-settings">
        <div className="panel-head"><h3>当前项目 · {data.project.title}</h3>
          <button className="btn small" type="button" onClick={() => onNavigate("shots")}>编辑 Blender 镜头映射</button></div>
        <form onSubmit={saveProject}>
          <div className="settings-fields">{PROJECT_FIELDS.filter(([key]) => key !== "budget" || budgetMode === "limited")
            .map((field) => <FieldInput key={field[0]} field={field}
              value={projectEdits[field[0]] ?? projectValues[field[0]]}
              onChange={(value) => updateProjectDraft((current) =>
                editField(current, projectRev, projectValues, field[0], value, submittingProject.current || undefined))} />)}</div>
          {projectDraft && <p className="hint" role="status">项目设置草稿已保留</p>}
          {projectDraft && !!projectConflict.length && <DraftConflict fields={projectConflict} draft={projectDraft}
            server={projectValues} label={(key) => LABELS[key] || key}
            onUseServer={(key) => updateProjectDraft((current) => editField(current, projectRev, projectValues, key, fieldValue(projectValues[key])))}
            onKeepDraft={() => updateProjectDraft((current) => rebaseDraft(current, projectRev, projectValues))} />}
          <div className="row">
            <button className="btn primary" type="submit" disabled={!projectDraft || !!projectConflict.length || !!busy}>保存项目设置</button>
            {projectDraft && <>
              <button className="btn" type="button" onClick={onRefresh}>刷新服务器版本</button>
              <button className="btn" type="button" disabled={!!busy} onClick={() => {
                if (window.confirm("清空当前项目的设置草稿？")) updateProjectDraft(() => undefined);
              }}>清空项目设置草稿</button>
            </>}
          </div>
        </form>
        <div className="settings-fields project-providers">
          <label>导演通道<select value={data.project.director_provider || "auto"} disabled={!!busy}
            onChange={(e) => void post(`${base}/provider`, { provider: e.target.value })}>
            <option value="auto">自动</option><option value="claude">Claude Code</option><option value="kedaya">GPT-6 备用</option>
          </select></label>
          <label>视频模型<select value={data.project.video_provider || ""} disabled={!!busy}
            onChange={(e) => void post(`${base}/video-provider`, { provider: e.target.value })}>
            <option value="" disabled>稍后选择模型</option>
            {providers.map((provider) => <option key={provider.id} value={provider.id}>
              {provider.name}{provider.available ? "" : "（未连接）"}
            </option>)}
          </select></label>
          <button className="btn" type="button" disabled={!!busy} onClick={() => {
            if (window.confirm("重置当前项目的导演会话？")) void post(`${base}/reset-session`);
          }}>重置导演会话</button>
        </div>
      </div>}

      {!!projectId && data && <BillingOrders projectId={projectId} refreshKey={`${refreshKey}:${data.rev}:${data.last_ids.events}`}
        initial={data.billing} onRefresh={onRefresh} onToast={onToast} />}

      {settings ? <>
        <form onSubmit={save}>
          {GROUPS.map(({ name, fields }) => <div className="panel settings-section" key={name}>
            <div className="panel-head"><h3>{name}</h3></div>
            <div className="settings-fields">{fields.map((field) => <FieldInput key={field[0]} field={field}
              value={localEdits[field[0]] ?? settings[field[0]]}
              onChange={(value) => updateDraft((current) =>
                editField(current, settings._rev, settingsValues, field[0], value, submitting.current || undefined))} />)}</div>
            {name === "MiniMax 本地服务" && <button className="btn small" type="button" disabled={!!busy} onClick={() => void post("/api/minimax/test")}>测试 MiniMax 连接</button>}
            {name === "ComfyUI" && <button className="btn small" type="button" disabled={!!busy} onClick={() => void post("/api/comfyui/test")}>测试 ComfyUI 连接</button>}
            {name === "Blender" && <>
              <p className="hint">视频渲染使用后台模式。每个镜头可在分镜编辑中填写 .blend、相机、起始帧或已渲染帧目录。</p>
              <div className="row">
                <button className="btn small" type="button" disabled={!!busy} onClick={() => {
                  if (window.confirm("启动 Blender 渲染一帧进行检查？")) void post("/api/blender/test");
                }}>测试渲染一帧</button>
                <button className="btn small" type="button" disabled={!!busy} onClick={() => void post("/api/blender/mcp-test")}>检测 MCP</button>
              </div>
            </>}
          </div>)}
          {draft && <p className="hint" role="status">工作台设置草稿已保留</p>}
          {draft && !!localConflict.length && <DraftConflict fields={localConflict} draft={draft} server={settingsValues}
            label={(key) => LABELS[key] || key}
            onUseServer={(key) => updateDraft((current) => editField(current, settings._rev, settingsValues, key, fieldValue(settingsValues[key])))}
            onKeepDraft={() => updateDraft((current) => rebaseDraft(current, settings._rev, settingsValues))} />}
          <div className="row settings-section">
            <button className="btn primary" type="submit" disabled={!draft || !!localConflict.length || !!busy}>保存工作台设置</button>
            {draft && <>
              <button className="btn" type="button" onClick={requestRefresh}>刷新服务器版本</button>
              <button className="btn" type="button" disabled={!!busy} onClick={() => {
                if (window.confirm("清空工作台设置草稿？")) updateDraft(() => undefined);
              }}>清空工作台设置草稿</button>
            </>}
          </div>
        </form>
        <div className="panel settings-section">
          <div className="panel-head"><h3>API Key</h3></div>
          {settings.secrets.map((secret) => <SecretInput key={secret.name} secret={secret} afterSave={requestRefresh} onToast={onToast} />)}
        </div>
      </> : !error && <div className="v2-loading">正在读取设置…</div>}

      <div className="panel settings-section">
        <div className="panel-head"><h3>Seedance 连接测试</h3></div>
        <p className="hint">确认测试会提交一条真实的视频生成任务。</p>
        <div className="row">
          <button className="btn" type="button" disabled={!!busy || isActiveJob(seedance)} onClick={() => void quoteSeedance(false)}>查看报价</button>
          <button className="btn danger" type="button" disabled={!!busy || !seedanceQuote?.quote_id || isActiveJob(seedance) || !!seedanceQuote.over_budget ||
            (testUnresolved.length > 0 && !acceptSeedanceUnresolved) || testRecovery.length > 0}
            onClick={() => void quoteSeedance(true)}>确认付费测试</button>
        </div>
        {seedanceQuote && <p>{seedanceQuote.model} · {seedanceQuote.duration || 5} 秒 · 约 ¥{seedanceQuote.estimated_cost}</p>}
        {!!testUnresolved.length && <label className="callout warn quote-confirm">
          <input type="checkbox" checked={acceptSeedanceUnresolved} onChange={(e) => setAcceptSeedanceUnresolved(e.target.checked)} />
          我已核对待确认订单 {testUnresolved.join("、")}，理解再次提交可能增加费用。
        </label>}
        {!!testRecovery.length && <p className="callout warn">已有可取回结果的测试订单，请在下方恢复原订单。</p>}
        {testProject && testProject !== projectId && <BillingOrders projectId={testProject} title="Seedance 测试订单"
          refreshKey={`${refreshKey}:${seedance?.status || ""}:${seedanceQuote?.quote_id || ""}`}
          onRefresh={requestRefresh} onToast={onToast} />}
        {seedance && <JobProgress job={seedance} onRefresh={requestRefresh} onToast={onToast} />}
        {seedance?.status === "done" && typeof seedance.result === "object" && seedance.result && "path" in seedance.result &&
          typeof seedance.result.path === "string" && seedance.project_id && (
            <a className="btn small" href={fileUrl(seedance.project_id, seedance.result.path)}>查看测试视频</a>
          )}
      </div>
    </section>
  );
}
