import { useEffect, useRef, useState } from "react";
import { api, fileUrl } from "../api";
import AudioStudioPanel from "../components/AudioStudioPanel";
import JobProgress, { isActiveJob } from "../components/JobProgress";
import { useResource } from "../resource";
import type { Job, ProjectData, TTSCandidate, VoiceOption } from "../types";

interface Props {
  projectId: string;
  data: ProjectData;
  refreshKey: number;
  onRefresh: () => void;
  onToast: (message: string) => void;
}

export default function VoiceoverPage({ projectId, data, refreshKey, onRefresh, onToast }: Props) {
  const project = data.project;
  const base = `/api/projects/${encodeURIComponent(projectId)}`;
  const voiceStatus = useResource<{ voices: VoiceOption[]; engine: string; provider: string; online: boolean; privacy: string }>("/api/tts/status", refreshKey);
  const voiceJobs = data.active_jobs.filter((job) => ["tts", "transcribe", "voiceover_plan"].includes(job.kind) && isActiveJob(job));
  const jobKey = voiceJobs.map((job) => job.id).join(",");
  const playbacks = useResource<{ candidates: TTSCandidate[] }>(`${base}/tts/candidates`, `${jobKey}:${refreshKey}`);
  const voices = voiceStatus.value?.voices || [];
  const engine = voiceStatus.value?.engine || voiceStatus.error || "正在检测语音引擎…";
  const [checked, setChecked] = useState<Record<string, boolean>>({});
  const [draftText, setText] = useState<string>();
  const text = draftText ?? project.transcript ?? "";
  const [rate, setRate] = useState("+0%");
  const [generating, setGenerating] = useState(false);
  const [recordStatus, setRecordStatus] = useState("未开始");
  const recorderRef = useRef<MediaRecorder | null>(null);
  const streamRef = useRef<MediaStream>(null);
  const mountedRef = useRef(false);
  const openingRef = useRef(false);
  const fileRef = useRef<HTMLInputElement | null>(null);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      const recorder = recorderRef.current;
      if (recorder) {
        recorder.ondataavailable = null;
        recorder.onstop = null;
        if (recorder.state !== "inactive") recorder.stop();
      }
      streamRef.current?.getTracks().forEach((track) => track.stop());
    };
  }, []);

  const candidates = playbacks.value?.candidates || [];
  const segments = project.segments || project.transcript_segments || [];

  async function setLanguage(language: string) {
    try {
      await api(base, { method: "PATCH", body: JSON.stringify({ rev: data.rev, language }) });
      onRefresh();
    } catch (error) {
      onToast((error as Error).message);
    }
  }

  async function fillFromCopy() {
    try {
      if (!data.copy_path) throw new Error("文案阶段完成后，可以从文案填入");
      const response = await fetch(fileUrl(projectId, data.copy_path));
      if (!response.ok) throw new Error("还没有 06_脚本/文案.md，先运行文案阶段或直接输入");
      setText((await response.text()).trim());
      onToast("已填入文案.md");
    } catch (error) {
      onToast((error as Error).message);
    }
  }

  async function generate() {
    const body = text.trim();
    if (!body) {
      onToast("先输入要读的文字");
      return;
    }
    const selected = voices.filter((voice, index) => checked[voice.id] ?? index < 3).map((voice) => voice.id);
    if (!selected.length) {
      onToast("至少勾选一个声音");
      return;
    }
    setGenerating(true);
    try {
      await api<{ job: Job }>(
        `/api/projects/${projectId}/tts/generate`,
        {
          method: "POST",
          body: JSON.stringify({ text: body, voices: selected, rate }),
        },
      );
      onToast("已提交语音生成任务");
      onRefresh();
    } catch (error) {
      onToast((error as Error).message);
    } finally {
      setGenerating(false);
    }
  }

  async function selectCandidate(path: string) {
    try {
      await api(`/api/projects/${projectId}/voiceover/select`, {
        method: "POST",
        body: JSON.stringify({ path }),
      });
      onToast("已选为口播");
      onRefresh();
    } catch (error) {
      onToast((error as Error).message);
    }
  }

  async function uploadAudio(file: File) {
    const form = new FormData();
    form.append("file", file);
    form.append("kind", "voiceover");
    try {
      await api(`/api/projects/${projectId}/upload`, { method: "POST", body: form });
      if (fileRef.current) fileRef.current.value = "";
      onToast("音频已上传，开始转写");
      await api(`/api/projects/${projectId}/transcribe`, { method: "POST" });
      onRefresh();
      return true;
    } catch (error) {
      onToast((error as Error).message);
      onRefresh();
      return false;
    }
  }

  async function toggleRecord() {
    const recorder = recorderRef.current;
    if (recorder && recorder.state === "recording") {
      recorder.stop();
      return;
    }
    if (openingRef.current) return;
    openingRef.current = true;
    try {
      const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
      if (!mountedRef.current) {
        stream.getTracks().forEach((track) => track.stop());
        return;
      }
      streamRef.current = stream;
      const chunks: Blob[] = [];
      const nextRecorder = new MediaRecorder(stream);
      recorderRef.current = nextRecorder;
      nextRecorder.ondataavailable = (event) => {
        if (event.data.size) chunks.push(event.data);
      };
      nextRecorder.onstop = async () => {
        stream.getTracks().forEach((track) => track.stop());
        streamRef.current = null;
        if (!mountedRef.current) return;
        const type = nextRecorder.mimeType || "audio/webm";
        const extension = type.includes("ogg") ? "ogg" : type.includes("mp4") ? "m4a" : "webm";
        const file = new File(chunks, `口播_录制.${extension}`, { type });
        setRecordStatus("录音完成，上传中…");
        const uploaded = await uploadAudio(file);
        if (mountedRef.current) setRecordStatus(uploaded ? "已上传" : "上传或转写提交失败");
      };
      nextRecorder.start();
      setRecordStatus("正在录音…");
    } catch (error) {
      streamRef.current?.getTracks().forEach((track) => track.stop());
      streamRef.current = null;
      onToast(`无法打开麦克风：${(error as Error).message}`);
    } finally {
      openingRef.current = false;
    }
  }

  async function transcribe() {
    try {
      await api(`/api/projects/${projectId}/transcribe`, { method: "POST" });
      onToast("正在转写，首次会下载模型");
      onRefresh();
    } catch (error) {
      onToast((error as Error).message);
    }
  }

  async function makePlan() {
    try {
      const estimate = await api<{ images: number; videos: number }>(`${base}/voiceover-plan`, {
        method: "POST", body: JSON.stringify({ confirm: false }),
      });
      if (!window.confirm(`更新分镜将使约 ${estimate.images} 张图片和 ${estimate.videos} 条视频片段过期。继续吗？`)) return;
      await api(`${base}/voiceover-plan`, { method: "POST", body: JSON.stringify({ confirm: true }) });
      onToast("正在按口播拆分镜");
      onRefresh();
    } catch (error) {
      onToast((error as Error).message);
    }
  }

  const recording = recorderRef.current?.state === "recording";

  return (
    <>
      {voiceJobs.map((job) => <JobProgress key={job.id} job={job} onRefresh={onRefresh} onToast={onToast} />)}
      <div className="panel" style={{ marginBottom: 14 }}>
        <div className="panel-head">
          <h3>AI 生成口播</h3>
          <span className="muted">{engine}</span>
        </div>
        {voiceStatus.value && <p className={voiceStatus.value.online ? "callout warn" : "hint"}>{voiceStatus.value.privacy}</p>}
        {playbacks.error && <p className="callout warn" role="alert">{playbacks.error}</p>}
        <p className="muted">输入要读的文字，勾选几个声音，生成后试听并挑一条作为口播；选好后可以继续转写、按口播分镜。</p>
        <textarea
          rows={4}
          value={text}
          onChange={(event) => setText(event.target.value)}
          placeholder="输入口播文案，或者点「从文案.md 填入」…"
        />
        <div className="voice-options">
          {voices.map((voice, index) => (
            <label className="voice-option" key={voice.id}>
              <input
                type="checkbox"
                checked={checked[voice.id] ?? index < 3}
                onChange={(event) =>
                  setChecked((previous) => ({ ...previous, [voice.id]: event.target.checked }))
                }
              />
              <span>
                <b>{voice.name}</b> · {voice.gender}
                <span className="v-desc">{voice.desc}</span>
              </span>
            </label>
          ))}
        </div>
        <div className="row" style={{ marginTop: 8 }}>
          <button className="btn small" type="button" onClick={() => void fillFromCopy()}>
            从文案.md 填入
          </button>
          <select value={rate} onChange={(event) => setRate(event.target.value)} style={{ maxWidth: 120 }}>
            <option value="-10%">慢速</option>
            <option value="+0%">正常</option>
            <option value="+10%">稍快</option>
          </select>
          <button className="btn primary" type="button" disabled={generating || voiceJobs.length > 0} onClick={() => void generate()}>
            {generating ? "生成中…" : "生成试听"}
          </button>
        </div>
        <div className="tts-candidates">
          {!candidates.length && (
            <div className="muted" style={{ fontSize: 11.5 }}>
              还没有 AI 语音，生成后会出现在这里。
            </div>
          )}
          {candidates.map((candidate) => {
            const selected = project.voiceover === candidate.path;
            return (
              <div className={`tts-candidate${selected ? " selected" : ""}`} key={candidate.path}>
                <div className="tts-meta">
                  <strong>{candidate.voice_name}</strong>
                  {candidate.voice_desc}
                  <br />
                  {candidate.engine} · {candidate.created_at}
                </div>
                <audio controls preload="none" src={fileUrl(projectId, candidate.path)} />
                <button
                  className="btn small"
                  type="button"
                  disabled={selected}
                  onClick={() => void selectCandidate(candidate.path)}
                >
                  {selected ? "已选用" : "用这条"}
                </button>
              </div>
            );
          })}
        </div>
      </div>

      <AudioStudioPanel projectId={projectId} data={data} refreshKey={refreshKey} onRefresh={onRefresh} onToast={onToast} />

      <div className="two-col">
        <div className="panel">
          <div className="panel-head">
            <h3>1. 录一段口播</h3>
          </div>
          <div className="recorder">
            <button className="btn" type="button" onClick={() => void toggleRecord()}>
              {recording ? "停止录音" : "开始录音"}
            </button>
            <span className="muted">{recordStatus}</span>
          </div>
          <div className="divider">或上传音频 / 视频</div>
          <input
            ref={fileRef}
            type="file"
            accept="audio/*,video/*"
            onChange={(event) => {
              const file = event.target.files?.[0];
              setRecordStatus(file ? `已选择：${file.name}` : "未开始");
            }}
          />
          <button
            className="btn primary"
            type="button"
            onClick={() => {
              const file = fileRef.current?.files?.[0];
              if (file) void uploadAudio(file);
              else onToast("先选一个音频文件");
            }}
          >
            上传并转写
          </button>
          <p className="hint">音频只保存在本地 04_声音/声音样本/。首次转写会下载 Whisper 模型。</p>
        </div>

        <div className="panel">
          <div className="panel-head">
            <h3>2. 转写与分镜</h3>
          </div>
          <div className="muted">
            {project.voiceover
              ? `口播文件：${project.voiceover}${project.transcript ? " · 已转写" : " · 未转写"}`
              : "还没有上传口播。"}
          </div>
          <label className="voice-language">转写语言<select value={project.language || "zh"} onChange={(e) => void setLanguage(e.target.value)}>
            <option value="zh">中文</option><option value="en">英语</option><option value="ja">日语</option><option value="auto">自动识别</option>
          </select></label>
          {project.voiceover && <audio key={project.voiceover} src={fileUrl(projectId, project.voiceover)} controls preload="metadata" />}
          <pre className="transcript">{project.transcript || "（转写结果会显示在这里）"}</pre>
          <div className="row">
            <button className="btn" type="button" disabled={!project.voiceover || !!voiceJobs.length} onClick={() => void transcribe()}>
              重新转写
            </button>
            <button className="btn primary" type="button" disabled={!project.transcript || !!voiceJobs.length} onClick={() => void makePlan()}>
              按口播生成分镜
            </button>
          </div>
        </div>
      </div>

      <div className="panel" style={{ marginTop: 14 }}>
        <div className="panel-head">
          <h3>3. 口播段落</h3>
        </div>
        <div className="segment-list">
          {!segments.length && <div className="muted">还没有转写段落。</div>}
          {segments.map((segment, index) => (
            <div className="segment" key={`${segment.start}-${index}`}>
              <span className="time">
                {Number(segment.start).toFixed(1)}–{Number(segment.end).toFixed(1)}s
              </span>
              <span>{segment.text}</span>
            </div>
          ))}
        </div>
      </div>
    </>
  );
}
