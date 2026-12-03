import { fieldValue, type Draft, type FieldValues } from "../drafts";

export default function DraftConflict({ fields, draft, server, label, onUseServer, onKeepDraft }: {
  fields: string[];
  draft: Draft;
  server: FieldValues;
  label: (field: string) => string;
  onUseServer: (field: string) => void;
  onKeepDraft: () => void;
}) {
  return (
    <div className="callout warn draft-conflict" role="alert">
      <h4>服务器与本地草稿修改了同一字段</h4>
      <ul>
        {fields.map((field) => <li key={field}>
          <strong>{label(field)}</strong>
          <span>服务器值 {String(fieldValue(server[field]) ?? "空")}</span>
          <span>草稿值 {String(draft.edits[field].after ?? "空")}</span>
          <button className="btn small" type="button" onClick={() => onUseServer(field)}>采用服务器值</button>
        </li>)}
      </ul>
      <button className="btn small" type="button" onClick={onKeepDraft}>基于最新版本保留我的修改</button>
    </div>
  );
}
