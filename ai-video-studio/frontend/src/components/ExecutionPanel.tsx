import { useEffect, useRef, useState, type FormEvent } from "react";
import { api } from "../api";
import { executionMediaUrl, executionQuery, formatElapsed, outputDirectory,
  type ExecutionArtifact, type ExecutionEvent, type ExecutionFilter, type ExecutionTarget } from "../execution";
import { useExecutionTrace } from "../executionSync";
import { useResource } from "../resource";
import type { Job, Stage } from "../types";
import { isActiveJob, jobStatusLabel } from "./JobProgress";

const STEP: Record<string, string> = {
  queued: "进入队列", starting: "开始执行", started: "开始执行", running: "执行中",
  preflight: "连接预检", retry: "失败重试", fallback: "切换备用通道", draft: "公开草稿",
  request: "发送请求", response: "收到响应", validation: "校验输出", validated: "校验通过",
  commit: "正式输出已记录", committed: "正式输出已记录", artifact: "记录产物",
  frame: "实际渲染帧", cancel_requested: "已请求取消", remote_stop: "远端停止结果",
  done: "执行完成", failed: "执行失败", cancelled: "本地任务取消",
  interrupted: "执行中断", resumed: "恢复执行", submitted: "已提交远端",
  tool_started: "工具已启动", tool_result: "工具返回结果", waiting: "等待服务结果", model: "模型信息",
  remote_unknown: "远端停止状态未知", artifact_committed: "正式输出已记录",
  shot_started: "开始生成镜头", review_confirmed: "人工复核已记录",
  visual_submit: "发送视觉复核材料", sample: "实际采样", technical_review: "技术检测",
};

const FIELDS: Record<string, string> = {
  tool: "CLI 工具", version: "工具版本", tool_version: "工具版本", provider: "通道",
  client: "客户端", channel: "通道", upstream: "配置上游", upstream_host: "配置上游主机",
  configured_model: "配置模型", model_source: "模型信息来源", response_model: "响应模型",
  reported_model: "响应模型", returned_model: "响应模型", model: "模型", prompt_hash: "输入提示词哈希", template_hash: "模板哈希",
  revision: "版本", input_version: "输入版本", output_version: "输出版本", artifact_hash: "输出内容哈希",
  artifact_kind: "产物类型", output_path: "产物路径", output_dir: "产物目录", attempt_id: "尝试编号",
  session_id: "外部会话 ID", thread_id: "线程 ID", external_id: "外部会话 ID",
  order_id: "服务订单 ID", remote_id: "远端任务 ID",
  destination: "发送目的地", visual_destination: "视觉复核发送到", endpoint: "服务端点",
  shot_id: "镜头", task_id: "任务对象", stage: "阶段", reason: "说明", status: "状态",
  from_provider: "原通道", to_provider: "备用通道", elapsed_ms: "耗时（毫秒）",
};

const KIND: Record<string, string> = {
  stage: "制作阶段", answer: "回答导演", message: "导演交流", image: "生成图片",
  video: "生成视频", rerun: "重新运行阶段", shot_regenerate: "单镜返工",
  transcribe: "口播转写", voiceover_plan: "按口播生成分镜", tts: "生成口播",
  ace_audio: "生成配乐或音效", ace_models: "下载音频模型", seedance_test: "Seedance 测试",
};

const REMOTE: Record<string, string> = {
  confirmed: "远端已确认停止", stopped: "远端已确认停止", cancelled: "远端已确认停止",
  stop_confirmed: "远端已确认停止", unknown: "远端停止状态未知",
  unconfirmed: "远端停止状态未知", stop_unknown: "远端停止状态未知",
  requested: "已请求远端停止", stop_requested: "已请求远端停止",
};

const CONNECTION = {
  live: "实时更新", reconnecting: "正在重连", connecting: "正在连接", finished: "已载入记录",
};

function displayTime(value?: string | null) {
  if (!value) return "—";
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? "—" : date.toLocaleString("zh-CN", { hour12: false });
}

function displayField(key: string, value: unknown, stages: Stage[]) {
  if (key === "stage") return stages.find((stage) => stage.id === value)?.name || String(value);
  if (key === "status" && typeof value === "string") return jobStatusLabel(value);
  if (key === "model_source" && typeof value === "string") {
    return ({ configured: "配置值，实际未核实", configuration: "配置值，实际未核实", response: "服务响应", reported: "服务响应", unverified: "实际未核实" } as Record<string, string>)[value] || value;
  }
  return typeof value === "string" || typeof value === "number" ? String(value) : "";
}

function Metadata({ values, stages }: { values: Record<string, unknown>; stages: Stage[] }) {
  return <dl className="trace-facts">
    {Object.entries(FIELDS).flatMap(([key, label]) => {
      const value = displayField(key, values[key], stages);
      if (!value) return [];
      return <div key={key}><dt>{label}</dt><dd>{value}</dd></div>;
    })}
  </dl>;
}

function safeArtifact(job: Job, item: ExecutionArtifact) {
  if (item.available === false) return;
  const owned = executionMediaUrl(item.url);
  if (owned) return owned;
  if (item.kind === "frame") {
    return `/api/jobs/${encodeURIComponent(job.id)}/execution/frames/${encodeURIComponent(item.id)}`;
  }
}

function mediaType(item: ExecutionArtifact): "image" | "video" | "audio" | "file" {
  const name = item.path || item.output_path || item.name || "";
  if (item.kind === "frame" || /^image\/(jpeg|png|gif|webp)$/.test(item.mime || "") || /\.(jpg|jpeg|png|gif|webp)$/i.test(name)) return "image";
  if (/^video\//.test(item.mime || "") || /\.(mp4|webm|mov)$/i.test(name)) return "video";
  if (/^audio\//.test(item.mime || "") || /\.(wav|mp3|m4a|ogg|flac)$/i.test(name)) return "audio";
  return "file";
}

function ArtifactCard({ job, item, onFolder }: { job: Job; item: ExecutionArtifact; onFolder: (path: string) => void }) {
  const url = safeArtifact(job, item);
  const type = mediaType(item);
  const label = item.name || item.path || item.output_path || (item.kind === "frame" ? `第 ${item.frame ?? "—"} 帧` : item.kind);
  const directory = outputDirectory(item.path || item.output_path);
  const version = item.version || item.output_version;
  const hash = item.sha256 || item.artifact_hash;
  return <li className="trace-artifact">
    <strong>{label}</strong>
    {version && <p>输出版本 <code>{version}</code></p>}
    {hash && <p>内容 SHA-256 <code>{hash}</code></p>}
    {!url && <p className="hint">原文件当前不可预览。产物版本记录仍可核对。</p>}
    {url && type === "image" && <a href={url} target="_blank" rel="noreferrer"><img src={url} alt={label} loading="lazy" /></a>}
    {url && type === "video" && <video controls playsInline preload="metadata" src={url} aria-label={label} />}
    {url && type === "audio" && <audio controls preload="metadata" src={url} aria-label={label} />}
    <div className="row">
      {url && type === "file" && <a className="btn small" href={url} target="_blank" rel="noreferrer">
        {/\.blend$/i.test(label) || item.kind === "scene" ? "打开留存场景文件" : "打开产物"}</a>}
      {directory && job.project_id && <button className="btn small" type="button" onClick={() => onFolder(directory)}>打开产物目录</button>}
    </div>
  </li>;
}

function EventEntry({ event, stages }: { event: ExecutionEvent; stages: Stage[] }) {
  const draft = event.step === "draft" || event.step === "public_draft";
  const committed = event.step === "commit" || event.step === "committed" || event.step === "artifact_committed";
  const step = draft ? "公开草稿" : STEP[event.step] || "执行记录";
  const details = Object.keys(FIELDS).some((key) => displayField(key, event[key], stages));
  const modelHint = !!event.configured_model && !event.response_model && !event.reported_model && !event.returned_model && event.model_source !== "response";
  const inputs = Array.isArray(event.inputs) ? event.inputs.filter((row): row is Record<string, unknown> =>
    !!row && typeof row === "object") : [];
  return <li className={`trace-event${draft ? " trace-draft" : ""}`} data-event-seq={event.id}>
    <header><strong>{step}</strong><time dateTime={event.ts}>{displayTime(event.ts)}</time><span>#{event.id}</span></header>
    {draft && <p className="hint">此内容为公开草稿。结构通过校验后才会写入正式分镜。</p>}
    {committed && <p className="hint">已经过校验并写入工作台。</p>}
    {event.message && (draft ? <pre className="trace-public-text">{event.message}</pre> : <p>{event.message}</p>)}
    {typeof event.frame === "number" && <p className="hint">实际帧号 {event.frame}
      {typeof event.total === "number" && ` · 计划 ${event.total} 帧`}</p>}
    {modelHint && <p className="hint">响应使用的实际模型尚未核实。</p>}
    {typeof event.remote_state === "string" && REMOTE[event.remote_state] && <p className="hint">{REMOTE[event.remote_state]}</p>}
    {details && <Metadata values={event} stages={stages} />}
    {!!inputs.length && <details><summary>输入素材版本</summary><ul className="trace-references">
      {inputs.map((row, index) => <li key={index}>
        <strong>{String(row.label || row.kind || row.shot_id || "素材")}</strong>
        {typeof row.path === "string" && <span>{row.path}</span>}
        {typeof row.version === "string" && <code>{row.version}</code>}
        {typeof row.sha256 === "string" && <code>{row.sha256}</code>}
      </li>)}
    </ul></details>}
  </li>;
}

function TraceView({ jobId, stages, refreshKey, onBack, onJob, onFolder, onRefresh }: {
  jobId: string; refreshKey: string; stages: Stage[]; onBack?: () => void; onJob: (id: string) => void;
  onFolder: (path: string) => void; onRefresh: () => void;
}) {
  const [retry, setRetry] = useState(0);
  const { snapshot, error, connection } = useExecutionTrace(jobId, `${refreshKey}:${retry}`);
  const [selectedAttempt, setSelectedAttempt] = useState("");
  const [clock, setClock] = useState(Date.now());
  const [busy, setBusy] = useState(false);
  const [actionError, setActionError] = useState("");
  const [copyNotice, setCopyNotice] = useState("");
  const job = snapshot?.job;
  const events = snapshot?.events || [];
  const live = isActiveJob(job);
  const latest = events.at(-1);
  const current = [...events].reverse().find((event) => !["draft", "public_draft", "frame"].includes(event.step)) || latest;
  const frameEvents = events.filter((event) => typeof event.frame === "number" && (event.step === "frame" || event.frame_id));
  const lastFrame = frameEvents.at(-1);
  const framesDone = lastFrame ? new Set(frameEvents.filter((event) => event.attempt_id === lastFrame.attempt_id)
    .map((event) => event.frame)).size : 0;
  const frameUrl = lastFrame ? executionMediaUrl(lastFrame.url) || (lastFrame.frame_id
    ? `/api/jobs/${encodeURIComponent(jobId)}/execution/frames/${encodeURIComponent(lastFrame.frame_id)}` : undefined)
    : undefined;
  const attemptIds = [...new Set([...(snapshot?.attempts || []).flatMap((attempt) =>
    attempt.kind === "tool" ? [String(attempt.attempt_id || attempt.id)] : []),
    ...events.flatMap((event) => event.attempt_id == null ? [] : [String(event.attempt_id)])])];
  const visibleEvents = selectedAttempt ? events.filter((event) => String(event.attempt_id) === selectedAttempt) : events;
  const remoteEntry = [...events].reverse().find((event) =>
    event.step === "remote_unknown" || (typeof event.remote_state === "string" && REMOTE[event.remote_state]));
  const remoteState = remoteEntry ? REMOTE[String(remoteEntry.remote_state)] || STEP[remoteEntry.step] : undefined;
  const externalIds = [...new Set(events.flatMap((event) => [event.thread_id, event.session_id, event.external_id, event.remote_id]
    .filter((id): id is string => typeof id === "string" && !!id)))];
  const threadIds = new Set(events.map((event) => event.thread_id));
  const artifacts = (snapshot?.artifacts || []).filter((item) => item.kind !== "frame");
  const eventOutput = [...events].reverse().find((event) => typeof event.output_path === "string" && outputDirectory(event.output_path));
  const folder = eventOutput && typeof eventOutput.output_path === "string" ? outputDirectory(eventOutput.output_path) : undefined;

  useEffect(() => {
    if (!live) return;
    const timer = window.setInterval(() => setClock(Date.now()), 1000);
    return () => window.clearInterval(timer);
  }, [live]);

  async function copy(value: string) {
    try {
      await navigator.clipboard.writeText(value);
      setCopyNotice("已复制标识");
    } catch {
      setCopyNotice("浏览器无法自动复制，请选择标识后复制");
    }
  }

  async function act(name: "cancel" | "resume") {
    setBusy(true);
    setActionError("");
    try {
      const result = await api<{ job: Job }>(`/api/jobs/${encodeURIComponent(jobId)}/${name}`, { method: "POST" });
      onRefresh();
      if (name === "resume" && result.job?.id !== jobId) onJob(result.job.id);
      else setRetry((n) => n + 1);
    } catch (error) {
      setActionError((error as Error).message);
    } finally {
      setBusy(false);
    }
  }

  return <>
    <div className="trace-navigation row">
      {onBack && <button className="btn small" type="button" onClick={onBack}>返回任务历史</button>}
      {job && <a className="btn small" href={`/api/jobs/${encodeURIComponent(jobId)}/execution/export`} download>下载执行记录</a>}
      <span className="hint" role="status">{CONNECTION[connection]}</span>
    </div>
    {error && <div className="callout warn" role="alert">
      {error} <button className="btn small" type="button" onClick={() => setRetry((n) => n + 1)}>重试读取</button>
    </div>}
    {actionError && <p className="callout warn" role="alert">{actionError}</p>}
    {!job && !error && <p className="muted">正在读取执行记录…</p>}
    {job && <>
      <div className="trace-current">
        <div>
          <span className="hint">当前步骤</span>
          <h3>{current?.message || job.message || (current ? STEP[current.step] : "") || job.label || KIND[job.kind] || job.kind}</h3>
          <p><strong>{jobStatusLabel(job.status)}</strong>{job.cancel_requested ? " · 已请求取消" : ""}
            {remoteState ? ` · ${remoteState}` : ""}</p>
        </div>
        <dl className="trace-facts">
          <div><dt>耗时</dt><dd>{formatElapsed(job.started_at || job.created_at, job.finished_at, clock)}</dd></div>
          <div><dt>最后有效更新</dt><dd>{displayTime(latest?.ts || job.updated_at || job.finished_at || job.started_at || job.created_at)}</dd></div>
          <div><dt>身份</dt><dd>{job.label || KIND[job.kind] || job.kind}</dd></div>
          <div><dt>阶段</dt><dd>{stages.find((row) => row.id === job.stage)?.name || job.stage || "—"}</dd></div>
          <div><dt>镜头</dt><dd>{job.shot_id || current?.shot_id || "—"}</dd></div>
          <div><dt>任务</dt><dd>{job.task_id || current?.task_id || "—"}</dd></div>
          <div><dt>开始</dt><dd>{displayTime(job.started_at)}</dd></div>
          <div><dt>结束</dt><dd>{displayTime(job.finished_at)}</dd></div>
          <div><dt>任务尝试</dt><dd>第 {job.attempt_no || 1} 次</dd></div>
        </dl>
        <Metadata values={job} stages={stages} />
        {job.error && <p className="callout warn">{job.error}</p>}
        <div className="row">
          {live && <button className="btn small" type="button" disabled={busy || job.cancel_requested}
            onClick={() => void act("cancel")}>{job.cancel_requested ? "已请求取消" : "取消任务"}</button>}
          {job.resumable && <button className="btn small" type="button" disabled={busy} onClick={() => void act("resume")}>恢复任务</button>}
          {job.previous_job_id && <button className="btn small" type="button" onClick={() => onJob(job.previous_job_id!)}>查看上一次尝试</button>}
        </div>
      </div>

      <section className="trace-section">
        <h4>任务与外部会话</h4>
        {[job.id, ...externalIds].map((id) => <div className="trace-id" key={id}>
          <label>{id === job.id ? "工作台任务 ID" : threadIds.has(id) ? "Codex 线程 ID" : "外部会话 ID"}
            <input readOnly value={id} onFocus={(e) => e.target.select()} /></label>
          <button className="btn small" type="button" onClick={() => void copy(id)}>
            {threadIds.has(id) ? "复制线程 ID" : "复制 ID"}</button>
        </div>)}
        {copyNotice && <p className="hint" role="status">{copyNotice}</p>}
        {job.project_id && folder && <button className="btn small" type="button" onClick={() => onFolder(folder)}>打开产物目录</button>}
      </section>

      {!!snapshot?.attempts?.length && <section className="trace-section">
        <h4>尝试记录</h4>
        <ul className="trace-jobs">{snapshot.attempts.map((attempt) => <li key={attempt.id}>
          <div><strong>{attempt.attempt_no ? `第 ${attempt.attempt_no} 次` : String(attempt.id)}</strong>
            {attempt.status && <span className="hint"> · {jobStatusLabel(attempt.status)}</span>}
            <p>{[attempt.tool, attempt.provider].filter(Boolean).join(" · ")}</p>
            {attempt.metadata && <Metadata values={attempt.metadata} stages={stages} />}
            <time className="hint">{displayTime(attempt.started_at)} → {displayTime(attempt.finished_at)}</time>
          </div>
          <button className="btn small" type="button" onClick={() => {
            if (attempt.job_id && attempt.job_id !== jobId) onJob(attempt.job_id);
            else setSelectedAttempt(attempt.kind === "tool" ? String(attempt.attempt_id || attempt.id) : "");
          }}>查看该次记录</button>
        </li>)}</ul>
      </section>}

      {lastFrame && <section className="trace-section">
        <h4>实际渲染帧</h4>
        <p>当前帧 {lastFrame.frame} · {typeof lastFrame.completed === "number" ? `完成 ${lastFrame.completed} 帧` : `已记录 ${framesDone} 帧`}
          {typeof lastFrame.total === "number" && ` / 计划 ${lastFrame.total} 帧`}
          {lastFrame.ts && ` · ${displayTime(lastFrame.ts)}`}</p>
        {frameUrl && <figure className="trace-frame">
          <a href={frameUrl} target="_blank" rel="noreferrer"><img key={frameUrl} src={frameUrl} alt={`实际渲染第 ${lastFrame.frame} 帧`} /></a>
        </figure>}
      </section>}

      {!!artifacts.length && <section className="trace-section">
        <h4>输出产物</h4>
        <ul className="trace-artifacts">{artifacts.map((item) => <ArtifactCard key={item.id} job={job} item={item} onFolder={onFolder} />)}</ul>
      </section>}

      <section className="trace-section">
        <div className="panel-head"><h4>执行时间线</h4>
          {!!attemptIds.length && <label>筛选尝试
            <select value={selectedAttempt} onChange={(e) => setSelectedAttempt(e.target.value)}>
              <option value="">所有尝试</option>
              {attemptIds.map((id) => <option key={id} value={id}>{id}</option>)}
            </select></label>}
        </div>
        {!visibleEvents.length && <p className="hint">这次任务没有已记录的步骤。</p>}
        <ol className="trace-events">
          {visibleEvents.map((event) => <EventEntry key={event.id} event={event} stages={stages} />)}
        </ol>
      </section>
    </>}
  </>;
}

interface HistoryResponse {
  jobs: Job[];
  next_before?: number | null;
}

function ExecutionHistory({ projectId, initial, stages, refreshKey, onOpen }: {
  projectId: string; initial: ExecutionFilter; stages: Stage[]; refreshKey: string; onOpen: (id: string) => void;
}) {
  const [form, setForm] = useState<ExecutionFilter>(initial);
  const [filter, setFilter] = useState<ExecutionFilter>(initial);
  const [before, setBefore] = useState<number[]>([]);
  const [retry, setRetry] = useState(0);
  const query = executionQuery(filter, before.at(-1));
  const { value, error } = useResource<HistoryResponse>(`/api/projects/${encodeURIComponent(projectId)}/execution?${query}`, `${refreshKey}:${retry}`);
  function search(event: FormEvent) {
    event.preventDefault();
    setBefore([]);
    setFilter({ ...form, shotId: form.shotId?.trim(), taskId: form.taskId?.trim() });
  }
  return <>
    <form className="trace-filters" aria-label="筛选任务历史" onSubmit={search}>
      <label>阶段<select value={form.stage || ""} onChange={(e) => setForm({ ...form, stage: e.target.value })}>
        <option value="">全部阶段</option>
        {stages.map((stage) => <option key={stage.id} value={stage.id}>{stage.name}</option>)}
      </select></label>
      <label>镜头<input placeholder="例如 S03" value={form.shotId || ""} onChange={(e) => setForm({ ...form, shotId: e.target.value })} /></label>
      <label>任务对象<input placeholder="任务 ID" value={form.taskId || ""} onChange={(e) => setForm({ ...form, taskId: e.target.value })} /></label>
      <label>类型<select value={form.kind || ""} onChange={(e) => setForm({ ...form, kind: e.target.value })}>
        <option value="">全部类型</option>
        {Object.entries(KIND).map(([id, label]) => <option key={id} value={id}>{label}</option>)}
      </select></label>
      <label>状态<select value={form.status || ""} onChange={(e) => setForm({ ...form, status: e.target.value })}>
        <option value="">全部状态</option>
        {["queued", "running", "done", "failed", "cancelled", "interrupted", "resumed"].map((s) =>
          <option key={s} value={s}>{jobStatusLabel(s)}</option>)}
      </select></label>
      <button className="btn" type="submit">应用筛选</button>
    </form>
    {error && <div className="callout warn" role="alert">{error}
      <button className="btn small" type="button" onClick={() => setRetry((n) => n + 1)}>重试读取</button></div>}
    {!value && !error && <p className="muted">正在读取历史…</p>}
    {value?.jobs.length === 0 && <p className="muted">没有符合这些条件的任务。</p>}
    <ul className="trace-jobs">
      {value?.jobs.map((job) => <li key={job.id}>
        <div><strong>{job.label || KIND[job.kind] || job.kind}</strong>
          <span className="hint"> · {jobStatusLabel(job.status)}{job.shot_id ? ` · ${job.shot_id}` : ""}</span>
          <p>{job.message || job.error || (job.stage && stages.find((stage) => stage.id === job.stage)?.name) || ""}</p>
          <time className="hint">{displayTime(job.started_at || job.created_at)} · 尝试 {job.attempt_no || 1}</time>
        </div>
        <button className="btn small" type="button" onClick={() => onOpen(job.id)}
          aria-label={`查看执行 ${job.label || KIND[job.kind] || job.kind}`}>查看执行</button>
      </li>)}
    </ul>
    {(!!before.length || value?.next_before) && <div className="row">
      {!!before.length && <button className="btn small" type="button" onClick={() => setBefore((pages) => pages.slice(0, -1))}>上一页</button>}
      {value?.next_before && <button className="btn small" type="button"
        onClick={() => setBefore((pages) => [...pages, value.next_before!])}>更早任务</button>}
    </div>}
  </>;
}

export default function ExecutionPanel({ projectId, stages, target, refreshKey, onClose, onFolder, onRefresh }: {
  projectId: string; stages: Stage[]; target: ExecutionTarget; refreshKey: string;
  onClose: () => void; onFolder: (path: string) => void; onRefresh: () => void;
}) {
  const dialog = useRef<HTMLDialogElement>(null);
  const [jobId, setJobId] = useState(target.jobId);
  const [viewedHistory, setViewedHistory] = useState(!target.jobId);
  useEffect(() => {
    const element = dialog.current;
    element?.showModal();
    return () => element?.close();
  }, []);
  return <dialog className="execution-panel" ref={dialog} aria-labelledby="execution-title"
    onCancel={(e) => { e.preventDefault(); onClose(); }} onClick={(e) => {
      if (e.target === e.currentTarget) onClose();
    }}>
    <div className="execution-shell">
      <header className="execution-panel-head">
        <h2 id="execution-title">{jobId ? "执行详情" : "任务历史"}</h2>
        <button className="icon-btn" type="button" aria-label="关闭执行详情" onClick={onClose}>×</button>
      </header>
      <div className="execution-scroll">
        {jobId && <TraceView key={jobId} jobId={jobId} stages={stages} refreshKey={refreshKey}
          onBack={projectId ? () => { setJobId(undefined); setViewedHistory(true); } : undefined}
          onJob={setJobId} onFolder={onFolder} onRefresh={onRefresh} />}
        {viewedHistory && <div hidden={!!jobId}>
          <ExecutionHistory projectId={projectId} initial={target} stages={stages} refreshKey={refreshKey} onOpen={setJobId} />
        </div>}
      </div>
    </div>
  </dialog>;
}
