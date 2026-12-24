// API types mirroring backend Pydantic schemas

export const TaskStatus = {
  PENDING: 'pending',
  RUNNING: 'running',
  COMPLETED: 'completed',
  FAILED: 'failed',
  CANCELLED: 'cancelled',
} as const

export type TaskStatus = (typeof TaskStatus)[keyof typeof TaskStatus]

export const ProjectType = {
  BACKEND_ONLY: 'backend_only',
  FRONTEND_ONLY: 'frontend_only',
  FULLSTACK: 'fullstack',
} as const

export type ProjectType = (typeof ProjectType)[keyof typeof ProjectType]

export const PackMode = {
  FULL: 'full',
  EXTERNAL: 'external',
} as const

export type PackMode = (typeof PackMode)[keyof typeof PackMode]

export const FrontendBuildTool = {
  NPM: 'npm',
  YARN: 'yarn',
  PNPM: 'pnpm',
  BUN: 'bun',
} as const

export type FrontendBuildTool = (typeof FrontendBuildTool)[keyof typeof FrontendBuildTool]

export const SourceType = {
  LOCAL: 'local',
  GIT: 'git',
} as const

export type SourceType = (typeof SourceType)[keyof typeof SourceType]

export type GitRefType = 'branch' | 'tag'

export interface GitRefs {
  branches: string[]
  tags: string[]
}

export type RepoDiagnosisStatus = 'ok' | 'warn' | 'missing'

export interface RepoDiagnosisCheck {
  key: string
  label: string
  status: RepoDiagnosisStatus
  path: string | null
}

/** A version read from the project: the Git tag built, pyproject.toml or package.json. */
export interface DetectedVersion {
  value: string
  source: string
}

/** Where a packwright.toml set a setting: its key, line and the line's text. */
export interface FileKeyRef {
  key: string
  line: number | null
  text: string
}

/** A source's packwright.toml as New build sees it: the settings it sets, or what is wrong with it. */
export interface PackwrightTomlPreview {
  values: Partial<Record<keyof BuildConfig, unknown>>
  keys: Partial<Record<keyof BuildConfig, FileKeyRef>>
  errors: string[]
}

export interface RepoDiagnosis {
  checks: RepoDiagnosisCheck[]
  version?: DetectedVersion | null
  packwright_toml?: PackwrightTomlPreview | null
}

/** What scanning a Git repository at a ref returns. */
export interface GitScanTree {
  directories: string[]
  dependency_groups: string[]
  analysis?: ProjectAnalysis
  /** The same fingerprints a local path gets from diagnoseRepo. */
  checks?: RepoDiagnosisCheck[]
  version?: DetectedVersion | null
  packwright_toml?: PackwrightTomlPreview | null
}

// ===== Projects =====

/** One build of a project, as its page lists it. */
export interface BuildBrief {
  task_id: string
  version: string | null
  status: TaskStatus
  user_name: string
  start_time: string
  end_time: string | null
}

export interface ProjectSummary {
  id: number
  name: string
  project_type: ProjectType
  source_type: SourceType
  source: string
  created_by: string
  created_at: string
  updated_at: string
  builds: number
  latest: BuildBrief | null
  last_passed: BuildBrief | null
  can_edit: boolean
}

/** A setting a build took from packwright.toml. */
export interface FileKey extends FileKeyRef {
  value: unknown
  /** The value the file replaced, and where it came from, when they differed. */
  replaced?: { origin: SettingOrigin; value: unknown } | null
}

export type SettingOrigin = 'file' | 'override' | 'project' | 'detected'

/** What a build was made with and where each value came from. */
export interface EffectiveSettings {
  /** null until the build's Config stage has read its source. */
  config: BuildConfig | null
  origins: Partial<Record<keyof BuildConfig, SettingOrigin>>
  /** null when the source had no packwright.toml. */
  file: { path: string; fields: Partial<Record<keyof BuildConfig, FileKey>> } | null
}

export interface ProjectDetail extends ProjectSummary {
  config: BuildConfig
  /** Artifacts of passed builds to keep; null follows the site's number, 0 keeps them by age. */
  keep_artifacts: number | null
  keep_artifacts_default: number
  history: BuildBrief[]
  /** What the latest build that read its source took from packwright.toml: read-only here. */
  from_file?: { task_id: string; commit_sha: string | null; fields: Partial<Record<keyof BuildConfig, FileKey>> } | null
}

/** An earlier build of the version about to be built. */
export interface SameVersionBuild {
  task_id: string
  status: TaskStatus
  user_name: string
  start_time: string
}

export interface GitPreviewFrontend {
  frontend_config: DetectedFrontendConfig
  // Map of .env* filename -> UTF-8 content (files > 100KB are omitted)
  env_files: Record<string, string>
  frontend_dir_exists: boolean
}

export interface BuildConfig {
  // Project Type
  project_type: ProjectType
  // Source selection
  source_type: SourceType
  git_url: string
  git_ref: string
  git_ref_type: GitRefType
  // Common
  project_path: string
  /** The version being built (1.2.0, v2.0.0-rc.1); '' when none was given. */
  version?: string
  output_dir: string
  // Backend (for backend_only and fullstack)
  python_version: string
  entry_point: string
  output_name: string
  onefile: boolean
  extra_dirs: string
  data_dirs: string
  pack_mode: PackMode
  include_packages: string
  // PEP 735 dependency groups to enable during `uv sync` (e.g. ['rocm'])
  // Maps to `uv sync --group <name>` flags. Empty array = no --group flag.
  dependency_groups: string[]
  // Frontend (for frontend_only and fullstack)
  frontend_dir: string
  frontend_build_tool: FrontendBuildTool
  frontend_build_command: string
  frontend_output_dir: string
  frontend_env_filename: string
  frontend_env_content: string
  // Docker output
  docker_enabled: boolean
  // Docker settings (when docker_enabled)
  docker_image_name: string
  docker_base_image: string
  docker_expose_port: number
  docker_env_vars: string
  docker_custom_commands: string
  docker_install_node: boolean
  docker_api_proxy: string
  /** State folders declared as volumes (relative to /app or absolute), comma-separated.
   *  null = not set yet: the folders the smoke run created are used and saved here. */
  docker_volumes?: string | null
  /** Run the program as root inside a backend image (default: non-root uid 10001). */
  docker_run_as_root?: boolean
  // nginx settings (frontend-only Docker image)
  nginx_client_max_body_size: string
  /** Idle timeout for the proxied backend — how long it may send nothing
   *  before nginx gives up. Not a cap on total request duration. */
  nginx_proxy_read_timeout: string
  /** Disable nginx buffering so SSE / chunked responses actually stream. */
  nginx_streaming?: boolean
  nginx_gzip: boolean
  // Nuitka performance
  nuitka_jobs: number
  // Nuitka optimization / diagnostics
  enable_anti_bloat: boolean
  include_package_data: string
  generate_report: boolean
  verify_after_build: boolean
}

// ===== Build result (preflight / artifact / verify) =====

export interface PreflightCheck {
  label: string
  passed: boolean
  detail: string
  critical: boolean
}

export interface ArtifactInfo {
  path: string
  size_bytes: number
  size_human: string
  file_count: number
  sha256: string | null
}

export type VerifyStatus = 'pass' | 'warn' | 'fail' | 'skipped'

export interface VerifyResult {
  status: VerifyStatus
  detail: string
  exit_code: number | null
  /** Folders the program created where it ran. */
  created_dirs?: string[]
  listeners?: { port: number; address: string }[]
  /** What the smoke test started: the binary on the build host, or the Docker image. */
  target?: 'binary' | 'image' | null
  /** The smoke container's name, for an image test (removed afterwards). */
  container?: string | null
}

export interface DiagnosisAction {
  label: string
  /** BuildConfig fields to change before rebuilding. Expressed as data so a
   *  new rule can offer a fix without any frontend change. */
  overrides: Record<string, unknown>
}

export interface Diagnosis {
  problem: string
  suggestion: string
  evidence: string
  /** Present only when the platform can apply the fix itself — most failures
   *  are in the user's own code and carry no action. */
  action?: DiagnosisAction | null
}

export interface BuildResult {
  preflight: PreflightCheck[]
  artifact: ArtifactInfo | null
  verify: VerifyResult | null
  report_file: string | null
  duration_seconds: number | null
  diagnosis: Diagnosis[]
  /** Error lines selected server-side and persisted with the record. Logs live
   *  only in memory and are evicted after an hour, so deriving them client-side
   *  produced nothing when revisiting an older failure — these survive. */
  error_lines?: string[]
  /** Build stage that was active when the failure happened. */
  failed_stage?: string | null
  /** C files Nuitka took from ccache vs. compiled; absent without ccache. */
  compile_cache?: { hits: number; compiled: number } | null
  /** Whether the build ran as an account of its own; absent on builds from before that existed. */
  isolation?: { isolated: boolean; reason: string | null } | null
  /** The Docker image a Docker build produced. */
  image?: ImageInfo | null
  /** Docker builds: the ports the program listened on against the exposed one. */
  port_check?: PortCheck | null
  /** SHA256SUMS, manifest and SBOM; absent for builds made before 1.5. */
  records?: BuildRecords | null
}

export interface BuildRecords {
  files: string[]
  /** Components listed in the SBOM. */
  components: number
  /** What the SBOM or the checksums do not cover. */
  notes: string[]
  /** Why there are none, when writing them failed. */
  error: string | null
}

export interface PortCheck {
  listening: number[]
  expected: number
  /** The port to set instead, when the program did not listen on the exposed one. */
  suggested: number | null
  message: string
}

export interface ImageInfo {
  name: string
  size_bytes: number | null
  /** The suggested `docker run`: port published, a named volume per state folder. */
  run_command?: string
  volumes?: string[]
  user?: string
}

/** GET /monitoring/isolation. The problems and notices are empty for people who are not administrators. */
export interface IsolationStatus {
  mode: 'auto' | 'required' | 'off'
  available: boolean
  problems: string[]
  notices: string[]
}

/** GET /monitoring/compile-cache: the ccache store Nuitka builds use. */
export interface CompileCacheStatus {
  enabled: boolean
  binary: string | null
  directory: string
  size_bytes: number | null
  /** null: no limit, or unknown. */
  max_size_bytes: number | null
  files: number | null
  /** Why the cache is off, e.g. "ccache is not installed"; null while it is on. */
  reason: string | null
}

/** What started a build (set by the server). */
export type BuildTrigger = 'console' | 'api' | 'push' | 'tag' | 'schedule'

export interface TaskCreate {
  project_name: string
  config: BuildConfig
  /** Settings filled in by detection and left as found (recorded as their origin). */
  detected_fields?: string[]
}

export interface TaskResponse {
  id: string
  user_name: string
  project_name: string
  python_version: string
  status: TaskStatus
  progress: number
  status_msg: string
  stage: string
  created_at: string
  updated_at: string | null
  config: BuildConfig
  logs: string[]
  result: BuildResult | null
  project_id?: number | null
  /** The exact commit a Git build checked out (null until cloned, and for Local sources). */
  commit_sha?: string | null
  trigger?: BuildTrigger
  effective?: EffectiveSettings | null
}

export interface HistoryItem {
  task_id: string
  user_name: string
  project_name: string
  python_version: string
  start_time: string
  end_time: string | null
  status: TaskStatus
  output_dir: string
  config?: BuildConfig
  result?: BuildResult | null
  project_id?: number | null
  commit_sha?: string | null
  trigger?: BuildTrigger
  effective?: EffectiveSettings | null
}

export interface DetectedFrontendConfig {
  detected: boolean
  build_tool: FrontendBuildTool | null
  build_command: string | null
  output_dir: string | null
  scripts: string[]
  has_vite_config: boolean
}

// ===== Project analysis (auto-suggest what to bundle) =====

export interface DirectoryClassification {
  name: string
  role: 'source' | 'data' | 'skip'
  reason: string
  imported_by_entry: boolean
  py_files: number
  data_files: number
}

export interface DetectedPython {
  /** Version read from the ABI tags on the project's compiled .so files, or
   *  null when there are none (pure Python) or they disagree. */
  version: string | null
  detail: string
  /** True when the .so files name conflicting versions — the venv itself is
   *  broken and no dropdown choice can compile it correctly. */
  inconsistent: boolean
}

export interface ProjectAnalysis {
  directories: DirectoryClassification[]
  entry_imports: string[]
  suggested_extra_dirs: string[]
  suggested_data_dirs: string[]
  detected_python?: DetectedPython
}

export interface WebSocketMessage {
  type: 'log' | 'status' | 'progress' | 'status_msg' | 'stage' | 'result' | 'commit_sha' | 'effective' | 'error' | 'pong'
  task_id: string
  // Shape depends on `type`; consumers narrow + cast per case.
  data: unknown
  timestamp: string
}

// ===== Auth Types =====

export interface RoleSummary {
  id: number
  name: string
  display_name: string
}

export interface User {
  id: number
  username: string
  email?: string | null
  is_active: boolean
  created_at?: string | null
  last_login?: string | null
  role?: RoleSummary | null
  has_security_question: boolean
}

export interface TokenResponse {
  access_token: string
  refresh_token?: string | null
  token_type: string
  expires_in: number
  user: User
  permissions: string[]
}

export interface RefreshTokenResponse {
  access_token: string
  refresh_token: string
  token_type: string
  expires_in: number
}

export interface LoginRequest {
  username: string
  password: string
  remember_me: boolean
}

// ===== Security Settings Types =====

export interface SecurityQuestionSet {
  question: string
  answer: string
}

export interface ForgotPasswordResponse {
  has_security_question: boolean
  security_question?: string | null
  message: string
}

export interface LoginHistoryItem {
  id: number
  login_time: string
  ip_address?: string | null
  device_type?: string | null
  browser?: string | null
  os?: string | null
  success: boolean
  failure_reason?: string | null
}

export interface LoginHistoryList {
  items: LoginHistoryItem[]
  total: number
  limit: number
  offset: number
}

export interface Session {
  id: number
  created_at: string
  expires_at: string
  is_remember_me: boolean
  device_info?: string | null
  ip_address?: string | null
  is_current: boolean
}

export interface SessionList {
  sessions: Session[]
  total: number
}

// ===== User Management Types =====

export interface Permission {
  id: number
  code: string
  name: string
  description?: string | null
  category: string
}

export interface Role {
  id: number
  name: string
  display_name: string
  description?: string | null
  created_at: string
  permissions: Permission[]
  parent_role_id?: number | null
  is_system: boolean
  is_active: boolean
}

export interface RoleCreate {
  name: string
  display_name: string
  description?: string | null
  permission_codes: string[]
  parent_role_id?: number | null
}

export interface RoleUpdate {
  display_name?: string | null
  description?: string | null
  permission_codes?: string[] | null
  /** null removes the parent; leave the field out to keep it. */
  parent_role_id?: number | null
  is_active?: boolean | null
}

export interface UserListItem {
  id: number
  username: string
  email?: string | null
  is_active: boolean
  created_at: string
  last_login?: string | null
  role?: RoleSummary | null
}

export interface PermissionCategory {
  category: string
  permissions: Permission[]
}

// --- Build statistics (dashboard) ---

export interface BuildStatsSummary {
  total: number
  completed: number
  failed: number
  cancelled: number
  success_rate: number | null
  avg_duration_seconds: number | null
}

export interface BuildStatsDaily {
  day: string
  total: number
  completed: number
  success_rate: number | null
}

export interface ProjectHealth {
  project_name: string
  total: number
  completed: number
  failed: number
  success_rate: number | null
  /** Outcome of the most recent build. */
  last_status: string
  last_run: string | null
  /** Last few outcomes, newest first — a run strip shows patterns a
   *  percentage hides (three greens then a red vs. alternating). */
  recent: string[]
}

export interface FailureReason {
  problem: string
  count: number
}

export interface CompileTarget {
  version: string
  venv: string
  usable: boolean
  target: string | null
}

export interface BuildEnvironment {
  service_python: string
  targets: CompileTarget[]
  /** Versions offered in the UI whose venv no longer resolves. */
  degraded: string[]
}

export interface BuildStats {
  window_days: number
  scope: 'own' | 'all'
  summary: BuildStatsSummary
  daily: BuildStatsDaily[]
  projects: ProjectHealth[]
  top_failures: FailureReason[]
  /** Percent of failures that produced an explanation. Low = users retry blind. */
  diagnosis_coverage: number | null
  environment: BuildEnvironment
}

/** /api/monitoring/stats — a live snapshot of the build host. */
export interface SystemStats {
  cpu: {
    percent: number
    percent_per_core: number[]
    count_physical: number
    count_logical: number
    frequency_current: number | null
    frequency_max: number | null
  }
  memory: {
    total: number
    available: number
    used: number
    percent: number
  }
  swap: {
    total: number
    used: number
    percent: number
  }
  disk: {
    total: number
    used: number
    free: number
    percent: number
  }
  network: {
    bytes_sent: number
    bytes_recv: number
  }
  gpus: Array<{
    id: number
    name: string
    load: number
    memory_used: number
    memory_total: number
    memory_percent: number
    temperature: number
  }>
}

export type ForgeKind = 'github' | 'gitea'

/** Where a project publishes its builds. The token itself never comes back. */
export interface ReleaseTarget {
  kind: ForgeKind
  url: string
  token_hint: string | null
  /** Publish a passed build of a Git tag by itself. */
  on_tag: boolean
  /** Leave releases Packwright creates as drafts. */
  draft: boolean
  created_by: string
  updated_at: string
}

/** The last attempt to publish a build. */
export interface ReleaseOutcome {
  ok: boolean
  tag: string
  by: string
  at: string
  repository: string | null
  url: string | null
  draft: boolean | null
  files: string[]
  error: string | null
}

export interface BuildRelease {
  /** Null: the build's project publishes nowhere. */
  repository: string | null
  can_publish: boolean
  publishing: boolean
  suggested_tag: string
  last: ReleaseOutcome | null
}

/** The registry a project pushes its Docker images to. The token itself never comes back. */
export interface ImageTarget {
  /** Without a tag; http:// in front only for a registry without TLS. */
  image: string
  username: string
  token_hint: string | null
  /** Push the image of a passed build of a Git tag by itself. */
  on_tag: boolean
  /** Move the tag latest along with the newest release. */
  latest: boolean
  created_by: string
  updated_at: string
}

/** The last attempt to push a build's image. */
export interface PushOutcome {
  ok: boolean
  tag: string
  by: string
  at: string
  /** With its tag, as `docker pull` takes it. */
  image: string | null
  digest: string | null
  latest: boolean
  /** Why latest was left alone. */
  latest_note: string | null
  error: string | null
}

export interface BuildImage {
  /** Null: the build made no image, or its project pushes nowhere. */
  image: string | null
  can_push: boolean
  pushing: boolean
  suggested_tag: string
  last: PushOutcome | null
}

export type NotificationKind = 'webhook' | 'discord' | 'slack'

/** Where a project's build results are sent. The URL itself never comes back. */
export interface ProjectNotification {
  id: number
  kind: NotificationKind
  /** Host and last 4 characters of the URL, e.g. "hooks.slack.com …a1b2". */
  url_hint: string
  on_failed: boolean
  on_passed: boolean
  created_by: string
  created_at: string
  last_sent_at: string | null
  last_ok: boolean | null
  last_error: string | null
}

/** Where an incoming webhook comes from. */
export type HookProvider = 'github' | 'gitlab' | 'gitea' | 'generic'

/** An incoming webhook of a project (its secret is never listed). */
export interface ProjectHook {
  id: number
  provider: HookProvider
  /** Path of the payload URL; `url` is the full URL as the server knows it. */
  path: string
  url: string
  branches: string[]
  tags: string[]
  enabled: boolean
  /** Why Packwright turned it off (its creator may no longer build). */
  disabled_reason: string | null
  has_signing_key: boolean
  /** Builds it starts run as this person. */
  created_by: string
  created_at: string
  secret_rotated_at: string | null
  last_delivery_at: string | null
  can_edit: boolean
}

/** The answer to creating a hook or rotating its secret: the only time the secret is shown. */
export interface CreatedProjectHook extends ProjectHook {
  secret: string
}

export interface HookDelivery {
  id: number
  received_at: string
  delivery_id: string | null
  event: string | null
  ref: string | null
  commit_sha: string | null
  result: 'built' | 'ignored' | 'rejected'
  reason: string | null
  task_id: string | null
}

/** What one run of a schedule came to. */
export interface ScheduleRun {
  id: number
  /** The slot it was for, and when it was handled. */
  due_at: string
  ran_at: string
  result: 'built' | 'skipped' | 'failed'
  reason: string | null
  commit_sha: string | null
  /** The build it started; for a skip, the build it matched or waited on. */
  task_id: string | null
}

/** A project's scheduled build. */
export interface ProjectSchedule {
  id: number
  cron: string
  /** The expression in words, when it can be said. */
  description: string | null
  timezone: string
  ref: string
  ref_type: 'branch' | 'tag'
  skip_unchanged: boolean
  enabled: boolean
  /** Why Packwright turned it off (its creator may no longer build). */
  disabled_reason: string | null
  next_run_at: string | null
  last_run_at: string | null
  last_run: ScheduleRun | null
  /** Builds it starts run as this person. */
  created_by: string
  created_at: string
  can_edit: boolean
}

export interface ScheduleInput {
  cron?: string
  timezone?: string
  ref?: string
  ref_type?: 'branch' | 'tag'
  skip_unchanged?: boolean
  enabled?: boolean
  take_over?: boolean
}

export interface SchedulePreview {
  cron: string
  timezone: string
  description: string | null
  next_runs: string[]
}
