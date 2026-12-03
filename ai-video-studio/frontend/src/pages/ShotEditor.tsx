import { useEffect, useRef, useState, type FormEvent } from "react";
import { api, fileUrl } from "../api";
import DraftConflict from "../components/DraftConflict";
import { confirmSubmission, conflictFields, draftPatch, editField, rebaseDraft, useDraft,
  type Draft, type FieldValue, type FieldValues } from "../drafts";
import { useResource } from "../resource";
import { useShotFocus } from "../shotFocus";
import type { BlenderShot, ProjectData, Shot } from "../types";

interface ShotsResponse {
  shots: Shot[];
  rev: number;
  md_changed: boolean;
  generated_version?: string | number;
  route_overrides?: Record<string, string>;
  blender_shots?: Record<string, BlenderShot>;
}

interface ImportPreview {
  rev: number;
  file_hash: string;
  diff: { id: string; field: string; before: unknown; after: unknown }[];
}

const MOVEMENT = [
  ["static", "固定"], ["push_in", "推近"], ["pull_out", "拉远"], ["pan_left", "左摇"],
  ["pan_right", "右摇"], ["pan_up", "上摇 / 仰拍"], ["top_down", "俯拍"], ["follow", "跟随"],
];

const LABELS: Record<string, string> = {
  duration: "时长", movement_type: "运镜", prompt: "提示词", route: "方案 C 路由",
  scene: "场景", blend: ".blend 路径", camera: "相机", start: "起始帧", frames_dir: "已渲染帧目录",
};

const shotFields = ["duration", "movement_type", "prompt"] as const;
const mappingFields = ["blend", "camera", "start", "frames_dir"] as const;
const keyFor = (id: string, field: string) => `${id}:${field}`;

function snapshot(value: ShotsResponse, project: ProjectData["project"]): FieldValues {
  const fields: FieldValues = {};
  for (const shot of value.shots) {
    fields[keyFor(shot.id, "duration")] = String(shot.duration);
    fields[keyFor(shot.id, "movement_type")] = shot.movement_type || "static";
    fields[keyFor(shot.id, "prompt")] = shot.prompt || "";
    fields[keyFor(shot.id, "route")] = (value.route_overrides ?? project.route_overrides)?.[shot.id] || "";
    const mapping = (value.blender_shots ?? project.blender_shots)?.[shot.id];
    for (const field of mappingFields) fields[keyFor(shot.id, field)] = String(mapping?.[field] ?? "");
  }
  return fields;
}

function payload(value: ShotsResponse, project: ProjectData["project"], submitted: Draft, fields: FieldValues) {
  const patch = draftPatch(submitted);
  const route_overrides = { ...(value.route_overrides ?? project.route_overrides) };
  const blender_shots = { ...(value.blender_shots ?? project.blender_shots) };
  const shots = value.shots.map((row) => {
    const shot = { ...row };
    for (const field of shotFields) {
      const next = patch[keyFor(row.id, field)];
      if (next != null) Object.assign(shot, { [field]: field === "duration" ? Number(next) : next });
    }
    const route = patch[keyFor(row.id, "route")];
    if (route != null) {
      if (route) route_overrides[row.id] = String(route);
      else delete route_overrides[row.id];
    }
    if (mappingFields.some((field) => keyFor(row.id, field) in patch)) {
      const mapping = { ...blender_shots[row.id] };
      for (const field of mappingFields) {
        const next = patch[keyFor(row.id, field)] ?? fields[keyFor(row.id, field)];
        if (next === "" || next == null) delete mapping[field];
        else Object.assign(mapping, { [field]: field === "start" ? Number(next) : next });
      }
      if (Object.keys(mapping).length) blender_shots[row.id] = mapping;
      else delete blender_shots[row.id];
    }
    return shot;
  });
  return { shots, route_overrides, blender_shots, rev: submitted.rev };
}

function formatDiff(value: unknown) {
  return value == null ? "—" : typeof value === "object" ? JSON.stringify(value) : String(value);
}

export default function ShotEditor({ projectId, data, refreshKey, onRefresh, onToast, focusShot }: {
  projectId: string;
  data: ProjectData;
  refreshKey: number;
  onRefresh: () => void;
  onToast: (message: string) => void;
  focusShot?: string;
}) {
  const base = `/api/projects/${encodeURIComponent(projectId)}`;
  const [reload, setReload] = useState(0);
  const { value: fetched, error } = useResource<ShotsResponse>(`${base}/shots`, `${data.rev}:${refreshKey}:${reload}`);
  const [saved, setSaved] = useState<ShotsResponse>();
  const value = saved && (!fetched || saved.rev > fetched.rev) ? saved : fetched;
  const { draft, update } = useDraft(`shots:${projectId}`);
  const submittedRef = useRef<Draft>(null);
  const [busy, setBusy] = useState(false);
  const [saveError, setSaveError] = useState("");
  const [preview, setPreview] = useState<ImportPreview>();
  const serverFields = value ? snapshot(value, data.project) : {};
  const conflicts = value ? conflictFields(draft, serverFields) : [];
  const current = { ...serverFields, ...draftPatch(draft) };
  const missingShots = Object.keys(draft?.edits || {}).some((key) => value && !Object.hasOwn(serverFields, key));
  useShotFocus("editor-shot", focusShot, !!value?.shots.length);

  useEffect(() => {
    const refresh = () => setReload((current) => current + 1);
    const interval = window.setInterval(refresh, 5000);
    window.addEventListener("focus", refresh);
    return () => {
      window.clearInterval(interval);
      window.removeEventListener("focus", refresh);
    };
  }, []);

  function edit(field: string, next: FieldValue) {
    if (!value) return;
    update((currentDraft) => editField(currentDraft, value.rev, serverFields, field, next, submittedRef.current || undefined));
  }

  function takeServer(field: string) {
    if (!value) return;
    edit(field, serverFields[field] ?? null);
  }

  async function save(event: FormEvent) {
    event.preventDefault();
    if (!draft || !value || busy || conflicts.length || missingShots) return;
    const submission = rebaseDraft(draft, value.rev, serverFields);
    if (!submission) {
      update(() => undefined);
      return;
    }
    submittedRef.current = submission;
    setBusy(true);
    setSaveError("");
    try {
      const body = payload(value, data.project, submission, serverFields);
      const result = await api<ShotsResponse>(`${base}/shots`, {
        method: "PUT", body: JSON.stringify(body),
      });
      setSaved(result);
      update((current) => confirmSubmission(current, submission, result.rev, snapshot(result, data.project)));
      onToast("已保存本次提交的分镜修改");
    } catch (error) {
      setSaveError((error as Error).message);
    } finally {
      submittedRef.current = null;
      setBusy(false);
      onRefresh();
    }
  }

  async function previewMarkdown() {
    setBusy(true);
    setSaveError("");
    try {
      setPreview(await api<ImportPreview>(`${base}/import-md/preview`));
    } catch (error) {
      setSaveError((error as Error).message);
    } finally {
      setBusy(false);
    }
  }

  async function importMarkdown() {
    if (!preview) return;
    setBusy(true);
    setSaveError("");
    try {
      await api(`${base}/import-md`, {
        method: "POST", body: JSON.stringify({ rev: preview.rev, file_hash: preview.file_hash }),
      });
      setPreview(undefined);
      onToast(draft ? "已导入。分镜草稿仍保留，请核对冲突字段。" : "已导入分镜表");
      onRefresh();
    } catch (error) {
      setSaveError((error as Error).message);
      setPreview(undefined);
      onRefresh();
    } finally {
      setBusy(false);
    }
  }

  return (
    <section className="panel shot-editor">
      <div className="panel-head">
        <h2>分镜编辑</h2>
        {value && <span className="muted">版本 {value.rev} · {value.shots.length} 个镜头</span>}
        {!!value?.shots.length && !value.md_changed && <a className="btn small"
          href={fileUrl(projectId, "01_剧情和分镜/分镜表.md", true)}>下载只读分镜表</a>}
      </div>
      {value?.md_changed && <div className="callout warn">
        文件已在外部修改，是否导入？
        <button className="btn small" type="button" disabled={busy} onClick={() => void previewMarkdown()}>预览导入差异</button>
      </div>}
      {preview && <div className="callout import-diff" aria-label="导入分镜差异">
        <h3>导入预览 · 当前版本 {preview.rev}</h3>
        <p className="hint">确认时会再次校验文件和项目版本。</p>
        <table className="editor-table"><thead><tr><th>镜头</th><th>字段</th><th>当前</th><th>文件</th></tr></thead>
          <tbody>{preview.diff.map((row, index) => <tr key={`${row.id}:${row.field}:${index}`}>
            <th scope="row">{row.id}</th><td>{LABELS[row.field] || row.field}</td>
            <td>{formatDiff(row.before)}</td><td>{formatDiff(row.after)}</td>
          </tr>)}</tbody></table>
        {!preview.diff.length && <p>文件内容与当前分镜一致。</p>}
        <div className="row">
          <button className="btn primary" type="button" disabled={busy} onClick={() => void importMarkdown()}>确认导入</button>
          <button className="btn" type="button" disabled={busy} onClick={() => setPreview(undefined)}>关闭预览</button>
        </div>
      </div>}
      {error && <div className="callout warn" role="alert">{error} <button className="btn small" type="button" onClick={onRefresh}>重试读取</button></div>}
      {saveError && <p className="callout warn" role="alert">保存或读取失败。草稿已保留。 {saveError}</p>}
      {draft && <p className="hint" role="status">分镜草稿已保留 · {Object.keys(draft.edits).length} 个修改</p>}
      {draft && !!conflicts.length && <DraftConflict fields={conflicts} draft={draft} server={serverFields}
        label={(key) => { const [id, field] = key.split(":"); return `${id} ${LABELS[field] || field}`; }}
        onUseServer={takeServer}
        onKeepDraft={() => { if (value && !missingShots) update((current) => rebaseDraft(current, value.rev, serverFields)); }} />}
      {missingShots && <p className="callout warn">有草稿镜头已从服务端移除。请在冲突处采用服务器值，再保存其余镜头。</p>}
      {!error && !value && <p>正在读取分镜…</p>}
      {value && !value.shots.length && <p>运行「分镜」阶段后，可以在此编辑镜头。</p>}
      {!!value?.shots.length && (
        <form onSubmit={save}>
          <div className="table-scroll">
            <table className="editor-table">
              <thead><tr><th>镜头</th><th>时长（秒）</th><th>运镜</th><th>视频提示词</th><th>方案 C 路由</th><th>Blender 映射</th></tr></thead>
              <tbody>{value.shots.map((shot) => {
                const k = (field: string) => keyFor(shot.id, field);
                return (
                  <tr key={shot.id} id={`editor-shot-${shot.id}`} tabIndex={-1} className={focusShot === shot.id ? "shot-focus" : ""}>
                    <th scope="row">{shot.id}<small>{shot.scene}</small></th>
                    <td><input aria-label={`${shot.id} 时长`} type="number" min={0.2} max={600} step={0.01} required
                      value={String(current[k("duration")] ?? "")} onChange={(e) => edit(k("duration"), e.target.value)} /></td>
                    <td><select aria-label={`${shot.id} 运镜`} value={String(current[k("movement_type")] || "static")}
                      onChange={(e) => edit(k("movement_type"), e.target.value)}>
                      {MOVEMENT.map(([id, label]) => <option key={id} value={id}>{label}</option>)}
                    </select></td>
                    <td><textarea aria-label={`${shot.id} 提示词`} rows={3} value={String(current[k("prompt")] ?? "")}
                      onChange={(e) => edit(k("prompt"), e.target.value)} /></td>
                    <td><select aria-label={`${shot.id} 方案 C 路由`} value={String(current[k("route")] ?? "")}
                      onChange={(e) => edit(k("route"), e.target.value)}>
                      <option value="">自动</option><option value="h3">H3</option>
                      <option value="blender25d">Blender 2.5D</option>
                    </select></td>
                    <td className="mapping-fields">{mappingFields.map((field) =>
                      <input key={field} aria-label={`${shot.id} ${LABELS[field]}`} placeholder={LABELS[field]}
                        type={field === "start" ? "number" : "text"} step={field === "start" ? 1 : undefined}
                        value={String(current[k(field)] ?? "")} onChange={(e) => edit(k(field), e.target.value)} />)}
                    </td>
                  </tr>
                );
              })}</tbody>
            </table>
          </div>
          <div className="row">
            <button className="btn primary" type="submit" disabled={busy || !draft || !!conflicts.length || missingShots}>保存分镜</button>
            <button className="btn" type="button" onClick={onRefresh}>刷新服务器版本</button>
            {draft && <button className="btn" type="button" disabled={busy} onClick={() => {
              if (window.confirm("清空此项目的分镜草稿？")) update(() => undefined);
            }}>清空草稿</button>}
          </div>
        </form>
      )}
    </section>
  );
}
