import { useCallback, useEffect, useRef, useState } from "react";
import { api, ApiError, fileUrl } from "./api";
import ExecutionPanel from "./components/ExecutionPanel";
import { ExecutionContext } from "./executionContext";
import type { ExecutionTarget } from "./execution";
import { renderMarkdown } from "./markdown";
import { FALLBACK_PROVIDERS } from "./providers";
import { useProjectLogs, useProjectSummary } from "./projectSync";
import type { Health, MigrationWarning, ProjectNavigate, ProjectRow, ProjectTab } from "./types";
import DirectorPage from "./pages/DirectorPage";
import FilesPage from "./pages/FilesPage";
import ImageQueuePage from "./pages/ImageQueuePage";
import SettingsPage from "./pages/SettingsPage";
import ShotEditor from "./pages/ShotEditor";
import SopPage from "./pages/SopPage";
import VideoPreviewPage from "./pages/VideoPreviewPage";
import VoiceoverPage from "./pages/VoiceoverPage";
import NewProjectModal from "./components/NewProjectModal";

const TABS: { id: ProjectTab; label: string }[] = [
  { id: "director", label: "导演台" },
  { id: "shots", label: "分镜编辑" },
  { id: "videos", label: "视频预览" },
  { id: "voiceover", label: "口播通道" },
  { id: "images", label: "图片队列" },
  { id: "files", label: "项目文件" },
  { id: "settings", label: "设置与状态" },
  { id: "sop", label: "SOP 手册" },
];

const LAST_PROJECT = "ai-video-studio-v2:last";

function errorMessage(error: ApiError) {
  if (error.status === 0) return "后端未连接。请检查工作台服务是否正在运行。";
  if (error.status === 404) return "项目不存在或已经移走。请选择其他项目，或重试读取。";
  if (error.status >= 500) return `后端发生错误（${error.status}）。${error.message}`;
  return error.message;
}

export default function App() {
  const [health, setHealth] = useState<Health | null>(null);
  const [projects, setProjects] = useState<ProjectRow[]>([]);
  const [migrationWarnings, setMigrationWarnings] = useState<MigrationWarning[]>([]);
  const [listError, setListError] = useState<ApiError>();
  const [projectId, setProjectId] = useState("");
  const [execution, setExecution] = useState<ExecutionTarget>();
  const [lastProject, setLastProject] = useState(() => localStorage.getItem(LAST_PROJECT) || "");
  const [tab, setTab] = useState<ProjectTab>("director");
  const [focusShot, setFocusShot] = useState<string>();
  const [toast, setToast] = useState("");
  const [showNew, setShowNew] = useState(false);
  const [videoPath, setVideoPath] = useState("");
  const [doc, setDoc] = useState<{ path: string; text: string } | null>(null);
  const [retry, setRetry] = useState(0);
  const toastTimer = useRef<number | undefined>(undefined);
  const docRequest = useRef<AbortController>(null);
  const { summary, error } = useProjectSummary(projectId, retry);
  const logs = useProjectLogs(tab === "director" ? projectId : "", summary?.last_ids);
  const data = summary ? { ...summary, ...logs } : undefined;

  const showToast = useCallback((message: string) => {
    setToast(message);
    window.clearTimeout(toastTimer.current);
    toastTimer.current = window.setTimeout(() => setToast(""), 5000);
  }, []);

  useEffect(() => () => {
    window.clearTimeout(toastTimer.current);
    docRequest.current?.abort();
  }, []);

  const loadHealth = useCallback(async () => {
    try {
      setHealth(await api<Health>("/api/health"));
    } catch {
      setHealth(null);
    }
  }, []);

  const loadProjects = useCallback(async () => {
    try {
      const result = await api<{ projects: ProjectRow[]; migration_warnings?: MigrationWarning[] }>("/api/projects");
      setProjects(result.projects);
      setMigrationWarnings(result.migration_warnings || []);
      setListError(undefined);
    } catch (error) {
      if (error instanceof ApiError) setListError(error);
    }
  }, []);

  useEffect(() => {
    void loadHealth();
    void loadProjects();
    const timer = window.setInterval(() => void loadHealth(), 30000);
    return () => window.clearInterval(timer);
  }, [loadHealth, loadProjects]);

  const refresh = useCallback(() => {
    setRetry((value) => value + 1);
    void loadHealth();
  }, [loadHealth]);

  const navigate: ProjectNavigate = (nextTab, shotId) => {
    setFocusShot(shotId);
    setTab(nextTab);
  };

  function selectProject(id: string) {
    setExecution(undefined);
    setFocusShot(undefined);
    docRequest.current?.abort();
    setProjectId(id);
    setDoc(null);
    setVideoPath("");
    if (id) {
      localStorage.setItem(LAST_PROJECT, id);
      setLastProject(id);
    }
  }

  async function openDoc(path: string) {
    if (!projectId) return;
    docRequest.current?.abort();
    const controller = new AbortController();
    docRequest.current = controller;
    try {
      const response = await fetch(fileUrl(projectId, path), { signal: controller.signal });
      if (!response.ok) throw new Error("读取失败 " + response.status);
      const text = await response.text();
      if (!controller.signal.aborted) setDoc({ path, text });
    } catch (error) {
      if (!controller.signal.aborted) showToast((error as Error).message);
    }
  }

  const directorOk = !!(health?.claude?.available || health?.has_chat_key);
  const providers = health?.video_providers?.length ? health.video_providers : FALLBACK_PROVIDERS;
  const projectTab = tab !== "settings" && tab !== "sop";
  const visibleError = projectTab ? (projectId ? error : listError) : undefined;
  const pageProps = data && { projectId, data, refreshKey: retry, onRefresh: refresh, onToast: showToast };

  return (
    <ExecutionContext.Provider value={setExecution}>
    <div className="app">
      <header className="topbar">
        <div className="brand">
          <div className="brand-mark">▶</div>
          <div><h1>AI 视频制作工作台</h1><p>导演 · 分镜 · 首尾帧 · 口播 · 视频</p></div>
        </div>
        <div className="topbar-actions">
          <select value={projectId} onChange={(event) => selectProject(event.target.value)} aria-label="选择项目">
            <option value="">选择项目…</option>
            {projects.map((project) => (
              <option key={project.id} value={project.id}>{project.title} · {project.stage || "—"}</option>
            ))}
          </select>
          <button className="btn small" type="button" onClick={() => setShowNew(true)}>+ 新建项目</button>
          <span className={`health-dot ${health ? (directorOk ? "ok" : "bad") : ""}`}
            title={health ? (directorOk ? "服务可用" : "导演通道不可用") : "后端未连接"} />
        </div>
      </header>

      <nav className="tabs">
        {TABS.map((item) => (
          <button key={item.id} className={`tab${tab === item.id ? " active" : ""}`}
            type="button" onClick={() => navigate(item.id)}>{item.label}</button>
        ))}
      </nav>

      <main className="view">
        {visibleError && (
          <div className="callout warn" role="alert">
            <p>{errorMessage(visibleError)}</p>
            <button className="btn" type="button" onClick={() => { void loadProjects(); refresh(); }}>重试</button>
          </div>
        )}

        {projectTab && !projectId && !!migrationWarnings.length && <div className="callout warn" role="status">
          <h3>旧项目导入提醒</h3>
          <ul>{migrationWarnings.map((warning, index) => <li key={index}>
            {warning.path} · {warning.reason}
          </li>)}</ul>
        </div>}

        {projectTab && !projectId && (
          <section className="empty">
            <div className="empty-inner">
              <h2>选择一个项目开始</h2>
              {projects.length > 0 && (
                <div className="project-picker">
                  {projects.map((project) => (
                    <button className="btn" type="button" key={project.id} onClick={() => selectProject(project.id)}>
                      {project.title}{project.id === lastProject ? " · 上次打开" : ""}
                    </button>
                  ))}
                </div>
              )}
              <button className="btn primary" type="button" onClick={() => setShowNew(true)}>新建项目</button>
            </div>
          </section>
        )}

        {projectTab && projectId && !data && !visibleError && <div className="v2-loading">正在读取项目…</div>}

        {visibleError?.status !== 404 && pageProps && (
          <div key={projectId}>
            {tab === "director" && <DirectorPage {...pageProps} health={health} onOpenVideo={setVideoPath}
              onOpenDoc={openDoc} onNavigate={navigate} />}
            {tab === "shots" && <ShotEditor {...pageProps} focusShot={focusShot} />}
            {tab === "voiceover" && <VoiceoverPage {...pageProps} />}
            {tab === "images" && <ImageQueuePage {...pageProps} health={health} focusShot={focusShot} />}
            {tab === "videos" && <VideoPreviewPage {...pageProps} focusShot={focusShot} onNavigate={navigate} onOpenDoc={openDoc} onOpenVideo={setVideoPath} />}
            {tab === "files" && <FilesPage {...pageProps} key={focusShot || ""} initialDir={focusShot} />}
          </div>
        )}

        {tab === "settings" && <SettingsPage key={projectId} projectId={projectId} data={data} health={health}
          refreshKey={retry} onRefresh={refresh} onToast={showToast} onNavigate={navigate} focusSection={focusShot} />}
        {tab === "sop" && <SopPage />}
      </main>

      {showNew && (
        <NewProjectModal providers={providers} onClose={() => setShowNew(false)}
          onSettings={() => { setShowNew(false); setTab("settings"); }}
          onCreated={(project) => {
            setShowNew(false);
            void loadProjects();
            selectProject(project.id);
            setTab("director");
            showToast("项目已创建");
          }}
          onToast={showToast}
        />
      )}

      {videoPath && (
        <div className="modal" onClick={() => setVideoPath("")}>
          <div className="modal-card preview-card" onClick={(event) => event.stopPropagation()}>
            <div className="panel-head">
              <h3>{videoPath}</h3>
              <button className="icon-btn" type="button" onClick={() => setVideoPath("")} aria-label="关闭视频">×</button>
            </div>
            <div className="preview-body">
              <video src={fileUrl(projectId, videoPath)} controls autoPlay playsInline preload="metadata" />
              <div className="preview-actions"><a className="btn" href={fileUrl(projectId, videoPath, true)}>下载视频</a></div>
            </div>
          </div>
        </div>
      )}

      {doc && (
        <div className="modal" onClick={() => setDoc(null)}>
          <div className="modal-card preview-card" onClick={(event) => event.stopPropagation()}>
            <div className="panel-head">
              <h3>{doc.path}</h3>
              <button className="icon-btn" type="button" onClick={() => setDoc(null)} aria-label="关闭文档">×</button>
            </div>
            <div className="doc-modal-body">
              <article className="markdown-body" onClick={(event) => {
                const href = (event.target as HTMLElement).closest("a")?.getAttribute("href");
                const shot = href?.match(/^#shot-(S\d+)$/)?.[1];
                if (shot) {
                  event.preventDefault();
                  setDoc(null);
                  navigate("videos", shot);
                }
              }} dangerouslySetInnerHTML={{ __html: renderMarkdown(doc.text, { projectId, path: doc.path }) }} />
            </div>
          </div>
        </div>
      )}

      {execution && <ExecutionPanel key={JSON.stringify(execution)} projectId={projectId} stages={data?.stages || []}
        target={execution} refreshKey={`${data?.rev || 0}:${data?.last_ids.events || 0}:${retry}`}
        onClose={() => setExecution(undefined)} onFolder={(path) => { setExecution(undefined); navigate("files", path); }}
        onRefresh={refresh} />}
      <div className={`toast${toast ? " show" : ""}`} role="status">{toast}</div>
    </div>
    </ExecutionContext.Provider>
  );
}
