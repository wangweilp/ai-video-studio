import { useEffect, useRef, useState } from "react";
import { api, ApiError, fileUrl } from "../api";
import QuoteCard, { BudgetBalance } from "../components/QuoteCard";
import StageChecklist from "../components/StageChecklist";
import JobProgress, { isActiveJob } from "../components/JobProgress";
import { FALLBACK_PROVIDERS } from "../providers";
import { useOpenExecution } from "../executionContext";
import { useResource } from "../resource";
import type { FileRow, Health, Job, ProjectData, ProjectNavigate, Quote } from "../types";

interface Props {
  projectId: string;
  data: ProjectData;
  health: Health | null;
  refreshKey: number;
  onRefresh: () => void;
  onToast: (message: string) => void;
  onOpenVideo: (path: string) => void;
  onOpenDoc: (path: string) => void;
  onNavigate: ProjectNavigate;
}

const STATUS: Record<string, string> = {
  ready: "待运行", running: "运行中", awaiting_answer: "等你回答", awaiting_images: "等图片",
  awaiting_provider: "等选模型", awaiting_approval: "等批准", awaiting_duration: "等时长选择",
  awaiting_av_mismatch: "等音画选择", awaiting_over_budget: "超出预算", over_budget: "超出预算", error: "出错", done: "完成",
};

function ChatContent({ content, paths, open }: { content: string; paths: string[]; open: (path: string) => void }) {
  const path = paths.find((item) => content.includes(item));
  if (!path) return content;
  const index = content.indexOf(path);
  return <>{content.slice(0, index)}<button className="chat-file-link inline-link" type="button"
    onClick={() => open(path)}>{path}</button>{content.slice(index + path.length)}</>;
}

export default function DirectorPage({ projectId, data, health, refreshKey, onRefresh, onToast,
  onOpenVideo, onOpenDoc, onNavigate }: Props) {
  const { project, stages, stage_index: currentIndex, checks } = data;
  const openExecution = useOpenExecution();
  const check = checks[project.stage];
  const pending = project.pending;
  const lastChatId = data.chat.at(-1)?.id;
  const [requoted, setRequoted] = useState<Quote>();
  const quote = requoted || pending?.quote;
  const base = `/api/projects/${encodeURIComponent(projectId)}`;
  const active = (data.active_jobs || []).filter(isActiveJob);
  const preview = useResource<{ videos: { path?: string | null; stale: boolean; missing: boolean }[] }>(
    data.final_path ? "" : `${base}/videos`, `${data.rev}:${data.last_ids.events}:${refreshKey}`,
  );
  const latestVideo = data.final_path || preview.value?.videos.filter((video) => !video.missing && !video.stale && video.path).at(-1)?.path;
  const jobsKey = active.map((job) => `${job.id}:${job.status}`).join(",");
  const history = useResource<{ jobs: Job[] }>(`${base}/jobs`, `${jobsKey}:${refreshKey}`);
  const docs = useResource<{ files: FileRow[] }>(`${base}/files?dir=06_脚本`, data.last_ids.chat);
  const paths = [...(docs.value?.files.map((file) => file.path) || []),
    "01_剧情和分镜/剧情.md", "01_剧情和分镜/分镜表.md", "01_剧情和分镜/首尾帧说明.md", "05_成片/复核报告.md", "02_图片/设定说明.md", ...(data.copy_path ? [data.copy_path] : [])];
  const interrupted = history.value?.jobs.filter((job) => job.status === "interrupted") || [];
  const providers = health?.video_providers?.length ? health.video_providers : FALLBACK_PROVIDERS;
  const [input, setInput] = useState("");
  const [busy, setBusy] = useState(false);
  const [missing, setMissing] = useState<string[]>([]);
  const [reason, setReason] = useState("");
  const chatEnd = useRef<HTMLDivElement>(null);
  const running = busy || active.length > 0 || project.stage_status === "running";
  const finished = project.stage === "done";
  const canNext = !running && !finished && check?.ok === true;
  const budget = project.budget || 0;
  const spent = project.video_spent || 0;
  const overBudget = quote?.budget_mode ? !!quote.over_budget : quote ? budget > 0 && Math.round((spent + quote.total) * 10000) / 10000 > budget
    : pending?.type === "over_budget";
  const shownMissing = missing.length ? missing : check?.missing || [];

  useEffect(() => {
    chatEnd.current?.scrollIntoView({ block: "end" });
  }, [lastChatId]);

  async function mutate(suffix: string, body?: object) {
    if (busy) return null;
    setBusy(true);
    setMissing([]);
    try {
      const result = await api<{ job?: Job }>(`${base}/${suffix}`, {
        method: "POST", body: body ? JSON.stringify(body) : undefined,
      });
      setRequoted(undefined);
      onRefresh();
      return result;
    } catch (error) {
      if (error instanceof ApiError && error.status === 409) {
        if (error.data?.quote && "total" in error.data.quote) setRequoted(error.data.quote);
        setMissing((error.data?.missing || []).map((item) => typeof item === "string" ? item :
          [item.label, item.detail].filter(Boolean).join(" · ")));
      }
      onToast((error as Error).message);
      return null;
    } finally {
      setBusy(false);
    }
  }

  async function sendMessage() {
    const message = input.trim();
    if (!message) return;
    const result = await mutate("message", { message });
    if (result) setInput((value) => value.trim() === message ? "" : value);
  }

  async function next(force = false) {
    if (await mutate("next", { force, reason: force ? reason.trim() : "" })) setReason("");
  }

  return (
    <div className="director-grid">
      <aside className="panel stages-panel">
        <div className="panel-head"><h3>制作流程</h3><span className="muted">{finished ? stages.length : currentIndex + 1} / {stages.length}</span></div>
        <div className="stage-list">
          {stages.map((stage, index) => {
            const stageCheck = checks[stage.id];
            const stale = stageCheck?.stale || (Array.isArray(data.stale) ? data.stale.includes(stage.id) : !!data.stale?.[stage.id]);
            const passed = index < currentIndex || finished;
            const state = passed ? "done" : stage.id === project.stage ? "active" : "";
            return (
              <div key={stage.id} className={`stage-item ${state}`}>
                <span className="num">{passed ? "✓" : index + 1}</span>
                <span className="name">{stage.name}<span className="desc">{stage.desc}</span></span>
                {stale && <span className="stale-label">已过期</span>}
                {(passed || index === currentIndex) && (
                  <button className="btn small stage-rerun" type="button" disabled={running}
                    aria-label={`重新生成：${stage.name}`} onClick={() => {
                      if (window.confirm(`重新生成「${stage.name}」？依赖该阶段的产物可能过期。`)) {
                        void mutate(`stages/${stage.id}/rerun`, { confirm: true });
                      }
                    }}>重新生成</button>
                )}
              </div>
            );
          })}
        </div>
        {check && <StageChecklist check={check} navigate={onNavigate} />}
      </aside>

      <section className="panel chat-panel">
        <div className="panel-head"><h3>{project.title}</h3><span className="muted">{STATUS[project.stage_status] || project.stage_status}</span></div>
        {(!project.video_provider || pending?.type === "provider") && (
          <div className="provider-banner">
            <h4>选择视频模型</h4>
            <div className="provider-options">
              {providers.map((provider) => (
                <button className="provider-option" key={provider.id} type="button" disabled={running} onClick={() => {
                  if (provider.available || window.confirm(provider.status_message || "模型当前不可用。仍然选择吗？")) {
                    void mutate("video-provider", { provider: provider.id });
                  }
                }}>
                  <span className="p-name">{provider.name} · {provider.cost_label}</span>
                  <span className="p-desc">{provider.desc}</span>
                  <span className={`p-state ${provider.available ? "ok" : "bad"}`}>{provider.available ? "可用" : provider.status_message || "未连接"}</span>
                </button>
              ))}
            </div>
          </div>
        )}

        {pending?.type === "question" && (
          <div className="pending-card"><h4>导演在等你回答</h4><p>{pending.question}</p></div>
        )}
        {quote && (pending?.type === "approval" || pending?.type === "over_budget" || requoted) && (
          <QuoteCard quote={quote} busy={running} overBudget={overBudget}
            onApprove={(accept_unresolved) => void mutate("approve", { quote_id: quote.quote_id, accept_unresolved })}
            onRefreshQuote={() => void mutate("run", {})}
            onOrders={() => onNavigate("settings", "billing-orders")} onBudget={() => onNavigate("settings", "project-settings")} />
        )}
        {pending?.type === "duration" && (
          <div className="pending-card paid">
            <h4>镜头时长超出模型范围</h4>
            <ul>{pending.shots?.map((shot) => <li key={shot.id}>{shot.id} · {shot.duration}s（模型支持 {shot.min}–{shot.max}s）</li>)}</ul>
            <div className="row">
              <button className="btn" type="button" disabled={running} onClick={() => void mutate("pending", { choice: "split" })}>拆分镜头</button>
              <button className="btn" type="button" disabled={running} onClick={() => void mutate("pending", { choice: "truncate" })}>调整到模型范围</button>
            </div>
          </div>
        )}
        {pending?.type === "av_mismatch" && (
          <div className="pending-card paid">
            <h4>口播比画面长 {Number(pending.diff || 0).toFixed(2)} 秒</h4>
            <div className="row">
              <button className="btn" type="button" disabled={running} onClick={() => void mutate("pending", { choice: "extend" })}>加长最后一个镜头</button>
              <button className="btn" type="button" disabled={running} onClick={() => void mutate("pending", { choice: "truncate" })}>截断口播</button>
            </div>
          </div>
        )}
        {pending?.type === "images" && (
          <div className="pending-card">
            <h4>等待图片</h4><p>还有 {pending.task_ids?.length || 0} 张图片没有就位。</p>
            <div className="row">
              <button className="btn" type="button" onClick={() => onNavigate("images")}>去图片队列</button>
              <button className="btn" type="button" disabled={running} onClick={() => void mutate("run", { skip_images: true })}>跳过图片继续</button>
            </div>
          </div>
        )}
        {pending?.type === "error" && <div className="pending-card paid" role="alert">{pending.error}</div>}

        {[...active, ...interrupted].map((job) => <JobProgress key={job.id} job={job} onRefresh={onRefresh} onToast={onToast} />)}
        {latestVideo && (
          <div className="latest-video">
            <button className="lv-thumb" type="button" onClick={() => onOpenVideo(latestVideo)}>
              <video src={fileUrl(projectId, latestVideo)} muted playsInline preload="metadata" />
              <span className="video-play">▶</span>
            </button>
            <div className="lv-caption">{data.final_path ? "成片预览" : "镜头预览"}</div>
          </div>
        )}

        <div className="chat-list">
          {data.chat.map((message) => (
            <div key={message.id} className={`msg ${message.role || "system"} ${message.kind || ""}`}>
              <ChatContent content={message.content} paths={paths} open={onOpenDoc} />
              {message.role === "director" && message.provider && <span className="meta">{message.provider}</span>}
            </div>
          ))}
          <div ref={chatEnd} />
        </div>
        <div className="composer">
          <textarea rows={2} value={input} aria-label="给导演留言" placeholder="说出你的想法，或回答导演的问题"
            onChange={(event) => setInput(event.target.value)} onKeyDown={(event) => {
              if (event.key === "Enter" && !event.shiftKey && !event.nativeEvent.isComposing && event.keyCode !== 229) {
                event.preventDefault();
                void sendMessage();
              }
            }} />
          <button className="btn primary" type="button" disabled={busy || !input.trim()} onClick={() => void sendMessage()}>发送</button>
        </div>
        <div className="composer-actions">
          <button className="btn primary" type="button" disabled={!canNext} onClick={() => void next()}>{project.stage === "copy" ? "完成流程" : "下一步 →"}</button>
          <button className="btn" type="button" disabled={running || finished}
            onClick={() => void mutate("run", {})}>{project.stage_status === "error" ? "重试当前阶段" : "运行当前阶段"}</button>
          {shownMissing.length > 0 && <ul className="action-missing" aria-live="polite">
            {shownMissing.map((item, index) => <li key={`${index}:${item}`}>{item}</li>)}</ul>}
          {data.expert_mode && check && !check.ok && (
            <div className="row force-controls">
              <input aria-label="强制继续的原因" placeholder="填写强制继续的原因" value={reason}
                onChange={(event) => setReason(event.target.value)} />
              <button className="btn danger" type="button" disabled={running || !reason.trim()}
                onClick={() => void next(true)}>强制继续</button>
            </div>
          )}
        </div>
      </section>

      <aside className="panel info-panel">
        <div className="panel-head"><h3>项目信息</h3></div>
        <div className="info-block">
          <div>{project.duration} 秒 · {project.aspect} · {data.shot_count} 镜头</div>
          {data.billing ? <BudgetBalance value={data.billing} /> : <div>预算 ¥{budget.toFixed(2)} · 已用 ¥{spent.toFixed(2)}</div>}
          {data.delivery && data.delivery.status !== "pending" && <button className="btn small" type="button"
            onClick={() => onNavigate("videos")}>查看成片验收</button>}
          <div>视频模型 {providers.find((item) => item.id === project.video_provider)?.name || "未选择"}</div>
          <div>导演 {project.director_provider || "auto"}</div>
          <div>{project.folder}</div>
        </div>
        <div className="panel-head">
          <h3>最近动作</h3>
          {openExecution && <button className="btn small" type="button" onClick={() => openExecution({})}>任务历史</button>}
        </div>
        <div className="event-list">
          {data.events.slice(-14).reverse().map((event) => (
            <div className="event-item" key={event.id}>
              <span className="t">{event.ts ? new Date(event.ts).toLocaleTimeString("zh-CN", { hour: "2-digit", minute: "2-digit" }) : ""}</span>
              {event.message}
            </div>
          ))}
        </div>
      </aside>
    </div>
  );
}
