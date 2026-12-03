import { useSyncExternalStore } from "react";

export type FieldValue = string | number | boolean | null;
export type FieldValues = Record<string, FieldValue | undefined>;

interface Edit {
  before: FieldValue;
  after: FieldValue;
}

export interface Draft {
  rev: number;
  edits: Record<string, Edit>;
}

export const fieldValue = (value: unknown): FieldValue =>
  typeof value === "string" || typeof value === "number" || typeof value === "boolean" ? value : null;

export function editField(draft: Draft | undefined, rev: number, server: FieldValues, field: string, value: FieldValue, submitted?: Draft): Draft | undefined {
  const edits = { ...draft?.edits };
  const before = edits[field] ? edits[field].before : fieldValue(server[field]);
  if (value === fieldValue(server[field]) && (!submitted?.edits[field] || submitted.edits[field].after === value)) delete edits[field];
  else edits[field] = { before, after: value };
  return Object.keys(edits).length ? { rev: draft?.rev ?? rev, edits } : undefined;
}

export function conflictFields(draft: Draft | undefined, server: FieldValues): string[] {
  return Object.entries(draft?.edits || {}).flatMap(([field, edit]) => {
    const actual = fieldValue(server[field]);
    return actual !== edit.before && actual !== edit.after ? [field] : [];
  });
}

export function draftPatch(draft: Draft | undefined): Record<string, FieldValue> {
  return Object.fromEntries(Object.entries(draft?.edits || {}).map(([field, edit]) => [field, edit.after]));
}

export function rebaseDraft(draft: Draft | undefined, rev: number, server: FieldValues): Draft | undefined {
  const edits = Object.fromEntries(Object.entries(draft?.edits || {}).flatMap(([field, edit]) => {
    const before = fieldValue(server[field]);
    return before === edit.after ? [] : [[field, { before, after: edit.after }]];
  }));
  return Object.keys(edits).length ? { rev, edits } : undefined;
}

export function confirmSubmission(current: Draft | undefined, submitted: Draft, rev: number, server?: FieldValues): Draft | undefined {
  const edits = Object.fromEntries(Object.entries(current?.edits || {}).flatMap(([field, edit]) => {
    const sent = submitted.edits[field];
    if (sent?.after === edit.after) return [];
    const before = sent ? fieldValue(server ? server[field] : sent.after) : edit.before;
    return before === edit.after ? [] : [[field, { before, after: edit.after }]];
  }));
  return Object.keys(edits).length ? { rev, edits } : undefined;
}

const listeners = new Set<() => void>();
const memory = new Map<string, string>();
const subscribe = (listener: () => void) => {
  listeners.add(listener);
  return () => { listeners.delete(listener); };
};

function snapshot(key: string): string {
  if (memory.has(key)) return memory.get(key) || "";
  try {
    return sessionStorage.getItem(key) || "";
  } catch {
    return "";
  }
}

function decode(value: string): Draft | undefined {
  try {
    const draft = JSON.parse(value) as Draft | undefined;
    if (draft && Number.isInteger(draft.rev) && draft.edits && typeof draft.edits === "object") return draft;
  } catch {
    // Empty or expired browser cache.
  }
}

export function useDraft(scope: string) {
  const key = `studio:draft:v1:${scope}`;
  const value = useSyncExternalStore(subscribe, () => snapshot(key));
  function update(next: (current: Draft | undefined) => Draft | undefined) {
    const draft = next(decode(snapshot(key)));
    const serialized = draft ? JSON.stringify(draft) : "";
    memory.set(key, serialized);
    try {
      if (serialized) sessionStorage.setItem(key, serialized);
      else sessionStorage.removeItem(key);
    } catch {
      // In-memory fallback when browser storage is unavailable.
    }
    listeners.forEach((notify) => notify());
  }
  return { draft: decode(value), update };
}
