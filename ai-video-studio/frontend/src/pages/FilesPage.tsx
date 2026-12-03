import { useEffect, useState } from "react";
import { fileUrl } from "../api";
import { renderMarkdown } from "../markdown";
import { useResource } from "../resource";
import type { FileListing, FileRow, ProjectData } from "../types";

const TEXT = /\.(md|markdown|txt|json|srt|py|js|css|html|toml|yml|yaml|log)$/i;

function fmtSize(bytes: number): string {
  if (bytes >= 1048576) return `${(bytes / 1048576).toFixed(1)} MB`;
  if (bytes >= 1024) return `${(bytes / 1024).toFixed(0)} KB`;
  return `${bytes} B`;
}

function FileViewer({ projectId, file }: { projectId: string; file: FileRow }) {
  const url = fileUrl(projectId, file.path);
  const [text, setText] = useState<string>();
  const [error, setError] = useState("");
  useEffect(() => {
    if (!TEXT.test(file.path)) return;
    const controller = new AbortController();
    fetch(url, { signal: controller.signal }).then((response) => {
      if (!response.ok) throw new Error(`读取失败 ${response.status}`);
      return response.text();
    }).then(setText).catch((reason: Error) => {
      if (!controller.signal.aborted) setError(reason.message);
    });
    return () => controller.abort();
  }, [url, file.path]);

  if (error) return <p role="alert">{error}</p>;
  if (TEXT.test(file.path) && text == null) return <div className="muted">加载中…</div>;
  if (/\.(png|jpe?g|webp|gif)$/i.test(file.path)) return <img src={url} alt={file.name} />;
  if (/\.(mp4|webm|mov)$/i.test(file.path)) return <video controls playsInline preload="metadata" src={url} />;
  if (/\.(mp3|wav|m4a|ogg|flac|aac)$/i.test(file.path)) return <audio controls preload="metadata" src={url} />;
  if (/\.(md|markdown)$/i.test(file.path)) return <article className="markdown-body" dangerouslySetInnerHTML={{ __html: renderMarkdown(text || "", { projectId, path: file.path }) }} />;
  if (TEXT.test(file.path)) return <pre className="doc-pre">{text?.slice(0, 300000)}</pre>;
  return <div className="muted">请下载文件查看内容。</div>;
}

export default function FilesPage({ projectId, data, refreshKey, onRefresh, initialDir }: {
  projectId: string; data: ProjectData; refreshKey: number; onRefresh: () => void; initialDir?: string;
}) {
  const storageKey = `studio:selected-file:${projectId}`;
  const [selectedPath, setSelectedPath] = useState(() => sessionStorage.getItem(storageKey) || "");
  const [dir, setDir] = useState(() => initialDir ?? selectedPath.split("/").slice(0, -1).join("/"));
  const { value, error } = useResource<FileListing>(`/api/projects/${encodeURIComponent(projectId)}/files?dir=${encodeURIComponent(dir)}`,
    `${data.rev}:${data.last_ids.events}:${refreshKey}`);
  const selected = value?.files.find((file) => file.path === selectedPath);
  const parts = dir.split("/").filter(Boolean);

  return (
    <section>
      <div className="section-head"><h2>项目文件</h2><button className="btn" type="button" onClick={onRefresh}>刷新</button></div>
      <nav className="row file-crumbs" aria-label="当前目录">
        <button className="btn small" type="button" onClick={() => setDir("")}>项目根目录</button>
        {parts.map((part, index) => {
          const path = parts.slice(0, index + 1).join("/");
          return <button className="btn small" type="button" key={path} onClick={() => setDir(path)}>{part}</button>;
        })}
      </nav>
      {error && <p className="callout warn" role="alert">{error}</p>}
      <div className="files-layout">
        <div className="file-list">
          {!error && !value && <p className="muted">正在读取目录…</p>}
          {value && !value.files.length && !value.dirs.length && <p className="muted">这个目录是空的。</p>}
          {value?.dirs.map((folder) => <div className="file-row" key={folder.path}>
            <button className="inline-link" type="button" onClick={() => setDir(folder.path)}>{folder.name} /</button>
          </div>)}
          {value?.files.map((file) => <div className={`file-row${selectedPath === file.path ? " active" : ""}`} key={file.path}>
            <button className="inline-link" type="button" onClick={() => {
              setSelectedPath(file.path);
              sessionStorage.setItem(storageKey, file.path);
            }}>{file.name}</button>
            <span className="size">{fmtSize(file.size)}</span>
          </div>)}
        </div>
        <div className="file-viewer">
          {selected && <div className="file-viewer-head"><strong>{selected.path}</strong>
            <a className="btn small" href={fileUrl(projectId, selected.path, true)}>下载</a></div>}
          <div className="file-viewer-body">
            {selected ? <FileViewer key={`${selected.path}:${selected.mtime}`} projectId={projectId} file={selected} />
              : <div className="file-viewer-empty">点击左侧文件查看内容</div>}
          </div>
        </div>
      </div>
    </section>
  );
}
