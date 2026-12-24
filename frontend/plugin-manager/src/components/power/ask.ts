/** What a familiar asks the user while it waits, as the pages word it. */
import { inject, provide } from 'vue'
import type { InjectionKey } from 'vue'
import { consoleErrorCode } from '@/api/console'
import type { BoardAsk, CommissionAnswer } from '@/api/console'
import { describeConsoleError } from './powerFormat'
import { capabilityMessageKey } from '@/utils/pluginCapabilities'

type Translate = (key: string, named?: Record<string, unknown>) => string
type Exists = (key: string) => boolean

const text = (value: unknown) => (typeof value === 'string' ? value : '')

const PLAN_APPROVAL_KEY_PREFIX = 'agent.ask.planApproval.'
const POWER_PLAN_APPROVAL_PREFIX = 'power.ask.planApproval.'

const PLAN_OPTION_VALUE_KEYS: Record<string, { label: string; description: string }> = {
  approve_keep: {
    label: `${POWER_PLAN_APPROVAL_PREFIX}approveKeepLabel`,
    description: `${POWER_PLAN_APPROVAL_PREFIX}approveKeepDesc`,
  },
  approve_clear: {
    label: `${POWER_PLAN_APPROVAL_PREFIX}approveClearLabel`,
    description: `${POWER_PLAN_APPROVAL_PREFIX}approveClearDesc`,
  },
  revise: {
    label: `${POWER_PLAN_APPROVAL_PREFIX}reviseLabel`,
    description: `${POWER_PLAN_APPROVAL_PREFIX}reviseDesc`,
  },
}

function toPowerPlanApprovalKey(rawKey: string): string {
  const key = rawKey.trim()
  if (!key) return ''
  if (key.startsWith(POWER_PLAN_APPROVAL_PREFIX)) return key
  if (key.startsWith(PLAN_APPROVAL_KEY_PREFIX)) {
    return `${POWER_PLAN_APPROVAL_PREFIX}${key.slice(PLAN_APPROVAL_KEY_PREFIX.length)}`
  }
  return ''
}

function normalizeNamedParams(raw: unknown): Record<string, unknown> | undefined {
  if (!raw || typeof raw !== 'object' || Array.isArray(raw)) return undefined
  const entries = Object.entries(raw as Record<string, unknown>)
  return entries.length ? Object.fromEntries(entries) : undefined
}

function translatePlanKey(
  rawKey: string,
  fallback: string,
  t?: Translate,
  te?: Exists,
  params?: Record<string, unknown>,
): string {
  if (!t || !te) return fallback
  const mapped = toPowerPlanApprovalKey(rawKey)
  if (mapped && te(mapped)) {
    return params && Object.keys(params).length ? t(mapped, params) : t(mapped)
  }
  return fallback
}

function positivePlanSteps(value: unknown): number | null {
  return typeof value === 'number' && Number.isInteger(value) && value > 0 ? value : null
}

/** Whether an ask represents a structured plan-approval card. */
export function isPlanApprovalAsk(ask: BoardAsk | null | undefined): boolean {
  if (!ask) return false
  if (ask.plan_approval === true) return true
  if (toPowerPlanApprovalKey(text(ask.header_key)) || toPowerPlanApprovalKey(text(ask.question_key))) return true
  if (Array.isArray(ask.questions)) {
    for (const item of ask.questions) {
      if (!item || typeof item !== 'object') continue
      const rec = item as Record<string, unknown>
      if (toPowerPlanApprovalKey(text(rec.header_key)) || toPowerPlanApprovalKey(text(rec.question_key))) return true
      if (Array.isArray(rec.options)) {
        for (const option of rec.options) {
          if (option && typeof option === 'object') {
            const obj = option as Record<string, unknown>
            if (toPowerPlanApprovalKey(text(obj.label_key)) || toPowerPlanApprovalKey(text(obj.description_key))) return true
          }
        }
      }
    }
  }
  return false
}

/** Localized heading for a plan-approval card in the console, falling back gracefully when keys are absent. */
export function planApprovalHeading(ask: BoardAsk, t: Translate, te: Exists): string {
  const headerKey = toPowerPlanApprovalKey(text(ask.header_key)) || `${POWER_PLAN_APPROVAL_PREFIX}header`
  if (te(headerKey)) return t(headerKey)
  const rawHeader = text(ask.header).trim()
  return rawHeader || ''
}

function derivePlanApprovalQuestion(
  ask: BoardAsk,
  rawQuestionKey: string,
  rawQuestionParams: Record<string, unknown> | undefined,
  fallbackText: string,
  t?: Translate,
  te?: Exists,
): string {
  const mapped = toPowerPlanApprovalKey(rawQuestionKey)
  if (mapped && t && te) {
    if (te(mapped)) {
      const derivedParams = rawQuestionParams ?? (() => {
        const title = text(ask.plan_title).trim()
        const steps = positivePlanSteps(ask.plan_steps)
        const path = text(ask.plan_path).trim()
        const built: Record<string, unknown> = {}
        if (title) built.title = title
        if (steps !== null) built.steps = steps
        if (path) built.path = path
        return Object.keys(built).length ? built : undefined
      })()
      return derivedParams ? t(mapped, derivedParams) : t(mapped)
    }
    return fallbackText
  }
  if (ask.plan_approval === true && t && te) {
    const title = text(ask.plan_title).trim()
    const steps = positivePlanSteps(ask.plan_steps)
    const path = text(ask.plan_path).trim()
    if (title && steps !== null) {
      const key = `${POWER_PLAN_APPROVAL_PREFIX}titleWithSteps`
      if (te(key)) return t(key, { title, steps })
    } else if (title) {
      const key = `${POWER_PLAN_APPROVAL_PREFIX}titleOnly`
      if (te(key)) return t(key, { title })
    } else if (steps !== null) {
      const key = `${POWER_PLAN_APPROVAL_PREFIX}stepsOnly`
      if (te(key)) return t(key, { steps })
    } else if (!fallbackText && path) {
      const key = `${POWER_PLAN_APPROVAL_PREFIX}fallbackQuestion`
      if (te(key)) return t(key, { path })
    }
  }
  return fallbackText
}

function resolvePlanApprovalQuestion(ask: BoardAsk, t: Translate, te: Exists): string {
  const topKey = text(ask.question_key).trim()
  const topParams = normalizeNamedParams(ask.question_params)
  const topFallback = text(ask.question).trim()
  if (topKey || topFallback) {
    return derivePlanApprovalQuestion(ask, topKey, topParams, topFallback, t, te)
  }
  const first = Array.isArray(ask.questions) && ask.questions.length === 1 && ask.questions[0] && typeof ask.questions[0] === 'object'
    ? ask.questions[0] as Record<string, unknown>
    : null
  if (first) {
    const itemKey = text(first.question_key).trim()
    const itemParams = normalizeNamedParams(first.question_params)
    const itemFallback = text(first.question).trim()
    if (itemKey || text(ask.plan_title).trim() || positivePlanSteps(ask.plan_steps) !== null) {
      return derivePlanApprovalQuestion(ask, itemKey, itemParams, itemFallback, t, te)
    }
  }
  return ''
}

/**
 * How a question is answered: a request for approval by one of its choices, a plugin's request
 * for confirmation by yes or no, questions that offer options by picking some, anything else in
 * words. Words can be added to each (to a choice as a note, which is passed on after it).
 */
export type AskShape = 'permission' | 'confirmation' | 'questions' | 'words'

export interface AskOption {
  value?: string
  label: string
  description: string
  role?: string
  labelKey?: string
  descriptionKey?: string
}

/** One of the questions of an `ask_user_question` call, as the pages show it with its options to pick. */
export interface AskQuestion {
  /** What the answer names it by: where it stands among the questions ("0", "1", ...). Its own id is the model's, and need not differ from another's. */
  id: string
  header?: string
  headerKey?: string
  text: string
  questionKey?: string
  questionParams?: Record<string, unknown>
  options: AskOption[]
  multi: boolean
}

export function askQuestions(ask: BoardAsk, t?: Translate, te?: Exists): AskQuestion[] {
  const isPlan = isPlanApprovalAsk(ask)
  return (Array.isArray(ask.questions) ? ask.questions : []).flatMap((item, index) => {
    if (!item || typeof item !== 'object') return []
    const rec = item as Record<string, unknown>
    const offered: AskOption[] = (Array.isArray(rec.options) ? rec.options : [])
      .map(option => {
        if (option && typeof option === 'object') {
          const obj = option as Record<string, unknown>
          const value = text(obj.value).trim()
          const role = text(obj.role).trim()
          const rawLabel = text(obj.label).trim()
          const labelKey = text(obj.label_key).trim()
          const rawDesc = text(obj.description).trim()
          const descriptionKey = text(obj.description_key).trim()
          let label = rawLabel
          if (labelKey) {
            label = translatePlanKey(labelKey, rawLabel || value, t, te)
          } else if (isPlan && value && PLAN_OPTION_VALUE_KEYS[value] && t && te) {
            const key = PLAN_OPTION_VALUE_KEYS[value].label
            label = te(key) ? t(key) : (rawLabel || value)
          }
          let description = rawDesc
          if (descriptionKey) {
            description = translatePlanKey(descriptionKey, rawDesc, t, te)
          } else if (isPlan && value && PLAN_OPTION_VALUE_KEYS[value] && t && te) {
            const key = PLAN_OPTION_VALUE_KEYS[value].description
            description = te(key) ? t(key) : rawDesc
          }
          return {
            ...(value ? { value } : {}),
            label,
            description,
            ...(role ? { role } : {}),
            ...(labelKey ? { labelKey } : {}),
            ...(descriptionKey ? { descriptionKey } : {}),
          }
        }
        return { label: String(option ?? '').trim(), description: '' }
      })
      .filter(option => Boolean(option.label || option.value))
    const rawHeader = text(rec.header).trim()
    const headerKey = text(rec.header_key).trim()
    const cleanHeader = headerKey ? translatePlanKey(headerKey, rawHeader, t, te) : rawHeader
    const rawQuestion = String(rec.question ?? '').trim()
    const questionKey = text(rec.question_key).trim()
    const questionParams = normalizeNamedParams(rec.question_params)
    const questionText = (questionKey || isPlan)
      ? derivePlanApprovalQuestion(ask, questionKey, questionParams, rawQuestion, t, te)
      : rawQuestion
    return [{
      id: String(index),
      ...(cleanHeader ? { header: cleanHeader } : {}),
      ...(headerKey ? { headerKey } : {}),
      text: questionText,
      ...(questionKey ? { questionKey } : {}),
      ...(questionParams ? { questionParams } : {}),
      options: offered,
      multi: rec.multi_select === true,
    }]
  })
}

/** Permission choices offered by an ask payload, accepting both `options` and `choices`. */
export function askOptions(ask: BoardAsk | null | undefined): string[] {
  if (!ask) return []
  const raw = ask.options?.length ? ask.options : (ask as { choices?: unknown }).choices
  return Array.isArray(raw) ? raw.filter((item): item is string => typeof item === 'string' && item.trim() !== '') : []
}

export function askShape(ask: BoardAsk): AskShape {
  if (askOptions(ask).length) return 'permission'
  if (ask.kind === 'confirmation') return 'confirmation'
  return askQuestions(ask).some(question => question.options.length) ? 'questions' : 'words'
}

/** What the user gave as the answer, as whoever shows the question hands it on. */
export type GivenAnswer = Pick<CommissionAnswer, 'text' | 'choice' | 'selected' | 'note'>

/** Whether it says anything: a choice, words, or an option that was picked. */
export function saysSomething(given: GivenAnswer): boolean {
  return Boolean(given.choice || given.text?.trim() || Object.values(given.selected ?? {}).some(labels => labels.length))
}

/** What an answer is being sent as, for the button that shows it is on its way. */
export const answeringAs = (given: GivenAnswer) => (given.choice ? `choice:${given.choice}` : 'answer')

/** The answer as it is sent: against the question that was shown, so that one put meanwhile does not get it. */
export function answerBody(given: GivenAnswer, ask: BoardAsk | null | undefined): CommissionAnswer {
  const selected = Object.fromEntries(Object.entries(given.selected ?? {}).filter(([, labels]) => labels.length))
  return {
    text: given.text?.trim() || undefined,
    choice: given.choice,
    selected: Object.keys(selected).length ? selected : undefined,
    note: given.note?.trim() || undefined,
    question_id: ask?.id,
  }
}

/** A plugin's request for confirmation answered with a button: yes or no, with what the user added. */
export const confirmation = (yes: boolean, added: string): GivenAnswer => ({ choice: yes ? 'yes' : 'no', text: added.trim() || undefined })

/**
 * How long the buttons of a question that took the place of another are held back, in
 * milliseconds: a press meant for the one that was there a moment ago must not answer this one.
 */
export const SETTLE_MS = 900

/**
 * Which question each commission was last shown asking, and until when its buttons are held
 * back, kept by the page that shows them (`rememberAsks`). The box of a question goes away once
 * it is answered, and the next one of the same commission is drawn anew: by this it knows that
 * it takes another's place, and holds its buttons back as one that changed where it stood does.
 * One taken away and drawn again before that moment is over goes on waiting for what is left.
 */
const ASK_MEMORY: InjectionKey<Map<string, { id: string; until: number }>> = Symbol('asks shown')
export function rememberAsks(): void {
  provide(ASK_MEMORY, new Map())
}
/**
 * For the box of a question: note that this one is shown for `place` (its commission), and say
 * for how long its buttons are to be held back yet, in milliseconds. The whole of `SETTLE_MS`
 * where another was shown there before (or `swapped`: it changed where the box stood); what is
 * left of that where the same one is drawn again before it is over; nothing otherwise.
 */
export function useTookPlace(): (place: string | null | undefined, id: string | undefined, swapped?: boolean) => number {
  const memory = inject(ASK_MEMORY, null)
  return (place, id, swapped = false) => {
    const now = Date.now()
    const last = memory && place ? memory.get(place) : undefined
    const another = swapped || (last !== undefined && last.id !== (id ?? ''))
    const until = another ? now + SETTLE_MS : last?.until ?? 0
    if (memory && place) memory.set(place, { id: id ?? '', until })
    return Math.max(0, until - now)
  }
}

/**
 * Why an answer was not taken, in the pages' words. One that came too late (the question was
 * answered elsewhere, taken back, or another is put by now) says so: what is shown is read anew.
 */
export function describeAnswerError(failure: unknown, t: Translate, te: Exists): string {
  return consoleErrorCode(failure) === 'not_taken' ? t('power.ask.stale') : describeConsoleError(failure, t, te)
}

/**
 * Whether NekoPower asks whether another familiar is to do, in a worktree of its own, what waits
 * for one busy with something else (in a project without a leader). Asked while the commission
 * waits for its turn: it is at no familiar then.
 */
export function isBeside(ask: BoardAsk | null | undefined): boolean {
  return ask?.detail?.tool === 'beside'
}

/**
 * Whether it asks about a change to who works on a project: a leader for it, a merge of two
 * members, one that retires, another kind for one, a project made of a familiar's work. Asked
 * each time, and answered with this once or not.
 */
export function isStaffing(ask: BoardAsk | null | undefined): boolean {
  return ask?.category === 'staffing'
}

/**
 * Whether NekoPower itself asks whether a project gets a leader, a rule of its having found one
 * due. Asked before the commission that brought it up starts: it is at no familiar then.
 */
export function isLeaderAsk(ask: BoardAsk | null | undefined): boolean {
  return isStaffing(ask) && ask?.detail?.action === 'leader' && ask?.detail?.by === 'host'
}

/** Whether it is NekoPower that asks, and no familiar: of another beside a busy one, or of a leader. */
export function isHostAsk(ask: BoardAsk | null | undefined): boolean {
  return isBeside(ask) || isLeaderAsk(ask)
}

/** What a question about who works on a project says, in a sentence; empty where the pages have no words for it. */
function staffingLine(ask: BoardAsk, t: Translate, te: Exists): string {
  const detail = ask.detail ?? {}
  const action = text(detail.action)
  const key = isLeaderAsk(ask) ? 'power.ask.staffing.leader_host' : `power.ask.staffing.${action}`
  if (!te(key)) return ''
  const preset = text(detail.preset)
  const kind = `power.home.presets.${preset}`
  return t(key, {
    by: text(detail.by), member: text(detail.member), into: text(detail.into), project: text(detail.project),
    role: te(kind) ? t(kind) : preset,
  })
}

/** What such a question says: what came, who is busy (and at what), and who would be opened for it. */
export function besideOf(ask: BoardAsk) {
  const detail = ask.detail ?? {}
  return {
    title: text(detail.title),
    project: text(detail.project),
    /** The name the one to be opened would have; it may come to have a number more. */
    member: text(detail.member),
    /** The name and the session of the busy one, and what it is at. */
    beside: text(detail.beside),
    besideSession: text(detail.beside_session),
    atHand: text(detail.at_hand),
  }
}

/** What a button of the answer says: for such a question, what becomes of the work. */
export function choiceLabel(ask: BoardAsk, option: string, t: Translate, te: Exists): string {
  const keys = [`power.space.familiars.choices.${option}`]
  if (isBeside(ask)) keys.unshift(`power.ask.beside.choices.${option}`)
  const key = keys.find(item => te(item))
  return key ? t(key) : option
}

/** What has to be known to answer such a question rightly; null for any other. */
export function besideHint(ask: BoardAsk, t: Translate, te: Exists): string | null {
  if (!isBeside(ask)) return null
  const { beside } = besideOf(ask)
  return t('power.ask.beside.hint', { name: beside || t('power.ask.beside.busyOne'), deny: choiceLabel(ask, 'deny', t, te) })
}

function categoryName(ask: BoardAsk, t: Translate, te: Exists): string {
  const category = String(ask.category ?? '')
  // The names the permission table has for them, and those of the kinds that table does not show.
  for (const key of [`power.runtime.permissions.categories.${category}`, `power.ask.categories.${category}`]) {
    if (te(key)) return t(key)
  }
  return category
}

/** Whom a familiar wants to call in, where what it asks is that: an agent of another maker, by the name it goes by. */
export const partnerOf = (ask: BoardAsk): string => (ask.category === 'open_session' ? text(ask.detail?.partner) : '')

/**
 * Return what it asks, as lines: the question or questions it put, or what
 * kind of thing it wants to be allowed to do (what exactly is shown beside
 * it, whole: `askWhole`).
 */
export function askLines(ask: BoardAsk, t: Translate, te: Exists): string[] {
  const settingChange = settingChangeOf(ask.detail)
  if (settingChange) {
    const summary = settingSummaryLine(settingChange, t, te)
    if (summary) return [summary]
  }
  if (isGovernanceApprovalAsk(ask)) {
    const detail = ask.detail ?? {}
    const approvalId = text(detail.approval_id) || text(ask.id)
    const askLine = text((ask as { line?: unknown }).line)
    const detailReason = text(detail.reason)
    const summary = askLine
      ? detailReason && !askLine.includes(detailReason)
        ? `${askLine} (${detailReason})`
        : askLine
      : detailReason
    const actionKind = text(detail.action_kind) || text(detail.approval_kind)
    const parts = [approvalId, actionKind, summary].filter(Boolean)
    if (parts.length) return [parts.join(' · ')]
  }
  if (isPlanApprovalAsk(ask)) {
    const planLine = resolvePlanApprovalQuestion(ask, t, te)
    if (planLine) return [planLine]
  }
  if (ask.question) return [ask.question]
  const parsedQuestions = askQuestions(ask, t, te)
  const lines = parsedQuestions.length
    ? parsedQuestions.map(item => {
        const labels = item.options.map(option => option.label).filter(Boolean)
        return item.text && labels.length ? `${item.text} (${labels.join(' / ')})` : item.text
      }).filter(Boolean)
    : (Array.isArray(ask.questions) ? ask.questions : [])
        .map(item => String(item ?? '').trim())
        .filter(Boolean)
  if (lines.length) return lines.length > 1 ? lines.map((line, index) => `${index + 1}. ${line}`) : lines
  if (isBeside(ask)) return [t('power.ask.beside.question')]
  if (isStaffing(ask)) {
    const line = staffingLine(ask, t, te)
    if (line) return [line]
  }
  const partner = partnerOf(ask)
  if (partner) return [t('power.ask.partner', { partner })]
  const detail = ask.detail ?? {}
  const tool = typeof detail.tool === 'string' ? detail.tool : ''
  // What a leader would do, in words where the pages have some: hand the work over, form a team.
  const toolName = tool && te(`power.ask.tools.${tool}`) ? t(`power.ask.tools.${tool}`) : tool
  return [[categoryName(ask, t, te), toolName].filter(Boolean).join(' · ')].filter(Boolean)
}

/** Return the one thing a request for approval is about, whole: the command it would run, or the path it would touch. */
export function askWhole(ask: BoardAsk): { kind: 'command' | 'path'; text: string } | null {
  const detail = ask.detail ?? {}
  for (const kind of ['command', 'path'] as const) {
    const text = detail[kind]
    if (typeof text === 'string' && text.trim()) return { kind, text }
  }
  return null
}

// Each call of `neko-dsh-plugin` in a command line, with the word after it; a call whose first word
// is not one of these may bring a plugin in. The same as `adds_plugin` in
// `nekopower/dsh/plugin_command.py`.
// The word is looked for on the same line only: a command on the next one is no argument.
const DSH_PLUGIN_CALL = /neko-dsh-plugin(?:\.cmd)?['"]?(?:[ \t]+['"]?([^\s'"]*))?/gi
// Not `allow-version`: it lets dsh load a plugin version it would refuse (`HARMLESS_COMMANDS`).
const DSH_PLUGIN_LOCAL = new Set([
  'list', 'ls', 'remove', 'rm', 'uninstall', 'un', 'why', 'revoke-version', 'version-exemptions',
])

/**
 * Return what has to be known before saying yes, when the request may add a dsh plugin: it runs
 * inside dsh with all that dsh may do, without a sandbox. Null for any other request.
 */
export function askWarning(ask: BoardAsk, t: Translate): string | null {
  const command = ask.detail?.command
  if (ask.category !== 'run_command' || typeof command !== 'string') return null
  const adds = [...command.matchAll(DSH_PLUGIN_CALL)].some(call => !DSH_PLUGIN_LOCAL.has((call[1] ?? '').toLowerCase()))
  return adds ? t('power.runtime.plugins.warning') : null
}

const SHOWN_APART = new Set(['command', 'path', 'tool', 'permissions', 'permissions_more', 'setting_change'])

export interface SettingConflictWarning {
  code: string
  ui_location_id: string
  message?: string
}

export interface SettingChangeDiff {
  field: string
  before: unknown
  after: unknown
  before_inherited?: boolean
}

export interface SettingChangeDetail {
  setting_key: string
  risk: string
  via: string
  target_name: string
  /** Gender kind of the target character: a preset has a second name for a male one. */
  target_gender?: string
  restarts_session: boolean
  clears_recent_history: boolean
  conflict_warnings: SettingConflictWarning[]
  diffs: SettingChangeDiff[]
}

const DEFAULT_CONFLICT_LOCATIONS: Record<string, string> = {
  privacy_mode_blocks_vision: 'privacy',
  custom_prompt_conflicts_with_preset: 'character_editor',
  voice_incompatible_or_starting: 'api_settings',
}

/** Parse structured `detail.setting_change` emitted by host-side self-settings confirmation cards. */
export function settingChangeOf(detail: Record<string, unknown> | null | undefined): SettingChangeDetail | null {
  if (!detail || typeof detail !== 'object') return null
  const raw = detail.setting_change
  if (!raw || typeof raw !== 'object' || Array.isArray(raw)) return null
  const obj = raw as Record<string, unknown>

  const conflictWarnings: SettingConflictWarning[] = []
  if (Array.isArray(obj.conflict_warnings)) {
    for (const item of obj.conflict_warnings) {
      if (typeof item === 'string' && item.trim()) {
        conflictWarnings.push({ code: item.trim(), ui_location_id: '' })
      } else if (item && typeof item === 'object' && !Array.isArray(item)) {
        const rec = item as Record<string, unknown>
        const code = text(rec.code).trim()
        if (code) {
          const message = text(rec.message).trim()
          conflictWarnings.push({
            code,
            ui_location_id: text(rec.ui_location_id).trim(),
            ...(message ? { message } : {}),
          })
        }
      }
    }
  }
  const directWarning = text(obj.warning).trim()
  if (directWarning && !conflictWarnings.some(item => item.message === directWarning)) {
    conflictWarnings.push({ code: 'warning', ui_location_id: '', message: directWarning })
  }

  const rawDiffs = Array.isArray(obj.diffs) ? obj.diffs : (Array.isArray(obj.diff_items) ? obj.diff_items : [])
  const diffs: SettingChangeDiff[] = []
  for (const item of rawDiffs) {
    if (!item || typeof item !== 'object' || Array.isArray(item)) continue
    const rec = item as Record<string, unknown>
    const field = text(rec.field).trim() || text(rec.label).trim() || text(rec.key).trim()
    if (!field) continue
    const before = 'before' in rec ? rec.before : ('old' in rec ? rec.old : ('old_value' in rec ? rec.old_value : null))
    const after = 'after' in rec ? rec.after : ('new' in rec ? rec.new : ('new_value' in rec ? rec.new_value : null))
    const beforeInherited = rec.before_inherited === true
    diffs.push({
      field,
      before,
      after,
      ...(beforeInherited ? { before_inherited: true } : {}),
    })
  }

  return {
    setting_key: text(obj.setting_key).trim(),
    risk: text(obj.risk).trim(),
    via: text(obj.via).trim() || text(obj.action_kind).trim(),
    target_name: text(obj.target_name).trim(),
    ...(text(obj.target_gender) ? { target_gender: text(obj.target_gender) } : {}),
    restarts_session: obj.restarts_session === true,
    clears_recent_history: obj.clears_recent_history === true,
    conflict_warnings: conflictWarnings,
    diffs,
  }
}

export function isSelfPersonaAsk(ask: BoardAsk | null | undefined): boolean {
  if (!ask) return false
  return ask.category === 'self_persona' || settingChangeOf(ask.detail)?.risk === 'persona'
}

export function isSelfSettingAsk(ask: BoardAsk | null | undefined): boolean {
  if (!ask) return false
  const domain = (ask as { domain?: unknown }).domain
  return ask.category === 'self_setting'
    || ask.category === 'self_persona'
    || domain === 'self_settings'
    || settingChangeOf(ask.detail) !== null
}

/** Whether an ask represents a Messenger governance / limit-raise approval card (``Q<id>``). */
export function isGovernanceApprovalAsk(ask: BoardAsk | null | undefined): boolean {
  if (!ask) return false
  const domain = (ask as { domain?: unknown }).domain
  return domain === 'messenger_governance' || Boolean(text(ask.detail?.approval_id))
}

/**
 * Whether the bubble beside a familiar on the colony (ColonyAsk) must hide direct quick-approve and require
 * opening AskBox via "More" so the user sees the full payload and warnings.
 */
export function blocksBubbleQuickApprove(ask: BoardAsk | null | undefined): boolean {
  if (!ask) return false
  if (ask.category === 'cron_schedule') return true
  if (isSelfPersonaAsk(ask)) return true
  if (isGovernanceApprovalAsk(ask)) {
    return Boolean(text(ask.detail?.ultra_high_risk_category))
  }
  const change = settingChangeOf(ask.detail)
  const domain = (ask as { domain?: unknown }).domain
  if (ask.category === 'self_setting' || domain === 'self_settings' || change !== null) {
    if (!change) return true
    return change.conflict_warnings.length > 0 || change.restarts_session || change.clears_recent_history
  }
  return false
}

/** Localized label for a self-setting key (`proactive.mode` -> `power.settings.keys.proactive_mode`). */
export function settingKeyLabel(settingKey: string, t: Translate, te: Exists): string {
  const normalized = settingKey.trim().replace(/[.:]/g, '_')
  if (!normalized) return ''
  const key = `power.settings.keys.${normalized}`
  return te(key) ? t(key) : settingKey
}

/** Localized label for a diff field name, falling back to the raw field name for custom profile fields. */
export function settingFieldLabel(field: string, t: Translate, te: Exists): string {
  const normalized = field.trim().replace(/[.:]/g, '_')
  if (!normalized) return ''
  for (const key of [`power.settings.keys.${normalized}`, `power.settings.fields.${normalized}`]) {
    if (te(key)) return t(key)
  }
  return field
}

/** Localized UI menu name for a backend `ui_location_id`. */
export function uiLocationLabel(locationId: string, t: Translate, te: Exists): string {
  const normalized = locationId.trim().replace(/[.:]/g, '_')
  if (!normalized) return ''
  const key = `power.settings.uiLocations.${normalized}`
  return te(key) ? t(key) : locationId
}

/** Localized conflict warning message for a `setting_change.conflict_warnings` entry. */
export function settingConflictText(warning: SettingConflictWarning, t: Translate, te: Exists): string {
  const locId = warning.ui_location_id || DEFAULT_CONFLICT_LOCATIONS[warning.code] || ''
  const location = locId ? uiLocationLabel(locId, t, te) : ''
  const key = `power.settings.conflicts.${warning.code}`
  if (te(key)) {
    const rendered = t(key, { location })
    if (warning.ui_location_id && location && !rendered.includes(location)) {
      return `${rendered} ${t('power.settings.locationHint', { location })}`
    }
    return rendered
  }
  if (warning.message) return warning.message
  return location ? `${warning.code} (${location})` : warning.code
}

const PRESET_ID_PATTERN = /^[a-z0-9_]+$/

function formatRawSettingValue(value: unknown, t: Translate, te?: Exists, field?: string, gender?: string): string {
  if (value === null) {
    return te && te('power.settings.values.default') ? t('power.settings.values.default') : 'Default'
  }
  if (value === undefined || value === '') return t('power.settings.values.empty')
  if (value === true) return t('power.settings.values.on')
  if (value === false) return t('power.settings.values.off')
  if (typeof value === 'string') {
    if ((field === 'character.persona_preset' || field === 'persona_preset') && PRESET_ID_PATTERN.test(value)) {
      const presetKey = `power.settings.presets.${value}`
      if (gender === 'male' && te?.(`${presetKey}_male`)) return t(`${presetKey}_male`)
      if (te && te(presetKey)) return t(presetKey)
    }
    return value
  }
  if (typeof value === 'number') return String(value)
  try {
    return JSON.stringify(value)
  } catch {
    return String(value)
  }
}

/** Format an arbitrary setting value (scalar, null, boolean, or JSON object) for diff display. */
export function formatSettingValue(
  value: unknown,
  t: Translate,
  te?: Exists,
  options?: { inherited?: boolean; field?: string; gender?: string },
): string {
  if (options?.inherited) {
    const defaultLabel = te && te('power.settings.values.default') ? t('power.settings.values.default') : 'Default'
    if (value === null || value === undefined || value === '') return defaultLabel
    return `${defaultLabel} (${formatRawSettingValue(value, t, te, options.field, options.gender)})`
  }
  return formatRawSettingValue(value, t, te, options?.field, options?.gender)
}

/** Concise frontend-localized summary for a structured self-settings ask (used by the colony's bubble and lists). */
export function settingSummaryLine(change: SettingChangeDetail, t: Translate, te: Exists): string {
  const keyLabel = change.setting_key ? settingKeyLabel(change.setting_key, t, te) : ''
  const head = keyLabel && change.target_name ? `${keyLabel} · ${change.target_name}` : keyLabel
  if (!change.diffs.length) return head
  if (change.setting_key === 'user.profile') {
    const diffText = change.diffs
      .map(d => `${settingFieldLabel(d.field, t, te)}: ${formatSettingValue(d.before, t, te, { inherited: d.before_inherited, field: d.field })} → ${formatSettingValue(d.after, t, te, { field: d.field })}`)
      .join('; ')
    return head ? `${head}: ${diffText}` : diffText
  }
  const first = change.diffs[0]
  const gender = change.target_gender
  const beforeText = formatSettingValue(first.before, t, te, { inherited: first.before_inherited, field: first.field, gender })
  const afterText = formatSettingValue(first.after, t, te, { field: first.field, gender })
  const changeText = `${beforeText} → ${afterText}`
  return head ? `${head}: ${changeText}` : changeText
}

/**
 * The permissions of a plugin a familiar writes that the user has not decided, told with the
 * question about starting it (told only: they are decided in the plugin manager). Each in the
 * words of the plugin manager's start dialog: its name, and what the plugin says of it.
 */
function permissionsFact(detail: Record<string, unknown>, t: Translate, te: Exists) {
  const items = (Array.isArray(detail.permissions) ? detail.permissions : [])
    .filter((item): item is { id?: unknown; reason?: unknown; declared?: unknown } => !!item && typeof item === 'object')
  if (!items.length) return null
  const lines = items.map(item => {
    const id = text(item.id)
    const key = capabilityMessageKey(id, 'title')
    const name = te(key) ? t(key) : id
    const reason = text(item.reason)
    const says = item.declared !== true
      ? t('pluginConsent.tab.undeclaredWarning')
      : reason ? t('pluginConsent.tab.pluginSays', { reason }) : t('pluginConsent.tab.noReason')
    return `· ${name}: ${says}`
  })
  const more = typeof detail.permissions_more === 'number' ? detail.permissions_more : 0
  if (more > 0) lines.push(t('power.ask.permissionsMore', { n: more }))
  return { name: 'permissions', label: label('permissions', t, te), value: lines.join('\n') }
}

/** Return what else a request for approval says, each with its name: where it would run, to whom something goes. */
export function askFacts(ask: BoardAsk, t: Translate, te: Exists): Array<{ name: string; label: string; value: string }> {
  if (isBeside(ask)) {
    // What came beside what the busy one is at: set side by side, the user tells whether it goes on with that.
    const said = besideOf(ask)
    return [
      { name: 'title', label: t('power.ask.beside.came'), value: said.title },
      { name: 'at_hand', label: t('power.ask.beside.atHand', { name: said.beside || t('power.ask.beside.busyOne') }), value: said.atHand },
      { name: 'member', label: t('power.ask.beside.member'), value: said.member },
      { name: 'tree', label: label('tree', t, te), value: ask.detail?.tree === true ? t('power.ask.treeNote') : '' },
    ].filter(fact => fact.value)
  }
  const detail = ask.detail ?? {}
  if (isStaffing(ask)) {
    // Who, whom and what are in the sentence. What is left to say: why the one who proposes it
    // does (its own words), or which rule found a leader due.
    const reason = text(detail.reason)
    const rule = `power.ask.staffing.reasons.${reason}`
    const why = isLeaderAsk(ask) ? (te(rule) ? t(rule) : '') : text(detail.action) === 'leader' ? text(detail.why) : text(detail.title)
    return why ? [{ name: 'why', label: label('why', t, te), value: why }] : []
  }
  const facts = []
  const told = permissionsFact(detail, t, te)
  if (told) facts.push(told)
  // A team is said one familiar a line (`members`); its `title` is the same in one line. Where the
  // service names the kind of each apart (`parts`), the kind is said by the name the pages give it.
  const parts = (Array.isArray(detail.parts) ? detail.parts : [])
    .filter((item): item is { preset?: unknown; description?: unknown } => !!item && typeof item === 'object')
    .map(item => {
      const preset = typeof item.preset === 'string' ? item.preset : ''
      const kind = te(`power.home.presets.${preset}`) ? t(`power.home.presets.${preset}`) : preset
      return [kind, typeof item.description === 'string' ? item.description : ''].filter(Boolean).join(': ')
    })
    .filter(Boolean)
  const strings = Array.isArray(detail.members) ? detail.members.filter((item): item is string => typeof item === 'string' && item !== '') : []
  const members = parts.length ? parts : strings
  for (const [name, value] of Object.entries(detail)) {
    if (name === 'members' && members.length) {
      facts.push({ name, label: label(name, t, te), value: members.map(item => `· ${item}`).join('\n') })
      continue
    }
    if (name === 'title' && members.length) continue
    // Of one that would change files: where, and what then becomes of what it changed.
    if (name === 'tree' && value === true) {
      facts.push({ name, label: label(name, t, te), value: t('power.ask.treeNote') })
      continue
    }
    // Of one that is called in, who it is is what is asked.
    if (detail.partner && (name === 'partner' || name === 'runtime')) continue
    if (SHOWN_APART.has(name) || (typeof value !== 'string' && typeof value !== 'number') || value === '') continue
    // Which session a name stands for is the service's to know: the name is said.
    if (name.endsWith('_id')) continue
    const key = `power.ask.facts.${name}`
    // The kind of familiar it would start, by the name the pages give that kind.
    const kind = `power.home.presets.${value}`
    // Of a limit on time or on messages the host says the number alone.
    const unit = `power.ask.units.${ask.category}`
    const shown = name === 'preset' && te(kind) ? t(kind) : (name === 'used' || name === 'more') && te(unit) ? t(unit, { count: String(value) }) : String(value)
    facts.push({ name, label: te(key) ? t(key) : name, value: shown })
  }
  return facts
}

function label(name: string, t: Translate, te: Exists): string {
  const key = `power.ask.facts.${name}`
  return te(key) ? t(key) : name
}

/** Return what a familiar asks in one line, for a list: its question, or the command or path it asks about, cut short. */
export function askSummary(ask: BoardAsk, t: Translate, te: Exists, limit = 80): string {
  const whole = askWhole(ask)
  let line = whole ? `${askLines(ask, t, te)[0] ?? ''}: ${whole.text.replace(/\s+/g, ' ')}` : askLines(ask, t, te).join(' ')
  if (isBeside(ask)) line = t('power.ask.beside.summary', { title: besideOf(ask).title })
  if (isStaffing(ask)) line = staffingLine(ask, t, te) || line
  return line.length > limit ? `${line.slice(0, limit - 1)}…` : line
}
