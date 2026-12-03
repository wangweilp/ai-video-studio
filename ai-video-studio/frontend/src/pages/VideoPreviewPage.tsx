import { useState } from "react";
import { api, fileUrl } from "../api";
import JobProgress, { isActiveJob } from "../components/JobProgress";
import { ExecutionDetails } from "../components/QuoteCard";
import ShotRegenerate from "../components/ShotRegenerate";
import { useOpenExecution } from "../executionContext";
import { useResource } from "../resource";
import { useShotFocus } from "../shotFocus";
import type { Delivery, DeliveryIssue, Execution, MigrationWarning, ProjectData, ProjectNavigate } from "../types";

interface Output {
  path?: string | null;
  sha256?: string | null;
  expected_duration?: number | null;
  actual_duration?: number | null;
  width?: number;
  height?: number;
  fps?: number;
  has_audio?: boolean;
}

interface ReferenceEvidence {
  path?: string;
  sha256?: string;
  task_id?: string;
  job_id?: string;
}

interface ShotVideo extends Output {
  id: string;
  job_id?: string | null;
  lineage?: { storyboard_hash?: string; shots_hash?: string; prompt_hash?: string;
    reference_jobs?: Record<string, ReferenceEvidence> };
  stale?: boolean;
  missing?: boolean;
  readable?: boolean;
  execution?: Execution | null;
  planned_execution?: Execution | Execution[] | null;
  samples?: { fraction: number; url: string }[];
}

interface HistoricVideo {
  id: string;
  path: string;
  url: string;
  version: string | null;
  status: string;
  input_version?: string;
  created_at?: string;
  sha256?: string;
  post_job_id?: string | null;
  review_job_id?: string | null;
}

interface DeliveryResponse extends Delivery {
  final?: (Output & { post_job_id?: string | null; review_job_id?: string | null;
    lineage?: { clips?: { shot_id: string; path?: string; sha256?: string; job_id?: string }[] } }) | null;
  shots?: ShotVideo[];
  history?: HistoricVideo[];
  migration?: { warnings?: MigrationWarning[] } | null;
  previous_review?: { version?: string; input_version?: string; status: string } | null;
}

const STATUS: Record<string, string> = {
  passed: "通过", rework: "需返工", needs_review: "需人工复查", pending: "待验收",
  incomplete: "不完整", stale: "旧版本",
};
const seconds = (n?: number | null) => n == null ? "—" : `${n.toFixed(2)} 秒`;

function IssueRow({ issue, onNavigate }: { issue: DeliveryIssue; onNavigate: ProjectNavigate }) {
  const involved = [...new Set([...(issue.shot_id ? [issue.shot_id] : []), ...issue.shot_ids || []])];
  return <li className="delivery-issue">
    <strong>{issue.message}</strong>
    <span className="muted">{issue.confirmed ? `已确认 · ${issue.confirmed.reason}` : issue.severity === "manual" ? "需要人工核对" : "需要修复"}</span>
    <div className="row">
      {issue.action && <button className="btn small" type="button" onClick={() => onNavigate(issue.action!.tab, issue.action!.shot_id)}>
        {issue.action.label || "定位问题"}
      </button>}
      {involved.map((id) => <a className="btn small" key={id} href={`#delivery-shot-${id}`}>查看镜头 {id}</a>)}
    </div>
  </li>;
}

export default function VideoPreviewPage({ projectId, data, refreshKey, focusShot, onNavigate, onOpenVideo,
  onOpenDoc, onRefresh, onToast }: {
  projectId: string;
  data: ProjectData;
  refreshKey: number;
  focusShot?: string;
  onNavigate: ProjectNavigate;
  onOpenVideo: (path: string) => void;
  onOpenDoc: (path: string) => void;
  onRefresh: () => void;
  onToast: (message: string) => void;
}) {
  const base = `/api/projects/${encodeURIComponent(projectId)}`;
  const openExecution = useOpenExecution();
  const { value, error } = useResource<DeliveryResponse>(`${base}/delivery`, `${data.rev}:${data.last_ids.events}:${refreshKey}`);
  const [busy, setBusy] = useState(false);
  const [actionError, setActionError] = useState("");
  const [reason, setReason] = useState("");
  const [manualCodes, setManualCodes] = useState<string[]>([]);
  const [openSamples, setOpenSamples] = useState<Record<string, boolean>>({});
  const delivery = value || data.delivery;
  const needsReview = (delivery?.issues || []).filter((issue) => issue.severity === "manual" && !issue.confirmed);
  const reviewing = needsReview.filter((issue) => manualCodes.includes(issue.code));
  const active = data.active_jobs.filter(isActiveJob);
  const blocked = busy || active.length > 0;
  const finalPath = value?.final?.path || data.final_path;
  const reportPath = delivery?.report_path;
  const collagePath = delivery?.collage_path;
  useShotFocus("delivery-shot", focusShot, !!value?.shots?.length);

  async function submit(suffix: string, body: object) {
    setBusy(true);
    setActionError("");
    try {
      await api(`${base}/${suffix}`, { method: "POST", body: JSON.stringify(body) });
      onRefresh();
      return true;
    } catch (error) {
      setActionError((error as Error).message);
      onRefresh();
      return false;
    } finally {
      setBusy(false);
    }
  }

  async function confirmReview() {
    if (!delivery?.version || !reason.trim() || !reviewing.length) return;
    if (await submit("delivery/confirm", { reason: reason.trim(), codes: reviewing.map((issue) => issue.code), version: delivery.version })) {
      setReason("");
      setManualCodes([]);
    }
  }

  return (
    <section>
      <div className="section-head"><h2>视频预览与验收</h2><div className="row">
        {openExecution && <button className="btn" type="button" onClick={() => openExecution({ stage: "videos" })}>视频任务历史</button>}
        <button className="btn" type="button" onClick={onRefresh}>刷新</button></div></div>
      {error && <p className="callout warn" role="alert">{error}</p>}
      {actionError && <p className="callout warn" role="alert">{actionError}</p>}
      {!!active.length && active.map((job) => <JobProgress key={job.id} job={job} onRefresh={onRefresh} onToast={onToast} />)}
      {!!value?.migration?.warnings?.length && <div className="callout warn" role="status">
        <h3>旧项目导入提醒</h3>
        <ul>{value.migration.warnings.map((warning, index) => <li key={index}>
          {warning.path}{warning.line != null ? ` 第 ${warning.line} 行` : warning.row != null ? ` · ${warning.row}` : ""} · {warning.reason}
        </li>)}</ul>
      </div>}
      {!delivery && !error && <p>正在读取验收结果…</p>}
      {delivery && <div className="panel delivery-panel">
        <div className="panel-head"><h3>成片验收 · {STATUS[delivery.status] || delivery.status}</h3>
          {delivery.version && <span className="muted">验收版本 {delivery.version}</span>}</div>
        {value?.previous_review && <p className="callout warn">
          可预览成片的上次结论为{STATUS[value.previous_review.status] || value.previous_review.status}。
          {value.previous_review.version && <>验收版本 <code>{value.previous_review.version}</code>。</>}
          {value.previous_review.input_version && <>输入版本 <code>{value.previous_review.input_version}</code>。</>}
        </p>}
        {value?.final && <p className="hint">
          实际 {seconds(value.final.actual_duration)} · 分镜 {seconds(value.final.expected_duration)}
          {value.final.width && value.final.height ? ` · ${value.final.width}×${value.final.height}` : ""}
          {value.final.fps ? ` · ${value.final.fps} fps` : ""}
          {value.final.has_audio != null ? ` · ${value.final.has_audio ? "含音轨" : "无音轨"}` : ""}
        </p>}
        <div className="row">
          {finalPath && <button className="btn primary" type="button" onClick={() => onOpenVideo(finalPath)}>
            {data.checks.post?.stale ? "播放旧版成片" : "播放当前成片"}
          </button>}
          {openExecution && value?.final?.post_job_id && <button className="btn small" type="button"
            onClick={() => openExecution({ jobId: value.final!.post_job_id! })}>查看后期执行</button>}
          {openExecution && value?.final?.review_job_id && <button className="btn small" type="button"
            onClick={() => openExecution({ jobId: value.final!.review_job_id! })}>查看复核执行</button>}
          {reportPath && <button className="btn" type="button" onClick={() => onOpenDoc(reportPath)}>打开复核报告</button>}
          {collagePath && <a className="btn" href={fileUrl(projectId, collagePath)} target="_blank" rel="noreferrer">查看抽帧拼图</a>}
          <button className="btn" type="button" disabled={blocked || !data.checks.videos?.ok}
            onClick={() => void submit("stages/post/rerun", { confirm: true })}>更新成片</button>
          <button className="btn" type="button" disabled={blocked || !data.checks.post?.ok}
            onClick={() => void submit("stages/review/rerun", { confirm: true })}>更新复核报告</button>
          {data.project.pending?.type === "av_mismatch" &&
            <button className="btn" type="button" onClick={() => onNavigate("director")}>处理音画时长</button>}
        </div>
        {!!value?.final?.lineage?.clips?.length && <details className="trace-section"><summary>成片使用的片段版本</summary>
          <ul className="trace-references">
            {value.final.lineage.clips.map((clip) => <li key={clip.shot_id}>
              <strong>{clip.shot_id}</strong>{clip.sha256 && <code>{clip.sha256}</code>}
              {openExecution && clip.job_id && <button className="btn small" type="button"
                onClick={() => openExecution({ jobId: clip.job_id! })}>查看此片段生成执行</button>}
            </li>)}
          </ul>
        </details>}
        {!!delivery.issues.length && <ul className="delivery-issues">
          {delivery.issues.map((issue, index) => <IssueRow key={`${issue.code}:${index}`} issue={issue} onNavigate={onNavigate} />)}
        </ul>}
        {!!needsReview.length && <form className="callout warn" onSubmit={(e) => { e.preventDefault(); void confirmReview(); }}>
          <h4>记录人工复查</h4>
          {needsReview.map((issue) => <label className="quote-confirm" key={issue.code}>
            <input type="checkbox" checked={manualCodes.includes(issue.code)} onChange={(e) => setManualCodes((codes) =>
              e.target.checked ? [...codes, issue.code] : codes.filter((code) => code !== issue.code))} />
            {issue.message}
          </label>)}
          <label className="review-reason">复查理由<textarea required value={reason} onChange={(e) => setReason(e.target.value)}
            placeholder="例如，说明这组重复镜头为什么应当保留" /></label>
          <button className="btn primary" type="submit" disabled={blocked || !reason.trim() || !reviewing.length}>确认所选复查项</button>
        </form>}
      </div>}
      <h3>镜头片段</h3>
      <div className="delivery-shots">
        {value?.shots?.map((shot) => {
          const clipCheck = data.checks.videos?.requirements.find((row) => row.id === `clip.${shot.id}`);
          const status = !shot.path || shot.missing ? "缺失" : shot.stale || clipCheck?.status === "stale" ? "旧版本"
            : shot.readable === false ? "无法播放" : "有效";
          return <article className={`panel delivery-shot${focusShot === shot.id ? " shot-focus" : ""}`} key={shot.id}
            id={`delivery-shot-${shot.id}`} tabIndex={-1}>
            <div className="panel-head"><h4>{shot.id} · {status}</h4></div>
            {shot.path && shot.readable !== false && <button className="video-tile" type="button" onClick={() => onOpenVideo(shot.path!)}>
              <video src={fileUrl(projectId, shot.path)} preload="metadata" muted playsInline aria-label={`预览镜头 ${shot.id}`} />
            </button>}
            <p className="hint">实际 {seconds(shot.actual_duration)} · 分镜 {seconds(shot.expected_duration)}</p>
            <div className="row">
              <button className="btn small" type="button" onClick={() => onNavigate("shots", shot.id)}>查看分镜</button>
              {openExecution && <button className="btn small" type="button" onClick={() =>
                openExecution(shot.job_id ? { jobId: shot.job_id } : { shotId: shot.id })}>
                {shot.job_id ? "查看执行" : "镜头任务历史"}</button>}
              <ShotRegenerate projectId={projectId} shotId={shot.id} disabled={blocked}
                onRefresh={onRefresh} onToast={onToast} navigate={onNavigate} />
            </div>
            {!!shot.samples?.length && <details onToggle={(event) => {
              const show = event.currentTarget.open;
              setOpenSamples((current) => ({ ...current, [shot.id]: show }));
            }}><summary>比较镜头 {shot.id} 的抽帧</summary>
              {openSamples[shot.id] && <div className="sample-grid">{shot.samples.map((sample) => {
                const fraction = `${Math.round(sample.fraction * 100)}%`;
                return <figure key={sample.fraction}>
                  <a href={sample.url} target="_blank" rel="noreferrer"><img src={sample.url} alt={`${shot.id} · ${fraction} 抽帧`} /></a>
                  <figcaption>镜头 {fraction} 时刻</figcaption>
                </figure>;
              })}</div>}
            </details>}
            {shot.lineage && <details><summary>片段输入与参考图来源</summary>
              <dl className="trace-facts">
                {shot.lineage.storyboard_hash && <div><dt>分镜版本</dt><dd><code>{shot.lineage.storyboard_hash}</code></dd></div>}
                {shot.lineage.shots_hash && <div><dt>镜头表版本</dt><dd><code>{shot.lineage.shots_hash}</code></dd></div>}
                {shot.lineage.prompt_hash && <div><dt>提示词哈希</dt><dd><code>{shot.lineage.prompt_hash}</code></dd></div>}
              </dl>
              <ul className="trace-references">{Object.entries(shot.lineage.reference_jobs || {}).map(([key, ref]) =>
                <li key={key}>
                  <strong>{key === "first" ? "首帧" : key === "last" ? "尾帧" : key}</strong>
                  {ref.path && <span>{ref.path}</span>}{ref.sha256 && <code>{ref.sha256}</code>}
                  {openExecution && (ref.job_id || ref.task_id) && <button className="btn small" type="button"
                    onClick={() => openExecution(ref.job_id ? { jobId: ref.job_id } : { taskId: ref.task_id })}>
                    {ref.job_id ? "查看参考图执行" : "参考图任务历史"}
                  </button>}
                </li>)}</ul>
            </details>}
            <details><summary>实际渲染记录</summary>
              {shot.execution ? <ExecutionDetails value={shot.execution} /> : <p className="hint">这条片段没有已记录的渲染参数。</p>}
            </details>
            {shot.planned_execution && <details><summary>当前配置与执行顺序</summary><ExecutionDetails value={shot.planned_execution} /></details>}
          </article>;
        })}
        {value?.shots?.length === 0 && <p className="muted">完成分镜后会按镜头显示片段。</p>}
      </div>
      {(value?.history?.length || 0) > 0 && <>
        <h3>历史成片</h3>
        <div className="delivery-shots">{value?.history?.map((row) => <article className="panel delivery-shot" key={row.id}>
          <h4>{row.version || row.id} · {STATUS[row.status] || row.status}</h4>
          <p className="hint">输入版本 {row.input_version || "—"}{row.created_at ? ` · ${row.created_at}` : ""}</p>
          <video controls playsInline preload="metadata" src={row.url} aria-label={`播放历史成片 ${row.version}`} />
          <div className="row">
            {openExecution && row.post_job_id && <button className="btn small" type="button"
              onClick={() => openExecution({ jobId: row.post_job_id! })}>查看历史后期执行</button>}
            {openExecution && row.review_job_id && <button className="btn small" type="button"
              onClick={() => openExecution({ jobId: row.review_job_id! })}>查看历史复核执行</button>}
          </div>
        </article>)}</div>
      </>}
    </section>
  );
}
