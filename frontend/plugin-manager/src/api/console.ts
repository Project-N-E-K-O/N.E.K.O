/**
 * What the pages about the task agents read and change.
 *
 * Every path is `/console/...` on the plugin server, which passes the request
 * on to the agent process. A refusal carries `detail.code`; the pages show
 * their own words for it (see `consoleErrorCode`), so the generic toast of the
 * request interceptor is switched off here.
 */
import request from '@/utils/request'
import type { ErrorDisplayRequestConfig } from '@/utils/request'
import { API_BASE_URL } from '@/utils/constants'

const quiet: ErrorDisplayRequestConfig = { suppressErrorMessage: true }

export type PermissionMode = 'auto' | 'first_ask' | 'always_ask' | 'allow' | 'deny'

export interface DshStatus {
  version: string
  supported: boolean
  platform?: string | null
  installed: boolean
  installed_at?: number | string | null
  path?: string | null
  download_bytes?: number | null
  downloading: boolean
  downloaded_bytes?: number | null
  last_error: string | null
  last_error_code: string | null
  /** The runtime new work goes to, by name. */
  preference: string
  in_use?: boolean
  sessions: number
  fallback_reason?: string | null
}

export interface DshPlugin {
  name: string
  version: string
  enabled: boolean
}

/** What a runtime can do. A page goes by this and never by the runtime's name. */
export interface RuntimeCapabilities {
  /** What was said in it is kept by the runtime itself, and cannot be read here. */
  owns_transcript: boolean
  /** False: all its sessions use the familiar model, whatever is set for one of them. */
  per_session_model: boolean
  /** Its tools are its own, and the host cannot take them from a session. */
  native_tools: boolean
  counts_requests: boolean
  redirect: boolean
  ephemeral_ask: boolean
  steer_mid_turn: boolean
  host_compacts: boolean
  images: boolean
  resume: boolean
  usage: 'full' | 'context' | 'none'
  asks_before: 'every_tool' | 'writes_and_commands' | 'none'
  model_route: 'host' | 'forwarded' | 'own'
  /** It was seen at work on a real computer. Of one that was not, what it asks before is only what its papers say. */
  tried?: boolean
}

export interface RuntimeListing {
  name: string
  /** What a page calls a runtime of another maker; the built-in one has none. */
  display?: string
  installed: boolean
  default: boolean
  capabilities: RuntimeCapabilities
  /** Why it could not be used the last time a task was to run in it. */
  last_error: string | null
  sessions: number
  installing: boolean
  install_error: string | null
}

export interface RuntimesView {
  /** The runtime new tasks go to when nothing says otherwise, by name. */
  default: string
  runtimes: RuntimeListing[]
}

export interface RuntimeView extends RuntimesView {
  dsh: DshStatus
  plugins: DshPlugin[]
}

export interface PermissionRow {
  category: string
  mode: PermissionMode
  /** What "auto" comes to for this category. */
  auto: Exclude<PermissionMode, 'auto'>
}

export interface PermissionsView {
  version: number
  unreadable: boolean
  modes: PermissionMode[]
  categories: PermissionRow[]
}

export interface ModelWindow {
  model: string
  /** What the model is told by when its settings are saved: its name alone may be another service's. */
  id: string
  window: number
  default: number
  set: number | null
  compact_at: number
  compact_at_set: number | null
  idle_compact_after: number
  idle_compact_after_set: number | null
  /** False when the user switched summing up idle sessions off for the model. */
  idle_compact_on: boolean
  reminded?: number
  reminded_at?: number
  learned?: number
  learned_at?: number
  lapses_at?: number
}

export interface WindowChanges {
  /** The `id` of the window the settings were read from; another model being configured now is answered with `stale`. */
  model_id?: string
  context_window?: number | null
  compact_at?: number | null
  idle_compact_after?: number | null
  idle_compact_on?: boolean
}

export interface Place {
  key: string
  path: string
  exists: boolean
  bytes: number | null
  /** False when adding up the directory was cut short: `bytes` is a lower bound then. */
  bytes_whole: boolean
}

export interface ProjectPRDelivery {
  remote: string
  base_branch: string | null
}

export interface SpaceProject {
  name: string
  description: string
  workdir: string | null
  status: string
  created_at: number
  last_commission_at: number
  commissions: number
  archived_at: number | null
  archive_year: string | null
  directory: string | null
  pr_delivery?: ProjectPRDelivery
}

export interface SpaceStrayTopic {
  topic: string
  scope: string
  summary: string
  entries: number
  reviews: number
  updated_at: number
}

export interface SpaceEntry {
  id: string
  project: string | null
  title: string
  description: string
  type: string
  created: string
  updated: string
  content: string
  confidence: string
  evidence: string[]
  evidence_outside: string[]
  seen: number
  status: 'active' | 'pending' | 'expired'
  outdated: string
}

export interface SpaceReview {
  commission_id: string
  project: string
  archive_year: string | null
  title: string
  status: string
  ended: string
  entries: string[]
  content: string
}

export interface TaskPreference {
  id: number
  kind: string
  text: string
  origin: 'stated' | 'inferred' | 'console'
  observations: number
  active: boolean
  lanlan_name: string | null
  updated_at: number
}

/** Where an entry or the rules belong: a project, an archived one, or the space all share. */
export interface SpaceScope {
  project?: string | null
  archive_year?: string | null
}

function scopeParams(scope: SpaceScope = {}): Record<string, string> {
  const params: Record<string, string> = {}
  if (scope.project) params.project = scope.project
  if (scope.archive_year) params.archive_year = scope.archive_year
  return params
}

const get = <T>(url: string, params?: Record<string, string | number>) =>
  request.get<T, T>(url, { ...quiet, params }) as Promise<T>
// The folder dialog stays open for two minutes, a draft is given 45 seconds, and cleaning large directories may take a while.
const PICK_TIMEOUT_MS = 140_000
const DRAFT_TIMEOUT_MS = 65_000
const CLEAN_TIMEOUT_MS = 125_000
/** One that goes on with a session of another program is renamed there too, and that may have to be started first. */
const RENAME_TIMEOUT_MS = 180_000
const send = <T>(
  method: 'post' | 'put' | 'patch' | 'delete', url: string, data?: unknown, params?: Record<string, string>, timeout?: number,
) => request.request<T, T>({ ...quiet, method, url, data, params, ...(timeout ? { timeout } : {}) }) as Promise<T>

/** Return the code of a refusal of a console route, or null for another failure. */
export function consoleErrorCode(error: unknown): string | null {
  const detail = (error as { response?: { data?: { detail?: unknown } } })?.response?.data?.detail
  if (detail && typeof detail === 'object' && typeof (detail as { code?: unknown }).code === 'string') {
    return (detail as { code: string }).code
  }
  return null
}

// -- the switches, and the browser the tools use ---------------------------------

export interface Capability {
  ready?: boolean
  reason?: string
}

export interface Switches {
  /** The one switch for all of it. */
  enabled: boolean
  flags: Record<string, boolean | undefined>
  gate: { ready?: boolean; reasons?: string[]; is_free_version?: boolean }
  capabilities: Record<string, Capability | undefined>
  model_images: { sees: boolean; source?: string; reason?: string; noted_at?: number; lapses_at?: number }
  /** Whether the main page shows the task HUD. Missing from an older agent process. */
  task_hud_visible?: boolean
}

export type DeviceSwitch = 'computer_use_enabled' | 'browser_use_enabled' | 'headless_browser_enabled'
/** What a console page may switch besides the one for all of it. */
export type ConsoleSwitch = DeviceSwitch | 'task_hud_visible'

export interface BrowserSettings {
  mode: string
  executable: string | null
  headless: boolean
}

export interface BrowserStatus {
  open: boolean
  connected: boolean
  owned: boolean
  attached: boolean
  mode: string | null
  pages: number
  pending_close?: boolean
}

export interface BrowserView {
  settings: BrowserSettings
  modes: string[]
  browsers: Array<{ kind: string; name: string; executable: string }>
  status?: BrowserStatus
  fallback_available?: boolean
}

export const getSwitches = () => get<{ switches: Switches }>('/console/switches')
export const setPower = (enabled: boolean) => send<{ success: boolean }>('post', '/console/switch', { enabled })
export const setDeviceSwitch = (key: ConsoleSwitch, value: boolean) =>
  send<{ success: boolean }>('post', '/console/switch', { key, value })
export const getBrowser = () => get<BrowserView>('/console/browser')
export const setBrowser = (settings: Partial<BrowserSettings>) => send<BrowserView>('post', '/console/browser', settings)
export const closeVisibleBrowser = () =>
  send<{ success: boolean; closed: boolean; detached: boolean; pending_close?: boolean; status?: BrowserStatus }>('post', '/console/browser/close')

// -- the familiars at a glance --------------------------------------------------

/** What a familiar asks while it waits for the user. */
export interface BoardAsk {
  id?: string
  kind?: string
  category?: string
  detail?: Record<string, unknown>
  options?: string[]
  header?: string
  header_key?: string
  question?: string
  question_key?: string
  question_params?: Record<string, unknown>
  questions?: unknown[]
  plan_approval?: boolean
  plan_title?: string
  plan_steps?: number | null
  plan_path?: string
  plan_text?: string
  plan_summary?: string
  wording?: string
  subject?: string
  subject_cut?: boolean
  subject_parts?: [string, string]
  content_to?: string
  content_to_cut?: boolean
  content_to_parts?: [string, string]
  line?: string
  line_cut?: boolean
}

export interface BoardCommission {
  id: string
  title: string
  /** `working`, `waiting_user`, `resting`, `queued`. */
  status: string
  started_at: number | string | null
  ask?: BoardAsk | null
}

export type FamiliarState = 'working' | 'waiting_user' | 'idle' | 'asleep' | 'compacting' | (string & {})

/** How far a familiar has come: its level, and how many things done that level begins and ends with. */
export interface FamiliarLevel { level: number; done: number; since: number; next: number }
/** A share of the things a familiar did: `part` of `of`, in whole percent; null of too few to say anything. */
export interface GrowthShare { part: number; of: number; value: number | null }
/** How far a familiar has come and how it works, counted by the host from what is on record. */
export interface FamiliarGrowth {
  level: FamiliarLevel
  stats: { reliable: GrowthShare; clean: GrowthShare; independent: GrowthShare; social: GrowthShare }
  /** How long it usually is at work on one it gets done, in seconds; null with none done. */
  pace_seconds: number | null
  streak: number
  best_streak: number
  projects: number
  days: number
  /** How many it did as which kind of familiar, the most first. */
  mastery: { preset: string; done: number }[]
  /** What it has earned, the one that stands highest first; `title` is the first of them. */
  badges: string[]
  title: string | null
}
/** One familiar: a session of a task agent, as the board shows it. */
export interface BoardCard {
  id: string
  /** The familiar it is a session of; null for one another familiar started, and for a copy. */
  agent_id?: string | null
  /** How far that familiar has come; null for a session that is no familiar's own. */
  level?: FamiliarLevel | null
  /** That it takes no work until the user recalls it: `idle` (out of use for long) or `dismissed`; empty otherwise. */
  shelved?: string
  name: string
  kind: string
  lanlan_name: string | null
  runtime: string | null
  workdir: string | null
  preset: string
  /** The kind it still works as, where its kind was changed and it has not started work since; else null. */
  preset_was?: string | null
  avatar: string
  /** The name a template of the user's gave itself; empty for a built-in preset. */
  label: string
  description: string
  /** Empty until the first review: the preset's name is shown then. */
  title: string
  duty: string
  duty_by: string
  doing: string
  summary?: string
  state: FamiliarState
  leader: boolean
  parent: string | null
  model: string | null
  /** Why the model set for its preset could not be used and its default was; absent when it could. */
  model_fallback?: string | null
  /** The slot of the model panel the user set for this one, whatever its kind; null (or left out) when it goes by its kind. */
  model_set?: string | null
  usage?: { requests: number; tokens: number }
  context_tokens?: number
  last_active_at?: number | null
  commission: BoardCommission | null
  /** The same for a project's leader and those it started for the commission it has in hand: one team. */
  team?: string | null
  /** The git worktree of its own it works in, or left for the user to decide on; see `Worktree`. */
  tree?: BoardTree | null
}

/** Where a git worktree stands: `held`, `unlanded` and `kept` are the user's to decide on. */
export type TreeState = 'making' | 'active' | 'landing' | 'resolving' | 'held' | 'unlanded' | 'kept' | 'pr_open' | (string & {})

/** A git worktree a familiar works in, as its card has it. */
export interface BoardTree {
  id: string
  path: string
  /** The project's directory within it. */
  workdir: string
  /** `git` for git worktrees, `copy` for non-git isolated directory copies. */
  kind?: 'git' | 'worktree' | 'copy' | (string & {})
  state: TreeState
  /** How many times what clashed went back to the familiar to merge. */
  rounds: number
  /** How many times an inspector looked at it. */
  checks: number
  conflicts: string[]
  /** Why it was not landed: `conflict`, `failed`, `inspection`, `ask`, `stopped`, `restart`, `skipped`; empty while it is at work. */
  reason: string
  project_dir: string
  commission_id: string | null
  pr_target?: { remote: string; base_branch: string; repository: string }
  /** The familiar asked for that pull request, nobody else did, and there is none yet: it can be merged instead. */
  pr_asked?: boolean
  pr_url?: string
  pr_auto_repair?: boolean
}

/** A git worktree on record, as the list of them has it. */
export interface Worktree extends BoardTree {
  session_id: string | null
  lanlan_name: string
  project: string | null
  created_at: number
  updated_at: number
  /** What its commission is called. */
  title: string
  session_name: string
}

/** Optional delivery payload when landing a worktree to a branch or pull request. */
export type LandWorktreePayload =
  | { strategy?: 'working_files'; instead_of_pr?: boolean }
  | { strategy: 'update_pr' }
  | { strategy: 'branch'; branch?: string; message?: string; remote?: string | null; base_branch?: string | null }
  | {
    strategy: 'pr'
    title: string
    body?: string
    branch?: string
    base_branch?: string | null
    remote?: string
    draft?: boolean
    commit_message?: string
  }

/** What came of landing a worktree as the user asked. */
export interface Landing {
  status: 'landed' | 'unchanged' | 'conflict' | 'failed' | (string & {})
  files: Array<{ path: string; status: string; added: number | null; deleted: number | null }>
  more: number
  conflicts: string[]
  /** Whether what clashed went back to its familiar to merge. */
  resolving: boolean
  detail: string
  kept_copies?: string | string[]
  /** Changed outside the project's directory, elsewhere in its repository: landed with the rest. */
  outside?: string[]
  /** Not carried over (too large, a repository of their own): still in the worktree, which stays. */
  skipped?: string[]
  branch?: string
  commit?: string
  remote?: string
  pr_url?: string
  pr_number?: number
  pending_delivery?: boolean
}

export interface WorktreePullRequest {
  url: string
  number: number
  state: 'draft' | 'open' | 'closed' | 'merged' | 'unavailable'
  checks: 'checksPassed' | 'checksFailed' | 'checksPending' | null
  review: 'approved' | 'changesRequested' | 'reviewRequired' | null
}

/**
 * What becomes of work that waits for a familiar busy with something else, in a project without a
 * leader: `ask` the user whether another is to do it in a worktree of its own, `open` another
 * without asking, `queue` it behind the busy one.
 */
export type BesideChoice = 'ask' | 'open' | 'queue'

export interface LandingSettings {
  /** `auto`: what a familiar changed is merged as soon as it is done; `ask`: it waits for the user. */
  mode: 'auto' | 'ask'
  /** Whether an inspector looks at what was changed before every landing. */
  inspect: boolean
  /** Missing where the service has no such setting. */
  beside?: BesideChoice
  /** How many worktrees a project may have, those the user sees to included; no setting of the user's. */
  worktrees_per_project?: number
}

export interface BoardProject {
  name: string
  description: string
  workdir: string | null
  archived: boolean
  done_today: number
  members: BoardCard[]
}

export interface BoardChannel {
  id: number
  lanlan_name: string
  channel_kind: string
  session_key: string
  session_id: string
  runtime_set: string
  memory_policy: Record<string, unknown>
  created_at: number
  updated_at: number
  card: BoardCard
}

export interface Board {
  revision: string
  /** True when nothing changed since the revision that was sent along: nothing else is in the answer then. */
  unchanged?: boolean
  projects?: BoardProject[]
  loose?: BoardCard[]
  channels?: BoardChannel[]
}

export const getBoard = (knownRevision?: string) =>
  get<Board>('/console/board', knownRevision ? { known_revision: knownRevision } : undefined)

/** A kind of familiar to choose from: a built-in preset, or a template the user wrote. */
export interface FamiliarTemplate {
  name: string
  label: string
  description: string
  avatar: string
  source: string
  /** Whether a familiar of it can change files, with a tool or through a command. */
  changes_files?: boolean | null
  /** Whether a familiar of it is held to it for certain in the built-in runtime only: in dsh it runs too, held to it by what it is told. */
  needs_builtin?: boolean | null
  valid: boolean
  error: string
}

/** What came of changing what kind of familiar a session is. */
export interface DutyChange {
  session_id: string
  preset: string
  was: string
  seat: string
  changed: boolean
  widened: boolean
  /** A run of it is under way, which goes on as the kind it was. */
  at_work: boolean
}

/** The form of a new familiar, as the user fills it in or as the model drafted it. */
export interface FamiliarForm {
  name: string
  title: string
  preset: string
  duty: string
  description: string
  rules: string
}

export const getProjectBoard = (project: string | null, knownRevision?: string) => {
  const params: Record<string, string> = {}
  if (project) params.project = project
  if (knownRevision) params.known_revision = knownRevision
  return get<Board>('/console/board', params)
}
/** The kinds to choose from; of a project, with the templates only it has, as that project has them. */
export const getTemplates = (project?: string | null) =>
  get<{ templates: FamiliarTemplate[] }>('/console/templates', project ? { project } : undefined)
export const draftFamiliar = (text: string, workdir?: string) =>
  send<{ draft: FamiliarForm }>('post', '/console/familiars/draft', { text, workdir: workdir || undefined }, undefined, DRAFT_TIMEOUT_MS)
/** `request`: the number of this request, to ask by whom it made (`settleRequest`). */
export const makeFamiliar = (form: FamiliarForm & { workdir?: string; request?: string }) =>
  send<{ project: SpaceProject; session_id: string }>('post', '/console/familiars', { ...form, workdir: form.workdir || undefined })
export const writeCard = (sessionId: string, lines: { title?: string; duty?: string; summary?: string }) =>
  send<{ written: string[] }>('patch', `/console/familiars/${encodeURIComponent(sessionId)}/card`, lines)
export const renameFamiliar = (sessionId: string, name: string) =>
  send<{ session_id: string; agent_id: string | null; name: string; changed: boolean }>(
    'post', `/console/familiars/${encodeURIComponent(sessionId)}/rename`, { name }, undefined, RENAME_TIMEOUT_MS,
  )
/** Make a familiar another kind (its preset); it holds from the next time the familiar starts work. */
export const changeDuty = (sessionId: string, preset: string) =>
  send<DutyChange>('post', `/console/familiars/${encodeURIComponent(sessionId)}/duty`, { preset })
/** A familiar that takes no work until it is recalled: dismissed by the user, or out of use for long (`idle`). */
export interface ShelvedFamiliar {
  /** What it is recalled by, and what its record is read by. */
  session_id: string
  agent_id: string
  name: string
  kind: string
  /** The project it is a member of; null for one that belongs to none. */
  project: string | null
  lanlan_name: string | null
  preset: string
  avatar: string
  label: string
  title: string
  duty: string
  summary: string
  shelved: 'dismissed' | 'idle' | (string & {})
  /** Since when, in seconds: when it was dismissed, or when its last thing was over. */
  since: number
  /** How many things it has done. */
  done: number
  /** How far it has come. */
  level?: FamiliarLevel
  last_active_at: number
}
export interface Library { familiars: ShelvedFamiliar[]; total: number }
/** What came of recalling a familiar: the session it works in from here on, and whether that is a new one. */
export interface FamiliarRecall {
  session_id: string
  agent_id: string
  was: string
  project: string | null
  changed: boolean
  anew: boolean
}
export interface ResumeJob {
  id: string
  title: string
  project: string | null
  /** As the ledger has it, or `resting`. */
  status: string
  created_at: number
  started_at: number | null
  ended_at: number | null
  /** The beginning of how it ended. */
  result: string
  session_id: string | null
}
/** Something on record of a familiar itself: `duty_changed`, `dismissed`, `recalled`, `model_set` or `merged`. */
export interface ResumeEvent {
  at: number
  kind: string
  session_id: string | null
  detail: Record<string, unknown>
}
/** What a familiar has done so far, put together from what is on record of it. */
export interface FamiliarResume {
  agent: {
    id: string; name: string; lanlan_name: string | null; created_at: number
    dismissed_at: number | null; recalled_at: number | null
    /** The session it works in, and what that one is. */
    session_id: string; kind: string | null; project: string | null; preset: string
    title: string; duty: string; summary: string
    /** Empty while it takes work; `idle` or `dismissed`. */
    shelved: string
  }
  sessions: { id: string; name: string; kind: string; project: string | null; created_at: number; last_active_at: number; current: boolean }[]
  counts: { all: number; done: number; failed: number; cancelled: number; blocked: number; under_way: number }
  usage: { requests: number; input: number; output: number; cache_read: number; cache_write: number; tokens: number }
  projects: { project: string | null; first_at: number; last_at: number; done: number; commissions: number; archived: boolean }[]
  /** The newest first; `next` is passed as `before` for the page of older ones while `more` says there are some. */
  jobs: ResumeJob[]
  next: number | null
  more: boolean
  events: ResumeEvent[]
  growth?: FamiliarGrowth
}
export const dismissFamiliar = (sessionId: string) =>
  send<{ session_id: string; agent_id: string; changed: boolean; dismissed_at: number | null }>(
    'post', `/console/familiars/${encodeURIComponent(sessionId)}/dismiss`, {},
  )
/** What came of setting which model one familiar is sent to. */
export interface FamiliarModel {
  session_id: string
  /** The slot it is set to; null when it goes by its kind. */
  model_set: string | null
  was: string | null
  /** The model it is sent to from its next start, by name; null when none is known. */
  model: string | null
  changed: boolean
  /** A run of it is under way, which goes on with the model it was opened with. */
  at_work: boolean
}
/** Set the slot of the model panel one familiar is sent to, whatever its kind; null has it go by its kind again. */
export const setFamiliarModel = (sessionId: string, slot: string | null) =>
  send<FamiliarModel>('post', `/console/familiars/${encodeURIComponent(sessionId)}/model`, { slot })
/** Merge a member of a project into another one of it, which takes over all it did and had. */
export const mergeFamiliar = (sessionId: string, into: string) =>
  send<{ session_id: string; merged: string; name: string; commissions: string[] }>(
    'post', `/console/familiars/${encodeURIComponent(sessionId)}/merge`, { into },
  )
/** Recall a shelved familiar: where it was, or into `project`. */
export const recallFamiliar = (sessionId: string, project?: string) =>
  send<FamiliarRecall>('post', `/console/familiars/${encodeURIComponent(sessionId)}/recall`, project ? { project } : {})
/** The shelved familiars of a project, or with `project` null those that belong to none. */
export const getLibrary = (project: string | null, offset = 0, limit?: number) => {
  const params: Record<string, string | number> = project === null ? { loose: 'true' } : { project }
  if (offset) params.offset = offset
  if (limit) params.limit = limit
  return get<Library>('/console/library', params)
}
export const getResume = (sessionId: string, before?: number) =>
  get<FamiliarResume>(`/console/familiars/${encodeURIComponent(sessionId)}/resume`, before ? { before } : undefined)
export const describeProject = (project: string, description: string) =>
  send<{ project: SpaceProject }>('post', '/console/space/projects/description', { project, description })
/** `seen`: the question the user had before them (null: none). Said while another waits, it is not taken for the answer to that one. */
export const tellCommission = (commissionId: string, text: string, seen?: { question_id: string | null; request?: string }) =>
  send<{ success: boolean }>('post', `/console/commissions/${encodeURIComponent(commissionId)}/tell`, { text, ...seen })
export const redirectCommission = (commissionId: string, text: string, spareBackgroundJobs = true, request?: string) =>
  send<{ success: boolean }>(
    'post',
    `/console/commissions/${encodeURIComponent(commissionId)}/redirect`,
    { text, spare_background_jobs: spareBackgroundJobs, ...(request && { request }) },
  )
/** What became of a request: `not_taken`, and it will not be, should it come yet; `going`: to be asked again. Where it was `taken`, what it was answered with. */
export interface Settled {
  state: 'taken' | 'not_taken' | 'going'
  commission_id?: string
  run?: number | null
  stopped?: boolean
  status?: string
  code?: string
  note_taken?: boolean | null
  /** The familiar that was made. */
  session_id?: string
}
/** Of a request no reply came to, by its number (`request`, `randomId`). `commission`: what was said to that one; without, work that was handed over, or a familiar that was to be made. */
export const settleRequest = (request: string, commission?: string, timeout?: number) =>
  send<Settled>('post', `/console/requests/${encodeURIComponent(request)}/settle`, commission ? { commission_id: commission } : {}, undefined, timeout)
const SETTLE_MOST_MS = 6000
const SETTLE_PAUSE_MS = 1500
/** The same, tried for a few seconds in all, however long the host takes to say anything. Null where nobody could say by then. */
export async function whatBecameOf(request: string, commission?: string): Promise<Settled | null> {
  const until = Date.now() + SETTLE_MOST_MS
  const ask = async () => {
    for (;;) {
      try {
        const settled = await settleRequest(request, commission, until - Date.now())
        if (settled.state !== 'going') return settled
      } catch (failure) {
        // The host has no answer to that, and will have none.
        const status = (failure as { response?: { status?: number } } | undefined)?.response?.status ?? 0
        if ((status >= 400 && status < 500) || status === 501) return null
      }
      if (Date.now() + SETTLE_PAUSE_MS >= until) return null
      await new Promise((next) => setTimeout(next, SETTLE_PAUSE_MS))
    }
  }
  // (One that failed is not over at its own limit: whether the server is there at all is looked at first, `utils/request.ts`.)
  let limit: ReturnType<typeof setTimeout> | undefined
  const late = new Promise<null>((tell) => { limit = setTimeout(() => tell(null), SETTLE_MOST_MS) })
  return Promise.race([ask(), late]).finally(() => clearTimeout(limit))
}
export interface EphemeralAnswer {
  success: boolean
  answer?: string
  text?: string
  model?: string
  needs_disk?: boolean
  cancelled?: boolean
  error?: string | null
}
const EPHEMERAL_TIMEOUT_MS = 72_000
const LAND_TIMEOUT_MS = 95_000
export const askEphemeralCommission = (commissionId: string, question: string, timeout = 30) =>
  send<EphemeralAnswer>(
    'post',
    `/console/commissions/${encodeURIComponent(commissionId)}/ask_ephemeral`,
    { question, timeout },
    undefined,
    EPHEMERAL_TIMEOUT_MS,
  )
/**
 * Answer what a familiar asks: `choice` for a request for approval, `text` for words, `selected`
 * for the options of its questions that were picked (by each question's id). `note` is a sentence
 * added to a choice, passed on to the familiar once the answer is in: `note_taken` says whether it was
 * (null: it took longer than the route waits for it, and is still being passed on). `then_stop`: once
 * the answer is taken, the run that asked is stopped as well; `stopped` says whether it was, and what worked on it closed.
 * Where it is false it can be stopped once more, also when it is down as stopped. What fails once the answer is taken is not
 * an error of the request.
 */
export interface CommissionAnswer {
  text?: string
  choice?: string
  question_id?: string
  selected?: Record<string, string[]>
  note?: string
  then_stop?: boolean
  /** The number of this request, to ask by what became of it (`settleRequest`). */
  request?: string
}
export const answerCommission = (commissionId: string, answer: CommissionAnswer) =>
  send<{ success: boolean; note_taken?: boolean | null; stopped?: boolean; status?: string; code?: string }>('post', `/console/commissions/${encodeURIComponent(commissionId)}/answer`, answer)
/** `run`: which run of it is meant, where that is known. Then no later one is stopped, and it fails unless all that worked on it took the stop. */
export const stopCommission = (commissionId: string, run?: number | null) =>
  send<{ status: string; stopped?: boolean }>('post', `/console/commissions/${encodeURIComponent(commissionId)}/stop`, run == null ? undefined : { run })
/**
 * Have back what was said to it: one sentence (`entry`, of its journal) as long as it waits for its turn; without, all of it, which stops
 * it as above. `seen`, `own`: the last row of the journal that was here as the user took it back, and the numbers of what they had said
 * by then and was not in it yet. Told more than that, from another window, it goes on (`told_since`).
 */
export const takeBackCommission = (commissionId: string, what: { entry: string } | { run?: number | null; seen?: number; own?: string[] }) =>
  send<{ stopped?: boolean }>('post', `/console/commissions/${encodeURIComponent(commissionId)}/take-back`, 'entry' in what || what.run != null || what.seen != null ? what : undefined)

// -- more familiars for a project that is there -------------------------------------

/** Add a familiar to a project: whether it works in a worktree of its own (`seat` "tree") is the service's to tell. */
export const addMember = (project: string, form: { preset?: string; title?: string; duty?: string; lanlan_name?: string | null }) =>
  send<{ session_id: string; seat: string }>('post', '/console/familiars/member', {
    project, preset: form.preset || undefined, title: form.title || undefined, duty: form.duty || undefined,
    lanlan_name: form.lanlan_name || undefined,
  })
/** Give a project its leader; `made` false when it had one. */
export const giveLeader = (project: string, characterName?: string | null) =>
  send<{ session_id: string; made: boolean }>('post', '/console/space/projects/leader', { project, lanlan_name: characterName || undefined })

// -- the git worktrees familiars work in, and landing what they changed ------------------

const tree = (id: string, action: string) => `/console/worktrees/${encodeURIComponent(id)}/${action}`
export const listWorktrees = (project?: string | null) =>
  get<{ worktrees: Worktree[] }>('/console/worktrees', project ? { project } : undefined)
/** Merge what it holds into the project's directory, or commit to a branch / open a PR when `payload` specifies it. */
export const landWorktree = (id: string, payload?: LandWorktreePayload) =>
  send<Landing>('post', tree(id, 'land'), payload, undefined, payload && payload.strategy && payload.strategy !== 'working_files' ? LAND_TIMEOUT_MS : undefined)
export const repairWorktreePr = (id: string) =>
  send<{ success: boolean }>('post', tree(id, 'repair-pr'), undefined, undefined, LAND_TIMEOUT_MS)
export const setWorktreePrAutoRepair = (id: string, enabled: boolean) =>
  send<{ success: boolean }>('post', tree(id, 'auto-repair-pr'), { enabled })
export const getFamiliarPullRequest = (sessionId: string) =>
  get<{ pull_request: WorktreePullRequest | null }>(`/console/familiars/${encodeURIComponent(sessionId)}/pull-request`)
/** Remove it with what it holds. */
export const discardWorktree = (id: string) => send<{ removed: boolean }>('post', tree(id, 'discard'))
/** Leave it to the user: nothing reminds of it any more. */
export const keepWorktree = (id: string) => send<{ worktree: Worktree }>('post', tree(id, 'keep'))
export const openWorktree = (id: string) => send<{ success: boolean }>('post', tree(id, 'open'))
export const getLanding = () => get<LandingSettings>('/console/landing')
export const setLanding = (changes: Partial<LandingSettings>) => send<LandingSettings>('post', '/console/landing', changes)

// -- what happened among the familiars, and who waits for whom ----------------------

/** A session of a familiar, the user, or a free place a commission waits for. */
export interface TimelineParty {
  type: 'session' | 'user' | 'place' | (string & {})
  session_id?: string | null
  commission_id?: string | null
}

/** One thing that happened. The page passes over a `kind` it does not know. */
export interface TimelineEntry {
  cursor: string
  at: number
  kind: string
  lanlan_name: string | null
  project: string | null
  session_id: string | null
  commission_id: string | null
  peer: TimelineParty | null
  text: string
  detail: Record<string, unknown>
}

export interface TimelinePage {
  entries: TimelineEntry[]
  /** What to pass as `after` for the page after this one. */
  next: string
  more: boolean
  /** Stands after everything on record now: from here on only what is new comes. */
  latest: string
}

/** Who waits for whom right now. */
export interface Wait {
  kind: 'queue' | 'place' | 'user' | 'notice' | 'child' | 'ask' | (string & {})
  waiter: TimelineParty
  target: TimelineParty
  since: number
  text: string
  lanlan_name: string | null
  projects: string[]
}

export const getTimeline = (params: { project?: string | null; after?: string; limit?: number } = {}) => {
  const query: Record<string, string | number> = {}
  if (params.project) query.project = params.project
  if (params.after) query.after = params.after
  if (params.limit) query.limit = params.limit
  return get<TimelinePage>('/console/timeline', query)
}
/** How a familiar stood where a page begins reading: it was at something already. */
export interface SceneStanding {
  session_id: string
  commission_id: string
  look: 'working' | 'waiting_user' | 'resting' | 'queued' | (string & {})
  since: number
}

/**
 * Where to begin reading for what happened lately: `after` is empty when that is the beginning of
 * the record. `before` is how many entries come before it, `scene` how the familiars stood there.
 * (Missing from a service from before they were added.)
 */
export const getTimelineStart = () =>
  get<{ after: string; latest: string; before?: number; scene?: SceneStanding[] }>('/console/timeline/start')
export const getWaits = (project?: string | null) =>
  get<{ waits: Wait[]; more: boolean }>('/console/waits', project ? { project } : undefined)

/** One task of the list a leader shares with its team, as the leader and its members wrote it. */
export interface TeamTask {
  id: string
  subject: string
  status: 'pending' | 'in_progress' | 'completed' | (string & {})
  /** The name of the member that took it (as the leader named it when it started the team); empty for nobody yet. */
  owner: string
  /** The ids of the tasks it waits for, and of those that wait for it. */
  blocked_by: string[]
  blocks: string[]
  description: string
  /** True when the description is longer than the host gives: only its beginning is here. */
  description_cut: boolean
  /**
   * Of the member whose part a task is, on the tasks the host put there when the team was formed: that
   * member's commission (kept on the list), and how its part stands (finer than `status`: handed back,
   * merged, not merged, stuck, failed, stopped) and why it was not merged, both read from the ledger as
   * the list is asked for. Absent on tasks the leader or a member wrote, and the last two where the
   * member's commission is not on record.
   */
  metadata?: { team_member?: string; team_state?: string; team_reason?: string }
}

/**
 * The list a leader shares with its team as it stands now: never as it stood at an earlier moment.
 * Empty when the team wrote none yet, when it cannot be read, and for a familiar that leads no team.
 */
export interface TeamTaskList {
  tasks: TeamTask[]
  /** How many more tasks there are than were given. */
  more: number
  /** When the list was last written; null when there is none. */
  updated_at: number | null
  /** Stands for the file as it was read: passed back as `known_revision`, an unchanged list is not sent again. */
  revision?: string | null
}

/** The list a leader shares now; `{ revision, unchanged: true }` while it is as `knownRevision` had it. */
export const getTeamTasks = (leaderSessionId: string, knownRevision?: string | null) =>
  get<TeamTaskList & { unchanged?: boolean }>(
    `/console/familiars/${encodeURIComponent(leaderSessionId)}/team-tasks`, knownRevision ? { known_revision: knownRevision } : undefined,
  )

// -- one familiar: what was said in it, what it used ---------------------------------

export interface TranscriptCall {
  name: string
  /** Its arguments as JSON text, cut when long. */
  arguments: string
  cut: boolean
}

export interface TranscriptEntry {
  /** Its place in the record: what `before` and `at` are given. */
  at: number
  role: 'user' | 'assistant' | 'tool_result' | 'notice' | 'summary' | (string & {})
  text: string
  /** True when `text` was cut: the whole entry is read with `at`. */
  cut: boolean
  calls: TranscriptCall[]
  /** The tool a result is of, or the kind of a notice. */
  tool: string | null
  failed: boolean
  pictures: number
  time: number | null
}

export interface TranscriptPage {
  /** A missing local record is either empty or held by a separate runtime. */
  readable: boolean
  reason?: 'dsh' | 'other_runtime' | 'empty' | (string & {})
  entries: TranscriptEntry[]
  /** What to pass as `before` for the page before this one; null at the beginning. */
  before: number | null
}

export const getTranscript = (sessionId: string, params: { before?: number | null; limit?: number; at?: number } = {}) => {
  const query: Record<string, string | number> = {}
  if (params.before !== undefined && params.before !== null) query.before = params.before
  if (params.limit) query.limit = params.limit
  if (params.at !== undefined) query.at = params.at
  return get<TranscriptPage>(`/console/familiars/${encodeURIComponent(sessionId)}/transcript`, query)
}

export interface UsageCount {
  requests: number
  input: number
  output: number
  cache_read: number
  cache_write: number
  tokens: number
}

export interface SessionUsage {
  session: UsageCount & { context_tokens: number }
  window: { window: number; compact_at?: number } | null
  /** Its latest commission: what the work it belongs to used, and what it may before the user is asked. */
  commission: { id: string; title: string; status: string; used: number; limit: number | null; own: UsageCount } | null
}

export interface CommissionUsage {
  commission: UsageCount
  used: number
  limit: number | null
  session: (UsageCount & { context_tokens: number }) | null
  window: { window: number; compact_at?: number } | null
}

/** One place in what was said where the words looked for occur. */
export interface TranscriptHit {
  /** Opened whole with `getTranscript(id, { at })`. */
  at: number
  role: TranscriptEntry['role']
  tool: string | null
  excerpt: string
  time: number | null
}

export interface TranscriptSearch {
  readable: boolean
  reason?: TranscriptPage['reason']
  /** The latest first. */
  hits: TranscriptHit[]
  /** How many places there are in all. */
  total: number
  /** False when the record is so long that only its end was looked through. */
  whole: boolean
}

export const searchTranscript = (sessionId: string, query: string) =>
  get<TranscriptSearch>(`/console/familiars/${encodeURIComponent(sessionId)}/transcript/search`, { q: query })

export const getSessionUsage = (sessionId: string) =>
  get<SessionUsage>(`/console/familiars/${encodeURIComponent(sessionId)}/usage`)
export interface SessionContextBreakdown {
  system: number
  tools: number
  space_brief: number
  messages: number
  compact_buffer: number
  free: number
  free_hard?: number
  total_used?: number
  compaction_window: number
  hard_limit: number
  estimated?: boolean
}
export const getSessionContext = (sessionId: string) =>
  get<{ context: SessionContextBreakdown }>(`/console/sessions/${encodeURIComponent(sessionId)}/context`)
export const getCommissionUsage = (commissionId: string) =>
  get<CommissionUsage>(`/console/commissions/${encodeURIComponent(commissionId)}/usage`)

// -- the commissions ------------------------------------------------------------------

export interface CommissionRow {
  id: string
  title: string
  /** As the ledger has it, or `resting`. */
  status: string
  reason: string
  result: string
  source: string
  route: string | null
  project: string | null
  lanlan_name: string | null
  parent_id: string | null
  session_id: string | null
  session: { name: string; kind: string; preset: string; title: string } | null
  runtime: string | null
  plugin_id: string | null
  entry_id: string | null
  created_at: number
  started_at: number | null
  ended_at: number | null
  updated_at: number
  usage: { requests: number; tokens: number }
  ask: BoardAsk | null
}

export const listCommissions = (
  params: { status?: string[]; project?: string | null; loose?: boolean; days?: number; limit?: number } = {},
) => {
  const query: Record<string, string | number> = {}
  if (params.status?.length) query.status = params.status.join(',')
  if (params.loose) query.loose = '1'
  else if (params.project) query.project = params.project
  if (params.days !== undefined) query.days = params.days
  if (params.limit) query.limit = params.limit
  return get<{ commissions: CommissionRow[]; more: boolean }>('/console/commissions', query)
}

export interface CommissionDetailFamiliar {
  session_id?: string | null
  name?: string | null
  kind?: string | null
  preset?: string | null
  title?: string | null
  level?: number | null
  leveled?: boolean
  reached?: number | null
}

export interface CommissionLandedFile {
  path: string
  status?: string | null
  added?: number | null
  deleted?: number | null
}

export interface CommissionDetail {
  id: string
  status: string
  /** The rows of what the user said to it and it does not have yet, while it is at work: each can be taken back. */
  unheard?: number[]
  title: string
  dispatch_text?: string | null
  user_text?: string | null
  full_result?: string | null
  full_result_truncated?: boolean
  result?: string | null
  status_reason?: string | null
  reason?: string | null
  route?: string | null
  source?: string | null
  plugin_id?: string | null
  parent_id?: string | null
  session_id?: string | null
  project?: string | null
  lanlan_name?: string | null
  familiar?: CommissionDetailFamiliar | null
  session?: { name: string; kind: string; preset: string; title: string } | null
  usage?: {
    requests?: number
    tokens?: number
    input?: number
    output?: number
    cache_read?: number
    cache_write?: number
    tokens_in?: number
    tokens_out?: number
    tokens_cache_read?: number
    tokens_cache_write?: number
    allowed?: number | null
  } | null
  has_plan?: boolean
  has_diff?: boolean
  landed_files?: Array<string | CommissionLandedFile>
  artifact_count?: number
  ask?: BoardAsk | null
  created_at?: number | null
  started_at?: number | null
  ended_at?: number | null
}

export interface CommissionEventItem {
  seq: number
  kind: string
  ts: number
  payload: Record<string, unknown>
}

export interface CommissionEventsPage {
  items: CommissionEventItem[]
  next_after: number | null
  has_more: boolean
}

export interface CommissionDiffFileSummary {
  path: string
  status: string
  additions?: number
  deletions?: number
  binary?: boolean
  size_bytes?: number
}

export interface CommissionDiffSummary {
  available: boolean
  reason?: string | null
  files: CommissionDiffFileSummary[]
  truncated?: boolean
}

export interface CommissionFileDiff {
  path: string
  patch: string
  truncated?: boolean
  omitted_by_budget?: boolean
  binary?: boolean
  size_bytes?: number
}

export interface CommissionPlanView {
  available: boolean
  content: string
  truncated?: boolean
  approved_at?: number | null
}

export interface CommissionArtifactItem {
  artifact_id: string
  name: string
  mime: string
  size_bytes?: number | null
  caption?: string | null
  exists: boolean
  preview_url?: string | null
}

export interface CommissionArtifactsView {
  items: CommissionArtifactItem[]
}

/** A piece of a paragraph that looks alike. */
export interface HandedRun { text: string; bold?: boolean; italic?: boolean }
/** One cell of a table: its text, or that with how it is written. */
export type HandedCell = string | { text: string; number?: boolean; bold?: boolean; span?: number }
export type HandedBlock =
  | { type: 'heading' | 'item'; level: number; marker?: string; runs: HandedRun[] }
  | { type: 'paragraph'; marker?: string; runs: HandedRun[] }
  | { type: 'table'; rows: HandedCell[][] }
/** `large`: more than is read, so none of it is here. */
export interface HandedSheet { name: string; rows: HandedCell[][]; truncated: boolean; large?: boolean }
/** What there is to see of a file that was handed over (`nekopower/host/handed_files.py`, `view_of`). A PDF and a picture are fetched as they are. */
export type HandedFileView =
  | { kind: 'pdf' }
  | { kind: 'picture' }
  | { kind: 'document'; blocks: HandedBlock[]; truncated: boolean }
  | { kind: 'sheets'; sheets: HandedSheet[]; truncated: boolean }
  | { kind: 'slides'; slides: { number: number; lines: string[] }[]; truncated: boolean }
  | { kind: 'markdown'; text: string; truncated: boolean }
  | { kind: 'text'; text: string; truncated: boolean }
  | { kind: 'closed'; why: 'kind' | 'locked' | 'large' | 'broken' | 'changed' | 'gone' }

export const getCommissionDetail = (commissionId: string) =>
  get<CommissionDetail>(`/console/commissions/${encodeURIComponent(commissionId)}`)

export const getCommissionEvents = (
  commissionId: string,
  params: { after?: number; limit?: number } = {},
) => {
  const query: Record<string, string | number> = {}
  if (typeof params.after === 'number' && Number.isFinite(params.after)) query.after = params.after
  if (typeof params.limit === 'number' && Number.isFinite(params.limit)) query.limit = params.limit
  return get<CommissionEventsPage>(
    `/console/commissions/${encodeURIComponent(commissionId)}/events`,
    query,
  )
}

export const getCommissionDiff = (commissionId: string) =>
  get<CommissionDiffSummary>(`/console/commissions/${encodeURIComponent(commissionId)}/diff`)

export const getCommissionFileDiff = (commissionId: string, file: string) =>
  get<CommissionFileDiff>(
    `/console/commissions/${encodeURIComponent(commissionId)}/diff`,
    { file },
  )

export const getCommissionPlan = (commissionId: string) =>
  get<CommissionPlanView>(`/console/commissions/${encodeURIComponent(commissionId)}/plan`)

export const getCommissionArtifacts = (commissionId: string) =>
  get<CommissionArtifactsView>(`/console/commissions/${encodeURIComponent(commissionId)}/artifacts`)

export const getCommissionArtifactContentUrl = (commissionId: string, artifactId: string) =>
  `${API_BASE_URL}/console/commissions/${encodeURIComponent(commissionId)}/artifacts/${encodeURIComponent(artifactId)}/content`

export const getCommissionArtifactView = (commissionId: string, artifactId: string) =>
  get<HandedFileView>(`/console/commissions/${encodeURIComponent(commissionId)}/artifacts/${encodeURIComponent(artifactId)}/view`)

/** Shows the directory it lies in, on the machine the host runs on. */
export const openCommissionArtifactFolder = (commissionId: string, artifactId: string) =>
  send<{ success: boolean }>('post', `/console/commissions/${encodeURIComponent(commissionId)}/artifacts/${encodeURIComponent(artifactId)}/open-folder`)

// -- the model each kind of familiar is sent to ----------------------------------------

export interface RoleModelInEffect {
  /** "starter": the model of the session that starts it; then nothing else is said. */
  follows: 'starter' | null
  slot?: string | null
  model?: string | null
  /** Whether it is the task agent model of the main app. */
  agent?: boolean
  free?: boolean
  /** Why its setting could not be used and its default was; null when it could. */
  fallback: string | null
}

export interface RoleModelPreset {
  preset: string
  label: string
  source: string
  valid: boolean
  /** The id of a slot, "inherit", or null for its default. */
  setting: string | null
  /** Present when scoped to a project: what the global setting is for this preset. */
  global_setting?: string | null
  default: 'agent' | 'advanced' | 'inherit' | (string & {})
  can_inherit: boolean
  in_effect: RoleModelInEffect
}

export interface RoleModelSlot {
  slot_id: string
  name: string
  source: string
  host_api: string | null
  model: string | null
  configured: boolean
  free: boolean
  error_code: string | null
}

export interface RoleModelsView {
  project?: string | null
  presets: RoleModelPreset[]
  /** The slots of the model panel that can call tools, in its order: read each time, none is written in the page. */
  slots: RoleModelSlot[]
  slots_error: string | null
}

export const getRoleModels = (project?: string | null) =>
  get<RoleModelsView>('/console/role-models', project ? { project } : undefined)
export const setRoleModel = (preset: string, value: string | null, project?: string | null) =>
  send<RoleModelsView>('post', '/console/role-models', project ? { preset, value, project } : { preset, value })

// -- colony node layout persistence ----------------------------------------------------

export interface ColonyLayoutPosition {
  x: number
  y: number
}

export const getColonyLayout = () =>
  get<{ positions: Record<string, ColonyLayoutPosition> }>('/console/colony/layout')
export const saveColonyLayout = (
  positions: Record<string, ColonyLayoutPosition | null>,
  options?: { merge?: boolean },
) => send<{ positions: Record<string, ColonyLayoutPosition> }>('put', '/console/colony/layout', {
  positions,
  ...(options?.merge ? { merge: true } : {}),
})

// -- the MCP tools ---------------------------------------------------------------------

export interface McpServer {
  server: string
  /** What was set for it; "auto": nothing of its own, it goes by the setting all servers share. */
  mode: PermissionMode
  effective: Exclude<PermissionMode, 'auto'>
  tools: Array<{ id: string; name: string; description: string }>
}

export interface McpView {
  version: number
  adapter: 'running' | 'stopped' | 'missing' | (string & {})
  plugins_on: boolean
  category: { mode: PermissionMode; auto: Exclude<PermissionMode, 'auto'> }
  servers: McpServer[]
  unreadable: boolean
}

export const getMcp = () => get<McpView>('/console/mcp')
/** Set one server, or with `server` null the setting all of them share. */
export const setMcpPermission = (server: string | null, mode: PermissionMode, expectedVersion: number) =>
  send<McpView>('post', '/console/mcp/permission', { server: server ?? undefined, mode, expected_version: expectedVersion })

// -- how much one commission may use ---------------------------------------------------

export interface UsageLimit {
  /** What holds now; null for no limit. */
  tokens: number | null
  /** What the user set; null while the default holds. */
  set: number | null
  default: number | null
  min: number
  max: number
}

export const getUsageLimit = () => get<UsageLimit>('/console/usage-limit')
export const setUsageLimit = (tokens: number | null) => send<UsageLimit>('post', '/console/usage-limit', { tokens })

// -- the runtime --------------------------------------------------------------

export const getRuntime = () => get<RuntimeView>('/console/runtime')
export const getRuntimes = () => get<RuntimesView>('/console/runtimes')
export const setDefaultRuntime = (runtime: string) =>
  send<RuntimesView>('post', '/console/runtimes/default', { runtime })
export const installDsh = () => send<RuntimeView>('post', '/console/runtime/dsh/install')
export const uninstallDsh = (purge: boolean) => send<RuntimeView>('post', '/console/runtime/dsh/uninstall', { purge })

// -- permissions ----------------------------------------------------------------

export const getPermissions = () => get<PermissionsView>('/console/permissions')
export const setPermission = (category: string, mode: PermissionMode, expectedVersion: number) =>
  send<PermissionsView>('post', '/console/permissions', { category, mode, expected_version: expectedVersion })

// -- the model's window ---------------------------------------------------------

export const getWindow = () => get<{ window: ModelWindow | null }>('/console/window')
export const setWindow = (changes: WindowChanges) => send<{ window: ModelWindow }>('post', '/console/window', changes)

// -- where things are & disk space management -----------------------------------

/** How much room a disk has for new work: `low` is worth saying, `blocked` means nothing new is begun. */
export type DiskLevel = 'ok' | 'low' | 'blocked'

export interface DiskUsage {
  total: number
  used: number
  free: number
  /** Missing from a service older than this page. */
  level?: DiskLevel
}

export interface LowDisk {
  /** As the user knows it: `C:` on Windows, the mount point elsewhere. */
  disk: string
  free: number
  level: DiskLevel
  /** Whether NekoPower's own data is on it. */
  data: boolean
  /** The projects that work on it. */
  projects: string[]
}

export interface DiskSpace {
  level: DiskLevel
  low_bytes: number
  block_bytes: number
  /** The disks that are low, the fullest first. */
  disks: LowDisk[]
}

export type StorageCategoryKey =
  | 'worktrees'
  | 'work_dirs'
  | 'transcripts'
  | 'space'
  | 'dsh'
  | 'browser_profile'
  | 'other'
  | (string & {})

export interface StorageCategory {
  key: StorageCategoryKey
  bytes: number
  bytes_whole: boolean
  count: number
  reclaimable_bytes: number
  cleanable: boolean
}

export interface StorageWorktree {
  id: string
  kind: 'tracked' | 'orphan' | (string & {})
  project: string | null
  title: string
  session_name: string
  session_id: string | null
  commission_id: string | null
  state: TreeState | 'discarding' | 'orphan'
  reason: string
  conflicts: string[]
  path: string
  workdir: string
  exists: boolean
  bytes: number
  bytes_whole: boolean
  created_at: number | null
  updated_at: number | null
  can_clean: boolean
  can_land: boolean
  stale: boolean
}

export interface StorageWorkDir {
  id: string
  scope: 'session' | 'project' | (string & {})
  project: string
  session_id: string | null
  session_name: string
  title: string
  session_status: string
  path: string
  bytes: number
  bytes_whole: boolean
  file_count: number
  empty: boolean
  last_active_at: number | null
  in_use: boolean
  can_clean: boolean
  stale: boolean
  referenced_by_project: boolean
}

export interface StorageTranscripts {
  bytes: number
  bytes_whole: boolean
  sessions: number
  expired_count: number
  expired_bytes: number
  outputs_count: number
  outputs_bytes: number
}

/** What the task agents handed over that lies in the host's own directories: no cleaning but its own removes it. */
export interface StorageHanded {
  count: number
  bytes: number
  /** How far the record was read for this. With the ids it says which files the user was told of: those go, and no newer one. */
  upto: number
  files: Array<{ id: string; name: string; bytes: number }>
}

export type TranscriptCleanMode = 'expired' | 'outputs' | 'handed'

export interface StorageSettingsValues {
  auto_clean_work_dirs: boolean
  work_dir_kept_days: number
  auto_clean_worktrees: boolean
  worktree_kept_days: number
}

export interface StorageSettings extends StorageSettingsValues {
  transcript_kept_days: number
  min_days: number
  max_days: number
  defaults: StorageSettingsValues
}

export interface StorageOverview {
  disk: DiskUsage | null
  total_bytes: number
  total_whole: boolean
  reclaimable_bytes: number
  categories: StorageCategory[]
  places: Place[]
  worktrees: StorageWorktree[]
  worktrees_more: number
  work_dirs: StorageWorkDir[]
  work_dirs_more: number
  transcripts: StorageTranscripts
  handed: StorageHanded
  settings: StorageSettings
}

export interface WorkDirCleanResult {
  cleaned: string[]
  freed_bytes: number
  failed: Array<{ id: string; code: string }>
}

export interface WorktreeCleanResult {
  cleaned: string[]
  deferred: string[]
  freed_bytes: number
  failed: Array<{ id: string; code: string }>
}

export interface TranscriptCleanResult {
  cleaned: number
  freed_bytes: number
  skipped: number
  /** Of what was handed over: how many there are by now that the user was not told of. They stay. */
  newer?: number
}

export type StorageOpenKind = 'place' | 'work_dir' | 'worktree'

export const getPlaces = () => get<{ places: Place[] }>('/console/places')
export const openPlace = (key: string) => send<{ success: boolean }>('post', '/console/places/open', { key })
export const getDiskSpace = () => get<DiskSpace>('/console/storage/space')
export const getStorage = () => get<StorageOverview>('/console/storage')
export const setStorageSettings = (changes: Partial<StorageSettingsValues>) =>
  send<{ settings: StorageSettings }>('post', '/console/storage/settings', changes)
export const cleanWorkDirs = (ids: string[]) =>
  send<WorkDirCleanResult>('post', '/console/storage/work-dirs/clean', { ids }, undefined, CLEAN_TIMEOUT_MS)
export const cleanWorktrees = (ids: string[]) =>
  send<WorktreeCleanResult>('post', '/console/storage/worktrees/clean', { ids }, undefined, CLEAN_TIMEOUT_MS)
export const cleanTranscripts = (mode: TranscriptCleanMode = 'expired', seen?: { upto: number; ids: string[] }) =>
  send<TranscriptCleanResult>('post', '/console/storage/transcripts/clean', { mode, ...seen }, undefined, CLEAN_TIMEOUT_MS)
export const openStorageItem = (kind: StorageOpenKind, id: string) =>
  send<{ success: boolean }>('post', '/console/storage/open', { kind, id })

// -- the task agent space -------------------------------------------------------

export const listProjects = () => get<{ projects: SpaceProject[] }>('/console/space/projects')
export const listStrayTopics = () => get<{ topics: SpaceStrayTopic[] }>('/console/space/stray-topics')
export const setProjectWorkdir = (project: string, workdir: string) =>
  send<{ project: SpaceProject }>('post', '/console/space/projects/workdir', { project, workdir })
export const setProjectPRDelivery = (project: string, delivery: ProjectPRDelivery | null) =>
  send<{ project: SpaceProject }>('post', '/console/space/projects/pr-delivery', { project, delivery })
/** Put a project away into the archive: nothing is removed, and a commission that names it brings it back. */
export const archiveProject = (project: string) =>
  send<{ project: SpaceProject }>('post', '/console/space/projects/archive', { project })
/** Show the system's dialog for choosing a folder; `path` is absent when the user closed it. */
export const pickDirectory = (start?: string | null) =>
  send<{ path?: string; cancelled?: boolean }>('post', '/console/space/pick-directory', { start: start || undefined }, undefined, PICK_TIMEOUT_MS)
export const readRules = (scope?: SpaceScope) => get<{ text: string }>('/console/space/rules', scopeParams(scope))
export const writeRules = (text: string, scope: SpaceScope = {}) =>
  send<{ text: string }>('put', '/console/space/rules', { text, project: scope.project || undefined, archive_year: scope.archive_year || undefined })
export const readIndex = (scope?: SpaceScope) => get<{ text: string }>('/console/space/index', scopeParams(scope))
export const listEntries = (scope?: SpaceScope) => get<{ entries: SpaceEntry[] }>('/console/space/entries', scopeParams(scope))
export const readEntry = (id: string, scope?: SpaceScope) =>
  get<{ entry: SpaceEntry }>(`/console/space/entries/${encodeURIComponent(id)}`, scopeParams(scope))
export const fileEntry = (entry: { title: string; content: string; description?: string; kind?: string }, scope: SpaceScope = {}) =>
  send<{ entry: SpaceEntry }>('post', '/console/space/entries', { ...entry, project: scope.project || undefined })
export const editEntry = (
  id: string,
  changes: { title?: string; description?: string; kind?: string; content?: string },
  scope: SpaceScope = {},
) => send<{ entry: SpaceEntry }>('patch', `/console/space/entries/${encodeURIComponent(id)}`, {
  ...changes,
  project: scope.project || undefined,
  archive_year: scope.archive_year || undefined,
})
export const deleteEntry = (id: string, scope?: SpaceScope) =>
  send<{ success: boolean }>('delete', `/console/space/entries/${encodeURIComponent(id)}`, undefined, scopeParams(scope))
export const confirmSpaceEntry = (id: string, scope?: SpaceScope) =>
  send<{ entry: SpaceEntry }>('post', `/console/space/entries/${encodeURIComponent(id)}/confirm`, {
    project: scope?.project || undefined,
  })
export interface SpaceLayerStatus {
  at: number | null
  tried: number | null
  parse_failures: number
  has_rules_mark: boolean
}
export interface SpaceStatus {
  tidying: boolean
  review_enabled: boolean
  consolidate_enabled: boolean
  upkeep_interval_seconds: number
  upkeep_at: number | null
  since: number | null
  review_backoff_until: number | null
  layers: Record<string, SpaceLayerStatus>
}
export interface SpaceTidyResult {
  ran: boolean
  reason?: string
  layers: string[]
  failed_layers?: string[]
  failed?: string[]
  status?: SpaceStatus
}
export const getSpaceStatus = (project?: string | null) =>
  get<{ status: SpaceStatus }>('/console/space/status', project ? { project } : undefined)
export const tidySpace = (project?: string | null) =>
  send<SpaceTidyResult>('post', '/console/space/tidy', project ? { project } : {}, undefined, CLEAN_TIMEOUT_MS)
export const listRemoved = (scope?: SpaceScope) => get<{ removed: unknown[] }>('/console/space/removed', scopeParams(scope))
export const unremoveSpaceNote = (title: string, scope?: SpaceScope) =>
  send<{ success: boolean }>('delete', '/console/space/removed', undefined, {
    title,
    ...(scope?.project ? { project: scope.project } : {}),
  })
export const listReviews = (project?: string | null, archiveYear?: string | null) =>
  get<{ reviews: SpaceReview[] }>(
    '/console/space/reviews',
    // Of an archived project by its year: one begun after it under the same name has reviews of its own.
    project ? { project, ...(archiveYear ? { archive_year: archiveYear } : {}) } : undefined,
  )
export const readReview = (commissionId: string) =>
  get<{ review: SpaceReview }>(`/console/space/reviews/${encodeURIComponent(commissionId)}`)
export const deleteReview = (commissionId: string) =>
  send<{ success: boolean }>('delete', `/console/space/reviews/${encodeURIComponent(commissionId)}`)

// -- how she likes tasks done ---------------------------------------------------

export const listPreferences = () => get<{ preferences: TaskPreference[] }>('/console/preferences')
export const editPreference = (id: number, changes: { text?: string; active?: boolean }) =>
  send<{ preference: TaskPreference }>('patch', `/console/preferences/${id}`, changes)
export const removePreference = (id: number) => send<{ success: boolean }>('delete', `/console/preferences/${id}`)

// -- built-in periodic & one-shot cron jobs -------------------------------------

export type CronDelivery = 'passive' | 'proactive' | 'silent'

export interface CronJob {
  id: string
  name: string
  schedule: string
  recurring: boolean
  prompt: string
  project: string | null
  session_id: string | null
  lanlan_name: string
  delivery: CronDelivery | (string & {})
  jitter_seconds: number
  enabled: boolean
  created_at: number
  updated_at: number
  expires_at: number | null
  next_run_at: number | null
  last_run_at: number | null
  last_commission_id: string | null
  last_status: string
  missed_count: number
  catch_up: boolean
}

export interface CronJobCreate {
  name: string
  schedule: string
  prompt: string
  recurring?: boolean
  project?: string | null
  session_id?: string | null
  delivery?: CronDelivery
  enabled?: boolean
  catch_up?: boolean
  no_expiry?: boolean
}

export interface CronJobUpdate {
  name?: string
  schedule?: string
  prompt?: string
  recurring?: boolean
  project?: string | null
  session_id?: string | null
  delivery?: CronDelivery
  enabled?: boolean
  catch_up?: boolean
  no_expiry?: boolean
  expires_at?: number | null
}

export const listCronJobs = (characterName?: string | null) =>
  get<{ jobs: CronJob[] }>('/console/cron/jobs', characterName ? { lanlan_name: characterName } : undefined)
export const createCronJob = (payload: CronJobCreate) =>
  send<{ job: CronJob }>('post', '/console/cron/jobs', payload)
export const updateCronJob = (jobId: string, payload: CronJobUpdate) =>
  send<{ job: CronJob }>('patch', `/console/cron/jobs/${encodeURIComponent(jobId)}`, payload)
export const deleteCronJob = (jobId: string) =>
  send<{ success: boolean }>('delete', `/console/cron/jobs/${encodeURIComponent(jobId)}`)
export const runCronJobNow = (jobId: string) =>
  send<{ success: boolean; status?: 'dispatched' | 'skipped' | 'low_disk' | (string & {}); commission_id?: string | null; job?: CronJob }>(
    'post', `/console/cron/jobs/${encodeURIComponent(jobId)}/run`,
  )
