import type { CheckRow, ProjectNavigate, StageCheck } from "../types";

const STATES: Record<string, [string, string]> = {
  ready: ["✓", "已就绪"], ok: ["✓", "已就绪"], passed: ["✓", "已就绪"],
  missing: ["×", "缺少素材"], stale: ["↻", "旧版本"], blocked: ["!", "已阻塞"],
  invalid: ["!", "文件无效"], waiting: ["…", "等待中"], skipped: ["–", "已跳过"],
};

function CheckItem({ row, navigate }: { row: CheckRow; navigate: ProjectNavigate }) {
  const [icon, status] = STATES[row.status] || (row.ok ? STATES.ready : STATES.missing);
  return <li className={`stage-check-row ${row.ok ? "ok" : "bad"}`} data-status={row.status}>
    <span className="ico" aria-hidden>{icon}</span>
    <span className="check-text">
      <strong>{row.label}</strong> <span className="status-text"> · {status}</span>
      {row.detail && <span className="check-detail">{row.detail}</span>}
    </span>
    {!row.ok && row.action && <button className="btn small" type="button"
      onClick={() => navigate(row.action!.tab, row.action!.shot_id ||
        (row.action!.tab === "images" && typeof row.object === "string" ? row.object : undefined))}>
      {row.action.label || (row.action.tab === "images" ? "定位图片任务" : row.action.shot_id ? `定位 ${row.action.shot_id}` : "定位问题")}
    </button>}
  </li>;
}

export default function StageChecklist({ check, navigate }: { check: StageCheck; navigate: ProjectNavigate }) {
  return <div className="stage-check">
    <div className="stage-check-head"><h4>本阶段检查</h4></div>
    <ul className="requirement-list">
      {check.requirements.map((row, index) => <CheckItem key={row.id || `${index}:${row.label}`} row={row} navigate={navigate} />)}
    </ul>
  </div>;
}
