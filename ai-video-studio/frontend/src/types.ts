export interface Caps {
  needs_first_frame: boolean;
  needs_last_frame: boolean;
  uses_prompt: boolean;
  duration_range: [number, number];
  exact_duration: boolean;
  cost_per_sec: number;
  needs_shot_mapping: boolean;
  resolution_note: string;
}

export interface Provider {
  id: string;
  name: string;
  short?: string;
  desc?: string;
  cost_label?: string;
  kind?: string;
  available: boolean;
  status_message?: string;
  caps?: Caps;
}

export interface Health {
  ok: boolean;
  claude?: { available?: boolean; message?: string; model?: string; bin?: string };
  codex?: { quota_blocked?: boolean; quota_message?: string; exists?: boolean };
  comfyui?: { available?: boolean; message?: string };
  whisper?: { installed?: boolean; model?: string };
  chat_model?: string;
  has_chat_key?: boolean;
  ffmpeg?: { available?: boolean; path?: string };
  video_providers: Provider[];
  warnings?: string[];
}

export interface ProjectRow {
  id: string;
  title: string;
  stage: string;
  stage_status: string;
  folder?: string;
  updated_at?: string;
  duration?: number;
  aspect?: string;
}

export interface ChatMessage {
  id: number;
  ts?: string;
  role: string;
  content: string;
  kind?: string;
  provider?: string;
  cost?: number;
}

export interface StudioEvent {
  id: number;
  ts?: string;
  message: string;
}

export interface Stage {
  id: string;
  name: string;
  desc: string;
}

export type ProjectTab = "director" | "shots" | "videos" | "voiceover" | "images" | "files" | "settings" | "sop";
export type ProjectNavigate = (tab: ProjectTab, targetId?: string) => void;

export interface CheckAction {
  tab: ProjectTab;
  shot_id?: string;
  label?: string;
}

export interface CheckRow {
  id: string;
  object: string | Record<string, unknown>;
  status: string;
  action?: CheckAction | null;
  label: string;
  ok: boolean;
  detail?: string;
}

export interface StageCheck {
  ok: boolean;
  blocking: boolean;
  missing: string[];
  requirements: CheckRow[];
  stale: boolean;
}

export interface FileRow {
  path: string;
  name: string;
  size: number;
  kind: string;
  mtime: string;
}

export interface FileListing {
  dir: string;
  dirs: Pick<FileRow, "path" | "name">[];
  files: FileRow[];
}

export interface Job {
  id: string;
  kind: string;
  status: string;
  stage?: string;
  project_id?: string | null;
  label?: string;
  progress: number;
  created_at?: string;
  started_at?: string | null;
  finished_at?: string | null;
  updated_at?: string | null;
  cancel_requested?: boolean;
  active?: boolean;
  resumable?: boolean;
  shot_id?: string | null;
  task_id?: string | null;
  previous_job_id?: string | null;
  root_job_id?: string | null;
  attempt_no?: number;
  message?: string;
  error?: string;
  result?: unknown;
}

export interface ImageCandidate {
  candidate_id: number;
  path: string;
  name: string;
  source: "scan" | "codex";
  created_at: string;
  bytes: number;
  job_id?: string | null;
  execution_id?: string | null;
}

export interface ImageTask {
  id: string;
  status?: string;
  kind?: string;
  path?: string;
  target?: string;
  ready?: boolean;
  pending_dir?: string;
  shot_id?: string;
  candidates?: ImageCandidate[];
  bound_candidate_id?: number;
  job_id?: string | null;
  execution_id?: string | null;
  prompt?: string;
  last_error?: string;
  error?: string;
}

export interface TTSCandidate {
  voice_id: string;
  voice_name: string;
  voice_desc: string;
  engine: string;
  path: string;
  bytes: number;
  created_at: string;
  text_preview: string;
}

export interface TranscriptSegment {
  start: number;
  end: number;
  text: string;
}

export interface AudioCandidate {
  id: string | number;
  kind: "music" | "sfx";
  engine: string;
  prompt?: string;
  lyrics?: string;
  duration?: number;
  bpm?: number;
  path: string;
  bytes?: number;
  created_at?: string;
  seed?: number;
}

export type BudgetMode = "free_only" | "limited" | "unlimited" | "legacy_unlimited";

export interface Billing {
  mode: BudgetMode;
  budget: number;
  spent: number;
  reserved: number;
  pending_reconciliation: number;
  estimated_incurred?: number;
  available: number | null;
}

export interface Execution {
  provider?: string;
  route?: string;
  routes?: string[];
  message?: string;
  [key: string]: unknown;
}

export interface SeedanceQuote {
  quote_id: string;
  model: string;
  duration?: number;
  estimated_cost: number;
  project_id?: string | null;
  over_budget?: boolean;
  unresolved_order_ids?: string[];
  recovery_order_ids?: string[];
}

export interface Quote {
  provider_name?: string;
  quote_id?: string;
  total: number;
  paid: boolean;
  budget?: number;
  spent?: number;
  reserved?: number;
  pending_reconciliation?: number;
  estimated_incurred?: number;
  available?: number | null;
  budget_mode?: BudgetMode;
  over_budget?: boolean;
  unresolved_order_ids?: string[];
  recovery_order_ids?: string[];
  items?: { id: string; duration: number; cost?: number; quote?: { estimated_cost?: number }; execution?: Execution | Execution[] }[];
}

export interface Pending {
  type?: string;
  stage?: string;
  question?: string;
  quote?: Quote;
  task_ids?: string[];
  error?: string;
  shots?: { id: string; duration: number; min: number; max: number }[];
  diff?: number;
}

export interface BlenderShot {
  blend?: string;
  camera?: string;
  frames_dir?: string;
  start?: number;
}

export interface Shot {
  id: string;
  duration: number;
  scene: string;
  movement_type?: string;
  prompt?: string;
  [key: string]: unknown;
}

export interface Project {
  id: string;
  title: string;
  idea?: string;
  duration: number;
  aspect: string;
  budget: number;
  budget_mode?: BudgetMode;
  fps?: number;
  fit?: string;
  language?: string;
  style?: string;
  stage: string;
  stage_status: string;
  pending?: Pending | null;
  video_provider?: string;
  director_provider?: string;
  folder?: string;
  cost?: number;
  video_spent?: number;
  last_provider?: string;
  transcript?: string;
  segments?: TranscriptSegment[];
  transcript_segments?: TranscriptSegment[];
  voiceover?: string;
  music?: string;
  sfx?: string;
  blender_shots?: Record<string, BlenderShot>;
  route_overrides?: Record<string, string>;
  av_policy?: string;
  mix?: { voice?: number; music?: number; sfx?: number; ducking?: boolean };
}

export interface LastIds {
  chat: number;
  events: number;
}

export interface MigrationWarning {
  path: string;
  reason: string;
  row?: number | string;
  line?: number;
}

export interface DeliveryIssue {
  code: string;
  message: string;
  severity: string;
  confirmed?: { reason: string; at: string };
  shot_id?: string;
  shot_ids?: string[];
  action?: CheckAction | null;
}

export interface Delivery {
  status: string;
  issues: DeliveryIssue[];
  version?: string;
  report_path?: string | null;
  collage_path?: string | null;
}

export interface Summary {
  project: Project;
  rev: number;
  stages: Stage[];
  stage_index: number;
  shot_count: number;
  checks: Record<string, StageCheck>;
  stale: string[] | Record<string, boolean>;
  active_jobs: Job[];
  last_ids: LastIds;
  final_path?: string | null;
  copy_path?: string | null;
  expert_mode: boolean;
  delivery?: Delivery;
  billing?: Billing;
}

export interface ProjectData extends Summary {
  chat: ChatMessage[];
  events: StudioEvent[];
}

export interface VoiceOption {
  id: string;
  name: string;
  desc: string;
  gender: string;
}
