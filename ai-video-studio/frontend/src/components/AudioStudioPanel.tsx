import { useEffect, useRef, useState } from "react";
import { api, fileUrl } from "../api";
import JobProgress, { isActiveJob } from "./JobProgress";
import { useJobMonitor } from "../jobMonitor";
import { useResource } from "../resource";
import type { AudioCandidate, Job, ProjectData } from "../types";

interface Props {
  projectId: string;
  data: ProjectData;
  refreshKey: number;
  onRefresh: () => void;
  onToast: (message: string) => void;
}

interface AudioStatus {
  available: boolean;
  message: string;
  engine: string;
  missing?: string[];
  downloadable?: boolean;
}

export default function AudioStudioPanel({ projectId, data, refreshKey, onRefresh, onToast }: Props) {
  const [status, setStatus] = useState<AudioStatus | null>(null);
  const [kind, setKind] = useState<"music" | "sfx">("music");
  const [prompt, setPrompt] = useState("");
  const [duration, setDuration] = useState(30);
  const [bpm, setBpm] = useState(90);
  const [lyrics, setLyrics] = useState("");
  const [language, setLanguage] = useState("en");
  const [keyscale, setKeyscale] = useState("A minor");
  const lastError = useRef("");
  const [submitting, setSubmitting] = useState(false);
  const { job: download, setJob: setDownload } = useJobMonitor(onToast);
  const job = data.active_jobs.find((job) => job.kind === "ace_audio" && isActiveJob(job));
  const base = `/api/projects/${encodeURIComponent(projectId)}`;
  const candidates = useResource<{ candidates: AudioCandidate[] }>(`${base}/audio/candidates`,
    `${job?.id || ""}:${data.rev}:${refreshKey}`);

  async function loadStatus() {
    try {
      setStatus(await api<AudioStatus>("/api/audio/status"));
    } catch (error) {
      setStatus({ available: false, message: (error as Error).message, engine: "ACE-Step 1.5" });
    }
  }

  useEffect(() => {
    void loadStatus();
  }, [download?.status]);

  useEffect(() => {
    if (job?.error && job.error !== lastError.current) {
      lastError.current = job.error;
      onToast("AI 音频失败：" + job.error);
    }
  }, [job?.error, onToast]);

  async function upload(file?: File) {
    if (!file) return;
    const form = new FormData();
    form.append("file", file);
    form.append("kind", kind);
    setSubmitting(true);
    try {
      await api(`${base}/upload`, { method: "POST", body: form });
      onToast("已上传，可以在候选里试听或选用");
      onRefresh();
    } catch (error) {
      onToast((error as Error).message);
    } finally {
      setSubmitting(false);
    }
  }

  async function downloadModels() {
    setSubmitting(true);
    try {
      const result = await api<{ job: Job }>("/api/audio/models/download", { method: "POST" });
      setDownload(result.job);
    } catch (error) {
      onToast((error as Error).message);
    } finally {
      setSubmitting(false);
    }
  }

  async function generate() {
    if (!prompt.trim()) {
      onToast("先写一段配乐 / 音效描述");
      return;
    }
    setSubmitting(true);
    try {
      await api(`${base}/audio/generate`, {
        method: "POST",
        body: JSON.stringify({
          kind,
          prompt: prompt.trim(),
          duration,
          bpm,
          lyrics,
          language,
          keyscale,
        }),
      });
      onToast(kind === "music" ? "AI 配乐开始生成" : "AI 音效开始生成");
      onRefresh();
    } catch (error) {
      onToast((error as Error).message);
    } finally {
      setSubmitting(false);
    }
  }

  async function selectCandidate(path: string, candidateKind: "music" | "sfx") {
    try {
      await api(`/api/projects/${projectId}/audio/select`, {
        method: "POST",
        body: JSON.stringify({ path, kind: candidateKind }),
      });
      onToast(candidateKind === "music" ? "已选为配乐" : "已选为音效");
      onRefresh();
    } catch (error) {
      onToast((error as Error).message);
    }
  }

  const busy = submitting || !!job;

  return (
    <div className="panel" style={{ marginBottom: 14 }}>
      <div className="panel-head">
        <h3>AI 配乐 / 音效</h3>
        <span className="muted">
          {status?.engine || "ACE-Step 1.5"} · {busy ? "生成中…" : status?.available ? "已就绪" : "未就绪"}
        </span>
        <button className="btn small" type="button" onClick={() => void loadStatus()}>
          重新检测
        </button>
      </div>
      <p className="muted">
        本地 ACE-Step 1.5 生成，免费；首次会加载模型。配乐会循环铺满全片，音效会叠加在口播下方。
      </p>
      {status && !status.available && (
        <div className="callout">
          {status.message}
          {status.missing?.length ? `（缺少：${status.missing.join("、")}）` : ""}
          {!!status.missing?.length && <button className="btn small" type="button"
            disabled={submitting || isActiveJob(download) || !status.downloadable} onClick={() => void downloadModels()}>下载模型</button>}
        </div>
      )}

      {job && <JobProgress job={job} onRefresh={onRefresh} onToast={onToast} />}
      {download && <JobProgress job={download} onRefresh={() => void loadStatus()} onToast={onToast} />}
      <div className="form-row">
        <div>
          <label className="field-label">类型</label>
          <select
            value={kind}
            onChange={(event) => {
              const value = event.target.value as "music" | "sfx";
              setKind(value);
              setDuration(value === "music" ? 30 : 5);
              if (value === "sfx") setLyrics("");
            }}
          >
            <option value="music">配乐</option>
            <option value="sfx">音效</option>
          </select>
        </div>
        <div>
          <label className="field-label">时长（秒）</label>
          <input
            type="number"
            min={2}
            max={300}
            value={duration}
            onChange={(event) => setDuration(Number(event.target.value || 10))}
          />
        </div>
        <div>
          <label className="field-label">BPM</label>
          <input
            type="number"
            min={10}
            max={300}
            value={bpm}
            disabled={kind === "sfx"}
            onChange={(event) => setBpm(Number(event.target.value || 90))}
          />
        </div>
      </div>

      <label className="field-label">{kind === "music" ? "音乐描述" : "音效描述"}</label>
      <textarea
        rows={3}
        value={prompt}
        onChange={(event) => setPrompt(event.target.value)}
        placeholder={
          kind === "music"
            ? "例如：cinematic ambient, cold synth drone, distant pulse, sparse piano, dark space, instrumental"
            : "例如：deep space whoosh, metallic hull creak, low rumble, no music"
        }
      />

      {kind === "music" && (
        <>
          <label className="field-label">歌词（可选，纯音乐留空）</label>
          <textarea rows={3} value={lyrics} onChange={(event) => setLyrics(event.target.value)} />
          <div className="form-row">
            <div>
              <label className="field-label">语言</label>
              <select value={language} onChange={(event) => setLanguage(event.target.value)}>
                <option value="en">English</option>
                <option value="zh">中文</option>
                <option value="unknown">纯音乐 / 无语言</option>
              </select>
            </div>
            <div>
              <label className="field-label">调性</label>
              <select value={keyscale} onChange={(event) => setKeyscale(event.target.value)}>
                <option>A minor</option>
                <option>E minor</option>
                <option>C minor</option>
                <option>C major</option>
                <option>G major</option>
              </select>
            </div>
          </div>
        </>
      )}

      <div className="row" style={{ marginTop: 8 }}>
        <button
          className="btn primary"
          type="button"
          disabled={busy || !status?.available}
          onClick={() => void generate()}
        >
          {busy ? "生成中…" : kind === "music" ? "生成配乐" : "生成音效"}
        </button>
        <span className="hint">
          {busy
            ? "首次生成会加载模型，可能需要几分钟；完成后自动出现在下方。"
            : status?.message || ""}
        </span>
      </div>

      <div className="row audio-upload">
        <label>上传{kind === "music" ? "配乐" : "音效"}
          <input type="file" accept="audio/*" disabled={busy} onChange={(event) => {
            void upload(event.target.files?.[0]); event.target.value = "";
          }} />
        </label>
      </div>
      <div className="tts-candidates">
        {candidates.error && <p className="callout warn" role="alert">{candidates.error}</p>}
        {candidates.value?.candidates.length === 0 && <div className="muted">还没有候选音频。</div>}
        {candidates.value?.candidates.map((candidate) => {
          const selected = (candidate.kind === "music" ? data.project.music : data.project.sfx) === candidate.path;
          return (
            <div className={`tts-candidate${selected ? " selected" : ""}`} key={candidate.path}>
              <div className="tts-meta">
                <strong>
                  {candidate.kind === "music" ? "配乐" : "音效"} · {candidate.engine}
                </strong>
                {[candidate.duration ? `${Number(candidate.duration).toFixed(1)} 秒` : "", candidate.bpm ? `${candidate.bpm} BPM` : ""].filter(Boolean).join(" · ")}
                <br />
                {candidate.created_at}
              </div>
              <audio controls preload="none" src={fileUrl(projectId, candidate.path)} />
              <button
                className="btn small"
                type="button"
                disabled={selected}
                onClick={() => void selectCandidate(candidate.path, candidate.kind)}
              >
                {selected ? "已选用" : "用这条"}
              </button>
            </div>
          );
        })}
      </div>
    </div>
  );
}
