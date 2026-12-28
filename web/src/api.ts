export type Json = Record<string, any>;

export interface Project {
  id: string;
  name: string;
  path: string;
  settings: Json;
  created_at: number;
}

export interface Run {
  id: string;
  project_id: string | null;
  pipeline: string;
  status: string;
  inputs: Json;
  limits: Json;
  cost_usd: number;
  tokens_in: number;
  tokens_out: number;
  llm_calls: number;
  branch: string | null;
  workspace: string | null;
  error: string | null;
  summary: Json | null;
  created_at: number;
  started_at: number | null;
  finished_at: number | null;
  resumed_by?: string | null;
  outcome?: string | null;
}

export interface Step {
  run_id: string;
  step_id: string;
  seq: number;
  name: string;
  type: string;
  status: string;
  role: string | null;
  model: string | null;
  round: number | null;
  cost_usd: number;
  tokens_in: number;
  tokens_out: number;
  llm_calls: number;
  output_name: string | null;
  error: string | null;
  started_at: number | null;
  finished_at: number | null;
}

export interface Question {
  id: string;
  question: string;
  why: string;
  area: string;
  type: "choice" | "multi" | "text" | "number";
  options: string[];
  recommended: string;
  impact: "high" | "medium" | "low";
}

export interface QuestionRound {
  round: number;
  max_rounds: number;
  title: string;
  summary: string;
  coverage: { area: string; status: "clear" | "partial" | "open"; note?: string }[];
  questions: Question[];
}

export interface Answer {
  value?: string | string[] | number;
  delegated?: boolean;
}

export interface Approval {
  run_id: string;
  step_id: string;
  status: string;
  message: string;
  note: string | null;
  kind: "approval" | "questions";
  payload: QuestionRound | null;
  answer: { answers: Record<string, Answer>; stop: boolean; via: string } | null;
}

export interface RunDetail {
  run: Run;
  steps: Step[];
  approvals: Approval[];
  artifacts: string[];
  project: Project | null;
}

export interface ConnAuth {
  type: "none" | "api_key" | "bearer" | "basic" | "oauth2_client" | "oauth2_code";
  in?: "header" | "query";
  header?: string;
  param?: string;
  prefix?: string;
  username?: string;
  token_url?: string;
  authorize_url?: string;
  client_id?: string;
  tenant?: string;
  scopes?: string;
}

export interface Connection {
  id: string;
  name: string;
  kind: "rest" | "odata" | "graphql" | "soap";
  base_url: string;
  allowed_hosts: string[];
  env: "sandbox" | "production";
  allow_writes: boolean;
  auth: ConnAuth;
  headers: Record<string, string>;
  docs_url: string;
  notes: string;
  read_post_paths: string[];
  spec: { source: "none" | "url"; value: string };
  rate_per_min: number;
  timeout_s: number;
  redact_pii: boolean;
  secrets: Record<string, { set: boolean; hint: string }>;
  authorized?: boolean;
  token_expires_at?: number | null;
  spec_summary: { format: string; title: string; count: number; loaded_at: number } | null;
  readiness: ConnReadiness;
}

export interface ConnReadiness {
  ok: boolean;
  items: { field: string; label: string; ok: boolean }[];
  optional: { field: string; label: string; ok: boolean }[];
}

export interface ConnPreset extends Partial<Omit<Connection, "auth">> {
  preset: string;
  label: string;
  auth: ConnAuth;
}

export interface ConnectionsInfo {
  connections: Connection[];
  presets: ConnPreset[];
  kinds: string[];
  auth_types: string[];
  secret_fields: Record<string, string[]>;
  redirect_uri: string;
}

export interface HttpCall {
  id: number;
  run_id: string | null;
  step_id: string | null;
  connection: string;
  method: string;
  url: string;
  status: number | null;
  ms: number;
  is_read: number;
  error: string | null;
  ts: number;
}

export interface OvQuestion {
  id: string;
  question: string;
  options: string[];
  recommended: string;
  multiple: boolean;
  why: string;
}

export interface OvItem {
  id: number;
  kind: "user" | "assistant" | "activity" | "card" | "demo" | "shot" | "delivery" | "error" | "project" | "autonomy" | "turn"
    | "task" | "plan" | "checks" | "verify" | "job" | "closed" | "deploy" | "remote" | "recap";
  tokens?: number;
  env?: string;
  code?: number;
  tail?: string;
  what?: string;
  steps?: { name: string; ok: boolean }[];
  seconds?: number;
  closed?: boolean;
  ts: number;
  text?: string;
  queued?: boolean;
  auto?: boolean;
  tool?: string;
  target?: string;
  sub?: boolean;
  intro?: string;
  questions?: OvQuestion[];
  answered?: boolean;
  answers?: Json;
  delegated?: boolean;
  url?: string;
  file?: string;
  path?: string;
  width?: number;
  summary?: string;
  checks?: string[];
  open_points?: string[];
  branch?: string;
  demo?: string;
  spent?: number;
  name?: string;
  created?: boolean;
  mode?: string;
  note?: string;
  detail?: string | { title?: string; steps?: string[]; warnings?: string[]; args?: Json };
  turn?: OvTurn;
  // goldfish tasks, plan, checks, verification, actions
  card?: "questions" | "plan" | "action";
  run?: string;
  task?: string;
  label?: string;
  title?: string;
  status?: string;
  outcome?: string;
  cost?: number;
  merged?: boolean;
  conflict?: boolean;
  plan?: string;
  slices?: { id: string; title: string; depends: string[]; parallel: boolean }[];
  estimate_usd?: number;
  check?: { verdict: string; summary: string; must_fix: { issue: string; why: string; fix: string }[]; should_consider?: string[]; questions_for_user?: string[] };
  round?: number;
  approved?: boolean;
  action?: string;
  why?: string;
  verdict?: string;
  must_fix?: { issue: string; why: string; fix: string }[];
  blocking?: string[];
  ok?: boolean;
  head?: string;
  results?: { name: string; cmd: string; ok: boolean; seconds: number }[];
  claims?: string[];
  criteria?: string[];
  waivers?: { check: string; reason: string }[];
  verify?: { verdict: string; round: number; run: string; summary: string; blocking: string[]; items: { claim: string; status: string; evidence?: string }[] } | null;
  reviews?: string[];
  job?: string;
}

export interface OvTask {
  id: string;
  task: string;
  label: string;
  cid: string;
  title: string;
  status: string;
  outcome: string | null;
  cost: number;
  calls: number;
  tokens_in: number;
  tokens_out: number;
  started: number;
  ended: number | null;
  models: string[];
  error: string | null;
  merge: { merged: boolean; conflicts?: string[] } | null;
  factory?: boolean;
}

export interface OvEvent {
  ts: number;
  cid: string;
  title: string;
  kind: string;
  text: string;
  status?: string;
  cost?: number;
  run?: string;
}

export interface OvTaskInfo {
  name: string;
  title: string;
  purpose: string;
  when: string;
  returns: string;
  writes: boolean;
  cost: string;
  factory_only: boolean;
}

export interface OvAgent {
  type: string;
  task: string;
  model: string;
  tools: number;
  parent: string;
}

export interface OvTurn {
  n: number;
  started: number;
  ended: number;
  request: string;
  auto: boolean;
  cost: number;
  status: string;
  subtype: string;
  model: string;
  tools: Record<string, number>;
  agents: OvAgent[];
  models: Record<string, { cost: number; tokens_in: number; tokens_out: number }>;
  skills: string[];
  commits: string[];
  shortstat: string;
  api_calls?: number;
  cache_read?: number;
  cache_write?: number;
  cache_write_1h?: number;
  cid?: string;
  title?: string;
}

export interface OvActivity {
  conversations: {
    id: string;
    title: string;
    status: string;
    spent: number;
    tasks_spent: number;
    turns: number;
    tasks: number;
    actions: number;
    agents: number;
    commits: number;
    project: string | null;
    project_id: string | null;
    branch: string | null;
    demo: string | null;
    updated_at: number;
    delivered: boolean;
    waiting: boolean;
    last_delivery: { ts: number; head: string | null; verify: string | null; summary: string; waivers: number } | null;
  }[];
  turns: OvTurn[];
  tasks: OvTask[];
  errors: { ts: number; cid: string; title: string; source: string; text: string; run?: string }[];
  events: OvEvent[];
  by_model: Record<string, { cost: number; tokens_in: number; tokens_out: number; calls: number }>;
  by_agent: Record<string, number>;
  by_task: Record<string, { count: number; cost: number; failed: number }>;
  daily: { day: string; elephant: number; goldfish: number }[];
  totals: { cost: number; elephant: number; goldfish: number; turns: number; tasks: number; agents: number; calls: number; actions: number; errors: number; conversations: number; deliveries: number };
}

export interface OvConv {
  id: string;
  title: string;
  status: "idle" | "queued" | "working" | "waiting_user" | "interrupted" | "error";
  busy?: boolean;
  tasks_spent?: number;
  tasks?: { id: string; task: string; label: string; status: string; cost?: number; started: number; ended?: number; max_usd: number; merge?: { merged: boolean } | null; factory?: boolean }[];
  plan?: { status: string; round: number } | null;
  autonomy: "guided" | "delegated";
  max_usd: number;
  spent: number;
  turns: number;
  project_id: string | null;
  workspace: string | null;
  branch: string | null;
  demo: { url: string; port: number; command: string; path: string } | null;
  todos: { content: string; status: string }[];
  log?: OvTurn[];
  items: OvItem[];
  queue: string[];
  seq: number;
  updated_at: number;
  created_at: number;
  partial?: boolean;
}

export type OvSummary = Pick<OvConv, "id" | "title" | "status" | "updated_at" | "created_at" | "spent" | "max_usd" | "project_id" | "autonomy">;

export interface AsstItem {
  id: string;
  type: "user" | "assistant" | "tool" | "question" | "proposal" | "error" | "plan";
  ts: number;
  text?: string;
  model?: string;
  name?: string;
  args?: Json;
  question?: string;
  details?: string;
  options?: string[];
  allow_text?: boolean;
  answer?: string;
  kind?: "start_run" | "add_project" | "clone_repo" | "project_settings" | "open_pr" | "git_op" | "issue_comment" | "work_plan";
  title?: string;
  plan_id?: string;
  explanation?: string;
  warning?: string;
  payload?: Json;
  status?: "pending" | "running" | "done" | "rejected" | "failed" | "answered" | "skipped";
  result?: Json;
  error?: string;
  note?: string;
}

export interface AsstSession {
  id: string;
  title: string;
  created_at: number;
  updated_at: number;
  items: AsstItem[];
  busy: boolean;
  error: string | null;
  project_id?: string | null;
  model?: string | null;
  channel?: { kind: string; ref: unknown } | null;
}

export interface GhRepo {
  full_name: string;
  name: string;
  owner: string;
  private: boolean;
  description: string;
  default_branch: string;
  updated_at: string;
  html_url: string;
  language: string | null;
  stars: number;
  archived: boolean;
  fork: boolean;
  size_kb: number;
}

export interface Detection {
  components: { language: string; where: string[] }[];
  language: string | null;
  suggestions: Record<string, any>;
  evidence: string[];
  notes: string[];
  ci_files: string[];
  /** set when a small model filled what the rules could not */
  ai?: DetectionAI;
}

export interface DetectionAI {
  model: string;
  confidence: "low" | "medium" | "high";
  cost_usd: number;
  cached?: boolean;
  fields: string[];
  evidence: { field: string; file: string; why: string; found: boolean }[];
  notes: string[];
}

export interface Job {
  id: string;
  kind: "clone" | "prepare" | string;
  title: string;
  project_id: string | null;
  status: "running" | "done" | "failed" | "cancelled" | "interrupted";
  step: string | null;
  log: string[];
  error: string | null;
  result: Json | null;
  started: number;
  finished: number | null;
  meta?: string;
}

export interface PipelineInput {
  name: string;
  type?: "text" | "bool" | "int" | "select" | "connection" | "connections" | "projects";
  label?: string;
  default?: any;
  required?: boolean;
  options?: string[];
}

export interface PipelineStep {
  id: string;
  name: string;
  type: string;
  role: string | null;
  when: boolean;
  children: string[];
}

export interface Pipeline {
  name: string;
  title: string;
  description: string;
  category?: string;
  use_when?: string;
  produces?: string;
  outline?: PipelineStep[];
  skills?: string[];
  inputs: PipelineInput[];
  workspace: string;
  needs_project: boolean;
  steps: number;
  limits?: Json;
  uses?: PipelineUses;
  error?: string;
}

export interface Sweep {
  containers: { name: string; state: string; image: string; status: string }[];
  workspaces: { name: string; path: string; source: string | null; branch?: string | null; wip_commit?: string | null }[];
  images: { tag: string; size: number; created: number; keep: boolean; why: string; removed?: boolean }[];
  events_removed: number;
  jobs_removed: number;
  freed_bytes: number;
  dry: boolean;
  at: number;
}

/** What a pipeline can touch: true always, "optional" depending on a condition or input, false never. */
export type Use = boolean | "optional";
export interface PipelineUses {
  sandbox: Use;
  web: Use;
  http: Use;
  approvals: Use;
  writes_code: Use;
  llm: Use;
}

export interface FactoryEvent {
  id: number;
  run_id: string | null;
  ts: number;
  kind: string;
  step_id: string | null;
  data: Json;
}

export interface Decision {
  id: string;
  source: "run" | "plan" | "assistant";
  kind: string;
  title: string;
  text: string;
  where: string;
  options: { id: string; label: string; style: string }[];
  run_id?: string;
  plan_id?: string;
  created_at?: number;
}

export interface FactoryState {
  decisions?: number;
  spend_today: number;
  spend_month: number;
  daily_usd: number | null;
  monthly_usd: number | null;
  active_runs: string[];
  active_jobs: number;
  mock: boolean;
  keys: Record<string, boolean>;
  model_profile?: string;
  model_profile_label?: string;
  local_models?: string[];
  docker: boolean;
  node: boolean;
  skills: number;
  usage_today: Json[];
  mock_forced: boolean;
  spark: number[];
  messaging: { telegram: boolean; discord: boolean };
}

export interface LocalModel {
  name: string;
  kind: string;
  base_url: string;
  model: string;
  context: number;
  output: number;
  concurrency: number;
  timeout_s: number;
  was?: string; // the name before an edit: the server's API key follows it
  extra_body?: Json | string; // extra request fields (JSON)
  effort_default?: string;
  effort_levels?: string[];
  send_effort?: boolean;
  web_search?: boolean; // Unsloth Studio: its web search for the web_helper role
  load?: Json | string; // Unsloth Studio: load settings (JSON)
  auto_load?: boolean;
}

export interface ProbeResult {
  ok: boolean;
  message: string;
  models: string[];
  details?: Record<string, { loaded: boolean | null; context: number | null; effort_levels: string[] }>;
}

export interface LocalModels {
  items: LocalModel[];
  kinds: string[];
  defaults: Partial<LocalModel>;
  keys: Record<string, { set: boolean; hint: string; name: string }>;
}

/** One role's settings in a model template. */
export interface RoleSettings {
  model: string;
  fallback?: string[];
  light?: string;
  escalate?: string[];
  params?: { reasoning_effort?: string };
  max_tokens?: number;
}

export interface ModelTemplate {
  id: string;
  label: string;
  description: string;
  builtin: boolean;
  problems: string[];
  roles: Record<string, RoleSettings>;
  default: RoleSettings | string | null;
  effective: Record<string, string>;
  changed: string[];
}

export interface EvalScenario {
  id: string;
  app: string;
  target: string | null;
  budget: number;
  minutes: number;
  expect: string[];
  request: string;
}

export interface EvalScenarioResult {
  id: string;
  outcome?: string;
  ok?: boolean;
  cost?: number;
  minutes?: number;
  verify_rounds?: number;
  plan_rounds?: number;
  turns?: number;
  api_calls?: number;
  trials?: number;
  trials_ok?: number;
  questions?: number;
  cost_overseer?: number;
  cost_tasks?: number;
  cache_read?: number;
  cache_write?: number;
  tasks?: Record<string, number>;
  by_role?: Record<string, { cost: number; tokens_in: number; tokens_out: number }>;
  error?: string;
  expect_skipped?: string[];
  delta?: { cost: number; minutes: number; verify_rounds: number; turns: number; ok_before?: boolean };
}

export interface EvalRun {
  id: string;
  started: number;
  ended: number | null;
  simulate: boolean;
  template: string;
  status: string;
  totals: { scenarios?: number; ok?: number; cost?: number; minutes?: number; verify_rounds?: number };
  scenarios: EvalScenarioResult[];
}

export interface Schedule {
  id: string;
  project_id: string;
  pipeline: string;
  inputs: Record<string, unknown>;
  label: string;
  at: string;
  days: number[];
  max_usd: number;
  batch: boolean;
  enabled: boolean;
  created: number;
  next: number | null;
  when: string;
  last: { at: number; run?: string; why?: string; error?: string; skipped?: string } | null;
}

export interface GhAppStatus {
  connected: boolean;
  pending?: boolean;
  app: { slug: string; name: string; owner: string; html_url: string } | null;
  user?: string | null;
  expires?: number;
  refresh_expires?: number;
  error?: string;
  install_url?: string;
  needs_login?: boolean;
}

export interface ModelTemplates {
  active: string;
  roles: string[];
  efforts: string[];
  templates: ModelTemplate[];
  servers: Record<string, string>;
  known_models: string[];
  created?: string;
}

export interface KeyStatus {
  name: string;
  label: string;
  provider: string;
  group: "llm" | "search" | "code" | "messaging";
  url: string;
  set: boolean;
  source: "app" | "env" | null;
  hint: string;
  verifiable: boolean;
  server?: string; // the key of a local model server
}

export interface Prefs {
  mock: boolean | null;
  base_url: string;
  notify: {
    events: Record<string, boolean>;
    include_details: boolean;
    skip_mock: boolean;
    live: boolean;
    quiet_when_panel: boolean;
  };
  telegram: {
    enabled: boolean;
    chats: { id: number; title: string; added_at: number }[];
    assistant?: boolean;
    digest?: { enabled: boolean; hour: number; summary?: boolean };
    voice?: boolean;
  };
  discord: { enabled: boolean };
}

export interface PrefsInfo {
  prefs: Prefs;
  mock_forced: boolean;
  mock: boolean;
  data_dir: string;
  config_dir: string;
  token: boolean;
  docker: boolean;
  node: boolean;
  tools: Record<string, boolean>;
}

export interface Messaging {
  prefs: Prefs;
  telegram: {
    configured: boolean;
    enabled: boolean;
    running: boolean;
    error: string | null;
    username: string | null;
    last_poll: number | null;
    chats: { id: number; title: string; added_at: number }[];
    pairing: { code: string; expires_in: number } | null;
  };
  discord: { configured: boolean; enabled: boolean };
}

export type Metric = "cost" | "calls" | "tokens";

export interface Inflight {
  id: string;
  run_id: string;
  step_id: string | null;
  role: string;
  model: string;
  started: number;
  est_usd: number;
}

export interface Metrics {
  now: number;
  start: number;
  bucket: number;
  n: number;
  providers: string[];
  series: Record<string, Record<Metric, number[]>>;
  mock_calls: number;
  total_calls: number;
  today: Record<string, { cost: number; calls: number; tokens: number; mock: number }>;
  inflight: Inflight[];
  running_steps: (Step & { pipeline: string })[];
}

export interface Skill {
  name: string;
  description: string;
  dir: string;
  source: string;
  files: string[];
  chars: number;
  plugin: string;
  user_only: boolean;
}

const token = new URLSearchParams(location.search).get("token") || localStorage.getItem("factoryToken") || "";
if (token) localStorage.setItem("factoryToken", token);

function headers(extra: Json = {}): HeadersInit {
  return token ? { ...extra, Authorization: `Bearer ${token}` } : extra;
}

async function req<T>(method: string, path: string, body?: unknown, text = false): Promise<T> {
  const r = await fetch(path, {
    method,
    headers: headers(body !== undefined ? { "Content-Type": "application/json" } : {}),
    body: body !== undefined ? JSON.stringify(body) : undefined,
  });
  if (!r.ok) {
    let msg = `${r.status} ${r.statusText}`;
    let code = "";
    try {
      const j = await r.json();
      if (j.detail && typeof j.detail === "object" && j.detail.message) {
        msg = String(j.detail.message);
        code = String(j.detail.code || "");
      } else msg = typeof j.detail === "string" ? j.detail : JSON.stringify(j.detail);
    } catch {
      /* not json */
    }
    throw Object.assign(new Error(msg), { code });
  }
  return (text ? r.text() : r.json()) as Promise<T>;
}

export interface Followups {
  issue?: {
    number: number;
    available: boolean;
    reason: string | null;
    posted: { url: string; at: number } | null;
    text: string;
    owner?: string;
    repo?: string;
  } | null;
  pr: {
    available: boolean;
    reason: string | null;
    pr: { number: number; url: string; state: string; draft: boolean } | null;
    owner?: string;
    repo?: string;
    branch?: string;
    commits?: number;
    title?: string;
    body?: string;
  };
  detect: {
    branch: string;
    suggestions: Record<string, any>;
    evidence: string[];
    notes: string[];
    build_files: string[];
    applied: boolean;
  } | null;
  commits: number | null;
  build_files: string[];
  preview: { status: "ready" | "failed" | "stopped"; url?: string; job_id?: string; until?: number; error?: string; command?: string; source?: string } | null;
  preview_plan: PreviewPlan | null;
  ci?: { state: string; branch: string; sha: string; runs: CiRun[] } | null;
  branch?: { state: string; overlaps: { branch: string; files: string[]; count: number }[]; behind?: number; open: number; limit: number } | null;
}

export interface PreviewPlan {
  available: boolean;
  reason?: string;
  command?: string;
  port?: number;
  source?: string;
  ref?: string;
}

export interface SpecEntry {
  dir: string;
  title: string;
  branch: string | null;
  tasks_open: number;
  tasks_done: number;
}

export interface PlanStep {
  id: string;
  title: string;
  pipeline: string;
  project_id: string | null;
  inputs: Record<string, unknown>;
  depends_on: string[];
  status: string;
  run_id: string | null;
  cost: number;
  added_by: string;
  why: string;
  note: string;
  max_usd: number | null;
}

export interface Plan {
  id: string;
  title: string;
  goal: string;
  status: string;
  origin: string;
  project_id: string | null;
  steps: PlanStep[];
  spent: number;
  max_usd: number;
  max_runs: number;
  max_hours: number;
  max_added: number;
  added: number;
  deadline: number;
  created_at: number;
  simulate: boolean;
  approval_policy?: string;
  supervised: boolean;
  question: { text: string; options: string[]; step_id?: string } | null;
  log: { at: number; kind: string; text: string; step_id?: string; run_id?: string }[];
}

export const api = {
  ovList: () => req<OvSummary[]>("GET", "/api/ov"),
  ovActivity: (f: { cid?: string; project?: string; since?: number } = {}) =>
    req<OvActivity>("GET", `/api/ov-activity?${new URLSearchParams(Object.entries(f).filter(([, v]) => v).map(([k, v]) => [k, String(v)])).toString()}`),
  ovReport: (kind: "stato" | "errori" | "oggi") => req<{ kind: string; text: string }>("GET", `/api/ov-report/${kind}`),
  docker: () => req<DockerInfo>("GET", "/api/docker"),
  ovLive: () =>
    req<{ id: string; title: string; status: string; spent: number; since: number; demo: string | null; doing: string; tasks: { id: string; task: string; label: string; started: number }[] }[]>("GET", "/api/ov-live"),
  ovTasks: () => req<OvTaskInfo[]>("GET", "/api/ov-tasks"),
  ovDecide: (id: string, card: number, approve: boolean, note = "") => req<OvConv>("POST", `/api/ov/${id}/decide`, { card, approve, note }),
  ovClose: (id: string, card: number, note = "") => req<OvConv>("POST", `/api/ov/${id}/close`, { card, note }),
  ovNew: (text: string, max_usd?: number) => req<OvConv>("POST", "/api/ov", { text, max_usd }),
  ovGet: (id: string, after = 0) => req<OvConv>("GET", `/api/ov/${id}?after=${after}`),
  ovSend: (id: string, text: string) => req<OvConv>("POST", `/api/ov/${id}/message`, { text }),
  ovAnswer: (id: string, card: number, answers: Json, delegate: boolean, note: string) =>
    req<OvConv>("POST", `/api/ov/${id}/answer`, { card, answers, delegate, note }),
  ovStop: (id: string) => req<OvConv>("POST", `/api/ov/${id}/stop`),
  ovSettings: (id: string, body: { title?: string; autonomy?: string; max_usd?: number }) => req<OvConv>("PUT", `/api/ov/${id}/settings`, body),
  ovDemoRestart: (id: string) => req<OvConv>("POST", `/api/ov/${id}/demo/restart`),
  ovDelete: (id: string) => req<Json>("DELETE", `/api/ov/${id}`),
  ovShot: (id: string, name: string) => `/api/ov/${id}/shots/${name}${token ? `?token=${encodeURIComponent(token)}` : ""}`,
  plans: () => req<Plan[]>("GET", "/api/plans"),
  plan: (id: string) => req<Plan>("GET", `/api/plans/${id}`),
  planControl: (id: string, action: "pause" | "resume" | "stop") => req<Plan>("POST", `/api/plans/${id}/control`, { action }),
  planAnswer: (id: string, text: string) => req<Plan>("POST", `/api/plans/${id}/answer`, { text }),
  planRetry: (id: string, step: string) => req<Plan>("POST", `/api/plans/${id}/steps/${step}/retry`),
  planStep: (id: string, step: string, approve: boolean) => req<Plan>("POST", `/api/plans/${id}/steps/${step}`, { approve }),
  followups: (id: string) => req<Followups>("GET", `/api/runs/${id}/followups`),
  openPr: (id: string, draft: boolean) => req<Job>("POST", `/api/runs/${id}/pr`, { draft }),
  commentIssue: (id: string) => req<Job>("POST", `/api/runs/${id}/issue-comment`),
  applyFollowup: (id: string, prepare: boolean) => req<Json>("POST", `/api/runs/${id}/followups/apply`, { prepare }),
  projectSpecs: (pid: string) => req<SpecEntry[]>("GET", `/api/projects/${pid}/specs`),
  state: () => req<FactoryState>("GET", "/api/state"),
  projects: () => req<Project[]>("GET", "/api/projects"),
  addProject: (name: string, path: string) => req<Project>("POST", "/api/projects", { name, path, settings: {} }),
  saveProjectSettings: (id: string, settings: Json) =>
    req<Project>("PUT", `/api/projects/${id}/settings`, { settings }),
  deleteProject: (id: string, purge = false) => req<Json>("DELETE", `/api/projects/${id}${purge ? "?purge=true" : ""}`),
  knowledge: (id: string) => req<{ dir: string; files: string[] }>("GET", `/api/projects/${id}/knowledge`),
  knowledgeFile: (id: string, path: string) =>
    req<string>("GET", `/api/projects/${id}/knowledge/file?path=${encodeURIComponent(path)}`, undefined, true),
  pipelines: () => req<Pipeline[]>("GET", "/api/pipelines"),
  pipelineSource: (name: string) => req<string>("GET", `/api/pipelines/${name}`, undefined, true),
  skills: () => req<Skill[]>("GET", "/api/skills"),
  runs: () => req<Run[]>("GET", "/api/runs?limit=200"),
  run: (id: string) => req<RunDetail>("GET", `/api/runs/${id}`),
  runEvents: (id: string) => req<FactoryEvent[]>("GET", `/api/runs/${id}/events`),
  artifact: (id: string, name: string) =>
    req<string>("GET", `/api/runs/${id}/artifacts/${encodeURIComponent(name)}`, undefined, true),
  createDemo: () => req<Project>("POST", "/api/demo"),
  /** Starts a run; past the project's open-branch limit it asks once whether to start anyway. */
  startRun: async (body: { project_id: string | null; pipeline: string; inputs: Json; limits: Json; simulate?: boolean }) => {
    try {
      return await req<{ id: string }>("POST", "/api/runs", body);
    } catch (e) {
      if ((e as { code?: string }).code !== "branch_limit") throw e;
      if (!confirm(`${(e as Error).message}\n\nAvviare comunque un altro branch?`)) throw new Error("Avvio annullato: troppi branch aperti");
      return await req<{ id: string }>("POST", "/api/runs", { ...body, allow_extra_branch: true });
    }
  },
  ci: (pid: string) => req<CiOverview>("GET", `/api/projects/${pid}/ci`),
  ciFailure: (pid: string, run?: number, branch?: string) =>
    req<CiFailure>("GET", `/api/projects/${pid}/ci/failure?` + new URLSearchParams({ ...(run ? { run: String(run) } : {}), ...(branch ? { branch } : {}) })),
  gitStatus: (pid: string) => req<GitStatus>("GET", `/api/projects/${pid}/git`),
  gitPlan: (pid: string, op: string, args: Json) => req<GitPlan>("POST", `/api/projects/${pid}/git/plan`, { op, args }),
  gitRun: (pid: string, op: string, args: Json) => req<Job>("POST", `/api/projects/${pid}/git/run`, { op, args }),
  branches: (pid: string) => req<BranchOverview>("GET", `/api/projects/${pid}/branches`),
  issues: (pid: string, state = "open", q = "") =>
    req<IssueList>("GET", `/api/projects/${pid}/issues?state=${state}&q=${encodeURIComponent(q)}`),
  refreshBranches: (pid: string) => req<Job>("POST", `/api/projects/${pid}/branches/refresh`),
  deleteBranches: (pid: string, names: string[], remote: boolean) =>
    req<{ deleted: { deleted: string; restore: string; remote_deleted?: boolean; remote_error?: string }[]; errors: { branch: string; error: string }[] }>(
      "POST",
      `/api/projects/${pid}/branches/delete`,
      { names, remote },
    ),
  cancel: (id: string) => req<Json>("POST", `/api/runs/${id}/cancel`),
  resume: (id: string, limits: Json = {}) => req<{ id: string }>("POST", `/api/runs/${id}/resume`, { limits }),
  rerun: (id: string, limits: Json = {}) => req<{ id: string }>("POST", `/api/runs/${id}/rerun`, { limits }),
  decide: (id: string, step_id: string, decision: "approve" | "reject", note?: string) =>
    req<Json>("POST", `/api/runs/${id}/decide`, { step_id, decision, note }),
  presence: () => req<Json>("POST", "/api/presence"),
  answer: (id: string, step_id: string, answers: Record<string, Answer>, stop: boolean, note?: string) =>
    req<Json>("POST", `/api/runs/${id}/answer`, { step_id, answers, stop, note }),
  config: (name: string) => req<{ yaml: string; data: Json }>("GET", `/api/config/${name}`),
  saveConfig: (name: string, yaml: string) => req<{ yaml: string; data: Json }>("PUT", `/api/config/${name}`, { yaml }),
  keys: () => req<KeyStatus[]>("GET", "/api/settings/keys"),
  setKey: (name: string, value: string | null) => req<KeyStatus[]>("PUT", `/api/settings/keys/${name}`, { value }),
  verifyKey: (name: string) => req<{ ok: boolean; message: string }>("POST", `/api/settings/keys/${name}/verify`),
  prefs: () => req<PrefsInfo>("GET", "/api/settings/prefs"),
  savePrefs: (prefs: Json) => req<PrefsInfo>("PUT", "/api/settings/prefs", { prefs }),
  messaging: () => req<Messaging>("GET", "/api/messaging"),
  pairTelegram: () => req<{ code: string; expires_in: number; username: string | null }>("POST", "/api/messaging/telegram/pair"),
  unpairTelegram: (id: number) => req<Messaging>("DELETE", `/api/messaging/telegram/chats/${id}`),
  testMessage: () => req<{ results: Record<string, boolean> }>("POST", "/api/messaging/test"),
  metrics: (minutes: number, bucket: number) => req<Metrics>("GET", `/api/metrics?minutes=${minutes}&bucket=${bucket}`),
  asstSessions: () => req<{ id: string; title: string; updated_at: number; busy: number }[]>("GET", "/api/assistant/sessions"),
  asstNew: () => req<AsstSession>("POST", "/api/assistant/sessions"),
  runPreview: (rid: string) => req<Json>("POST", `/api/runs/${rid}/preview`),
  projectPreviewPlan: (pid: string) => req<PreviewPlan>("GET", `/api/projects/${pid}/preview`),
  projectPreview: (pid: string) => req<Json>("POST", `/api/projects/${pid}/preview`),
  asstModels: () => req<string[]>("GET", "/api/assistant/models"),
  asstContext: (id: string, ctx: { project_id?: string; model?: string }) =>
    req<AsstSession>("PUT", `/api/assistant/sessions/${id}/context`, ctx),
  asstGet: (id: string) => req<AsstSession>("GET", `/api/assistant/sessions/${id}`),
  asstDelete: (id: string) => req<Json>("DELETE", `/api/assistant/sessions/${id}`),
  asstSend: (id: string, text: string) => req<AsstSession>("POST", `/api/assistant/sessions/${id}/messages`, { text }),
  asstCard: (id: string, card: string, body: { action: string; value?: string; payload?: Json; note?: string }) =>
    req<AsstSession>("POST", `/api/assistant/sessions/${id}/cards/${card}`, body),
  githubMe: () => req<{ connected: boolean; user: Json | null; app?: GhAppStatus; via?: string | null }>("GET", "/api/github/me"),
  githubAppStart: (org = "") => req<{ action: string; manifest: string }>("POST", "/api/github/app/start", { org }),
  githubAppLogin: () => req<{ url: string }>("POST", "/api/github/app/login"),
  githubAppDisconnect: () => req<{ ok: boolean; settings_url?: string }>("DELETE", "/api/github/app"),
  githubRepos: (q = "") => req<GhRepo[]>("GET", `/api/github/repos?q=${encodeURIComponent(q)}`),
  githubSearch: (q: string) => req<GhRepo[]>("GET", `/api/github/search?q=${encodeURIComponent(q)}`),
  detectProject: (pid: string) => req<Detection>("GET", `/api/projects/${pid}/detect`),
  projectEnv: (pid: string) => req<{ found: EnvSpec; confirmed: EnvSpec | null }>("GET", `/api/projects/${pid}/environment`),
  confirmEnv: (pid: string, commit: boolean) =>
    req<{ confirmed: EnvSpec; job?: Job }>("POST", `/api/projects/${pid}/environment`, { commit }),
  forgetEnv: (pid: string) => req<Json>("DELETE", `/api/projects/${pid}/environment`),
  demoEnvs: () => req<DemoEnv[]>("GET", "/api/demoenvs"),
  saveDemoEnv: (e: Partial<DemoEnv>) => req<DemoEnv>("POST", "/api/demoenvs", e),
  deleteDemoEnv: (id: string) => req<Json>("DELETE", `/api/demoenvs/${id}`),
  demoEnvOp: (id: string, op: "key" | "scan" | "pin" | "test") => req<Json>("POST", `/api/demoenvs/${id}/${op}`),
  projectDeploy: (pid: string) => req<DeployInfo>("GET", `/api/projects/${pid}/deploy`),
  setDeploy: (pid: string, type: string, why: string) => req<Json>("POST", `/api/projects/${pid}/deploy`, { type, why }),
  deployTrial: (pid: string) => req<Job>("POST", `/api/projects/${pid}/deploy/trial`),
  detectAi: (pid: string) => req<Job>("POST", `/api/projects/${pid}/detect/ai`),
  prepareProject: (pid: string) => req<Job>("POST", `/api/projects/${pid}/prepare`),
  decisions: () => req<{ items: Decision[]; count: number }>("GET", "/api/decisions"),
  decideAny: (id: string, body: { option: string; note?: string; value?: string }) => req<Json>("POST", `/api/decisions/${id}`, body),
  repairProject: (pid: string) => req<Job>("POST", `/api/projects/${pid}/repair`),
  clone: (source: string, name?: string, branch?: string) => req<Job>("POST", "/api/github/clone", { source, name, branch }),
  job: (id: string) => req<Job>("GET", `/api/jobs/${id}`),
  jobs: (q: { project_id?: string; active?: boolean; limit?: number } = {}) =>
    req<Job[]>(
      "GET",
      `/api/jobs?${new URLSearchParams(Object.entries(q).filter(([, v]) => v !== undefined).map(([k, v]) => [k, String(v)])).toString()}`,
    ),
  cancelJob: (id: string) => req<Json>("POST", `/api/jobs/${id}/cancel`),
  schedules: () => req<{ schedules: Schedule[]; pipelines: string[] }>("GET", "/api/schedules"),
  scheduleCreate: (s: Partial<Schedule>) => req<Schedule>("POST", "/api/schedules", s),
  scheduleUpdate: (id: string, s: Partial<Schedule>) => req<Schedule>("PUT", `/api/schedules/${id}`, s),
  scheduleDelete: (id: string) => req<Json>("DELETE", `/api/schedules/${id}`),
  scheduleRun: (id: string) => req<{ run: string }>("POST", `/api/schedules/${id}/run`),
  evals: () => req<{ scenarios: EvalScenario[]; estimate_usd: number; runs: EvalRun[] }>("GET", "/api/evals"),
  evalRun: (id: string) => req<EvalRun>("GET", `/api/evals/${id}`),
  evalStart: (scenarios: string[], simulate: boolean, template = "") =>
    req<{ id: string; estimate_usd: number }>("POST", "/api/evals", { scenarios, simulate, template }),
  maintenance: () => req<{ preview: Sweep; summary: string; last: Sweep | null }>("GET", "/api/maintenance"),
  cleanup: () => req<{ report: Sweep; summary: string }>("POST", "/api/maintenance/cleanup"),
  connections: () => req<ConnectionsInfo>("GET", "/api/connections"),
  createConnection: (data: Json) => req<Connection>("POST", "/api/connections", { data }),
  updateConnection: (id: string, data: Json) => req<Connection>("PUT", `/api/connections/${id}`, { data }),
  deleteConnection: (id: string) => req<Json>("DELETE", `/api/connections/${id}`),
  setConnSecret: (id: string, field: string, value: string | null) =>
    req<Connection>("PUT", `/api/connections/${id}/secrets/${field}`, { value }),
  testConnection: (id: string, path: string) => req<{ ok: boolean; output: string }>("POST", `/api/connections/${id}/test`, { path }),
  loadSpec: (id: string, text?: string) => req<{ ok: boolean; spec: Json }>("POST", `/api/connections/${id}/spec`, { text: text ?? null }),
  connectionCalls: (id: string) => req<HttpCall[]>("GET", `/api/connections/${id}/calls`),
  oauthStart: (id: string) => req<{ url: string; redirect_uri: string }>("POST", `/api/connections/${id}/oauth/start`),
  oauthForget: (id: string) => req<Json>("POST", `/api/connections/${id}/oauth/forget`),
  runHttp: (id: string) => req<HttpCall[]>("GET", `/api/runs/${id}/http`),
  httpCall: (callId: number) => req<Json>("GET", `/api/http/${callId}`),
  localModels: () => req<LocalModels>("GET", "/api/models/local"),
  saveLocalModels: (items: LocalModel[]) => req<LocalModels>("PUT", "/api/models/local", { items }),
  testLocalModel: (e: Partial<LocalModel> & { api_key?: string }) =>
    req<ProbeResult>("POST", "/api/models/local/test", e),
  loadLocalModel: (name: string) => req<{ ok: boolean; message: string }>("POST", `/api/models/local/${name}/load`),
  templates: () => req<ModelTemplates>("GET", "/api/models/templates"),
  createTemplate: (label: string, copy_from?: string) =>
    req<ModelTemplates>("POST", "/api/models/templates", { label, copy_from }),
  saveTemplate: (id: string, t: { label?: string; description?: string; roles: Record<string, RoleSettings>; default?: RoleSettings | string | null }) =>
    req<ModelTemplates>("PUT", `/api/models/templates/${id}`, t),
  deleteTemplate: (id: string) => req<ModelTemplates>("DELETE", `/api/models/templates/${id}`),
  setProfile: (name: string) => req<ModelTemplates>("PUT", "/api/models/profile", { name }),
};

export function eventsUrl(runId?: string | null, after = 0): string {
  const q = new URLSearchParams();
  if (runId) q.set("run_id", runId);
  if (after) q.set("after", String(after));
  if (token) q.set("token", token);
  return `/api/events?${q.toString()}`;
}

export function usd(v: number | null | undefined, digits = 2): string {
  if (v === null || v === undefined) return "—";
  if (v > 0 && v < 0.01) return `$${v.toFixed(4)}`;
  return `$${v.toFixed(digits)}`;
}

export function ago(ts: number | null | undefined): string {
  if (!ts) return "—";
  const s = Math.max(0, Date.now() / 1000 - ts);
  if (s < 60) return `${Math.floor(s)}s`;
  if (s < 3600) return `${Math.floor(s / 60)}m`;
  if (s < 86400) return `${Math.floor(s / 3600)}h`;
  return `${Math.floor(s / 86400)}d`;
}

export function duration(a: number | null, b: number | null): string {
  if (!a) return "";
  const s = Math.max(0, (b || Date.now() / 1000) - a);
  if (s < 60) return `${s.toFixed(0)}s`;
  if (s < 3600) return `${Math.floor(s / 60)}m${String(Math.floor(s % 60)).padStart(2, "0")}s`;
  return `${Math.floor(s / 3600)}h${String(Math.floor((s % 3600) / 60)).padStart(2, "0")}m`;
}

export interface BranchInfo {
  name: string;
  sha: string;
  date: number;
  author: string;
  subject: string;
  factory: boolean;
  default: boolean;
  on_origin: boolean;
  checked_out: boolean;
  state: "default" | "working" | "review" | "pr" | "merged" | "superseded" | "unfinished" | "stale" | "other";
  action?: "delete" | "decide" | "merge" | "pr" | null;
  ahead?: number;
  behind?: number;
  in_default?: "merged" | "squash" | null;
  parent?: string;
  parent_ahead?: number;
  parent_behind?: number;
  run?: { id: string; pipeline: string; status: string; title: string; cost_usd: number; created_at: number };
  pr?: { number: number; url: string; state: string; draft: boolean; merged: boolean };
  resumed_by?: string;
  files?: string[];
  files_count?: number;
  age_days?: number | null;
  notes?: string[];
  overlaps?: { branch: string; files: string[]; count: number }[];
}

export interface BranchOverview {
  git: boolean;
  default?: string;
  rules?: { max_open: number; stale_days: number; stale_behind: number; block_over_max: boolean };
  branches: BranchInfo[];
  warnings: string[];
  counts?: { open: number; cleanup: number; total: number };
}

export interface GitStatus {
  git: boolean;
  default?: string;
  current?: string | null;
  dirty?: number;
  origin?: boolean;
  github?: string | null;
  origin_url?: string;
  ahead?: number;
  behind?: number;
  fetched_at?: number | null;
  no_remote_branch?: boolean;
  notes?: string[];
}

export interface GitPlan {
  op: string;
  title: string;
  project_id: string;
  default: string;
  steps: string[];
  warnings: string[];
  blocked: string | null;
  args: Json;
}

export interface CiRun {
  id: number;
  workflow: string;
  file: string;
  event: string;
  branch: string;
  sha: string;
  status: string;
  conclusion: string | null;
  url: string;
  created_at: string;
  title: string;
}

export interface CiOverview {
  available: boolean;
  reason?: string;
  github?: string;
  default?: string;
  state?: "success" | "failure" | "pending" | "none";
  workflows?: { workflow: string; file: string; streak: number; last: CiRun; runs: CiRun[] }[];
  branches?: Record<string, { state: string; sha: string; url: string; failed: string[] }>;
  warnings?: string[];
}

export interface CiFailure {
  run: CiRun;
  workflow_file: string;
  failed_jobs: { job: string; job_id: number; url: string; steps: string[]; log: string }[];
}

export interface Issue {
  number: number;
  title: string;
  state: string;
  url: string;
  author: string;
  labels: string[];
  comments: number;
  updated_at: string;
  run?: { id: string; status: string; pipeline: string; cost: number } | null;
}

export interface IssueList {
  available: boolean;
  reason?: string;
  repo?: string;
  issues: Issue[];
}

export type DockerInfo = {
  available: boolean;
  error?: string;
  at: number;
  containers: { name: string; kind: string; owner: "chat" | "run" | "job" | null; ref: string | null; image: string; state: string; status: string; ports: string; cpu: string | null; mem: string | null; mem_pct: string | null; size: string }[];
  images: { id: string; name: string; size: string; created: string; factory: boolean; in_use: boolean; pulled?: boolean; last_used?: number | null }[];
  disk: { type: string; size: string; reclaimable: string; count: string; active: string }[];
};

export interface EnvService {
  name: string;
  image: string;
  env: Record<string, string>;
  port: number | null;
  health: string;
}
export interface EnvSpec {
  source: string;
  level: "A" | "B" | "C";
  reasons: string[];
  services: EnvService[];
  app_env: Record<string, string>;
  seed: string[];
  evidence?: string[];
  files?: Record<string, string>;
}

export interface DeployTrial {
  ok: boolean;
  ref: string;
  mode?: string;
  at: number;
  seconds?: number;
  steps: { name: string; ok: boolean; detail: string }[];
}
export interface DeployInfo {
  target: { type: string; why?: string; at?: number; by?: string; last_trial?: DeployTrial } | null;
  detected: { type: string; why: string; source: string };
  targets: Record<string, { label: string; hint: string }>;
  manifest: Json | null;
  problems: string[] | null;
}

export interface DemoEnv {
  id: string;
  name: string;
  project_id: string | null;
  host: string;
  port: number;
  user: string;
  workdir: string;
  url: string;
  kind: string;
  mode: "declared" | "agent";
  disposable: boolean;
  demo: boolean;
  commands: Record<string, string>;
  snapshot: { create?: string; restore?: string };
  max_commands: number;
  timeout_s: number;
  public_key: string;
  pinned: boolean;
  key: boolean;
}
