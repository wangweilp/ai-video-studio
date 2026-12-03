import { useState } from "react";
import { api, fileUrl } from "../api";
import { useShotFocus } from "../shotFocus";
import { useOpenExecution } from "../executionContext";
import { useResource } from "../resource";
import JobProgress, { isActiveJob } from "../components/JobProgress";
import type { Health, ImageTask, Job, ProjectData } from "../types";

interface Props {
  projectId: string;
  data: ProjectData;
  health: Health | null;
  refreshKey: number;
  onRefresh: () => void;
  onToast: (message: string) => void;
  focusShot?: string;
}

async function copyText(text: string): Promise<boolean> {
  if (navigator.clipboard?.writeText) {
    try {
      await navigator.clipboard.writeText(text);
      return true;
    } catch {
      // 回退到旧接口
    }
  }
  const textarea = document.createElement("textarea");
  textarea.value = text;
  textarea.style.position = "fixed";
  textarea.style.opacity = "0";
  document.body.appendChild(textarea);
  textarea.select();
  let ok = false;
  try {
    ok = document.execCommand("copy");
  } catch {
    ok = false;
  }
  textarea.remove();
  return ok;
}

export default function ImageQueuePage({ projectId, data, health, refreshKey, onRefresh, onToast, focusShot }: Props) {
  const base = `/api/projects/${encodeURIComponent(projectId)}`;
  const openExecution = useOpenExecution();
  const { value, error } = useResource<{ tasks: ImageTask[] }>(`${base}/image-tasks`,
    `${data.rev}:${data.last_ids.events}:${refreshKey}`);
  const tasks = value?.tasks || [];
  const selectedTask = focusShot ? tasks.find((task) => task.shot_id === focusShot || task.id === focusShot) : undefined;
  useShotFocus("image-shot", focusShot, !!selectedTask);
  const [warnings, setWarnings] = useState<string[]>([]);
  const imageJob = data.active_jobs.find((job) => job.kind === "image" && isActiveJob(job));
  const codex = health?.codex || {};
  const [busy, setBusy] = useState<Record<string, boolean>>({});
  const [fallback, setFallback] = useState("");

  async function copyPrompt(prompt: string) {
    const ok = await copyText(prompt || "");
    if (ok) {
      onToast("提示词已复制，去 ChatGPT 生成后回来上传");
    } else {
      setFallback(prompt || "");
    }
  }

  async function upload(taskId: string, file?: File) {
    if (!file) return;
    const form = new FormData();
    form.append("file", file);
    setBusy((previous) => ({ ...previous, [taskId]: true }));
    try {
      await api(`/api/projects/${projectId}/image-tasks/${encodeURIComponent(taskId)}/upload`, {
        method: "POST",
        body: form,
      });
      onToast("图片已回填");
      onRefresh();
    } catch (error) {
      onToast("上传失败：" + (error as Error).message);
    } finally {
      setBusy((previous) => ({ ...previous, [taskId]: false }));
    }
  }

  async function bind(taskId: string, candidateId: number) {
    setBusy((previous) => ({ ...previous, [taskId]: true }));
    try {
      await api(`${base}/image-tasks/${encodeURIComponent(taskId)}/bind`, {
        method: "POST", body: JSON.stringify({ candidate_id: candidateId }),
      });
      onToast("候选图已绑定到当前任务");
      onRefresh();
    } catch (error) {
      onToast((error as Error).message);
    } finally {
      setBusy((previous) => ({ ...previous, [taskId]: false }));
    }
  }

  async function retry(taskId: string) {
    try {
      await api<{ job: Job }>(`${base}/image-tasks/run`, {
        method: "POST",
        body: JSON.stringify({ task_id: taskId }),
      });
      onToast("出图任务已提交");
      onRefresh();
    } catch (error) {
      onToast((error as Error).message);
    }
  }

  async function scan() {
    try {
      const result = await api<{ completed: unknown[]; warnings?: string[] }>(`/api/projects/${projectId}/scan-images`, {
        method: "POST",
      });
      setWarnings(result.warnings || []);
      onToast(`扫描完成，回填 ${result.completed?.length || 0} 张`);
      onRefresh();
    } catch (error) {
      onToast((error as Error).message);
    }
  }

  return (
    <section>
      <div className="section-head">
        <div>
          <div className="kicker">IMAGE QUEUE</div>
          <h2>图片队列</h2>
          <p className="muted">
            Codex 额度可用时会自动出图；没有额度时，点每张卡片的「复制提示词」，去 ChatGPT 生成后直接上传回填，也可以放进
            <code> 02_图片/待生成/</code> 再扫描。
          </p>
        </div>
        <button className="btn" type="button" onClick={() => void scan()}>
          扫描待生成目录
        </button>
      </div>

      {codex.quota_blocked && (
        <div className="callout">
          Codex 当前额度受限：{codex.quota_message || ""}。任务将转入手动队列。
        </div>
      )}

      {openExecution && <div className="row"><button className="btn small" type="button"
        onClick={() => openExecution({ kind: "image" })}>图片任务历史</button></div>}
      {error && <p className="callout warn" role="alert">{error}</p>}
      {imageJob && <JobProgress job={imageJob} onRefresh={onRefresh} onToast={onToast} />}
      {!!warnings.length && <ul className="callout warn" role="status">
        {warnings.map((warning, index) => <li key={index}>{warning}</li>)}</ul>}
      <div className="task-list">
        {!tasks.length && (
          <div className="panel muted">还没有图片任务。运行「画风与设定图」或「首尾帧」后，这里会出现任务。</div>
        )}
        {tasks.map((task) => {
          const status = task.status || "pending";
          const working = !!busy[task.id];
          return (
            <div className={`task${selectedTask?.id === task.id ? " shot-focus" : ""}`} key={task.id}
              id={selectedTask?.id === task.id ? `image-shot-${focusShot}` : undefined} tabIndex={-1}>
              <div className="task-head">
                <strong>{task.id}</strong>
                <span className={`badge ${status}`}>{status}</span>
                <span className="path">{task.target}</span>
                {openExecution && <button className="btn small" type="button" onClick={() => {
                  const jobId = task.job_id || task.execution_id;
                  openExecution(jobId ? { jobId } : { taskId: task.id, shotId: task.shot_id });
                }}>查看执行</button>}
              </div>
              <p className="hint"><code>{task.pending_dir || `02_图片/待生成/${task.id}/`}</code></p>
              <div className="task-prompt">{task.prompt}</div>
              {task.error && <div className="task-error">{task.error}</div>}
              {!!task.candidates?.length && <div className="candidate-gallery">
                <p>{task.bound_candidate_id ? "当前图片来自已绑定候选。" : "检测到候选图片，请为这个任务选择一张。"}</p>
                <div className="candidate-grid">{task.candidates.map((candidate) => (
                  <figure key={candidate.candidate_id}>
                    <img src={fileUrl(projectId, candidate.path)} alt={candidate.name} loading="lazy" />
                    <figcaption>{candidate.name} · {candidate.source === "scan" ? "手动扫描" : "Codex"}</figcaption>
                    {openExecution && (candidate.job_id || candidate.execution_id) && <button className="btn small" type="button"
                      onClick={() => openExecution({ jobId: candidate.job_id || candidate.execution_id! })}>候选生成记录</button>}
                    <button className="btn small" type="button"
                      disabled={working || !!imageJob || task.bound_candidate_id === candidate.candidate_id}
                      onClick={() => void bind(task.id, candidate.candidate_id)}>
                      {task.bound_candidate_id === candidate.candidate_id ? "已绑定" : "绑定这张图"}
                    </button>
                  </figure>
                ))}</div>
              </div>}
              <div className="task-actions">
                <button
                  className="btn small copy-btn"
                  type="button"
                  onClick={() => void copyPrompt(task.prompt || "")}
                >
                  复制提示词
                </button>
                {!task.ready && (
                  <>
                    <input
                      type="file"
                      accept="image/*"
                      disabled={working || !!imageJob}
                      onChange={(event) => {
                        const file = event.target.files?.[0];
                        void upload(task.id, file);
                        event.target.value = "";
                      }}
                    />
                    <button
                      className="btn small"
                      type="button"
                      disabled={working || !!imageJob}
                      onClick={() => void retry(task.id)}
                    >
                      重试 Codex
                    </button>
                    {working && <span className="upload-hint">上传中…</span>}
                  </>
                )}
              </div>
            </div>
          );
        })}
      </div>

      {fallback && (
        <div className="modal" onClick={() => setFallback("")}>
          <div className="modal-card" onClick={(event) => event.stopPropagation()}>
            <div className="panel-head">
              <h3>手动复制提示词</h3>
              <button className="icon-btn" type="button" onClick={() => setFallback("")}>
                ×
              </button>
            </div>
            <p className="muted">浏览器拒绝了自动复制，提示词已全选，按 Ctrl+C 复制即可。</p>
            <textarea
              className="copy-fallback"
              rows={14}
              readOnly
              value={fallback}
              autoFocus
              onFocus={(event) => event.target.select()}
            />
          </div>
        </div>
      )}
    </section>
  );
}
