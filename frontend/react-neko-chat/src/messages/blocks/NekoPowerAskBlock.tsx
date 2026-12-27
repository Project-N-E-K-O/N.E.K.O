import { useEffect, useRef, useState } from 'react';
import { i18n } from '../../i18n';
import { NekoIcon } from '../../ui/NekoIcon';
import { usePowerDetailOpener, type OpenPowerDetailHandler } from '../PowerDetailContext';
import { powerDetailRefSchema, type ChatMessage, type MessageAction, type MessageBlock, type PowerDetailRef } from '../../message-schema';

type AskBlock = Extract<MessageBlock, { type: 'nekopower_ask' }>;

function isSelfSettingsBlock(block: AskBlock): boolean {
  const question = (block.question && typeof block.question === 'object' ? block.question : {}) as Record<string, unknown>;
  const detail = (question.detail && typeof question.detail === 'object' ? question.detail : {}) as Record<string, unknown>;
  return block.taskId.startsWith('self-settings:')
    || block.questionId.startsWith('self-settings:')
    || question.domain === 'self_settings'
    || question.category === 'self_setting'
    || question.category === 'self_persona'
    || Boolean(detail.setting_change && typeof detail.setting_change === 'object' && !Array.isArray(detail.setting_change));
}

function isGovernanceApprovalBlock(block: AskBlock): boolean {
  const question = (block.question && typeof block.question === 'object' ? block.question : {}) as Record<string, unknown>;
  const detail = (question.detail && typeof question.detail === 'object' ? question.detail : {}) as Record<string, unknown>;
  return block.taskId.startsWith('approval:')
    || question.domain === 'messenger_governance'
    || Boolean(typeof detail.approval_id === 'string' && detail.approval_id.trim());
}

function resolveAskDetailRef(block: AskBlock, fallbackTab: PowerDetailRef['tab']): PowerDetailRef | null {
  // Self-settings and messenger governance approval cards are not familiar commissions:
  // never route them to CommissionDetail.vue (which would 404).
  if (isSelfSettingsBlock(block) || isGovernanceApprovalBlock(block)) return null;
  const rawRef = (block.question as Record<string, unknown> | null | undefined)?.commission_ref;
  const parsed = powerDetailRefSchema.safeParse(rawRef);
  if (parsed.success) {
    return parsed.data.tab ? parsed.data : { ...parsed.data, tab: fallbackTab };
  }
  return {
    page: 'commission',
    commission: block.taskId,
    tab: fallbackTab,
  };
}

/**
 * How long the buttons of a question that took the place of another are held back: a press
 * meant for the one that was there a moment ago must not answer this one.
 */
export const NEKOPOWER_ASK_SETTLE_MS = 900;
// A command or path longer than this is not read at a glance: it is shown whole before an
// approval that holds for more than this once is offered.
const GLANCE_CHARS = 80;
const SETTING_DIFF_LONG_CHARS = 80;
const WIDE_CHOICES = ['always', 'session'];
const SETTING_CHOICES = ['once', 'deny'];
const CHOICE_WORDS: Record<string, [string, string]> = {
  always: ['agent.ask.always', 'Always allow'],
  session: ['agent.ask.session', 'Allow for this task'],
  once: ['agent.ask.once', 'Just this once'],
  deny: ['agent.ask.deny', 'Deny'],
};

const text = (value: unknown) => (typeof value === 'string' ? value.trim() : '');

export interface SettingConflictWarning {
  code: string;
  uiLocationId: string;
  message: string;
}

export interface SettingDiffItem {
  field: string;
  before: string;
  after: string;
}

export interface SettingChangeView {
  settingKey: string;
  risk: string;
  isPersona: boolean;
  via: string;
  targetName: string;
  restartsSession: boolean;
  clearsRecentHistory: boolean;
  conflictWarnings: SettingConflictWarning[];
  diffs: SettingDiffItem[];
  hasLongDiff: boolean;
}

export interface GovernanceApprovalView {
  approvalId: string;
  approvalKind: string;
  actionKind: string;
  targetScope: string;
  ultraHighRiskCategory: string;
  desktopOnly: boolean;
  limitKey: string;
  delta: number | null;
  proposedEffective: number | null;
  durationHours: number | null;
  unit: string;
  reason: string;
  evidenceExcerpt: string;
}

const PRESET_ID_PATTERN = /^[a-z0-9_]+$/;

function formatRawSettingValue(value: unknown, field?: string, gender?: string): string {
  if (value === null) {
    return i18n('agent.ask.settings.defaultValue', 'Default');
  }
  if (value === undefined || value === '') {
    return i18n('agent.ask.settings.emptyValue', '(empty)');
  }
  if (typeof value === 'boolean') {
    return value
      ? i18n('agent.ask.settings.valueOn', 'On')
      : i18n('agent.ask.settings.valueOff', 'Off');
  }
  if (typeof value === 'string') {
    if ((field === 'character.persona_preset' || field === 'persona_preset') && PRESET_ID_PATTERN.test(value)) {
      // A preset has a second name for a male character (`name_male`).
      return i18n(`memory.characterSelection.${value}.name`, value, gender === 'male' ? { context: 'male' } : undefined);
    }
    return value;
  }
  if (typeof value === 'number') return String(value);
  try { return JSON.stringify(value); } catch { return String(value); }
}

function formatSettingValue(value: unknown, options?: { inherited?: boolean; field?: string; gender?: string }): string {
  if (options?.inherited) {
    const defaultLabel = i18n('agent.ask.settings.defaultValue', 'Default');
    if (value === null || value === undefined || value === '') {
      return defaultLabel;
    }
    return `${defaultLabel} (${formatRawSettingValue(value, options.field, options.gender)})`;
  }
  return formatRawSettingValue(value, options?.field, options?.gender);
}

function settingFieldLabel(field: string): string {
  if (!field) return '';
  return i18n(`agent.ask.settings.settingKeys.${field}`, field);
}

function settingSummaryLine(settingChange: SettingChangeView): string {
  const keyLabel = settingChange.settingKey ? settingFieldLabel(settingChange.settingKey) : '';
  const head = keyLabel && settingChange.targetName
    ? `${keyLabel} · ${settingChange.targetName}`
    : keyLabel;
  if (!settingChange.diffs.length) return head;
  if (settingChange.settingKey === 'user.profile') {
    const diffText = settingChange.diffs
      .map(d => `${settingFieldLabel(d.field)}: ${d.before} → ${d.after}`)
      .join('; ');
    return head ? `${head}: ${diffText}` : diffText;
  }
  const first = settingChange.diffs[0];
  const changeText = `${first.before} → ${first.after}`;
  return head ? `${head}: ${changeText}` : changeText;
}

const DEFAULT_CONFLICT_LOCATIONS: Record<string, string> = {
  privacy_mode_blocks_vision: 'privacy',
  custom_prompt_conflicts_with_preset: 'character_editor',
  voice_incompatible_or_starting: 'api_settings',
};
const MISSING_LOCATION_SENTINEL = '__NEKO_MISSING_LOCATION__';

function settingConflictText(warning: SettingConflictWarning): string {
  const locId = warning.uiLocationId || DEFAULT_CONFLICT_LOCATIONS[warning.code] || '';
  const location = locId ? i18n(`agent.ask.settings.uiLocations.${locId}`, locId) : '';
  if (location) {
    return i18n(`agent.ask.settings.conflicts.${warning.code}`, warning.message || warning.code, { location });
  }
  const rendered = i18n(
    `agent.ask.settings.conflicts.${warning.code}`,
    warning.message || warning.code,
    { location: MISSING_LOCATION_SENTINEL },
  );
  if (rendered.includes(MISSING_LOCATION_SENTINEL)) {
    return warning.message || warning.code;
  }
  return rendered;
}

function settingChangeOf(
  question: Record<string, unknown>,
  detail: Record<string, unknown>,
): SettingChangeView | null {
  let raw: Record<string, unknown> | null = detail.setting_change && typeof detail.setting_change === 'object' && !Array.isArray(detail.setting_change)
    ? detail.setting_change as Record<string, unknown>
    : null;
  if (!raw && question.domain === 'self_settings') {
    const merged: Record<string, unknown> = { ...detail, ...question };
    const hasMeta = Boolean(
      text(merged.setting_key)
      || text(merged.warning)
      || text(merged.risk)
      || text(merged.action_kind)
      || merged.restarts_session === true
      || merged.clears_recent_history === true
      || Array.isArray(merged.diffs)
      || Array.isArray(merged.diff_items)
      || Array.isArray(merged.conflict_warnings),
    );
    if (hasMeta) raw = merged;
  }
  if (!raw) return null;
  const category = text(question.category);
  const risk = text(raw.risk) || (category === 'self_persona' ? 'persona' : 'medium');
  const isPersona = risk === 'persona' || category === 'self_persona';
  const conflictWarnings: SettingConflictWarning[] = (Array.isArray(raw.conflict_warnings) ? raw.conflict_warnings : [])
    .flatMap(item => {
      if (typeof item === 'string') {
        const codeOnly = text(item);
        return codeOnly ? [{ code: codeOnly, uiLocationId: '', message: '' }] : [];
      }
      if (!item || typeof item !== 'object') return [];
      const obj = item as Record<string, unknown>;
      const code = text(obj.code);
      if (!code) return [];
      return [{ code, uiLocationId: text(obj.ui_location_id), message: text(obj.message) }];
    });
  const directWarning = text(raw.warning);
  if (directWarning && !conflictWarnings.some(item => item.message === directWarning)) {
    conflictWarnings.push({ code: 'warning', uiLocationId: '', message: directWarning });
  }
  const gender = text(raw.target_gender);
  const rawDiffs = Array.isArray(raw.diffs) ? raw.diffs : (Array.isArray(raw.diff_items) ? raw.diff_items : []);
  const diffs: SettingDiffItem[] = rawDiffs
    .flatMap(item => {
      if (!item || typeof item !== 'object') return [];
      const obj = item as Record<string, unknown>;
      const field = text(obj.field) || text(obj.label) || text(obj.key);
      if (!field) return [];
      const beforeVal = 'before' in obj ? obj.before : ('old' in obj ? obj.old : obj.old_value);
      const afterVal = 'after' in obj ? obj.after : ('new' in obj ? obj.new : obj.new_value);
      const beforeInherited = obj.before_inherited === true;
      return [{
        field,
        before: formatSettingValue(beforeVal, { inherited: beforeInherited, field, gender }),
        after: formatSettingValue(afterVal, { field, gender }),
      }];
    });
  const hasLongDiff = diffs.some(
    item => item.before.length > SETTING_DIFF_LONG_CHARS
      || item.after.length > SETTING_DIFF_LONG_CHARS
      || item.before.includes('\n')
      || item.after.includes('\n'),
  );
  return {
    settingKey: text(raw.setting_key),
    risk,
    isPersona,
    via: text(raw.via) || text(raw.action_kind),
    targetName: text(raw.target_name),
    restartsSession: raw.restarts_session === true,
    clearsRecentHistory: raw.clears_recent_history === true,
    conflictWarnings,
    diffs,
    hasLongDiff,
  };
}

// What the user typed and picked for a question that is not answered yet, by task and question.
// Above the composer one question is shown at a time: one that gives way to another (of another
// task) and comes back has what was put into it still there. Let go of once the question is over.
const drafts = new Map<string, { reply: string; picked: Record<string, string[]>; sent: boolean }>();
// One whose answer is on its way is not answered yet: where that fails it waits again, and what
// was put into it is still its draft (its card may have given way to another's meanwhile).
const unanswered = (state: AskBlock['state']) => state === 'pending' || state === 'sending';

/**
 * Lets go of what was put into questions that these messages say are answered or over, and of
 * all of it once the chat is emptied. One that is over is not always drawn so (above the
 * composer its card is just taken away), and a chat that is emptied draws none of its cards
 * again: so it is the chat itself, where the messages are held, that says so.
 */
export function useNekoPowerAskDrafts(messages: ChatMessage[]): void {
  useEffect(() => {
    if (!drafts.size) return;
    // The chat was emptied: none of its questions is left, but those whose answers are on their
    // way. Their cards are put back once what waits is read anew, and where the answer then is
    // not taken the question waits again, with what was put into it.
    if (!messages.length) {
      for (const [key, draft] of [...drafts]) if (!draft.sent) drafts.delete(key);
      return;
    }
    // Otherwise only those the messages say are answered or over. One whose card is not among
    // them may have been pushed out by newer messages (the chat keeps its latest) while its
    // question still waits: it is put back, and what was typed for it is still wanted then.
    for (const message of messages) {
      for (const block of message.blocks) {
        if (block.type === 'nekopower_ask' && !unanswered(block.state)) drafts.delete(`${block.taskId}:${block.questionId}`);
      }
    }
  }, [messages]);
}

export interface AskOption {
  value?: string;
  label: string;
  description: string;
  role?: string;
  labelKey?: string;
  descriptionKey?: string;
}

export interface AskQuestion {
  /** Where it stands among the questions ("0", "1", ...): what the answer names it by. */
  id: string;
  header?: string;
  headerKey?: string;
  text: string;
  questionKey?: string;
  questionParams?: Record<string, string>;
  options: AskOption[];
  multi: boolean;
}

function isPlanReviseOption(option: { role?: string; value?: string }, index: number, total: number): boolean {
  if (option.role === 'revise' || option.value === 'revise') return true;
  if (option.role === 'approve' || option.value === 'approve_keep' || option.value === 'approve_clear') return false;
  return total > 1 && index === total - 1;
}

const PERMISSION_WORDING_PATTERN = /^[a-z0-9_]+$/;
const ROLE_PRESET_PATTERN = /^[a-z_]+$/;
const MISSING_PERMISSION_WORDING_SENTINEL = '__NEKO_MISSING_PERMISSION_WORDING__';
const DEFAULT_PERMISSION_CUT_MARK = ' …[middle left out, not shown in full]… ';

function collapseInlineWs(value: unknown): string {
  if (value === null || value === undefined) return '';
  return String(value).trim().replace(/\s+/g, ' ');
}

function toI18nParams(raw: unknown): Record<string, string> | undefined {
  if (!raw || typeof raw !== 'object' || Array.isArray(raw)) return undefined;
  const entries = Object.entries(raw as Record<string, unknown>);
  if (!entries.length) return undefined;
  return Object.fromEntries(entries.map(([k, v]) => [k, v == null ? '' : String(v)]));
}

function permissionPiece(raw: unknown, cut: unknown, parts: unknown, cutMark: string): string {
  if (cut === true && Array.isArray(parts) && parts.length === 2) {
    return `${String(parts[0] ?? '')}${cutMark}${String(parts[1] ?? '')}`;
  }
  return typeof raw === 'string' ? raw : '';
}

function renderPermissionTemplate(key: string, fallback: string, params: Record<string, string>): string {
  const values = Object.values(params).join('\n');
  let nonce = '__NEKO_PERM_TOK_';
  while (values.includes(nonce) || fallback.includes(nonce)) {
    nonce += '_';
  }
  const tokenByKey: Record<string, string> = {};
  const valueByToken: Record<string, string> = {};
  for (const [name, val] of Object.entries(params)) {
    const token = `${nonce}${name}__`;
    tokenByKey[name] = token;
    valueByToken[token] = val;
  }
  const templateWithTokens = i18n(key, fallback, tokenByKey);
  if (templateWithTokens === fallback) return fallback;
  const escapedNonce = nonce.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
  return templateWithTokens.replace(
    new RegExp(`${escapedNonce}[a-zA-Z0-9_]+__`, 'g'),
    (tok) => (Object.prototype.hasOwnProperty.call(valueByToken, tok) ? valueByToken[tok] : tok),
  );
}

function localizedPermissionLine(question: Record<string, unknown>): string {
  const wording = text(question.wording);
  if (!wording || !PERMISSION_WORDING_PATTERN.test(wording)) return '';
  const detail = (question.detail && typeof question.detail === 'object' ? question.detail : {}) as Record<string, unknown>;
  const cutMark = i18n('agent.ask.permissions.cutMark', DEFAULT_PERMISSION_CUT_MARK);
  const shownDetail = permissionPiece(question.subject, question.subject_cut, question.subject_parts, cutMark);
  const preset = text(detail.preset);
  const role = preset
    ? (ROLE_PRESET_PATTERN.test(preset) ? i18n(`agent.taskHud.roles.${preset}`, preset) : preset)
    : '';
  const params: Record<string, string> = {
    used: detail.used == null ? '' : String(detail.used),
    more: detail.more == null ? '' : String(detail.more),
    count: detail.count == null ? '' : String(detail.count),
    by: collapseInlineWs(detail.by),
    member: collapseInlineWs(detail.member),
    into: collapseInlineWs(detail.into),
    partner: collapseInlineWs(detail.partner),
    role,
    detail: shownDetail,
  };
  const rendered = renderPermissionTemplate(
    `agent.ask.permissions.wordings.${wording}`,
    MISSING_PERMISSION_WORDING_SENTINEL,
    params,
  ).trim();
  if (!rendered || rendered === MISSING_PERMISSION_WORDING_SENTINEL) return '';
  const hasContentTo = typeof question.content_to === 'string' && question.content_to.trim().length > 0;
  if (!hasContentTo) return rendered;
  const shownContentTo = permissionPiece(question.content_to, question.content_to_cut, question.content_to_parts, cutMark);
  const contentLine = renderPermissionTemplate(
    'agent.ask.permissions.wordings.managed_delivery_content',
    'deliver content to the model {{detail}}',
    { detail: shownContentTo },
  ).trim();
  return contentLine ? `${rendered} · ${contentLine}` : rendered;
}

/**
 * What a request for approval asks to allow, in one line: localized from structured
 * `wording` / `subject` / `detail` via the active frontend locale pack, falling back
 * to the backend single-language English `line`. With whether that line leaves part
 * of the command or path out (`line_cut`).
 * The same as `saidHere` in frontend/app-shell/src/features/app-nekopower-ask.ts: what is changed in one is
 * changed in the other.
 */
function saidHere(question: Record<string, unknown>): { line: string; cut: boolean } {
  const localized = localizedPermissionLine(question);
  return { line: localized || text(question.line), cut: question.line_cut === true };
}

/** What a question of a NekoPower commission is shown and answered by. */
export function askView(question: Record<string, unknown>) {
  const detail = (question.detail && typeof question.detail === 'object' ? question.detail : {}) as Record<string, unknown>;
  const settingChange = settingChangeOf(question, detail);
  const isSelfSetting = Boolean(settingChange)
    || question.domain === 'self_settings'
    || question.category === 'self_setting'
    || question.category === 'self_persona';
  const isSelfPersona = Boolean(settingChange?.isPersona) || question.category === 'self_persona';
  const isGovernanceApproval = question.domain === 'messenger_governance' || Boolean(text(detail.approval_id));
  const governanceApproval: GovernanceApprovalView | null = isGovernanceApproval ? {
    approvalId: text(detail.approval_id) || text(question.id),
    approvalKind: text(detail.approval_kind),
    actionKind: text(detail.action_kind),
    targetScope: text(detail.target_scope),
    ultraHighRiskCategory: text(detail.ultra_high_risk_category),
    desktopOnly: detail.desktop_only === true,
    limitKey: text(detail.limit_key),
    delta: typeof detail.delta === 'number' ? detail.delta : null,
    proposedEffective: typeof detail.proposed_effective === 'number' ? detail.proposed_effective : null,
    durationHours:
      typeof detail.duration_hours === 'number' && Number.isFinite(detail.duration_hours) && detail.duration_hours > 0
        ? detail.duration_hours
        : null,
    unit: text(detail.unit),
    reason: text(detail.reason) || text(question.line),
    evidenceExcerpt: text(detail.evidence_excerpt),
  } : null;
  const rawOptions = Array.isArray(question.options) && question.options.length > 0
    ? question.options
    : (Array.isArray(question.choices) ? question.choices : []);
  const options = rawOptions.filter((option): option is string => {
    if (typeof option !== 'string' || !(option in CHOICE_WORDS)) return false;
    if ((isSelfSetting || isGovernanceApproval) && !SETTING_CHOICES.includes(option)) return false;
    return true;
  });
  const questions: AskQuestion[] = (Array.isArray(question.questions) ? question.questions : []).flatMap((item, index) => {
    if (!item || typeof item !== 'object') return [];
    const asked = item as Record<string, unknown>;
    const offered: AskOption[] = (Array.isArray(asked.options) ? asked.options : [])
      .map(option => {
        if (option && typeof option === 'object') {
          const obj = option as Record<string, unknown>;
          const value = text(obj.value);
          const rawLabel = text(obj.label);
          const labelKey = text(obj.label_key);
          const label = labelKey ? i18n(labelKey, rawLabel || value) : rawLabel;
          const rawDesc = text(obj.description);
          const descriptionKey = text(obj.description_key);
          const description = descriptionKey ? i18n(descriptionKey, rawDesc) : rawDesc;
          const role = text(obj.role);
          return {
            ...(value ? { value } : {}),
            label,
            description,
            ...(role ? { role } : {}),
            ...(labelKey ? { labelKey } : {}),
            ...(descriptionKey ? { descriptionKey } : {}),
          };
        }
        return { label: text(String(option ?? '')), description: '' };
      })
      .filter(option => Boolean(option.label || option.value));
    const rawHeader = text(asked.header);
    const headerKey = text(asked.header_key);
    const header = headerKey ? i18n(headerKey, rawHeader) : rawHeader;
    const rawQuestionText = text(asked.question);
    const itemQuestionKey = text(asked.question_key);
    const itemQuestionParams = toI18nParams(asked.question_params);
    const itemText = itemQuestionKey ? i18n(itemQuestionKey, rawQuestionText, itemQuestionParams) : rawQuestionText;
    return [{
      id: String(index),
      ...(header ? { header } : {}),
      ...(headerKey ? { headerKey } : {}),
      text: itemText,
      ...(itemQuestionKey ? { questionKey: itemQuestionKey } : {}),
      ...(itemQuestionParams ? { questionParams: itemQuestionParams } : {}),
      options: offered,
      multi: asked.multi_select === true,
    }];
  });
  const said = saidHere(question);
  const lineCut = said.cut;
  const shape = options.length ? 'permission' as const
    : question.kind === 'confirmation' ? 'confirmation' as const
      : questions.some(item => item.options.length) ? 'questions' as const : 'words' as const;
  const requireWholeBeforeApprove = shape === 'permission' && question.category === 'cron_schedule';
  // The line that says it left part of something out: of the command or path, or (where it names
  // neither) of whatever else it is said by, and of whom something is delivered to.
  // For cron_schedule, require the actual bound command payload (never fall back to a short title/tool name).
  const whole = requireWholeBeforeApprove
    ? text(detail.command)
    : lineCut
      ? [text(detail.command) || text(detail.path) || text(question.key) || text(detail.title) || text(detail.tool), text(detail.content_to)]
        .filter(Boolean).join('\n')
      : text(detail.command) || text(detail.path);
  const headerKey = text(question.header_key);
  const header = headerKey ? i18n(headerKey, text(question.header)) : text(question.header);
  const questionKey = text(question.question_key);
  const questionParams = toI18nParams(question.question_params);
  const questionText = questionKey ? i18n(questionKey, text(question.question), questionParams) : text(question.question);
  const settingSummary = settingChange ? settingSummaryLine(settingChange) : '';
  const line = shape === 'permission'
    ? (isSelfSetting
      ? settingSummary || said.line || questionText || whole || text(detail.title) || text(detail.tool) || text(question.category)
      : said.line || whole || text(detail.title) || text(detail.tool) || text(question.category) || questionText)
    : [questionText, text(question.details)].filter(Boolean).join(' ');
  return {
    shape,
    header,
    line,
    whole,
    // The folder a command is to be run in, where it names one: the same command does something
    // else in another project, so it is said beside what is approved.
    cwd: shape === 'permission' ? text(detail.cwd) : '',
    // The line that says it leaves part of the command or path out.
    lineCut: shape === 'permission' && lineCut,
    // Whether all of what it would do has to be opened before a wider approval (or any approval for cron_schedule) is offered.
    needsWhole: shape === 'permission' && (requireWholeBeforeApprove || lineCut || (Boolean(whole) && (whole.length > GLANCE_CHARS || whole.includes('\n')))),
    requireWholeBeforeApprove,
    planApproval: question.plan_approval === true,
    planText: text(question.plan_text),
    planPath: text(question.plan_path),
    planSummary: text(question.plan_summary),
    settingChange,
    isSelfSetting,
    isSelfPersona,
    governanceApproval,
    isGovernanceApproval,
    options,
    questions,
    quick: questions.length === 1 && !questions[0].multi,
  };
}

/**
 * What a NekoPower commission asks the user, answered where it is shown: buttons for what can
 * be picked and a line for words beside them. The host sends the answer and says how it fared
 * (`state`): this only hands over what was pressed.
 *
 * `settle`: it took the place of another question a moment ago (in the slot above the
 * composer), so its buttons wait for a moment.
 */
export default function NekoPowerAskBlock({ block, message, interactive, onAction, onOpenPowerDetail, presentation = 'card', settle = false }: {
  block: AskBlock;
  message: ChatMessage;
  interactive: boolean;
  presentation?: 'card' | 'bubble';
  settle?: boolean;
  onAction?: (message: ChatMessage, action: MessageAction) => void;
  onOpenPowerDetail?: OpenPowerDetailHandler;
}) {
  const openPowerDetail = usePowerDetailOpener(onOpenPowerDetail);
  const view = askView(block.question);
  const draftKey = `${block.taskId}:${block.questionId}`;
  const [reply, setReply] = useState(() => drafts.get(draftKey)?.reply ?? '');
  const [picked, setPicked] = useState<Record<string, string[]>>(() => drafts.get(draftKey)?.picked ?? {});
  useEffect(() => {
    // Kept until the question is answered or over, also while an answer is on its way. (Above the
    // composer a card is taken away without being drawn as answered: the chat lets go of what is
    // left of it then, `useNekoPowerAskDrafts`.) Put in anew each time, so that the one let go of
    // when there are too many is the one left longest.
    drafts.delete(draftKey);
    if (unanswered(block.state) && (reply || Object.values(picked).some(labels => labels.length))) {
      drafts.set(draftKey, { reply, picked, sent: block.state === 'sending' });
    }
    if (drafts.size > 50) drafts.delete(drafts.keys().next().value as string);
  }, [draftKey, block.state, reply, picked]);
  // Whether a word is being composed in the line (an input method is at work). Not for good where
  // its end is never told (the line was disabled or left meanwhile): Enter and "send" would do
  // nothing from then on.
  const composing = useRef(false);
  useEffect(() => { composing.current = false; }, [block.state]);
  const open = block.state === 'pending' || block.state === 'sending';
  // Shown whole from the start where "once" alone allows all of it: the Python packages a
  // familiar's plugin locks, asked about each time (one approval installs every one of them).
  const packages = (block.question as { category?: unknown }).category === 'plugin_dependencies';
  const showToolArguments = view.shape === 'confirmation' && block.taskId.startsWith('role-action:')
    && (block.question as { category?: unknown }).category === 'tool_arguments';
  const defaultWholeOpen = open && (view.requireWholeBeforeApprove || packages) && Boolean(view.whole);
  const [wholeOpen, setWholeOpen] = useState(defaultWholeOpen);
  useEffect(() => { setWholeOpen(defaultWholeOpen); }, [draftKey, defaultWholeOpen]);
  // Keep plan text visible by default on pending approvals so a misleading summary cannot hide edits.
  const [planOpen, setPlanOpen] = useState(open);
  useEffect(() => { setPlanOpen(open); }, [draftKey, open]);
  const hasApproveOption = view.shape === 'permission' && view.options.some(option => option !== 'deny');
  const defaultSettingDiffOpen = Boolean(
    open && view.settingChange && (hasApproveOption || view.settingChange.isPersona || !view.settingChange.hasLongDiff),
  );
  const [settingDiffOpen, setSettingDiffOpen] = useState(defaultSettingDiffOpen);
  useEffect(() => { setSettingDiffOpen(defaultSettingDiffOpen); }, [draftKey, defaultSettingDiffOpen]);
  const [settling, setSettling] = useState(settle);
  useEffect(() => {
    if (!settle) return;
    const timer = setTimeout(() => setSettling(false), NEKOPOWER_ASK_SETTLE_MS);
    return () => clearTimeout(timer);
  }, [settle]);

  const isPlanApproval = view.planApproval || Boolean(view.planText);
  const planBlocked = open && isPlanApproval && (!view.planText || !planOpen);
  const personaDiffMissing = Boolean(view.isSelfPersona && (!view.settingChange || view.settingChange.diffs.length === 0));
  const planDetailRef = resolveAskDetailRef(block, 'plan');
  const wideDetailRef = resolveAskDetailRef(block, 'overview');
  const held = !interactive || block.state !== 'pending' || settling;
  const displayQuestionText = (item: AskQuestion) => {
    const trimmedPlan = view.planText.trim();
    if (trimmedPlan) {
      if (view.planSummary && item.text === `${view.planSummary}\n\n${trimmedPlan}`) {
        return view.planSummary;
      }
      if (item.text.trim() === trimmedPlan) {
        return item.header || view.header || view.planPath || i18n('agent.ask.title', 'NekoPower · waiting for you');
      }
    }
    return item.text;
  };
  const somePicked = Object.values(picked).some(labels => labels.length);
  const give = (given: Record<string, unknown>, allowWhenPlanBlocked = false) => {
    if (held || (planBlocked && !allowWhenPlanBlocked)) return;
    if (personaDiffMissing && typeof given.choice === 'string' && given.choice !== 'deny') return;
    onAction?.(message, {
      id: 'answer', label: 'answer', action: 'nekopower_ask_answer',
      payload: { taskId: block.taskId, questionId: block.questionId, ...given },
    });
  };
  const pick = (item: AskQuestion, label: string, allowWhenPlanBlocked = false) => {
    if (held || (planBlocked && !allowWhenPlanBlocked)) return;
    if (view.quick) {
      give({ selected: { [item.id]: [label] }, text: planBlocked ? '' : reply }, allowWhenPlanBlocked);
      return;
    }
    const had = picked[item.id] ?? [];
    const now = had.includes(label) ? had.filter(each => each !== label) : item.multi ? [...had, label] : [label];
    setPicked({ ...picked, [item.id]: now });
  };
  const sendWords = () => {
    // Words alone are no answer to a request for approval: they would be read as a refusal.
    if (held || planBlocked || view.shape === 'permission' || (!reply.trim() && !somePicked)) return;
    give(somePicked ? { selected: picked, text: reply } : { text: reply });
  };
  const buttonsOnly = (view.shape === 'permission' && block.noNote)
    || (view.shape === 'confirmation' && block.taskId.startsWith('role-action:'));
  const compact = presentation === 'bubble';
  // The card shows the line whole, so only one that was cut (or requires full payload review like cron_schedule)
  // has more to open; above the composer the line is clamped, and anything not read at a glance is opened first.
  const needsWhole = view.requireWholeBeforeApprove || (compact ? view.needsWhole : view.lineCut);
  const wholeGateBlocked = view.requireWholeBeforeApprove
    ? (!view.whole || !wholeOpen)
    : (needsWhole && !wholeOpen);
  const hasGatedPermissionChoice = view.requireWholeBeforeApprove
    ? view.options.some(option => option !== 'deny')
    : view.options.some(option => WIDE_CHOICES.includes(option));
  const hit = (id: string) => (compact ? {
    'data-compact-hit-region': 'true', 'data-compact-hit-region-id': `nekopower-ask:${block.taskId}:${id}`,
    'data-compact-hit-region-kind': 'message-action', 'data-compact-no-drag': 'true',
  } : {});
  const placeholder = view.shape === 'permission'
    ? i18n('agent.ask.notePlaceholder', 'Add a sentence (optional), then press a button')
    : view.shape === 'words'
      ? i18n('agent.ask.replyPlaceholder', 'Type your answer…')
      : i18n('agent.ask.addPlaceholder', 'Type an answer, or add a sentence and pick above');

  const titleKey = text((block.question as Record<string, unknown>)?.title_key);
  const resolvedTitle = titleKey
    ? i18n(titleKey, block.title || '')
    : (view.isSelfSetting
      ? i18n('agent.ask.settings.title', block.title || 'Confirm setting change')
      : (view.isGovernanceApproval
        ? i18n('agent.ask.governance.title', block.title || 'Approval required')
        : (block.title || '')));
  const hasStructuredSettingCard = Boolean(
    view.settingChange && (view.settingChange.settingKey || view.settingChange.diffs.length > 0),
  );
  return (
    <section className={`message-block nekopower-ask nekopower-ask-${presentation} nekopower-ask-${block.state}`}
      data-nekopower-ask={block.taskId} data-question-id={block.questionId} data-shape={view.shape} data-compact-no-drag="true"
      aria-label={i18n('agent.ask.title', 'NekoPower · waiting for you')}>
      <header className="nekopower-ask-head">
        <strong>{i18n('agent.ask.title', 'NekoPower · waiting for you')}</strong>
        {resolvedTitle ? <span>{resolvedTitle}</span> : null}
      </header>

      {/* Its questions each on a line, with what they offer where they offer something; else one line. */}
      {view.questions.length ? view.questions.map((item, index) => {
        const shownText = displayQuestionText(item);
        return (
          <div key={item.id} className="nekopower-ask-question" data-question={item.id}>
            <p className="nekopower-ask-line">{view.questions.length > 1 ? `${index + 1}. ${shownText}` : shownText}</p>
            {item.options.length && open ? (
              <div className="nekopower-ask-options" role="group" aria-label={shownText}>
                {item.options.map((option, optionIndex) => {
                  const submitValue = option.value || option.label;
                  const on = (picked[item.id] ?? []).includes(submitValue);
                  const isRevise = isPlanReviseOption(option, optionIndex, item.options.length);
                  const optionDisabled = held || (planBlocked && !isRevise);
                  return (
                    <button key={submitValue} type="button" className={`nekopower-ask-option${on ? ' is-on' : ''}`}
                      aria-pressed={view.quick ? undefined : on} disabled={optionDisabled} data-option={submitValue}
                      {...hit(`option:${item.id}:${submitValue}`)} onClick={() => pick(item, submitValue, isRevise)}>
                      <b>{option.label}</b>
                      {option.description && !compact ? <span>{option.description}</span> : null}
                    </button>
                  );
                })}
              </div>
            ) : null}
          </div>
        );
      }) : (
        <>
          {/* What an approval is asked for is drawn whole where nothing here opens all of it; structured setting cards render their own localized header/diffs below. */}
          {showToolArguments ? (
            <pre className="nekopower-ask-whole" tabIndex={0}>{view.line}</pre>
          ) : !hasStructuredSettingCard ? (
            <p className={`nekopower-ask-line${view.shape === 'permission' && !(needsWhole && view.whole) ? ' nekopower-ask-line-whole' : ''}`}>{view.line}</p>
          ) : null}
          {view.cwd ? <p className="nekopower-ask-cwd" data-ask-cwd="true">{i18n('agent.ask.cwd', 'In folder')} {view.cwd}</p> : null}
        </>
      )}

      {view.planPath ? <p className="nekopower-ask-cwd" data-ask-plan-path="true">{view.planPath}</p> : null}
      {view.planText ? (
        <>
          {planOpen ? <pre className="nekopower-ask-whole" data-ask-plan-text="true" tabIndex={0}>{view.planText}</pre> : null}
          <div className="nekopower-ask-row">
            <button type="button" className="nekopower-ask-button is-plain" data-ask-plan="toggle" {...hit('plan')}
              onClick={() => setPlanOpen(!planOpen)}>
              {planOpen ? i18n('agent.ask.hideWhole', 'Show less') : i18n('agent.ask.showWhole', 'Show all of it')}
            </button>
            {planDetailRef ? (
              <button
                type="button"
                className="nekopower-ask-button is-plain nekopower-ask-detail-link has-trailing-icon"
                data-ask-open-detail="plan"
                disabled={!interactive || !openPowerDetail}
                {...hit('open-detail-plan')}
                onClick={() => openPowerDetail?.(planDetailRef)}
              >
                <span>{i18n('agent.ask.openDetailContext', 'View full context in familiar details')}</span>
                <NekoIcon name="external" className="chat-trailing-icon" />
              </button>
            ) : null}
          </div>
        </>
      ) : isPlanApproval && planDetailRef ? (
        <div className="nekopower-ask-row">
          <button
            type="button"
            className="nekopower-ask-button is-plain nekopower-ask-detail-link has-trailing-icon"
            data-ask-open-detail="plan"
            disabled={!interactive || !openPowerDetail}
            {...hit('open-detail-plan')}
            onClick={() => openPowerDetail?.(planDetailRef)}
          >
            <span>{i18n('agent.ask.openDetailContext', 'View full context in familiar details')}</span>
            <NekoIcon name="external" className="chat-trailing-icon" />
          </button>
        </div>
      ) : null}

      {view.governanceApproval ? (() => {
        const gov = view.governanceApproval;
        const signedDelta = gov.delta != null ? `${gov.delta >= 0 ? '+' : ''}${gov.delta}${gov.unit ? ` ${gov.unit}` : ''}` : '';
        return (
          <div className="nekopower-ask-setting" data-ask-governance="true" data-approval-id={gov.approvalId}>
            <div className="nekopower-ask-setting-meta">
              {gov.approvalId ? <span className="nekopower-ask-setting-key"><code>{gov.approvalId}</code>{gov.actionKind ? ` · ${gov.actionKind}` : ''}</span> : null}
              {gov.ultraHighRiskCategory ? (
                <span className="nekopower-ask-setting-badge is-persona" data-governance-ultra-risk={gov.ultraHighRiskCategory}>
                  {i18n('agent.ask.governance.ultraHighRisk', 'High risk')}: {gov.ultraHighRiskCategory}
                </span>
              ) : null}
              {gov.desktopOnly ? (
                <span className="nekopower-ask-setting-badge is-high" data-governance-desktop-only="true">
                  {i18n('agent.ask.governance.desktopOnly', 'Desktop only')}
                </span>
              ) : null}
            </div>
            {gov.targetScope ? (
              <p className="nekopower-ask-cwd" data-governance-scope="true">
                {i18n('agent.ask.governance.scopeLabel', 'Scope')}: <code>{gov.targetScope}</code>
              </p>
            ) : null}
            {gov.approvalKind === 'limit_raise' && gov.limitKey && signedDelta ? (
              <p className="nekopower-ask-cwd" data-governance-limit="true">
                {i18n('agent.ask.governance.limitAdjustment', 'Temporary limit adjustment')}: <code>{gov.limitKey}</code> ({signedDelta}
                {gov.proposedEffective != null
                  ? ` → ${gov.proposedEffective}${gov.unit ? ` ${gov.unit}` : ''} (${i18n('agent.ask.governance.atRequestTime', 'at request time')})`
                  : ''})
              </p>
            ) : null}
            {gov.approvalKind === 'limit_raise' ? (
              <p className="nekopower-ask-cwd" data-governance-duration="true">
                {i18n('agent.ask.governance.durationLabel', 'Duration')}:{' '}
                {gov.durationHours != null
                  ? i18n('agent.ask.governance.durationHours', '{{hours}}h', { hours: String(gov.durationHours) })
                  : i18n('agent.ask.governance.untilUtcMidnight', 'until UTC midnight')}
              </p>
            ) : null}
            {gov.evidenceExcerpt ? (
              <p className="nekopower-ask-cwd" data-governance-evidence="true">
                {i18n('agent.ask.governance.evidenceLabel', 'Evidence')}: {gov.evidenceExcerpt}
              </p>
            ) : null}
          </div>
        );
      })() : null}

      {view.settingChange || personaDiffMissing ? (() => {
        const sc = view.settingChange;
        const warnings: Array<{ code: string; text: string }> = (sc?.conflictWarnings ?? []).map(warning => ({
          code: warning.code,
          text: settingConflictText(warning),
        }));
        if (sc?.restartsSession) {
          warnings.push({
            code: 'restarts_session',
            text: i18n('agent.ask.settings.restartsSession', 'This change will end the current voice/chat session.'),
          });
        }
        if (sc?.clearsRecentHistory) {
          warnings.push({
            code: 'clears_recent_history',
            text: i18n('agent.ask.settings.clearsRecentHistory', 'This change will clear recent conversation history (undoing will not restore cleared messages).'),
          });
        }
        if (personaDiffMissing) {
          warnings.push({
            code: 'diff_missing',
            text: i18n('agent.ask.settings.diffMissing', 'Change details are missing; approval is disabled for safety.'),
          });
        }
        const keyLabel = sc?.settingKey ? settingFieldLabel(sc.settingKey) : '';
        const risk = sc?.risk || (view.isSelfPersona ? 'persona' : '');
        const diffs = sc?.diffs ?? [];
        return (
          <div className="nekopower-ask-setting" data-ask-setting="true" data-setting-risk={risk}>
            {keyLabel || risk ? (
              <div className="nekopower-ask-setting-meta">
                {keyLabel ? (
                  <span className="nekopower-ask-setting-key">
                    {sc?.targetName ? `${keyLabel} · ${sc.targetName}` : keyLabel}
                  </span>
                ) : null}
                {risk ? (
                  <span className={`nekopower-ask-setting-badge is-${risk}`} data-setting-risk-badge={risk}>
                    {i18n(`agent.ask.settings.risk.${risk}`, risk)}
                  </span>
                ) : null}
              </div>
            ) : null}
            {warnings.length ? (
              <div className="nekopower-ask-setting-warnings" role="alert">
                {warnings.map((warning, index) => (
                  <p key={`${warning.code}-${index}`} className="nekopower-ask-setting-warning" data-setting-warning={warning.code}>
                    {warning.text}
                  </p>
                ))}
              </div>
            ) : null}
            {diffs.length ? (
              <>
                <div className="nekopower-ask-row">
                  <button
                    type="button"
                    className="nekopower-ask-button is-plain"
                    data-ask-setting-diff="toggle"
                    aria-expanded={settingDiffOpen}
                    {...hit('setting-diff')}
                    onClick={() => setSettingDiffOpen(prev => !prev)}
                  >
                    {settingDiffOpen
                      ? i18n('agent.ask.settings.diffToggleHide', 'Hide changes')
                      : i18n('agent.ask.settings.diffToggleShow', 'Show changes')}
                  </button>
                </div>
                {settingDiffOpen ? (
                  <div className="nekopower-ask-setting-diffs" data-ask-setting-diffs="true">
                    {diffs.map((diff, index) => (
                      <div key={`${diff.field}-${index}`} className="nekopower-ask-setting-diff-row" data-setting-diff-field={diff.field}>
                        <span className="nekopower-ask-setting-diff-field">{settingFieldLabel(diff.field)}</span>
                        <div className="nekopower-ask-setting-diff-values">
                          <span className="nekopower-ask-setting-diff-before" data-setting-diff-before="true">
                            <small>{i18n('agent.ask.settings.before', 'Before')}</small>
                            <code>{diff.before}</code>
                          </span>
                          <NekoIcon name="arrow-right" className="nekopower-ask-setting-diff-arrow" />
                          <span className="nekopower-ask-setting-diff-after" data-setting-diff-after="true">
                            <small>{i18n('agent.ask.settings.after', 'After')}</small>
                            <code>{diff.after}</code>
                          </span>
                        </div>
                      </div>
                    ))}
                  </div>
                ) : null}
              </>
            ) : null}
          </div>
        );
      })() : null}

      {open && view.shape === 'permission' ? (
        <>
          {needsWhole && view.whole ? (
            <>
              {wholeOpen ? <pre className="nekopower-ask-whole" tabIndex={0}>{view.whole}</pre> : null}
              <div className="nekopower-ask-row">
                <button type="button" className="nekopower-ask-button is-plain" data-ask-whole="toggle" {...hit('whole')}
                  onClick={() => setWholeOpen(!wholeOpen)}>
                  {wholeOpen ? i18n('agent.ask.hideWhole', 'Show less') : i18n('agent.ask.showWhole', 'Show all of it')}
                </button>
              </div>
            </>
          ) : null}
          <div className="nekopower-ask-row" role="group">
            {view.options
              // Wider approvals (and any non-deny cron_schedule approval): only offered with the full payload in view.
              .filter(option => {
                if (view.requireWholeBeforeApprove && option !== 'deny') return Boolean(view.whole) && wholeOpen;
                return !WIDE_CHOICES.includes(option) || !needsWhole || wholeOpen;
              })
              .map(option => (
                <button key={option} type="button" className={`nekopower-ask-button${option === 'deny' ? ' is-deny' : ''}`}
                  disabled={held || (personaDiffMissing && option !== 'deny')} data-choice={option} {...hit(`choice:${option}`)}
                  onClick={() => give({ choice: option, note: reply })}>
                  {i18n(CHOICE_WORDS[option][0], CHOICE_WORDS[option][1])}
                </button>
              ))}
          </div>
          {wholeGateBlocked && hasGatedPermissionChoice ? (
            view.whole ? (
              <p className="nekopower-ask-hint">{i18n('agent.ask.wideHint', 'Wider approvals appear once all of it is shown')}</p>
            ) : wideDetailRef ? (
              // Cut or missing full payload: upgrade the dead text into a direct jump to familiar details.
              <button
                type="button"
                className="nekopower-ask-hint nekopower-ask-hint-button"
                data-ask-open-detail="wide-blocked"
                disabled={!interactive || !openPowerDetail}
                aria-label={i18n('agent.ask.openDetailAction', 'Open familiar details')}
                {...hit('open-detail-wide')}
                onClick={() => openPowerDetail?.(wideDetailRef)}
              >
                <span>{i18n('agent.ask.wideBlocked', 'Not all of it can be shown here: give a wider approval in the NekoPower window')}</span>
                <NekoIcon name="external" className="chat-trailing-icon" />
              </button>
            ) : (
              <p className="nekopower-ask-hint">{i18n('agent.ask.wideBlocked', 'Not all of it can be shown here: give a wider approval in the NekoPower window')}</p>
            )
          ) : null}
        </>
      ) : null}

      {open && view.shape === 'confirmation' ? (
        <div className="nekopower-ask-row" role="group">
          <button type="button" className="nekopower-ask-button" disabled={held} data-confirm="yes" {...hit('yes')}
            onClick={() => give({ choice: 'yes', text: reply })}>{i18n('agent.ask.yes', 'Yes, go ahead')}</button>
          <button type="button" className="nekopower-ask-button is-deny" disabled={held} data-confirm="no" {...hit('no')}
            onClick={() => give({ choice: 'no', text: reply })}>{i18n('agent.ask.no', 'No')}</button>
        </div>
      ) : null}

      {open && !buttonsOnly ? (
        <form className="nekopower-ask-say" onSubmit={event => { event.preventDefault(); if (!composing.current) sendWords(); }}>
          <input type="text" value={reply} placeholder={placeholder} aria-label={placeholder} disabled={!interactive || block.state !== 'pending' || planBlocked}
            data-ask-input="true" {...hit('input')}
            onChange={event => setReply(event.target.value)}
            onCompositionStart={() => { composing.current = true; }}
            onCompositionEnd={() => { composing.current = false; }}
            onBlur={() => { composing.current = false; }}
            // Words alone are no answer to a request for approval (they would read as a refusal):
            // there the line only goes along with a button. And the Enter that picks a word being
            // composed (Chinese, Japanese) is no Enter of the form: it would send what is half typed.
            onKeyDown={event => {
              event.stopPropagation();
              const picksWord = event.nativeEvent.isComposing || event.nativeEvent.keyCode === 229 || composing.current;
              if (event.key === 'Enter' && (view.shape === 'permission' || picksWord)) event.preventDefault();
            }} />
          {view.shape !== 'permission' ? (
            <button type="submit" className="nekopower-ask-button is-solid" disabled={held || planBlocked || (!reply.trim() && !somePicked)} data-ask-send="true" {...hit('send')}>
              {i18n('agent.ask.send', 'Send')}
            </button>
          ) : null}
        </form>
      ) : null}

      {block.state === 'answered' ? (
        <p className="nekopower-ask-result" role="status">
          {block.answer ? i18n('agent.ask.answered', 'Answered: {{answer}}', { answer: block.answer }) : i18n('agent.ask.answeredPlain', 'Answered')}
        </p>
      ) : null}
      {block.state === 'closed' && !block.notice ? (
        <p className="nekopower-ask-result is-gone" role="status">{i18n('agent.ask.closed', 'This question is over')}</p>
      ) : null}
      {block.notice ? <p className="nekopower-ask-notice" role="status">{block.notice}</p> : null}
    </section>
  );
}
