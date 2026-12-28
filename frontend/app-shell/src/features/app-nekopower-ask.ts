/**
 * What a NekoPower commission asks the user, answered with buttons and a line for words.
 *
 * Two places of the main page use this: the task HUD draws the question of a task that
 * waits for the user inside its card (`render`), and the chat window shows each question
 * as a card among the messages (`receive`, a `nekopower_ask` block the React chat draws).
 * Every answer goes to `POST /api/agent/commissions/{id}/answer`, against the id of the
 * question that was shown: one put meanwhile does not get it (409).
 *
 * A question is `{id, kind, ...}` as the agent process hands it over:
 *   - `permission`: `options` (always / session / once / deny), `wording` (template key),
 *     `subject` / `subject_cut` / `subject_parts` (and optional `content_to*`), `line` / `line_cut`
 *     (single-language English fallback), `detail`;
 *   - `confirmation`: `question`; answered yes or no, or in words;
 *   - `questions`: `questions` (each `{header?, header_key?, question, question_key?, question_params?, options?, multi_select?}`);
 *   - anything else (`report`): `question`, `details`; answered in words.
 */
import type { BusEnvelope } from '../foundation/messaging-types';
import type {
    AgentQuestion, Answer, AnswerResponse, AnswerResult, AskBlock, AskBox, AskButton, AskCard, AskChatHost,
    AskControls, AskMessage, AskOption, AskQuestion, AskTarget, AskView, AskWindow, ButtonVariant, ChatMessage,
    PowerDetailRef, QuestionFrame, QuestionsResponse, RenderOptions, SettingChangeView, SettingConflictWarning,
    TranslationParams, WaitingQuestion, WaitingSnapshot,
} from './nekopower-ask-types';

declare const window: AskWindow;
type InlineStyle = Partial<CSSStyleDeclaration>;

export function init(): void {
    'use strict';

    var SETTLE_MS = 900;
    // An answer with no reply at all is not waited on for ever: after this long it is looked into
    // like one whose connection broke (the server's own forward gives up after 10 s, with a 504).
    // Until then the HUD takes no other answer, so a request that never comes back would hold them all.
    var ANSWER_MS = 15000;
    // An answer whose fate is not known is looked into again this often; after this many times
    // less often, for as long as its card is there (the server may be away for a while, and the
    // card must not stay shut once it is back).
    var RECHECK_MS = 3000;
    var RECHECKS = 20;
    var RECHECK_SLOW_MS = 15000;
    // How long what waits is read for, in milliseconds, the body of the answer included: a read
    // that never ends would keep every later one waiting on it, and nothing looked into.
    var READ_MS = 8000;
    var SETTING_CHOICES = ['once', 'deny'];
    // A command or path longer than this is not read at a glance: it is shown whole before an
    // approval that holds for more than this once is offered.
    var GLANCE_CHARS = 80;
    var SETTING_DIFF_LONG_CHARS = 80;

    function tr(key: string, fallback: string, vars?: TranslationParams): string {
        var arg = vars ? Object.assign({}, vars, { defaultValue: fallback }) : fallback;
        var text = '';
        try {
            if (typeof window.safeT === 'function') {
                var fromSafe = window.safeT(key, arg);
                if (typeof fromSafe === 'string' && fromSafe && fromSafe !== key && fromSafe !== fallback) text = fromSafe;
            }
            if (!text && typeof window.t === 'function') {
                var fromT = window.t(key, vars ? arg : undefined);
                if (typeof fromT === 'string' && fromT && fromT !== key && fromT !== fallback) text = fromT;
            }
        } catch (_) { text = ''; }
        if (typeof text !== 'string' || !text || text === key) text = fallback;
        if (vars && typeof vars === 'object') {
            text = text.replace(/\{\{([a-zA-Z0-9_]+)\}\}|\{([a-zA-Z0-9_]+)\}/g, function (match, dbl?: string, sgl?: string) {
                var name = dbl || sgl;
                return name && Object.prototype.hasOwnProperty.call(vars, name) ? String(vars[name]) : match;
            });
        }
        return text;
    }

    var WORDS: Record<string, [string, string]> = {
        title: ['agent.ask.title', '喵能力 · 等你回话'],
        always: ['agent.ask.always', '始终允许'],
        session: ['agent.ask.session', '这件事里都允许'],
        once: ['agent.ask.once', '只这一次'],
        deny: ['agent.ask.deny', '拒绝'],
        yes: ['agent.ask.yes', '是，照做'],
        no: ['agent.ask.no', '不要'],
        send: ['agent.ask.send', '发送'],
        reply: ['agent.ask.replyPlaceholder', '打字回答…'],
        add: ['agent.ask.addPlaceholder', '打字回答，或补一句再点选项'],
        note: ['agent.ask.notePlaceholder', '补一句（可选），再点按钮'],
        showWhole: ['agent.ask.showWhole', '看全部'],
        hideWhole: ['agent.ask.hideWhole', '收起'],
        wideHint: ['agent.ask.wideHint', '看过全部内容，才会出现「始终允许」这类选项'],
        answered: ['agent.ask.answered', '已回答：{answer}'],
        answeredPlain: ['agent.ask.answeredPlain', '已回答'],
        closed: ['agent.ask.closed', '这个问题已经结束了'],
        stale: ['agent.ask.stale', '没送到：这个问题已经答过了，或者它换了个新问题。'],
        noteLost: ['agent.ask.noteLost', '回答送到了，补的那句没送到。'],
        failed: ['agent.ask.failed', '没送到，再试一次吧。'],
        unsure: ['agent.ask.unsure', '还不确定送到没有，过一会儿再看。'],
        goneUnsure: ['agent.ask.goneUnsure', '这个问题已经结束了；这次的回答有没有算上，不确定。'],
        wideBlocked: ['agent.ask.wideBlocked', '这里看不到完整内容，「始终允许」这类选项请到喵能力界面里选'],
        cwd: ['agent.ask.cwd', '在目录'],
        expandChatApproval: ['agent.ask.expandChatApproval', '展开聊天窗审批'],
        openDetailShort: ['agent.ask.openDetailShort', '详文'],
        heavyPlanHint: ['agent.ask.heavyPlanHint', '方案较长，请到聊天窗或使魔详文审批'],
        heavyPermissionHint: ['agent.ask.heavyPermissionHint', '需查看完整内容后再决定'],
        heavyQuestionsHint: ['agent.ask.heavyQuestionsHint', '包含多项选择，请在聊天窗中完成'],
        heavyQuestionsSummary: ['agent.ask.heavyQuestionsSummary', '{{count}} 个问题待确认']
    };
    function word(name: string, vars?: TranslationParams) { return tr(WORDS[name][0], WORDS[name][1], vars); }

    function text(value: unknown) { return typeof value === 'string' ? value.trim() : ''; }

    var PRESET_ID_PATTERN = /^[a-z0-9_]+$/;

    function formatRawSettingValue(value: unknown, field?: string, gender?: string): string {
        if (value === null) {
            return tr('agent.ask.settings.defaultValue', 'Default');
        }
        if (value === undefined || value === '') {
            return tr('agent.ask.settings.emptyValue', '(empty)');
        }
        if (typeof value === 'boolean') {
            return value
                ? tr('agent.ask.settings.valueOn', 'On')
                : tr('agent.ask.settings.valueOff', 'Off');
        }
        if (typeof value === 'string') {
            if ((field === 'character.persona_preset' || field === 'persona_preset') && PRESET_ID_PATTERN.test(value)) {
                // A preset has a second name for a male character (`name_male`).
                return tr('memory.characterSelection.' + value + '.name', value, gender === 'male' ? { context: 'male' } : undefined);
            }
            return value;
        }
        if (typeof value === 'number') return String(value);
        try { return JSON.stringify(value); } catch (_) { return String(value); }
    }

    function formatSettingValue(value: unknown, options?: { inherited?: boolean; field: string; gender?: string }) {
        var opts = options && typeof options === 'object' ? options : null;
        if (opts && opts.inherited) {
            var defaultLabel = tr('agent.ask.settings.defaultValue', 'Default');
            if (value === null || value === undefined || value === '') {
                return defaultLabel;
            }
            return defaultLabel + ' (' + formatRawSettingValue(value, opts.field, opts.gender) + ')';
        }
        return formatRawSettingValue(value, opts ? opts.field : '', opts ? opts.gender : '');
    }

    function settingFieldLabel(field: string) {
        if (!field) return '';
        return tr('agent.ask.settings.settingKeys.' + field, field);
    }

    function settingSummaryLine(settingChange: SettingChangeView) {
        if (!settingChange) return '';
        var keyLabel = settingChange.settingKey ? settingFieldLabel(settingChange.settingKey) : '';
        var head = keyLabel && settingChange.targetName
            ? keyLabel + ' · ' + settingChange.targetName
            : keyLabel;
        if (!settingChange.diffs || !settingChange.diffs.length) return head;
        if (settingChange.settingKey === 'user.profile') {
            var diffText = settingChange.diffs.map(function (d) {
                return settingFieldLabel(d.field) + ': ' + d.before + ' → ' + d.after;
            }).join('; ');
            return head ? (head + ': ' + diffText) : diffText;
        }
        var first = settingChange.diffs[0];
        var changeText = first.before + ' → ' + first.after;
        return head ? (head + ': ' + changeText) : changeText;
    }

    var DEFAULT_CONFLICT_LOCATIONS: Partial<Record<string, string>> = {
        privacy_mode_blocks_vision: 'privacy',
        custom_prompt_conflicts_with_preset: 'character_editor',
        voice_incompatible_or_starting: 'api_settings'
    };
    var MISSING_LOCATION_SENTINEL = '__NEKO_MISSING_LOCATION__';

    function settingConflictText(warning: SettingConflictWarning) {
        var locId = warning.uiLocationId || DEFAULT_CONFLICT_LOCATIONS[warning.code] || '';
        var location = locId ? tr('agent.ask.settings.uiLocations.' + locId, locId) : '';
        if (location) {
            return tr('agent.ask.settings.conflicts.' + warning.code, warning.message || warning.code, { location: location });
        }
        var rendered = tr(
            'agent.ask.settings.conflicts.' + warning.code,
            warning.message || warning.code,
            { location: MISSING_LOCATION_SENTINEL }
        );
        if (rendered.indexOf(MISSING_LOCATION_SENTINEL) !== -1) {
            return warning.message || warning.code;
        }
        return rendered;
    }

    function settingChangeOf(asked: AgentQuestion, detail: NonNullable<AgentQuestion['detail']>): SettingChangeView | null {
        var raw = detail && detail.setting_change && typeof detail.setting_change === 'object' && !Array.isArray(detail.setting_change)
            ? detail.setting_change
            : null;
        if (!raw && asked && asked.domain === 'self_settings') {
            var merged = Object.assign({}, detail || {}, asked);
            var hasMeta = Boolean(
                text(merged.setting_key)
                || text(merged.warning)
                || text(merged.risk)
                || text(merged.action_kind)
                || merged.restarts_session === true
                || merged.clears_recent_history === true
                || Array.isArray(merged.diffs)
                || Array.isArray(merged.diff_items)
                || Array.isArray(merged.conflict_warnings)
            );
            if (hasMeta) raw = merged;
        }
        if (!raw) return null;
        var category = text(asked && asked.category);
        var risk = text(raw.risk) || (category === 'self_persona' ? 'persona' : 'medium');
        var isPersona = risk === 'persona' || category === 'self_persona';
        var conflictWarnings = (Array.isArray(raw.conflict_warnings) ? raw.conflict_warnings : [])
            .map(function (item) {
                if (typeof item === 'string') {
                    var codeOnly = text(item);
                    return codeOnly ? { code: codeOnly, uiLocationId: '', message: '' } : null;
                }
                if (!item || typeof item !== 'object') return null;
                var code = text(item.code);
                if (!code) return null;
                return {
                    code: code,
                    uiLocationId: text(item.ui_location_id),
                    message: text(item.message)
                };
            })
            .filter(item => item !== null);
        var directWarning = text(raw.warning);
        if (directWarning && !conflictWarnings.some(function (item) { return item.message === directWarning; })) {
            conflictWarnings.push({ code: 'warning', uiLocationId: '', message: directWarning });
        }
        var gender = text(raw.target_gender);
        var rawDiffs = Array.isArray(raw.diffs) ? raw.diffs : (Array.isArray(raw.diff_items) ? raw.diff_items : []);
        var diffs = rawDiffs
            .map(function (item) {
                if (!item || typeof item !== 'object') return null;
                var field = text(item.field) || text(item.label) || text(item.key);
                if (!field) return null;
                var beforeVal = 'before' in item ? item.before : ('old' in item ? item.old : item.old_value);
                var afterVal = 'after' in item ? item.after : ('new' in item ? item.new : item.new_value);
                var beforeInherited = item.before_inherited === true;
                return {
                    field: field,
                    before: formatSettingValue(beforeVal, { inherited: beforeInherited, field: field, gender: gender }),
                    after: formatSettingValue(afterVal, { field: field, gender: gender })
                };
            })
            .filter(item => item !== null);
        var hasLongDiff = diffs.some(function (item) {
            return item.before.length > SETTING_DIFF_LONG_CHARS
                || item.after.length > SETTING_DIFF_LONG_CHARS
                || item.before.indexOf('\n') !== -1
                || item.after.indexOf('\n') !== -1;
        });
        return {
            settingKey: text(raw.setting_key),
            risk: risk,
            isPersona: isPersona,
            via: text(raw.via) || text(raw.action_kind),
            targetName: text(raw.target_name),
            restartsSession: raw.restarts_session === true,
            clearsRecentHistory: raw.clears_recent_history === true,
            conflictWarnings: conflictWarnings,
            diffs: diffs,
            hasLongDiff: hasLongDiff
        };
    }

    var PERMISSION_WORDING_PATTERN = /^[a-z0-9_]+$/;
    var ROLE_PRESET_PATTERN = /^[a-z_]+$/;
    var MISSING_PERMISSION_WORDING_SENTINEL = '__NEKO_MISSING_PERMISSION_WORDING__';
    var DEFAULT_PERMISSION_CUT_MARK = ' …[middle left out, not shown in full]… ';

    function collapseInlineWs(value: unknown) {
        if (value === null || value === undefined) return '';
        return String(value).trim().replace(/\s+/g, ' ');
    }

    function toI18nParams(raw?: TranslationParams) {
        if (!raw || typeof raw !== 'object' || Array.isArray(raw)) return undefined;
        var keys = Object.keys(raw);
        if (!keys.length) return undefined;
        var out: Record<string, string> = {};
        keys.forEach(function (k) {
            out[k] = raw[k] == null ? '' : String(raw[k]);
        });
        return out;
    }

    function permissionPiece(raw: string | undefined, cut: boolean | undefined, parts: string[] | undefined, cutMark: string) {
        if (cut === true && Array.isArray(parts) && parts.length === 2) {
            return String(parts[0] == null ? '' : parts[0]) + cutMark + String(parts[1] == null ? '' : parts[1]);
        }
        return typeof raw === 'string' ? raw : '';
    }

    function renderPermissionTemplate(key: string, fallback: string, params: Record<string, string>) {
        var keys = Object.keys(params || {});
        var joinedValues = keys.map(function (k) { return String(params[k]); }).join('\n');
        var nonce = '__NEKO_PERM_TOK_';
        while (joinedValues.indexOf(nonce) !== -1 || String(fallback || '').indexOf(nonce) !== -1) {
            nonce += '_';
        }
        var tokenByKey: Record<string, string> = {};
        var valueByToken: Record<string, string> = {};
        keys.forEach(function (name) {
            var token = nonce + name + '__';
            tokenByKey[name] = token;
            valueByToken[token] = String(params[name]);
        });
        var templateWithTokens = tr(key, fallback, tokenByKey);
        if (templateWithTokens === fallback) return fallback;
        var escapedNonce = nonce.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
        return templateWithTokens.replace(new RegExp(escapedNonce + '[a-zA-Z0-9_]+__', 'g'), function (tok) {
            return Object.prototype.hasOwnProperty.call(valueByToken, tok) ? valueByToken[tok] : tok;
        });
    }

    function localizedPermissionLine(asked: AgentQuestion) {
        var wording = text(asked && asked.wording);
        if (!wording || !PERMISSION_WORDING_PATTERN.test(wording)) return '';
        var detail = asked.detail && typeof asked.detail === 'object' ? asked.detail : {};
        var cutMark = tr('agent.ask.permissions.cutMark', DEFAULT_PERMISSION_CUT_MARK);
        var shownDetail = permissionPiece(asked.subject, asked.subject_cut, asked.subject_parts, cutMark);
        var preset = text(detail.preset);
        var role = preset
            ? (ROLE_PRESET_PATTERN.test(preset) ? tr('agent.taskHud.roles.' + preset, preset) : preset)
            : '';
        var params = {
            used: detail.used == null ? '' : String(detail.used),
            more: detail.more == null ? '' : String(detail.more),
            count: detail.count == null ? '' : String(detail.count),
            by: collapseInlineWs(detail.by),
            member: collapseInlineWs(detail.member),
            into: collapseInlineWs(detail.into),
            role: role,
            detail: shownDetail
        };
        var rendered = renderPermissionTemplate(
            'agent.ask.permissions.wordings.' + wording,
            MISSING_PERMISSION_WORDING_SENTINEL,
            params
        ).trim();
        if (!rendered || rendered === MISSING_PERMISSION_WORDING_SENTINEL) return '';
        var hasContentTo = typeof asked.content_to === 'string' && asked.content_to.trim().length > 0;
        if (!hasContentTo) return rendered;
        var shownContentTo = permissionPiece(asked.content_to, asked.content_to_cut, asked.content_to_parts, cutMark);
        var contentLine = renderPermissionTemplate(
            'agent.ask.permissions.wordings.managed_delivery_content',
            'deliver content to the model {{detail}}',
            { detail: shownContentTo }
        ).trim();
        return contentLine ? (rendered + ' · ' + contentLine) : rendered;
    }

    /** The questions of an `ask_user_question` call, each named by where it stands among them. */
    function questionsOf(question: AgentQuestion) {
        var list = Array.isArray(question?.questions) ? question.questions : [];
        var made: AskQuestion[] = [];
        list.forEach(function (item, index) {
            if (!item || typeof item !== 'object') return;
            var options = (Array.isArray(item.options) ? item.options : []).map(function (option) {
                if (option && typeof option === 'object') {
                    var value = text(option.value);
                    var rawLabel = text(option.label);
                    var labelKey = text(option.label_key);
                    var label = labelKey ? tr(labelKey, rawLabel || value) : rawLabel;
                    var rawDesc = text(option.description);
                    var descriptionKey = text(option.description_key);
                    var description = descriptionKey ? tr(descriptionKey, rawDesc) : rawDesc;
                    var role = text(option.role);
                    var built: AskOption = { label: label, description: description, role: role };
                    if (value) built.value = value;
                    if (labelKey) built.labelKey = labelKey;
                    if (descriptionKey) built.descriptionKey = descriptionKey;
                    return built;
                }
                return { label: text(String(option == null ? '' : option)), description: '', role: '' };
            }).filter(function (option) { return Boolean(option.label || option.value); });
            var rawHeader = text(item.header);
            var headerKey = text(item.header_key);
            var header = headerKey ? tr(headerKey, rawHeader) : rawHeader;
            var rawQuestion = text(item.question);
            var questionKey = text(item.question_key);
            var questionParams = toI18nParams(item.question_params);
            var questionText = questionKey ? tr(questionKey, rawQuestion, questionParams) : rawQuestion;
            var entry: AskQuestion = {
                id: String(index),
                header: header,
                text: questionText,
                options: options,
                multi: item.multi_select === true
            };
            if (headerKey) entry.headerKey = headerKey;
            if (questionKey) entry.questionKey = questionKey;
            if (questionParams) entry.questionParams = questionParams;
            made.push(entry);
        });
        return made;
    }

    /**
     * What a request for approval asks to allow, in one line: localized from structured
     * `wording` / `subject` / `detail` via the active frontend locale pack, falling back
     * to the backend single-language English `line`. With whether that line leaves part
     * of the command or path out (`line_cut`).
     * The same as `saidHere` in frontend/react-neko-chat/src/messages/blocks/NekoPowerAskBlock.tsx: what is
     * changed in one is changed in the other.
     */
    function saidHere(asked: AgentQuestion) {
        var localized = localizedPermissionLine(asked);
        return { line: localized || text(asked.line), cut: asked.line_cut === true };
    }

    /** What a question is shown and answered by. */
    function view(question?: AgentQuestion | null): AskView {
        var asked = question && typeof question === 'object' ? question : {};
        var detail = asked.detail && typeof asked.detail === 'object' ? asked.detail : {};
        var settingChange = settingChangeOf(asked, detail);
        var isSelfSetting = Boolean(settingChange)
            || asked.domain === 'self_settings'
            || asked.category === 'self_setting'
            || asked.category === 'self_persona';
        var isSelfPersona = Boolean(settingChange && settingChange.isPersona) || asked.category === 'self_persona';
        var isGovernanceApproval = asked.domain === 'messenger_governance' || Boolean(text(detail.approval_id));
        var governanceApproval = isGovernanceApproval ? {
            approvalId: text(detail.approval_id) || text(asked.id),
            approvalKind: text(detail.approval_kind),
            actionKind: text(detail.action_kind),
            targetScope: text(detail.target_scope),
            ultraHighRiskCategory: text(detail.ultra_high_risk_category),
            desktopOnly: detail.desktop_only === true,
            limitKey: text(detail.limit_key),
            delta: typeof detail.delta === 'number' ? detail.delta : null,
            proposedEffective: typeof detail.proposed_effective === 'number' ? detail.proposed_effective : null,
            durationHours: (typeof detail.duration_hours === 'number' && isFinite(detail.duration_hours) && detail.duration_hours > 0)
                ? detail.duration_hours
                : null,
            unit: text(detail.unit),
            reason: text(detail.reason) || text(asked.line),
            evidenceExcerpt: text(detail.evidence_excerpt)
        } : null;
        var rawOptions = Array.isArray(asked.options) && asked.options.length > 0
            ? asked.options
            : (Array.isArray(asked.choices) ? asked.choices : []);
        var options = rawOptions.filter(function (option) {
            if (!WORDS[option]) return false;
            if ((isSelfSetting || isGovernanceApproval) && SETTING_CHOICES.indexOf(option) === -1) return false;
            return true;
        });
        var questions = questionsOf(asked);
        var shape: AskView['shape'] = options.length ? 'permission'
            : asked.kind === 'confirmation' ? 'confirmation'
                : questions.some(function (item) { return item.options.length; }) ? 'questions' : 'words';
        var requireWholeBeforeApprove = shape === 'permission' && asked.category === 'cron_schedule';
        var whole = requireWholeBeforeApprove ? text(detail.command) : (text(detail.command) || text(detail.path));
        var said = saidHere(asked);
        // The line that says it left part of something out: of the command or path, or (where it
        // names neither) of whatever else it is said by, and of whom something is delivered to.
        // For cron_schedule, require the actual bound command payload (never fall back to a short title/tool name).
        var cut = said.cut;
        if (cut && !requireWholeBeforeApprove) {
            whole = [whole || text(asked.key) || text(detail.title) || text(detail.tool), text(detail.content_to)]
                .filter(Boolean).join('\n');
        }
        var headerKey = text(asked.header_key);
        var header = headerKey ? tr(headerKey, text(asked.header)) : text(asked.header);
        var questionKey = text(asked.question_key);
        var questionParams = toI18nParams(asked.question_params);
        var questionText = questionKey
            ? tr(questionKey, text(asked.question), questionParams)
            : text(asked.question);
        var settingSummary = settingChange ? settingSummaryLine(settingChange) : '';
        var line = shape === 'permission'
            ? (isSelfSetting
                ? (settingSummary || said.line || questionText || whole || text(detail.title) || text(detail.tool) || text(asked.category))
                : (said.line || whole || text(detail.title) || text(detail.tool) || text(asked.category) || questionText))
            : [questionText, text(asked.details)].filter(Boolean).join(' ');
        if (!line && questions.length) line = questions.map(function (item) { return item.text; }).filter(Boolean).join(' ');
        return {
            id: text(asked.id),
            shape: shape,
            header: header,
            line: line,
            whole: whole,
            // The folder a command is to be run in, where it names one: the same command does
            // something else in another project, so it is said beside what is approved.
            cwd: shape === 'permission' ? text(detail.cwd) : '',
            // Whether all of what it would do has to be opened before a wider approval (or any approval for cron_schedule) is offered.
            needsWhole: shape === 'permission'
                && (requireWholeBeforeApprove || cut || (Boolean(whole) && (whole.length > GLANCE_CHARS || whole.indexOf('\n') !== -1))),
            requireWholeBeforeApprove: requireWholeBeforeApprove,
            category: text(asked.category),
            lineCut: cut,
            wholeBlocked: shape === 'permission' && (Boolean(requireWholeBeforeApprove && !whole) || Boolean(cut && !whole)),
            planApproval: asked.plan_approval === true,
            planText: text(asked.plan_text),
            planPath: text(asked.plan_path),
            planSummary: text(asked.plan_summary),
            settingChange: settingChange,
            isSelfSetting: isSelfSetting,
            isSelfPersona: isSelfPersona,
            governanceApproval: governanceApproval,
            isGovernanceApproval: isGovernanceApproval,
            options: options,
            questions: questions,
            quick: questions.length === 1 && !questions[0].multi
        };
    }

    /**
     * Classify how a question should render inside the narrow HUD (decision 4C + 3B):
     *   - 'light': quick one-click approval (simple permission, confirmation, single-select single question, non-plan) — zero input box;
     *   - 'words': free-text-only ask (report(waiting) / optionless question) — 1-line input + Send + Detail, no Deny button;
     *   - 'heavy': plan approval, permission requiring full inspection or plugin_dependencies, multi-question or multi-select — 2-line summary + Focus Chat + Detail + optional Deny.
     */
    function classifyHudTier(question: AgentQuestion, shown?: AskView): 'light' | 'words' | 'heavy' {
        var asked = question && typeof question === 'object' ? question : {};
        var s = shown || view(asked);
        if (s.planApproval || Boolean(s.planText)) return 'heavy';
        if (s.isGovernanceApproval && s.shape === 'permission') {
            if (s.governanceApproval && s.governanceApproval.ultraHighRiskCategory) return 'heavy';
            return 'light';
        }
        if (s.isSelfSetting && s.shape === 'permission') {
            if (
                s.isSelfPersona
                || !s.settingChange
                || s.settingChange.conflictWarnings.length > 0
                || s.settingChange.restartsSession
                || s.settingChange.clearsRecentHistory
            ) {
                return 'heavy';
            }
            return 'light';
        }
        if (s.shape === 'words') return 'words';
        if (s.shape === 'permission') {
            var wholeBlocked = Boolean(s.wholeBlocked) || Boolean(s.requireWholeBeforeApprove && !s.whole) || Boolean(s.lineCut && !s.whole);
            if (s.needsWhole || s.requireWholeBeforeApprove || wholeBlocked || asked.category === 'plugin_dependencies') {
                return 'heavy';
            }
            return 'light';
        }
        if (s.shape === 'confirmation') return 'light';
        if (s.shape === 'questions') {
            if (s.quick && !s.planApproval && !s.planText) return 'light';
            return 'heavy';
        }
        return 'words';
    }

    /** What an answer reads as once it is given: the button that was pressed, the words. */
    function shownAnswer(given: Answer, shown?: AskView) {
        var parts: string[] = [];
        if (given.choice && WORDS[given.choice]) parts.push(word(given.choice));
        var questions = shown && Array.isArray(shown.questions) ? shown.questions : null;
        var selections = given.selected || {};
        Object.keys(selections).forEach(function (key) {
            var q = questions ? questions.find(function (item) { return item && item.id === key; }) : null;
            var pickedValues = selections[key] || [];
            pickedValues.forEach(function (val) {
                var matched = q && Array.isArray(q.options)
                    ? q.options.find(function (opt) { return opt && ((opt.value || opt.label) === val); })
                    : null;
                parts.push(matched && matched.label ? matched.label : val);
            });
        });
        if (text(given.text)) parts.push(text(given.text));
        if (text(given.note)) parts.push(text(given.note));
        return parts.join(' · ');
    }

    // Only desktop followers borrow a socket. A newly opened chat may have
    // missed the live frame. Ask the matching pet for its action scope over desktop
    // IPC, never for card contents. /questions remains the source of truth.
    const TERMINAL_TOPIC = 'role-action-terminal';
    const SCOPE_HEADER = 'X-Neko-Action-Scope';
    const LOOKUP_RETRY_MS = 10000;
    // The last confirmed connection and the live lookup are independent.
    // A new check supersedes only the lookup, never the displayed question.
    type PetPage = { name: string; socket?: WebSocket | null; scope?: string } & (
        | { state: 'restore' }
        | { state: 'bound'; scope: string }
        | { state: 'await-ready' }
        | { state: 'pending' | 'late' | 'retry'; request: string; recoverChat: boolean;
            ready: Promise<void>; dispose(): void }
    );
    let petPage: PetPage | null = null;
    let waitingForScope = false;
    let requestSeq = 0;

    // One owner for both deadlines and all lookup waiters. The bus listener
    // belongs to this chat view and outlives any one request.
    // Replacing it also releases a sync that is still waiting on the old pet.
    function replacePetPage(next: PetPage | null = null) {
        const old = petPage;
        petPage = next;
        if (old && 'dispose' in old) old.dispose();
    }

    function currentPetPage() {
        if (petPage && (petPage.name !== character() || petPage.socket !== window.appState?.socket)) {
            replacePetPage();
        }
        return petPage;
    }

    // The server marks the page when it grants action scopes. Without them no
    // pet can answer, so a lookup would only hold up every restored question.
    function grantsActionScopes() {
        return document.documentElement?.getAttribute?.('data-neko-role-runtime') === '1';
    }

    function refreshPetPage() {
        if (!grantsActionScopes() || !desktopFollower() || !desktopBus()) return;
        const page = currentPetPage();
        // Reserve the next lookup for this restore before HTTP reads coalesce.
        // It can start now, after another read, or at the backoff deadline.
        if (!page?.scope && (page?.state === 'late' || page?.state === 'retry')) page.state = 'retry';
        else replacePetPage({ name: character(), socket: window.appState?.socket, state: 'restore' });
    }

    function desktopFollower() {
        return window.__NEKO_MULTI_WINDOW__ === true && !isElectronPetMultiWindowHost();
    }

    function localScope() {
        return text(window.nekoTerminalControl?.actionScope?.());
    }

    function desktopBus() {
        const bus = window.nekoCrossWindowBus;
        return window.__NEKO_MULTI_WINDOW__ === true && bus?.getTransportMode?.() === 'electron-ipc' ? bus : null;
    }

    // Compare IPC deliveries within a sender. Remember only the active pet
    // and its predecessor. An unnumbered notice can still prompt a scope check.
    const petMessages = new Map<string, number>();

    function notePetMessage(senderId?: string, msgId?: number) {
        if (senderId == null || msgId === undefined || !Number.isSafeInteger(msgId)) return true;
        const sender = String(senderId);
        if (msgId <= (petMessages.get(sender) ?? -1)) return false;
        petMessages.delete(sender);
        petMessages.set(sender, msgId);
        if (petMessages.size > 2) petMessages.delete(Array.from(petMessages.keys())[0]);
        return true;
    }

    function receivePetMessage({ senderRole, senderId, msgId, targetScope, payload }: BusEnvelope) {
        if (senderRole !== 'pet' || targetScope !== 'chat') return;
        const page = currentPetPage();
        const reply = payload as { request?: string; lanlan_name?: string; action_scope?: string; ready?: boolean } | null;
        if (!page || reply?.lanlan_name !== page.name || window.nekoTerminalControl?.isReadonly?.()) return;
        if (reply.ready === true) {
            if (!notePetMessage(senderId, msgId)) return;
            if (page.scope) {
                // Every newer notice owns a fresh request id. Only its reply
                // can change the binding, even if an earlier check is pending.
                void findPetPage(true);
            } else if (page.state === 'await-ready'
                    || ((page.state === 'pending' || page.state === 'late') && page.recoverChat)) {
                replacePetPage();
                void sync(false); // One recovery, without arming another wait.
            }
            return;
        }

        if ((page.state !== 'pending' && page.state !== 'late') || reply.request !== page.request) return;
        const scope = text(reply.action_scope);
        if (!scope) return;
        notePetMessage(senderId, msgId);
        bindPetPage(page, scope);
    }

    function bindPetPage(page: PetPage & { recoverChat: boolean }, scope: string) {
        replacePetPage({ name: page.name, socket: page.socket, state: 'bound', scope });
        if (page.scope ? scope !== page.scope || page.recoverChat : page.state === 'late') void sync(false);
    }

    // Only the chat restore owns a missed read. A HUD poll or an answer check
    // must never start a chat sync. Superseding notices inherit this one bit.
    function deferChatRead(scope?: string) {
        const page = currentPetPage();
        if (page?.scope && 'recoverChat' in page && (!scope || page.scope === scope)) page.recoverChat = true;
    }

    function listenForDesktopTerminal() {
        const bus = desktopBus();
        if (!bus) return;
        if (bus.getRole() !== 'pet') {
            bus.subscribe(TERMINAL_TOPIC, receivePetMessage);
            return;
        }
        // A follower can ask before our socket has received its first scope.
        // Keep at most one request per desktop view, never a question or scope.
        const pending = new Map<string, { name: string; request: string; until: number }>();
        function replyWhenReady() {
            const scope = localScope();
            if (!scope) return;
            pending.forEach(({ name, request, until }) => {
                if (name !== character() || Date.now() >= until) return;
                bus?.publish(TERMINAL_TOPIC, {
                    request, lanlan_name: name, action_scope: scope,
                }, { targetScope: 'chat' });
            });
            pending.clear();
        }
        function announceReady() {
            const name = character();
            if (!name || !localScope()) return;
            replyWhenReady();
            // A chat may have asked before this pet existed. Signal readiness
            // only. A matching follower still has to request the current scope.
            bus?.publish(TERMINAL_TOPIC, { ready: true, lanlan_name: name }, { targetScope: 'chat' });
        }
        window.addEventListener('neko:action-scope-changed', announceReady);
        bus.subscribe(TERMINAL_TOPIC, ({ senderRole, targetScope, payload }) => {
            if (targetScope !== 'pet' || (senderRole !== 'compact-chat' && senderRole !== 'full-chat')) return;
            const request = payload as { request?: string; lanlan_name?: string } | null;
            const name = character();
            if (!name || request?.lanlan_name !== name || !text(request.request)) return;
            pending.set(senderRole, { name, request: text(request.request), until: Date.now() + LOOKUP_RETRY_MS });
            replyWhenReady();
        });
        announceReady();
    }

    // The pet initializes asks before the bus, the chat in the reverse order.
    if (window.nekoCrossWindowBus) listenForDesktopTerminal();
    else if (window.__NEKO_MULTI_WINDOW__ === true) window.addEventListener('DOMContentLoaded', listenForDesktopTerminal);

    function findPetPage(recheck = false) {
        if (!grantsActionScopes() || !desktopFollower() || window.nekoTerminalControl?.isReadonly?.()) return;
        const current = currentPetPage();
        if (current && current.state !== 'restore' && !recheck) {
            return current.state === 'pending' && !current.scope ? current.ready : undefined;
        }
        const recoverChat = current?.state === 'restore'
            || Boolean(current?.scope && 'recoverChat' in current && current.recoverChat);
        const name = character();
        const bus = desktopBus();
        if (!name || !bus || bus.getRole() === 'pet') return;

        const request = bus.getSenderId() + ':' + (++requestSeq);
        const socket = window.appState?.socket;
        let release!: () => void;
        const ready = new Promise<void>(resolve => { release = resolve; });
        const page: PetPage = {
            name, socket, state: 'pending', ready, request, recoverChat, scope: current?.scope,
            dispose() {
                clearTimeout(timer);
                clearTimeout(expiry);
                release();
            },
        };
        replacePetPage(page);

        function backoff() {
            if (page.state !== 'pending') return;
            page.state = 'late';
            release(); // Let unrelated questions proceed. A valid late reply repairs one snapshot.
        }
        const timer = setTimeout(backoff, 500);
        const expiry = setTimeout(() => {
            if (currentPetPage() !== page) return;
            if (page.state === 'retry') {
                replacePetPage({ name, socket, state: 'restore' });
                void sync(false);
            } else if (page.scope) {
                bindPetPage(page, page.scope);
            } else {
                replacePetPage(recoverChat ? { name, socket, state: 'await-ready' } : null);
            }
        }, LOOKUP_RETRY_MS);
        const sent = bus.publish(TERMINAL_TOPIC, { request, lanlan_name: name }, { targetScope: 'pet' });
        if (!sent.ok) backoff();
        else if (sent.transport === 'electron-ipc') void sent.ack.then(ack => { if (!ack?.ok) backoff(); });
        return ready;
    }

    function rolePageHeaders(forAnswer = false): Record<string, string> | null {
        if (window.nekoTerminalControl?.isReadonly?.()) return null;
        const owner = currentPetPage();
        // During a check the shown card keeps its exact click route, but an
        // empty list from the previous connection cannot withdraw the card.
        if (desktopFollower() && !forAnswer && owner?.state !== 'bound') return null;
        const scope = desktopFollower() ? owner?.scope : localScope();
        return scope ? { [SCOPE_HEADER]: scope } : null;
    }

    async function mutationHeaders(anew: boolean) {
        var headers: Record<string, string> = { 'Content-Type': 'application/json' };
        var security = window.nekoLocalMutationSecurity;
        // The page reads its token once and keeps it: asked for anew where the server turned
        // that one down (the read failed, or it is of an earlier launch).
        if (anew && security && typeof security.refreshToken === 'function') {
            try { await security.refreshToken(); } catch (_) { /* Sent with what there is. */ }
        }
        try {
            if (security && typeof security.getMutationHeaders === 'function') {
                Object.assign(headers, await security.getMutationHeaders());
            }
        } catch (_) { /* Sent without it: the server says so. */ }
        return headers;
    }

    /**
     * Send an answer. Resolves to `{ok, stale, noteLost}`: `stale` when the question was
     * answered, taken back or replaced meanwhile; `noteLost` when the answer is in and the
     * sentence added to it was not taken.
     */
    async function answer(taskId: string, questionId: string, given: Answer,
        target?: { windowId: string; scope: string }): Promise<AnswerResult> {
        var body: Answer & { question_id?: string; window_id?: string } = { question_id: questionId || undefined };
        if (target) body.window_id = target.windowId;
        if (given.choice) body.choice = given.choice;
        if (text(given.text)) body.text = text(given.text);
        if (text(given.note)) body.note = text(given.note);
        var selected: Record<string, string[]> = {};
        var selections = given.selected || {};
        Object.keys(selections).forEach(function (key) {
            if (selections[key] && selections[key].length) selected[key] = selections[key];
        });
        if (Object.keys(selected).length) body.selected = selected;
        // At most ANSWER_MS in all, the token (asked for anew, maybe) included: one that never
        // comes does not keep the answer waiting either. Given up, the request is cut off, and
        // one not sent yet is not sent later.
        var send = async function (anew: boolean) {
            var gate = typeof AbortController === 'function' ? new AbortController() : null;
            var timer: ReturnType<typeof setTimeout> | undefined;
            var late = new Promise<never>(function (_, fail) {
                timer = setTimeout(function () {
                    if (gate) gate.abort();
                    fail(new Error('no reply to the answer in time'));
                }, ANSWER_MS);
            });
            var work = (async function () {
                var headers = await mutationHeaders(anew);
                if (target) {
                    // Only the controller that displayed the local window can answer.
                    if (!target.scope || target.scope !== localScope() || window.nekoTerminalControl?.isReadonly?.()) return null;
                    headers[SCOPE_HEADER] = target.scope;
                } else if (taskId.startsWith('role-action:')) {
                    await findPetPage();
                    const page = rolePageHeaders(true);
                    if (!page) return null;
                    Object.assign(headers, page);
                }
                var init: RequestInit = { method: 'POST', headers, body: JSON.stringify(body) };
                if (gate) init.signal = gate.signal;
                var sent = await fetch('/api/agent/commissions/' + encodeURIComponent(taskId) + '/answer', init);
                var said: AnswerResponse | null = null;
                try { said = await sent.json(); } catch (_) { said = null; }
                return { response: sent, result: said };
            })();
            try {
                return await Promise.race([work, late]);
            } finally {
                clearTimeout(timer);
            }
        };
        try {
            var got = await send(false);
            // Turned away for the page's token alone: nothing was passed on, so it is sent once
            // more, with a token asked for anew. Any other refusal is what it is.
            if (got?.response.status === 403 && got.result && got.result.error_code === 'csrf_validation_failed') got = await send(true);
            if (!got) return { ok: false, stale: false, noteLost: false };
            var response = got.response;
            var result = got.result;
            if (response.ok) return { ok: true, stale: false, noteLost: Boolean(result && result.note_taken === false) };
            var errCode = result && (result.code || (result.detail && result.detail.code));
            if (response.status !== 504) {
                return {
                    ok: false,
                    stale: response.status === 409 && errCode !== 'approval_conflict',
                    noteLost: false
                };
            }
        } catch (_) {
            // The connection broke after the answer was sent: it may have been taken all the same.
            // Looked into as below, and not said to have failed.
        }
        // The server gave up waiting after it had passed the answer on: it may be in. Where the
        // same question still waits it was not, and can be sent again. Where it waits no more it is
        // over, by this answer or by something else (answered elsewhere first, stopped): which is
        // not known, and it is not said to be answered. Nor where what waits cannot be read.
        var waits = await whetherWaits(taskId, questionId);
        if (waits === null) return { ok: false, stale: false, noteLost: false, unsure: true };
        return waits ? { ok: false, stale: false, noteLost: false } : { ok: false, stale: false, noteLost: false, gone: true };
    }

    function isLocalTaskId(taskId: string) {
        var id = String(taskId || '');
        return id.indexOf('self-settings:') === 0 || id.indexOf('nekopower-enable:') === 0 || id.indexOf('role-action:') === 0;
    }

    function isSelfSettingsAsk(options: AskTarget, shown?: AskView) {
        var taskId = text(options && options.taskId != null ? String(options.taskId) : '');
        var questionId = text(shown && shown.id);
        return taskId.indexOf('self-settings:') === 0
            || questionId.indexOf('self-settings:') === 0
            || Boolean(shown && shown.isSelfSetting);
    }

    function isGovernanceApprovalAsk(options: AskTarget, shown?: AskView) {
        var taskId = text(options && options.taskId != null ? String(options.taskId) : '');
        return taskId.indexOf('approval:') === 0 || Boolean(shown && shown.isGovernanceApproval);
    }

    function isGovernanceTaskId(taskId: string) {
        return typeof taskId === 'string' && taskId.indexOf('approval:') === 0;
    }

    /** Whether a task still waits with this very question: true, false, or null where that cannot be read. */
    async function whetherWaits(taskId: string, questionId: string): Promise<boolean | null> {
        var snapshot = await readWaiting();
        if (!snapshot || (snapshot.roleUnreadable && taskId.startsWith('role-action:'))) return null;
        var found = snapshot.rows.some(function (row) {
            return row && String(row.task_id) === String(taskId) && view(row.question).id === (questionId || '');
        });
        if (!found && snapshot.agentUnreadable && !isLocalTaskId(taskId)) return null;
        if (!found && snapshot.governanceUnavailable && isGovernanceTaskId(String(taskId))) return null;
        return found;
    }

    /**
     * Look into an answer whose fate is not known until it is: `settled(true)` once the same
     * question is seen to wait still (the answer was not taken, and can be given again),
     * `settled(false)` once it waits no more. Not given up while `wanted` says somebody still
     * wants to know (the card is there), only looked into less often after a while.
     */
    function lookInto(taskId: string, questionId: string, wanted: () => boolean, settled: (waiting: boolean) => void, tried?: number) {
        var looks = tried || 0;
        setTimeout(function () {
            if (!wanted()) return;
            whetherWaits(taskId, questionId).then(function (waits) {
                if (!wanted()) return;
                if (waits === null) lookInto(taskId, questionId, wanted, settled, looks + 1);
                else settled(waits);
            });
        }, looks < RECHECKS ? RECHECK_MS : RECHECK_SLOW_MS);
    }

    /** Read waiting questions along with whether agent_server was unreadable (partial local-only response). */
    async function readWaiting(restoreChat = false): Promise<(WaitingSnapshot & { roleUnreadable: boolean }) | null> {
        var gate = typeof AbortController === 'function' ? new AbortController() : null;
        var timer: ReturnType<typeof setTimeout> | undefined;
        // Given up on after a while: not read, which is not the same as nothing waiting.
        var deadline = new Promise<null>(function (resolve) {
            timer = setTimeout(function () {
                if (gate) gate.abort();
                resolve(null);
            }, READ_MS);
        });
        const pageReady = findPetPage();
        if (pageReady) await pageReady;
        const page = rolePageHeaders();
        // The pet can publish ready immediately after its first scope reply,
        // before this read even gets to send that scope.
        if (restoreChat && !page) deferChatRead();
        var fetchOpts: RequestInit = { cache: 'no-store', headers: page ?? {}, signal: gate?.signal };
        var read = (async function () {
            try {
                var response = await fetch('/api/agent/questions', fetchOpts);
                if (response.ok) {
                    var result: QuestionsResponse = await response.json();
                    return {
                        rows: Array.isArray(result?.questions) ? result.questions : [],
                        agentUnreadable: Boolean(result && result.agent_unreadable),
                        governanceUnavailable: Boolean(result && result.governance_unavailable)
                    };
                }
                // Main endpoint preserves non-2xx (e.g. 502) when NekoPower is ON and agent_server
                // is down; fall back to local_only=1 so main_server self-settings cards still render
                // while agentUnreadable prevents wiping existing task cards.
                var localResponse = await fetch('/api/agent/questions?local_only=1', fetchOpts);
                if (!localResponse.ok) return null;
                var localResult: QuestionsResponse = await localResponse.json();
                return {
                    rows: Array.isArray(localResult?.questions) ? localResult.questions : [],
                    agentUnreadable: true,
                    governanceUnavailable: true
                };
            } catch (_) {
                return null;
            }
        })();
        var snapshot = await Promise.race([read, deadline]);
        clearTimeout(timer);
        if (!snapshot) return null;
        const roleUnreadable = !page || page[SCOPE_HEADER] !== rolePageHeaders()?.[SCOPE_HEADER];
        if (roleUnreadable) {
            const rows = snapshot.rows.filter(row => !String(row?.task_id).startsWith('role-action:'));
            if (restoreChat && page && rows.length !== snapshot.rows.length) deferChatRead(page[SCOPE_HEADER]);
            snapshot.rows = rows;
        }
        return { ...snapshot, roleUnreadable };
    }

    /** What commissions ask right now, read from the agent process: `[{task_id, title, question, route}]`. */
    async function waiting() {
        var snapshot = await readWaiting();
        return snapshot ? snapshot.rows : null;
    }

    // ------------------------------------------------------------------------------------
    // The question inside a card of the task HUD: plain DOM, styled as the HUD styles itself.
    // ------------------------------------------------------------------------------------

    function el<K extends keyof HTMLElementTagNameMap>(tag: K, style?: InlineStyle | null, content?: string) {
        var node = document.createElement(tag);
        if (style) Object.assign(node.style, style);
        if (content != null) node.textContent = content;
        return node;
    }

    var BUTTON = {
        font: 'inherit', fontSize: '11px', lineHeight: '1.5', padding: '2px 8px', borderRadius: '6px', cursor: 'pointer',
        border: '1px solid var(--neko-popup-accent, #2a7bc4)', color: 'var(--neko-popup-accent, #2a7bc4)',
        background: 'var(--neko-popup-bg, rgba(255, 255, 255, 0.9))', maxWidth: '100%', overflow: 'hidden',
        textOverflow: 'ellipsis', whiteSpace: 'nowrap'
    };
    var DENY = { borderColor: 'var(--neko-popup-error, #dc2626)', color: 'var(--neko-popup-error, #dc2626)' };
    var PLAIN = { borderColor: 'var(--neko-popup-border-color, rgba(0, 0, 0, 0.18))', color: 'var(--neko-popup-text-sub, #666)' };
    var ROW = { display: 'flex', flexWrap: 'wrap', gap: '4px' };

    function buildDetailRef(options: AskTarget, shown?: AskView): PowerDetailRef | null {
        // Self-settings and messenger governance approval cards are not familiar commissions:
        // never route them to CommissionDetail.vue (which would 404).
        if (isSelfSettingsAsk(options, shown) || isGovernanceApprovalAsk(options, shown)) return null;
        if (options && options.detailRef && typeof options.detailRef === 'object' && options.detailRef.page) {
            return options.detailRef;
        }
        var taskId = text(options && options.taskId != null ? String(options.taskId) : '');
        if (!taskId) return null;
        return {
            page: 'commission',
            commission: taskId,
            tab: (shown && (shown.planApproval || shown.planText)) ? 'plan' : 'overview'
        };
    }

    function openDetailFromAsk(options: AskTarget, shown: AskView) {
        var ref = buildDetailRef(options, shown);
        if (!ref) return false;
        if (window.AgentHUD && typeof window.AgentHUD.openPowerWindow === 'function') {
            window.AgentHUD.openPowerWindow(ref);
            return true;
        }
        return false;
    }

    function isElectronPetMultiWindowHost() {
        var pathname = (window.location && typeof window.location.pathname === 'string') ? window.location.pathname : '';
        if (/^\/chat(?:_full)?(?:\/|$)/.test(pathname)) return false;
        return Boolean(window.nekoPet) || window.__NEKO_MULTI_WINDOW__ === true;
    }

    function canFocusChatForApproval() {
        if (window.nekoPet && typeof window.nekoPet.focusChatWindow === 'function') {
            return true;
        }
        // On legacy Electron Pet multi-window shells without nekoPet.focusChatWindow,
        // the Pet window disables in-page React chat, so a focus-chat button would be a dead click.
        if (isElectronPetMultiWindowHost()) {
            return false;
        }
        return true;
    }

    function focusChatForApproval(options: AskTarget, shown?: AskView) {
        if (window.nekoPet && typeof window.nekoPet.focusChatWindow === 'function') {
            window.nekoPet.focusChatWindow({
                reason: 'heavy_ask',
                taskId: options && options.taskId != null ? String(options.taskId) : '',
                questionId: shown ? shown.id : ''
            });
            return true;
        }
        if (isElectronPetMultiWindowHost()) {
            return false;
        }
        if (window.reactChatWindowHost && typeof window.reactChatWindowHost.openWindow === 'function') {
            // Only invoked by an explicit user click on the approval card's expand-chat
            // button (`focusChatBtn`); pass 'user' so authoritative desktop hosts preserve
            // window focus, active-game suppression override, and priority 6.
            window.reactChatWindowHost.openWindow({ source: 'user' });
            return true;
        }
        return false;
    }

    function extractConciseQuestionText(shown: AskView) {
        if (shown.planApproval || shown.planText) {
            var trimmedPlan = shown.planText ? shown.planText.trim() : '';
            var firstQuestion = shown.questions && shown.questions[0] ? shown.questions[0] : null;
            var candidate = shown.planSummary || '';
            if (!candidate && firstQuestion && firstQuestion.text) {
                var qText = firstQuestion.text;
                if (trimmedPlan && qText.indexOf(trimmedPlan) !== -1) {
                    qText = qText.replace(trimmedPlan, '').trim();
                }
                candidate = qText || firstQuestion.header || '';
            }
            if (!candidate && shown.line) {
                var cleanLine = trimmedPlan ? shown.line.replace(trimmedPlan, '').trim() : shown.line;
                candidate = cleanLine;
            }
            return candidate || shown.header || shown.planPath || word('title');
        }
        if (shown.shape === 'questions') {
            var first = shown.questions[0];
            if (shown.questions.length > 1) {
                var countText = word('heavyQuestionsSummary', { count: shown.questions.length });
                return first && first.text ? (countText + ' · ' + first.text) : countText;
            }
            return (first && first.text) || shown.line || word('title');
        }
        return shown.line || word('title');
    }

    /**
     * Draw a question inside a narrow HUD card using 4C + 3B three-tier static layering:
     *   - 'light': 1-line prompt + 1 row of quick buttons (zero input box);
     *   - 'words': 1-2 line prompt + 1-line input + [Send] + [Details] (no [Deny]);
     *   - 'heavy': 2-line summary + [Open chat to review] + [Details] + optional [Deny] (no 140px pre / no multi-form).
     * `options`: `taskId`, `question`, `noNote`, `settle`, `detailRef`, `onNoteLost`.
     * `look: 'nk'` draws it with the style library's buttons and field (the task HUD since its
     * 2026-12 redesign; static/css/agent-task-hud.css holds the classes), and two more options
     * go with it: `onGive(button, input)` is asked before an answer is sent (false: not sent; the
     * HUD lights the pressed button and holds the rest meanwhile), `onResult(result)` is told
     * what came of it. Without `look` it is drawn as before, with inline styles.
     * The returned node always exposes `box.settle()`.
     */
    function render(options: RenderOptions): AskBox {
        var shown = view(options.question);
        var tier = classifyHudTier(options.question, shown);
        var nk = options.look === 'nk' && typeof window.NekoUI?.createButton === 'function' ? window.NekoUI : null;
        // Inline styles of the old look; the new look styles by class.
        var css = function (style: InlineStyle) { return nk ? null : style; };
        var box = el('div', css({ display: 'flex', flexDirection: 'column', gap: '5px', marginTop: '6px', fontSize: '12px', lineHeight: '1.45' }));
        box.className = nk ? 'task-ask nkh-askbox' : 'task-ask';
        box.dataset.questionId = shown.id;
        box.dataset.shape = shown.shape;
        box.dataset.tier = tier;
        // Pressing in it neither drags the HUD nor does what a press on the card does.
        ['mousedown', 'touchstart', 'pointerdown', 'click'].forEach(function (name) {
            box.addEventListener(name, function (event) { event.stopPropagation(); });
        });

        var busy = false;
        var done = false;
        // Whether an answer was taken is not known yet: nothing more is sent until it is.
        var unknown = false;
        var settling = Boolean(options.settle);
        var settingChange = shown.settingChange;
        var personaDiffMissing = Boolean(shown.isSelfPersona && (!settingChange || settingChange.diffs.length === 0));
        var hasApproveButton = tier === 'light'
            && shown.shape === 'permission'
            && shown.options.some(function (option) { return option !== 'deny'; });
        var settingDiffOpen = Boolean(
            settingChange && (hasApproveButton || settingChange.isPersona || !settingChange.hasLongDiff)
        );
        var buttons: AskButton[] = [];
        var input: HTMLInputElement | null = null;
        // New look: the answer that was taken. Its button stays lit (a disabled primary button is
        // drawn unlit), the others are faded by the HUD while it folds the question away.
        var taken = false;
        var pressed: AskButton | null = null;

        function refresh() {
            buttons.forEach(function (btn) {
                if (btn._navOnly) {
                    btn.disabled = false;
                    if (!nk) {
                        btn.style.opacity = '1';
                        btn.style.cursor = 'pointer';
                    }
                    return;
                }
                if (nk) {
                    // While it is on its way the pressed button stays as it is (lit, busy); the
                    // HUD holds the whole question meanwhile.
                    btn.disabled = !taken && ((done || settling || unknown)
                        || (personaDiffMissing && btn._personaDiffGated === true));
                    if (btn === pressed && busy) btn.setAttribute('aria-busy', 'true');
                    else btn.removeAttribute('aria-busy');
                    return;
                }
                btn.disabled = busy || done || settling || unknown
                    || (personaDiffMissing && btn._personaDiffGated === true);
                btn.style.opacity = btn.disabled ? '0.55' : '1';
                btn.style.cursor = btn.disabled ? 'default' : 'pointer';
            });
            if (input) input.disabled = nk ? (!taken && (done || unknown)) : (busy || done || unknown);
        }
        // kind: the style library's button for the new look (primary / secondary / ghost);
        // style: the inline style of the old look.
        function button(
            label: string, style: InlineStyle | null, press: (node: AskButton) => void,
            navOnly: boolean, kind: ButtonVariant, iconName?: string,
        ) {
            var node: AskButton;
            if (nk) {
                node = nk.createButton({ label: label, variant: kind || 'secondary', size: 'sm', icon: iconName });
            } else {
                node = el('button', Object.assign({}, BUTTON, style || {}), label);
                node.type = 'button';
                // 旧样式里的行尾记号也走图标登记表；登记表没加载时退回字符（目前只有 external 一种）
                if (iconName) {
                    var icons = window.NekoIcons;
                    if (icons && typeof icons.create === 'function') {
                        var mark = icons.create(iconName, { className: 'nk-icon--xs' });
                        mark.style.display = 'block';
                        node.style.display = 'inline-flex';
                        node.style.alignItems = 'center';
                        node.style.gap = '4px';
                        node.appendChild(mark);
                    } else if (iconName === 'external') {
                        node.textContent = (label == null ? '' : label) + ' \u2197';
                    }
                }
            }
            node.title = label;
            node._navOnly = Boolean(navOnly);
            node.addEventListener('click', function () { if (!node.disabled) press(node); });
            buttons.push(node);
            return node;
        }
        // The same in the new look: which setting and how risky on one line, the warnings as lines
        // with a dot, the changes before and after in a soft box that opens and closes.
        function buildSettingChangeBlockNk(ui: AskControls) {
            var settingWrap = el('div');
            settingWrap.className = 'task-ask-setting';
            settingWrap.dataset.askSetting = 'true';
            var risk = (settingChange && settingChange.risk) || (shown.isSelfPersona ? 'persona' : '');
            if (risk) settingWrap.dataset.settingRisk = risk;
            if ((settingChange && settingChange.settingKey) || risk) {
                var metaRow = el('div');
                metaRow.className = 'task-ask-setting-meta nkh-ask__meta';
                if (settingChange && settingChange.settingKey) {
                    var keyLabel = settingFieldLabel(settingChange.settingKey);
                    var keyEl = el('b', null, settingChange.targetName ? keyLabel + ' · ' + settingChange.targetName : keyLabel);
                    keyEl.className = 'task-ask-setting-key';
                    metaRow.appendChild(keyEl);
                }
                if (risk) {
                    var riskBadge = el('span', null, tr('agent.ask.settings.risk.' + risk, risk));
                    riskBadge.className = 'task-ask-setting-badge nkh-ask__risk';
                    riskBadge.dataset.settingRisk = (settingChange && settingChange.isPersona) || risk === 'persona' ? 'persona' : risk;
                    metaRow.appendChild(riskBadge);
                }
                settingWrap.appendChild(metaRow);
            }
            var warnings: Array<{ code: string; text: string }> = [];
            (settingChange ? settingChange.conflictWarnings : []).forEach(function (warning) {
                warnings.push({ code: warning.code, text: settingConflictText(warning) });
            });
            if (settingChange && settingChange.restartsSession) {
                warnings.push({ code: 'restarts_session', text: tr('agent.ask.settings.restartsSession', 'This change will end the current voice/chat session.') });
            }
            if (settingChange && settingChange.clearsRecentHistory) {
                warnings.push({ code: 'clears_recent_history', text: tr('agent.ask.settings.clearsRecentHistory', 'This change will clear recent conversation history (undoing will not restore cleared messages).') });
            }
            if (personaDiffMissing) {
                warnings.push({ code: 'diff_missing', text: tr('agent.ask.settings.diffMissing', 'Change details are missing; approval is disabled for safety.') });
            }
            if (warnings.length) {
                var warningList = el('div');
                warningList.className = 'task-ask-setting-warnings nkh-ask__warns';
                warningList.setAttribute('role', 'alert');
                warnings.forEach(function (item) {
                    var line = el('div', null, item.text);
                    line.className = 'task-ask-setting-warning nkh-ask__warn';
                    line.dataset.settingWarning = item.code;
                    warningList.appendChild(line);
                });
                settingWrap.appendChild(warningList);
            }
            if (settingChange && settingChange.diffs.length) {
                var diffsBox = el('div');
                diffsBox.className = 'task-ask-setting-diffs nkh-ask__diffs';
                diffsBox.dataset.askSettingDiffs = 'true';
                diffsBox.hidden = !settingDiffOpen;
                settingChange.diffs.forEach(function (diff) {
                    var row = el('div');
                    row.className = 'task-ask-setting-diff-row';
                    row.dataset.settingDiffField = diff.field;
                    row.appendChild(el('b', null, settingFieldLabel(diff.field)));
                    var beforeEl = el('div', null, tr('agent.ask.settings.before', 'Before') + ': ' + diff.before);
                    beforeEl.className = 'nkh-ask__diffv';
                    beforeEl.dataset.settingDiffBefore = 'true';
                    var afterEl = el('div', null, tr('agent.ask.settings.after', 'After') + ': ' + diff.after);
                    afterEl.className = 'nkh-ask__diffv';
                    afterEl.dataset.settingDiffAfter = 'true';
                    row.appendChild(beforeEl);
                    row.appendChild(afterEl);
                    diffsBox.appendChild(row);
                });
                var toggleLabel = function () {
                    return settingDiffOpen
                        ? tr('agent.ask.settings.diffToggleHide', 'Hide changes')
                        : tr('agent.ask.settings.diffToggleShow', 'Show changes');
                };
                var diffToggle = ui.createButton({ label: toggleLabel(), variant: 'secondary', size: 'sm' });
                diffToggle.dataset.askSettingDiff = 'toggle';
                diffToggle.setAttribute('aria-expanded', settingDiffOpen ? 'true' : 'false');
                diffToggle.addEventListener('click', function () {
                    settingDiffOpen = !settingDiffOpen;
                    diffsBox.hidden = !settingDiffOpen;
                    var text = diffToggle.querySelector('span');
                    if (text) text.textContent = toggleLabel();
                    diffToggle.setAttribute('aria-expanded', settingDiffOpen ? 'true' : 'false');
                });
                var toggleRow = el('div');
                toggleRow.className = 'nkh-ask__acts';
                toggleRow.appendChild(diffToggle);
                settingWrap.appendChild(toggleRow);
                settingWrap.appendChild(diffsBox);
            }
            return settingWrap;
        }
        function buildSettingChangeBlock() {
            if (!settingChange && !personaDiffMissing) return null;
            if (nk) return buildSettingChangeBlockNk(nk);
            var settingWrap = el('div', { display: 'flex', flexDirection: 'column', gap: '4px' });
            settingWrap.className = 'task-ask-setting';
            settingWrap.dataset.askSetting = 'true';
            var risk = (settingChange && settingChange.risk) || (shown.isSelfPersona ? 'persona' : '');
            if (risk) settingWrap.dataset.settingRisk = risk;

            if ((settingChange && settingChange.settingKey) || risk) {
                var metaRow = el('div', { display: 'flex', flexWrap: 'wrap', alignItems: 'center', gap: '5px', fontSize: '11px' });
                metaRow.className = 'task-ask-setting-meta';
                if (settingChange && settingChange.settingKey) {
                    var keyLabel = settingFieldLabel(settingChange.settingKey);
                    var keyText = settingChange.targetName ? keyLabel + ' · ' + settingChange.targetName : keyLabel;
                    var keyEl = el('span', { fontWeight: '600', overflowWrap: 'anywhere' }, keyText);
                    keyEl.className = 'task-ask-setting-key';
                    metaRow.appendChild(keyEl);
                }
                if (risk) {
                    var isPersonaRisk = Boolean((settingChange && settingChange.isPersona) || risk === 'persona');
                    var riskBadge = el('span', {
                        fontSize: '10px', padding: '1px 6px', borderRadius: '999px',
                        background: isPersonaRisk ? 'rgba(220, 38, 38, 0.12)' : 'rgba(217, 119, 6, 0.14)',
                        color: isPersonaRisk ? 'var(--neko-popup-error, #b91c1c)' : '#a16207'
                    }, tr('agent.ask.settings.risk.' + risk, risk));
                    riskBadge.className = 'task-ask-setting-badge';
                    metaRow.appendChild(riskBadge);
                }
                settingWrap.appendChild(metaRow);
            }

            var warnings: Array<{ code: string; text: string }> = [];
            (settingChange ? settingChange.conflictWarnings : []).forEach(function (warning) {
                warnings.push({ code: warning.code, text: settingConflictText(warning) });
            });
            if (settingChange && settingChange.restartsSession) {
                warnings.push({
                    code: 'restarts_session',
                    text: tr('agent.ask.settings.restartsSession', 'This change will end the current voice/chat session.')
                });
            }
            if (settingChange && settingChange.clearsRecentHistory) {
                warnings.push({
                    code: 'clears_recent_history',
                    text: tr('agent.ask.settings.clearsRecentHistory', 'This change will clear recent conversation history (undoing will not restore cleared messages).')
                });
            }
            if (personaDiffMissing) {
                warnings.push({
                    code: 'diff_missing',
                    text: tr('agent.ask.settings.diffMissing', 'Change details are missing; approval is disabled for safety.')
                });
            }
            if (warnings.length) {
                var warningList = el('div', { display: 'flex', flexDirection: 'column', gap: '3px' });
                warningList.className = 'task-ask-setting-warnings';
                warningList.setAttribute('role', 'alert');
                warnings.forEach(function (item) {
                    var banner = el('div', {
                        fontSize: '11px', padding: '4px 7px', borderRadius: '6px', overflowWrap: 'anywhere',
                        background: 'rgba(217, 119, 6, 0.14)', border: '1px solid rgba(217, 119, 6, 0.35)',
                        color: 'var(--neko-popup-text, inherit)'
                    }, item.text);
                    banner.className = 'task-ask-setting-warning';
                    banner.dataset.settingWarning = item.code;
                    warningList.appendChild(banner);
                });
                settingWrap.appendChild(warningList);
            }

            if (settingChange && settingChange.diffs.length) {
                var diffsBox = el('div', {
                    display: settingDiffOpen ? 'flex' : 'none', flexDirection: 'column', gap: '4px',
                    padding: '6px 8px', maxHeight: '150px', overflow: 'auto', borderRadius: '6px',
                    background: 'var(--neko-hud-subtle-bg, rgba(0, 0, 0, 0.06))', fontSize: '11px'
                });
                diffsBox.className = 'task-ask-setting-diffs';
                diffsBox.dataset.askSettingDiffs = 'true';
                settingChange.diffs.forEach(function (diff) {
                    var row = el('div', { display: 'flex', flexDirection: 'column', gap: '2px', overflowWrap: 'anywhere' });
                    row.className = 'task-ask-setting-diff-row';
                    row.dataset.settingDiffField = diff.field;
                    var fieldEl = el('div', { fontWeight: '600' }, settingFieldLabel(diff.field));
                    var valuesEl = el('div', { fontFamily: 'Consolas, Menlo, monospace', whiteSpace: 'pre-wrap', wordBreak: 'break-word' });
                    var beforeLabel = tr('agent.ask.settings.before', 'Before');
                    var afterLabel = tr('agent.ask.settings.after', 'After');
                    var beforeSpan = el('span', { opacity: '0.8', whiteSpace: 'pre-wrap' }, beforeLabel + ': ' + diff.before);
                    beforeSpan.dataset.settingDiffBefore = 'true';
                    var arrowSpan = el('span', { margin: '0 4px', opacity: '0.6' }, '→');
                    var afterSpan = el('span', { fontWeight: '600', whiteSpace: 'pre-wrap' }, afterLabel + ': ' + diff.after);
                    afterSpan.dataset.settingDiffAfter = 'true';
                    valuesEl.appendChild(beforeSpan);
                    valuesEl.appendChild(arrowSpan);
                    valuesEl.appendChild(afterSpan);
                    row.appendChild(fieldEl);
                    row.appendChild(valuesEl);
                    diffsBox.appendChild(row);
                });
                var diffToggle = el('button', Object.assign({}, BUTTON, PLAIN), settingDiffOpen
                    ? tr('agent.ask.settings.diffToggleHide', 'Hide changes')
                    : tr('agent.ask.settings.diffToggleShow', 'Show changes'));
                diffToggle.type = 'button';
                diffToggle.dataset.askSettingDiff = 'toggle';
                diffToggle.setAttribute('aria-expanded', settingDiffOpen ? 'true' : 'false');
                diffToggle.addEventListener('click', function () {
                    settingDiffOpen = !settingDiffOpen;
                    diffsBox.style.display = settingDiffOpen ? 'flex' : 'none';
                    diffToggle.textContent = settingDiffOpen
                        ? tr('agent.ask.settings.diffToggleHide', 'Hide changes')
                        : tr('agent.ask.settings.diffToggleShow', 'Show changes');
                    diffToggle.setAttribute('aria-expanded', settingDiffOpen ? 'true' : 'false');
                });
                settingWrap.appendChild(el('div', ROW)).appendChild(diffToggle);
                settingWrap.appendChild(diffsBox);
            }

            return settingWrap;
        }
        async function give(given: Answer, node: AskButton) {
            if (busy || done || settling || unknown || taken) return;
            if (personaDiffMissing && given && given.choice && given.choice !== 'deny') return;
            // The new look: whoever shows it lights the pressed button first, and may say not now
            // (an answer was just given, and the next question slid under the pointer).
            if (nk && typeof options.onGive === 'function' && options.onGive(node || null, input) === false) return;
            busy = true;
            pressed = node || null;
            status.textContent = '';
            refresh();
            var result = await answer(options.taskId, shown.id, given);
            busy = false;
            if (result.ok) {
                done = true;
                if (nk) taken = true;
                var said = shownAnswer(given, shown);
                // The new look folds the question away once it is taken: no line is added below it
                // first (that would make it jump just before it folds).
                if (!nk) status.textContent = said ? word('answered', { answer: said }) : word('answeredPlain');
                // Said by whoever shows this, outside it: the question is taken away the moment the
                // task goes on, which may be before this is known.
                if (result.noteLost) {
                    if (typeof options.onNoteLost === 'function') options.onNoteLost(word('noteLost'));
                    else status.textContent += ' ' + word('noteLost');
                }
                if (nk) status.dataset.tone = 'ok';
                else status.style.color = 'var(--neko-popup-success, #16a34a)';
            } else {
                status.textContent = word(result.stale ? 'stale' : result.gone ? 'goneUnsure' : result.unsure ? 'unsure' : 'failed');
                if (nk) status.dataset.tone = 'danger';
                else status.style.color = 'var(--neko-popup-error, #dc2626)';
                // Too late, or over: the question is closed, and what waits now is read anew.
                if (result.stale || result.gone) { done = true; sync(); }
                if (result.unsure) {
                    // Sent again now it could be taken twice over; looked into until it is known.
                    unknown = true;
                    lookInto(options.taskId, shown.id, function () { return unknown && box.isConnected; }, function (waits) {
                        unknown = false;
                        done = !waits;
                        status.textContent = word(waits ? 'failed' : 'goneUnsure');
                        if (!waits) sync();
                        refresh();
                    });
                }
            }
            if (nk && typeof options.onResult === 'function') {
                try { options.onResult(result); } catch (_) { /* the answer is what it is */ }
            }
            refresh();
        }

        var detailRef = options.hideDetail ? null : buildDetailRef(options, shown);
        // The new look's line of buttons: options as small secondary buttons; for a permission,
        // 「只这一次」 is the main one and comes first, the wider approvals follow, and 「拒绝」 is
        // words only, pushed to the end of the line.
        var PERMISSION_ORDER = ['once', 'session', 'always', 'deny'];
        function actsRow() {
            var row = el('div', css(ROW));
            if (nk) row.className = 'nkh-ask__acts';
            return row;
        }

        if (tier === 'light') {
            // Tier 1 (Light approval): full-wrap prompt (never truncate commands/cwd before approval) + 1 row of quick buttons, zero input box.
            var hasStructuredSettingCard = Boolean(
                settingChange && (settingChange.settingKey || settingChange.diffs.length > 0)
            ) && shown.shape !== 'questions';
            if (!hasStructuredSettingCard) {
                var lightPromptText = shown.shape === 'questions'
                    ? ((shown.questions[0] && shown.questions[0].text) || shown.line)
                    : shown.line;
                var lightLine = el('div', css({ overflowWrap: 'anywhere' }), lightPromptText);
                lightLine.className = nk ? 'task-ask-line nkh-ask__q' : 'task-ask-line';
                if (shown.shape === 'confirmation' && options.taskId.startsWith('role-action:')
                        && options.question.category === 'tool_arguments') {
                    // Keep all arguments readable without pushing approval buttons off the HUD.
                    lightLine.tabIndex = 0;
                    Object.assign(lightLine.style, {
                        maxHeight: 'min(10rem, 30vh)', overflowY: 'auto', whiteSpace: 'pre-wrap', userSelect: 'text',
                    });
                } else if (lightPromptText) lightLine.title = lightPromptText;
                box.appendChild(lightLine);
            }
            if (shown.cwd) {
                var where = el('div', css({ fontSize: '11px', opacity: '0.85', overflowWrap: 'anywhere' }), word('cwd') + ' ' + shown.cwd);
                where.className = nk ? 'task-ask-cwd nkh-ask__sub' : 'task-ask-cwd';
                where.title = shown.cwd;
                box.appendChild(where);
            }
            var settingBlock = buildSettingChangeBlock();
            if (settingBlock) box.appendChild(settingBlock);
            if (shown.governanceApproval) {
                var gov = shown.governanceApproval;
                var govMeta = el('div', css({ display: 'flex', flexWrap: 'wrap', gap: '4px', fontSize: '11px', opacity: '0.88' }));
                govMeta.className = nk ? 'task-ask-governance-meta nkh-ask__meta' : 'task-ask-governance-meta';
                govMeta.dataset.askGovernance = gov.approvalId || 'true';
                var mono = css({ fontFamily: 'monospace' });
                if (gov.approvalId) govMeta.appendChild(el('span', mono, gov.approvalId));
                if (gov.targetScope) govMeta.appendChild(el('span', null, tr('agent.ask.governance.scopeLabel', 'Scope') + ': ' + gov.targetScope));
                if (gov.approvalKind === 'limit_raise' && gov.limitKey && gov.delta != null) {
                    var sign = gov.delta >= 0 ? '+' : '';
                    var deltaText = gov.limitKey + ' ' + sign + gov.delta + (gov.unit ? ' ' + gov.unit : '');
                    if (gov.proposedEffective != null) {
                        deltaText += ' → ' + gov.proposedEffective + (gov.unit ? ' ' + gov.unit : '')
                            + ' (' + tr('agent.ask.governance.atRequestTime', 'at request time') + ')';
                    }
                    govMeta.appendChild(el('span', mono, deltaText));
                }
                if (gov.approvalKind === 'limit_raise') {
                    var durationText = tr('agent.ask.governance.durationLabel', 'Duration') + ': '
                        + (gov.durationHours != null
                            ? tr('agent.ask.governance.durationHours', '{{hours}}h', { hours: gov.durationHours })
                            : tr('agent.ask.governance.untilUtcMidnight', 'until UTC midnight'));
                    var durEl = el('span', null, durationText);
                    durEl.setAttribute('data-governance-duration', 'true');
                    govMeta.appendChild(durEl);
                }
                if (gov.desktopOnly) {
                    var desk = el('span', css({ color: 'var(--neko-popup-error, #dc2626)' }), tr('agent.ask.governance.desktopOnly', 'Desktop only'));
                    if (nk) desk.className = 'nkh-ask__risk';
                    govMeta.appendChild(desk);
                }
                box.appendChild(govMeta);
            }
            var quickRow = actsRow();
            if (shown.shape === 'permission') {
                var permissionOptions = nk
                    ? shown.options.slice().sort(function (a, b) { return PERMISSION_ORDER.indexOf(a) - PERMISSION_ORDER.indexOf(b); })
                    : shown.options;
                permissionOptions.forEach(function (option) {
                    var node = button(word(option), option === 'deny' ? DENY : null, function (pressedNode) {
                        give({ choice: option }, pressedNode);
                    }, false, option === 'deny' ? 'ghost' : option === 'once' ? 'primary' : 'secondary');
                    node.dataset.choice = option;
                    if (nk && option === 'deny') node.classList.add('nkh-deny');
                    if (personaDiffMissing && option !== 'deny') node._personaDiffGated = true;
                    quickRow.appendChild(node);
                });
            } else if (shown.shape === 'confirmation') {
                ([['yes', null], ['no', DENY]] as const).forEach(function (pair) {
                    var node = button(word(pair[0]), pair[1], function (pressedNode) { give({ choice: pair[0] }, pressedNode); },
                        false, pair[0] === 'no' ? 'ghost' : 'secondary');
                    node.dataset.confirm = pair[0];
                    if (nk && pair[0] === 'no') node.classList.add('nkh-deny');
                    quickRow.appendChild(node);
                });
            } else if (shown.shape === 'questions' && shown.questions[0]) {
                var singleQ = shown.questions[0];
                singleQ.options.forEach(function (option) {
                    var submitValue = option.value || option.label;
                    var node = button(option.label, null, function (pressedNode) {
                        var selected: Record<string, string[]> = {};
                        selected[singleQ.id] = [submitValue];
                        give({ selected: selected }, pressedNode);
                    }, false, 'secondary');
                    node.dataset.option = submitValue;
                    if (option.description) node.title = option.label + ' — ' + option.description;
                    quickRow.appendChild(node);
                });
            }
            box.appendChild(quickRow);
        } else if (tier === 'words') {
            // Tier 2 (Free-text exception): 1-2 line prompt + 1-line input + [Send] + [Details], never [Deny].
            var wordsLine = el('div', css({
                overflow: 'hidden', display: '-webkit-box', webkitBoxOrient: 'vertical', webkitLineClamp: '2', overflowWrap: 'anywhere'
            }), shown.line);
            wordsLine.className = nk ? 'task-ask-line nkh-ask__q' : 'task-ask-line';
            if (nk) wordsLine.dataset.clamp = '2';
            if (shown.line) wordsLine.title = shown.line;
            box.appendChild(wordsLine);

            var say = el('div', css({ display: 'flex', gap: '4px', alignItems: 'center' }));
            if (nk) {
                say.className = 'nkh-ask__reply';
                var field = nk.createField({ placeholder: word('reply'), ariaLabel: word('reply'), width: '100%' });
                input = field.input;
                input.classList.add('task-ask-input');
                say.appendChild(field.element);
            } else {
                input = el('input', {
                    flex: '1', minWidth: '0', font: 'inherit', fontSize: '11px', padding: '2px 6px', borderRadius: '6px',
                    border: '1px solid var(--neko-popup-border-color, rgba(0, 0, 0, 0.18))', color: 'inherit',
                    background: 'var(--neko-popup-bg, rgba(255, 255, 255, 0.9))'
                });
                input.type = 'text';
                input.className = 'task-ask-input';
                input.placeholder = word('reply');
                input.setAttribute('aria-label', input.placeholder);
                say.appendChild(input);
            }

            var send: AskButton;
            const wordsInput = input;
            var sendWords = function () {
                if (!text(wordsInput.value)) {
                    if (nk) { try { wordsInput.focus({ preventScroll: true }); } catch (_) {} }
                    return;
                }
                give({ text: wordsInput.value }, send);
            };
            // 「发送」 is the main button of a typed answer.
            send = button(word('send'), null, sendWords, false, 'primary');
            send.dataset.askSend = 'true';
            say.appendChild(send);
            if (detailRef) {
                var wordsDetailBtn = button(word('openDetailShort'), PLAIN, function () {
                    openDetailFromAsk(options, shown);
                }, true, 'secondary', 'external');
                wordsDetailBtn.dataset.askAction = 'open-detail';
                say.appendChild(wordsDetailBtn);
            }
            input.addEventListener('keydown', function (event) {
                // Not while a word is being composed: that Enter picks the word.
                if (event.key === 'Enter' && !event.isComposing && event.keyCode !== 229) { event.preventDefault(); sendWords(); }
                event.stopPropagation();
            });
            box.appendChild(say);
        } else {
            // Tier 3 (Heavy approval): 2-line concise prompt + [Open chat to review] + [Details] + optional [Deny].
            var heavyText = extractConciseQuestionText(shown);
            var heavyLine = el('div', css({
                overflow: 'hidden', display: '-webkit-box', webkitBoxOrient: 'vertical', webkitLineClamp: '1', overflowWrap: 'anywhere',
                fontWeight: '500'
            }), heavyText);
            heavyLine.className = nk ? 'task-ask-line nkh-ask__q' : 'task-ask-line';
            if (nk) heavyLine.dataset.clamp = '1';
            if (heavyText) heavyLine.title = heavyText;
            box.appendChild(heavyLine);

            var heavyHintText = (shown.planApproval || shown.planText)
                ? word('heavyPlanHint')
                : (shown.isSelfSetting && shown.settingChange && shown.settingChange.conflictWarnings.length > 0)
                    ? settingConflictText(shown.settingChange.conflictWarnings[0])
                    : (shown.isSelfSetting && shown.settingChange && shown.settingChange.clearsRecentHistory)
                        ? tr('agent.ask.settings.clearsRecentHistory', 'This change will clear recent conversation history (undoing will not restore cleared messages).')
                        : (shown.isSelfSetting && shown.settingChange && shown.settingChange.restartsSession)
                            ? tr('agent.ask.settings.restartsSession', 'This change will end the current voice/chat session.')
                            : shown.shape === 'permission'
                                ? word('heavyPermissionHint')
                                : word('heavyQuestionsHint');
            var heavyHint = el('div', css({
                fontSize: '11px', color: 'var(--neko-popup-text-sub, #666)',
                overflow: 'hidden', display: '-webkit-box', webkitBoxOrient: 'vertical', webkitLineClamp: '1', overflowWrap: 'anywhere'
            }), heavyHintText);
            heavyHint.className = nk ? 'task-ask-heavy-hint nkh-ask__sub' : 'task-ask-heavy-hint';
            if (nk) heavyHint.dataset.clamp = '1';
            if (heavyHintText) heavyHint.title = heavyHintText;
            if (shown.isSelfSetting && shown.settingChange && shown.settingChange.conflictWarnings.length > 0) {
                heavyHint.dataset.settingWarning = shown.settingChange.conflictWarnings[0].code;
            }
            box.appendChild(heavyHint);

            var heavyRow = actsRow();
            if (canFocusChatForApproval()) {
                var focusChatBtn = button(word('expandChatApproval'), null, function () {
                    focusChatForApproval(options, shown);
                }, true, 'secondary');
                focusChatBtn.dataset.askAction = 'focus-chat';
                heavyRow.appendChild(focusChatBtn);
            }

            if (detailRef) {
                var heavyDetailBtn = button(word('openDetailShort'), PLAIN, function () {
                    openDetailFromAsk(options, shown);
                }, true, 'secondary', 'external');
                heavyDetailBtn.dataset.askAction = 'open-detail';
                heavyRow.appendChild(heavyDetailBtn);
            }

            if (shown.shape === 'permission' && shown.options.indexOf('deny') !== -1) {
                var denyBtn = button(word('deny'), DENY, function (pressedNode) {
                    give({ choice: 'deny' }, pressedNode);
                }, false, 'ghost');
                denyBtn.dataset.choice = 'deny';
                if (nk) denyBtn.classList.add('nkh-deny');
                heavyRow.appendChild(denyBtn);
            }
            box.appendChild(heavyRow);
        }

        var status = el('div', css({ fontSize: '11px' }));
        status.className = nk ? 'task-ask-status nkh-ask__status' : 'task-ask-status';
        status.setAttribute('role', 'status');
        box.appendChild(status);

        var settleTimer: ReturnType<typeof setTimeout> | undefined;
        function settle() {
            settling = true;
            refresh();
            clearTimeout(settleTimer);
            settleTimer = setTimeout(function () { settling = false; refresh(); }, SETTLE_MS);
        }
        if (settling) settle();
        const askBox = Object.assign(box, { settle });
        refresh();
        return askBox;
    }

    // ------------------------------------------------------------------------------------
    // The chat window: each question a card among the messages (`nekopower_ask` block).
    // ------------------------------------------------------------------------------------

    var PREFIX = 'nekopower-ask-';
    // By task: the card of what it asks now (`{message, questionId}`); the cards are the chat's to keep.
    var open = new Map<string, AskCard>();
    var queued: Array<Parameters<typeof show>> = [];
    // The ids of questions whose cards were closed or answered here (the latest few hundred): a
    // report of one of them that arrives late (it was on its way as the answer came) shows no card.
    var over: string[] = [];
    // The cards whose answers are on their way, by task and question, whatever became of the
    // card meanwhile (taken out of the chat as the page was turned to another character, and
    // turned back): a question shown again while its answer is on its way is that card, as it
    // stands, and not a new one to be answered a second time.
    var flying = new Map<string, AskCard>();
    function isOver(questionId: string) { return Boolean(questionId) && over.indexOf(questionId) !== -1; }
    function setOver(questionId: string) {
        if (!questionId || isOver(questionId)) return;
        over.push(questionId);
        if (over.length > 300) over.shift();
    }
    // When each task was last told of by the page's connection (a count, not a time): what a read
    // that began before that says of the task is older, and is not gone by.
    var told = new Map<string, { at: number; whole: number; closed: string }>();
    var tellings = 0;

    function character() {
        return (window.lanlan_config && window.lanlan_config.lanlan_name) || '';
    }

    function host() {
        var api = window.reactChatWindowHost;
        return api && typeof api.appendMessage === 'function' && typeof api.updateMessage === 'function' ? api : null;
    }
    /** Whether the chat still has a message; true where that cannot be told. */
    function inChat(api: AskChatHost, messageId: string) {
        try {
            var state = typeof api.getState === 'function' ? api.getState() : null;
            if (!state || !Array.isArray(state.messages)) return true;
            return state.messages.some(function (message) { return message && message.id === messageId; });
        } catch (_) {
            return true;
        }
    }
    function patch(card: AskCard, changes: Partial<Pick<AskBlock, 'state' | 'answer' | 'notice'>>) {
        var api = host();
        card.message = Object.assign({}, card.message, {
            blocks: [Object.assign({}, card.message.blocks[0], changes)]
        });
        // (The chat does nothing for a message it does not have: a card that is out of it is
        // kept up to date here alone.)
        if (api) api.updateMessage(card.message.id, { blocks: card.message.blocks });
    }
    /** Close the card of a task's question: all of that task's, or the one that asked `questionId`. */
    function close(taskId: string, questionId?: string) {
        queued = queued.filter(function (args) {
            if (args[0] !== taskId || (questionId && view(args[2]).id !== questionId)) return true;
            // One that only waited for the window is over like the rest: a late report of it is not shown.
            setOver(view(args[2]).id);
            return false;
        });
        if (questionId) {
            setOver(questionId);
            flying.delete(taskId + ':' + questionId);
        } else {
            // Whatever the task asked is over: also what its card was taken out of the chat
            // with (an answer on its way, or one nothing is known of), which is not put back.
            Array.from(flying.entries()).forEach(function ([key, sent]) {
                if (key.indexOf(taskId + ':') !== 0) return;
                setOver(sent.questionId);
                flying.delete(key);
            });
        }
        var card = open.get(taskId);
        if (!card || (questionId && card.questionId !== questionId)) return;
        open.delete(taskId);
        setOver(card.questionId);
        flying.delete(taskId + ':' + card.questionId);
        var block = card.message.blocks[0];
        if (block.state !== 'pending' && block.state !== 'sending') return;
        // One that was being looked into (its answer was sent, and what came of it is not known)
        // is not looked into any more: it does not go on saying that it will be.
        patch(card, card.looking ? { state: 'closed', notice: word('goneUnsure') } : { state: 'closed' });
    }
    /** Whether something is of another character than `mine`, the one this page is with. */
    function ofAnother(mine: string, name?: string) {
        return Boolean(mine && name && name !== mine);
    }
    /**
     * Take the card of a task out of the chat without its question being over: it is another
     * character's, and waits on her page (it got here while the page was being turned to this one).
     */
    function takeAway(taskId: string) {
        var card = open.get(taskId);
        if (!card) return;
        open.delete(taskId);
        var api = host();
        if (api && typeof api.removeMessage === 'function') api.removeMessage(card.message.id);
        else if (card.message.blocks[0].state === 'pending' || card.message.blocks[0].state === 'sending') patch(card, { state: 'closed' });
    }
    function show(taskId: string, title: string | undefined, question: AgentQuestion, route?: string, whose?: string) {
        var shown = view(question);
        // Before anything is let go of for it: a late report of a question that is over must not
        // take the place of the next one, which waits for the window.
        if (isOver(shown.id)) return;
        // Put while the page was with another character, and kept for the window since: hers,
        // not shown here. (Her page shows it; turned back to her, it is read anew.)
        if (ofAnother(character(), whose)) {
            queued = queued.filter(function (args) { return args[0] !== taskId; });
            return;
        }
        var api = host();
        if (!api) {
            // Only the latest of a task: an earlier one is over by the time the window is there.
            queued = queued.filter(function (args) { return args[0] !== taskId; });
            queued.push([taskId, title, question, route, whose]);
            tries = 0;
            // One look at a time, for all that waits: each question starting its own would use up
            // the looks between them before the window is there.
            if (!draining) draining = setTimeout(drain, 500);
            return;
        }
        // Shown from here on: what waited for the window of this task is older, and is let go of.
        queued = queued.filter(function (args) { return args[0] !== taskId; });
        rehydrateFromChat();
        // Rehydration may just have marked this question as already answered/closed.
        if (isOver(shown.id)) return;
        var card = open.get(taskId);
        if (card && card.questionId === shown.id) {
            // The chat keeps only its latest messages: a card that was pushed out while its
            // question still waits is put back, as it stands.
            if (!inChat(api, card.message.id)) api.appendMessage(card.message);
            return;
        }
        // Another question of the same task: the last one is over. That one alone: closing all
        // that the task asked would take along the very one that is shown here, where its answer
        // is on its way.
        if (card) close(taskId, card.questionId);
        var sent = flying.get(taskId + ':' + shown.id);
        if (sent) {
            open.set(taskId, sent);
            if (!inChat(api, sent.message.id)) api.appendMessage(sent.message);
            // One whose answer nothing is known of yet is looked into again, now it is shown.
            if (sent.looking && !sent.watched) lookFor(sent, taskId + ':' + shown.id);
            return;
        }
        // A task asks one thing at a time. A new question of it is shown: whatever else an
        // answer of this task is on its way to (its card out of the chat) is over, and a late
        // report of that one does not take the place of this one.
        Array.from(flying.entries()).forEach(function ([key, sent]) {
            if (key.indexOf(taskId + ':') !== 0) return;
            setOver(sent.questionId);
            flying.delete(key);
        });
        var now = new Date();
        var resolvedTitle = (question && typeof question === 'object' && text(question.title_key))
            ? tr(text(question.title_key), text(title))
            : (shown.isSelfSetting
                ? tr('agent.ask.settings.title', text(title) || 'Confirm setting change')
                : (shown.isGovernanceApproval
                    ? tr('agent.ask.governance.title', text(title) || 'Approval required')
                    : text(title)));
        var message: AskMessage = {
            id: PREFIX + taskId + '-' + (shown.id || now.getTime()),
            role: 'system',
            author: word('title'),
            time: now.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' }),
            createdAt: now.getTime(),
            blocks: [{
                type: 'nekopower_ask', taskId: taskId, questionId: shown.id, title: resolvedTitle, question: question,
                state: 'pending', noNote: route === 'plugin'
            }]
        };
        open.set(taskId, { message: message, questionId: shown.id, whose: text(whose) });
        api.appendMessage(message);
    }

    /** A `nekopower_question` frame of the main server: a question to show, or (none) one that is over. */
    function receive(frame: QuestionFrame) {
        if (!frame || !frame.task_id) return;
        const question = frame.question;
        const closing = !question || typeof question !== 'object';
        if (String(frame.task_id).startsWith('role-action:') && (closing || frame.window_confirmation)) {
            // Never send the local preview through chat, history or the desktop bus.
            window.NekoPowerAsk.onWindowQuestion?.(frame);
            if (frame.window_confirmation) return;
        }
        // What a question that is over was (its report came late): not shown, and nothing new
        // of its task, so what is read of the task meanwhile stands.
        if (!closing && isOver(view(frame.question).id)) return;
        // `at`: when the task was last told of at all. `whole`: when it was last told what it
        // asks now, or that whatever it asked is over. That one named question of it is over
        // says nothing of the others, and is kept apart (`closed`): it does not undo `whole`.
        var said = told.get(String(frame.task_id)) || { at: 0, whole: 0, closed: '' };
        said.at = ++tellings;
        if (closing && text(frame.question_id)) said.closed = text(frame.question_id);
        else said.whole = said.at;
        told.set(String(frame.task_id), said);
        if (closing) {
            // Only the question ends. Its close can arrive after another
            // question has bound this view to the current connection.
            close(String(frame.task_id), text(frame.question_id));
            return;
        }
        // Of another character than the one this page is with (sent to every page, its own not
        // being open): not shown here, as what is read on connecting is not (`sync`).
        if (ofAnother(character(), frame.lanlan_name)) {
            takeAway(String(frame.task_id));
            return;
        }
        if (String(frame.task_id).startsWith('role-action:')) {
            if (window.nekoTerminalControl?.isReadonly?.()) return;
            if (desktopFollower() && text(frame.action_scope)) {
                replacePetPage({ name: character(), socket: window.appState?.socket, state: 'bound', scope: text(frame.action_scope) });
            }
        }
        show(String(frame.task_id), frame.title, question, frame.route, frame.lanlan_name);
    }

    var syncing: Promise<void> | null = null;
    let queuedSync = false;
    var restoringWebAsk = false;

    function isAskMessage(message: ChatMessage): message is AskMessage {
        return !!message && Array.isArray(message.blocks) && message.blocks[0]?.type === 'nekopower_ask';
    }

    /**
     * Adopt ask cards already present in the chat window (for example after Electron hands chat
     * history over between compact and full windows, or Web mode restores answered cards).
     */
    function rehydrateFromChat() {
        var api = host();
        if (!api || typeof api.getState !== 'function') return;
        var state: { messages?: ChatMessage[] } | null = null;
        try { state = api.getState(); } catch (_) { state = null; }
        var list = state && Array.isArray(state.messages) ? state.messages : [];
        if (!list.length) return;
        list.forEach(function (message) {
            if (!isAskMessage(message)) return;
            var block = message.blocks[0];
            var taskId = String(block.taskId || '');
            var questionId = text(block.questionId);
            if (block.state === 'answered' || block.state === 'closed') {
                if (questionId) setOver(questionId);
                if (taskId) {
                    var tracked = open.get(taskId);
                    if (tracked && (!questionId || tracked.questionId === questionId)) {
                        open.delete(taskId);
                    }
                    if (questionId) flying.delete(taskId + ':' + questionId);
                }
            }
        });
        for (var i = list.length - 1; i >= 0; i -= 1) {
            var message = list[i];
            if (!isAskMessage(message)) continue;
            var block = message.blocks[0];
            if (block.state !== 'pending' && block.state !== 'sending') continue;
            var taskId = String(block.taskId || '');
            var questionId = text(block.questionId);
            if (!taskId || isOver(questionId) || open.has(taskId)) continue;
            var flight = taskId + ':' + questionId;
            var inFlight = flying.get(flight);
            if (inFlight) {
                open.set(taskId, inFlight);
                continue;
            }
            var adopted = { message: message, questionId: questionId, whose: '' };
            open.set(taskId, adopted);
            if (block.state === 'sending') lookFor(adopted, flight);
        }
    }
    /**
     * Read what waits now: questions put while the page was away are shown, cards of ones that are
     * over closed. What the page's connection said of a task while the read was on its way is
     * newer than the read, and stands; so does the character the page is with by then.
     */
    function sync(refreshPet = true): Promise<void> {
        var api = host();
        if (!window.nekoChatHistory && api && typeof api.restoreWebAskHistory === 'function') {
            restoringWebAsk = true;
            try { api.restoreWebAskHistory(character()); } catch (_) { /* ignore */ }
            restoringWebAsk = false;
        }
        rehydrateFromChat();
        // Invalidate at the request boundary, before coalescing HTTP reads.
        if (refreshPet) refreshPetPage();
        if (syncing) {
            // Asked for while one is on its way: that one may have been answered before what
            // prompted this, so another follows it.
            queuedSync = true;
            return syncing;
        }
        var since = tellings;
        var mine = character();
        // Every actual chat sync, including a coalesced read, can run before
        // the new socket's scope arrives. HUD list reads never opt into this.
        waitingForScope = !desktopFollower() && !localScope();
        syncing = readWaiting(true).then(function (snapshot) {
            syncing = null;
            const rerun = queuedSync || mine !== character();
            queuedSync = false;
            if (snapshot && mine === character()) {
                // The old pet's snapshot is not authoritative for role cards
                // across a queued reconnect. Ordinary tasks remain current.
                const roleUnreadable = snapshot.roleUnreadable || (rerun && desktopFollower());
                var rows = snapshot.rows;
                var agentUnreadable = snapshot.agentUnreadable;
                var governanceUnavailable = snapshot.governanceUnavailable;
                var asked = new Map<string, WaitingQuestion>();
                rows.forEach(function (row) {
                    if (roleUnreadable && String(row?.task_id).startsWith('role-action:')) return;
                    if (row && row.task_id && row.question) asked.set(String(row.task_id), row);
                });
                // Whether the connection told since what a task asks now (or that whatever it asked
                // is over): the read is older than that, and is not gone by for the task. That one
                // named question of it is over is no such word: that one is closed already, and
                // the others of the task are as the read says.
                var fresh = function (taskId: string) { return (told.get(taskId) || { whole: 0 }).whole > since; };
                // For what the read says a task asks: nor where that very question was closed since.
                var newerThan = function (taskId: string, questionId: string) {
                    var said = told.get(taskId);
                    return fresh(taskId) || Boolean(said && said.at > since && said.closed === questionId);
                };
                Array.from(open.keys()).forEach(function (taskId) {
                    const card = open.get(taskId);
                    if (!card) return;
                    var row = asked.get(taskId);
                    // A card of another character's question: a read that came back while the page
                    // was being turned to this one (the chat is emptied some moments before the
                    // page knows whom it is with) put it here. Taken out, whatever was said since.
                    if (ofAnother(mine, (row && row.lanlan_name) || card.whose)) {
                        takeAway(taskId);
                        return;
                    }
                    if (fresh(taskId)) return;
                    if (roleUnreadable && taskId.startsWith('role-action:')) return;
                    // Partial response (agent_server unreadable, only local cards returned): never
                    // prematurely close non-local task-agent cards that were absent from the read.
                    if (agentUnreadable && !isLocalTaskId(taskId)) return;
                    // Governance approvals could not be read: preserve open approval cards rather than
                    // treating the partial list as "no pending approvals".
                    if (governanceUnavailable && isGovernanceTaskId(taskId)) return;
                    if (!row || view(row.question).id !== card.questionId) close(taskId);
                });
                // What waits for the chat window to be there, likewise: one that is over is not shown then.
                queued = queued.filter(function (args) {
                    var row = asked.get(args[0]);
                    if (ofAnother(mine, (row && row.lanlan_name) || args[4])) return false;
                    if (roleUnreadable && args[0].startsWith('role-action:')) return true;
                    if (agentUnreadable && !isLocalTaskId(args[0])) return true;
                    if (governanceUnavailable && isGovernanceTaskId(args[0])) return true;
                    if (fresh(args[0]) || (row && view(row.question).id === view(args[2]).id)) return true;
                    // The read lists it no more: it is over, and a late report of it is not shown.
                    setOver(view(args[2]).id);
                    return false;
                });
                asked.forEach(function (row, taskId) {
                    // Of another character than the one this page is with: its page shows it, as
                    // the connection would have sent it there.
                    if (newerThan(taskId, view(row.question).id) || ofAnother(mine, row.lanlan_name)) return;
                    show(taskId, row.title, row.question, row.route, row.lanlan_name);
                });
            }
            if (rerun) return sync(false);
        });
        return syncing;
    }

    // The socket opens before the controller's first frame. Reconcile the
    // initial partial read once, without polling or waiting on ordinary asks.
    window.addEventListener('neko:action-scope-changed', function () {
        if (window.nekoTerminalControl?.isReadonly?.()) {
            replacePetPage();
            for (const id of Array.from(open.keys())) if (id.startsWith('role-action:')) takeAway(id);
            queued = queued.filter(args => !args[0].startsWith('role-action:'));
        } else if (waitingForScope && localScope()) {
            waitingForScope = false;
            void sync(false);
        }
    });
    window.addEventListener('neko:websocket-disconnected', function (event) {
        if (event.detail?.source === 'socket_close') replacePetPage();
    });

    // The chat was emptied (the character was switched): its cards are gone with it. What the
    // character the page is with now is asked is read anew.
    window.addEventListener('react-chat-window:messages-cleared', function () {
        replacePetPage();
        // One whose answer is on its way is kept: where its question still waits when that is
        // read, the card is put back as it stands (not to be answered a second time), and what
        // comes of the answer is said on it.
        Array.from(open.keys()).forEach(function (taskId) {
            if (open.get(taskId)?.message.blocks[0].state !== 'sending') open.delete(taskId);
        });
        queued = [];
        sync();
    });

    /**
     * Look into a card whose answer was sent and nothing is known of, until it is: while the card
     * is shown. Taken out of the chat it is left be (`watched` says so), and looked into again
     * once it is shown again.
     */
    function lookFor(card: AskCard, flight: string) {
        var block = card.message.blocks[0];
        card.looking = true;
        card.watched = true;
        lookInto(block.taskId, block.questionId, function () {
            var shown = open.get(block.taskId) === card;
            if (!shown) card.watched = false;
            return shown;
        }, function (waits) {
            card.looking = false;
            card.watched = false;
            flying.delete(flight);
            if (waits) {
                patch(card, { state: 'pending', notice: word('failed') });
                return;
            }
            open.delete(block.taskId);
            setOver(card.questionId);
            patch(card, { state: 'closed', notice: word('goneUnsure') });
            sync();
        });
    }

    window.addEventListener('react-chat-window:messages-replaced', function (event) {
        if (restoringWebAsk) return;
        var detail = event && event.detail ? event.detail : {};
        rehydrateFromChat();
        if (detail.historyRestore) sync();
    });

    window.addEventListener('react-chat-window:action', function (event) {
        var detail = event.detail || {};
        var action = detail.action || {};
        if (action.action !== 'nekopower_ask_answer') return;
        var payload = action.payload || {};
        var taskId = String(payload.taskId || '');
        if (!open.has(taskId)) rehydrateFromChat();
        const card = open.get(taskId);
        if (!card || card.questionId !== text(payload.questionId)) return;
        var block = card.message.blocks[0];
        if (block.state !== 'pending') return;
        var given = { choice: payload.choice, text: payload.text, note: payload.note, selected: payload.selected };
        patch(card, { state: 'sending', notice: '' });
        var flight = block.taskId + ':' + block.questionId;
        flying.set(flight, card);
        answer(block.taskId, block.questionId, given).then(function (result) {
            // Noted whatever became of the card meanwhile: a question that is plainly over is
            // not shown again by a read that is older than this.
            if (result.ok || result.stale || result.gone) setOver(card.questionId);
            // One nothing is known of yet is kept as on its way, until it is known.
            var known = !result.unsure || isOver(card.questionId);
            if (known) flying.delete(flight);
            // The task may ask its next question before this is back: that card is the one kept.
            var mine = open.get(block.taskId) === card;
            var forget = function () { if (mine) open.delete(block.taskId); };
            if (!mine && !known) {
                // Taken out of the chat meanwhile (the page is with another character): it says
                // what is not known once it is shown again, and is looked into from then.
                var there = host();
                if (there && inChat(there, card.message.id)) {
                    // The chat could not take it out, and closed it where it stood: it stays so,
                    // says what is not known of its answer, and is not shown anew beside itself.
                    flying.delete(flight);
                    setOver(card.questionId);
                    patch(card, { notice: word('goneUnsure') });
                    return;
                }
                card.looking = true;
                patch(card, { state: 'sending', notice: word('unsure') });
                return;
            }
            if (!mine) {
                // Closed while the answer was on its way (it was answered elsewhere, or is over):
                // the card says so already, and is not opened again whatever came of this.
                var api = host();
                // (Not of a chat that was emptied meanwhile: its cards are gone.)
                if (!api || !inChat(api, card.message.id)) return;
                if (result.ok) patch(card, { state: 'answered', answer: shownAnswer(given, view(block.question)), notice: result.noteLost ? word('noteLost') : '' });
                // It stays closed; what is not known of this answer is said on it. (Of one that
                // was plainly refused nothing is: it did not count, and the card says it is over.)
                else if (result.stale) patch(card, { notice: word('stale') });
                else if (result.gone || result.unsure) patch(card, { notice: word('goneUnsure') });
                return;
            }
            if (result.ok) {
                forget();
                setOver(card.questionId);
                patch(card, { state: 'answered', answer: shownAnswer(given, view(block.question)), notice: result.noteLost ? word('noteLost') : '' });
            } else if (result.stale || result.gone) {
                forget();
                setOver(card.questionId);
                patch(card, { state: 'closed', notice: word(result.stale ? 'stale' : 'goneUnsure') });
                sync();
            } else if (result.unsure) {
                // Not to be sent again until it is known whether this was taken: the card stays as
                // one whose answer is on its way, and is looked into until it is known.
                patch(card, { state: 'sending', notice: word('unsure') });
                lookFor(card, flight);
            } else {
                patch(card, { state: 'pending', notice: word('failed') });
            }
        });
    });

    // Once the chat window is there: what waited for it is shown. The page's connection reads
    // what was asked before it opened (`sync`, from `app-websocket.js` as it connects).
    var tries = 0;
    var draining: ReturnType<typeof setTimeout> | null = null;
    function drain() {
        draining = null;
        if (!queued.length) return;
        if (!host()) {
            if (tries++ < 120) draining = setTimeout(drain, 500);
            return;
        }
        var waitingToShow = queued.splice(0, queued.length);
        waitingToShow.forEach(function (args) { show.apply(null, args); });
    }

    window.NekoPowerAsk = {
        onWindowQuestion: null,
        view: view, classifyHudTier: classifyHudTier, buildDetailRef: buildDetailRef, focusChatForApproval: focusChatForApproval,
        answer: answer, waiting: waiting, render: render, receive: receive, sync: sync, rehydrate: rehydrateFromChat, shownAnswer: shownAnswer,
        word: word, SETTLE_MS: SETTLE_MS, ANSWER_MS: ANSWER_MS, RECHECK_MS: RECHECK_MS, RECHECKS: RECHECKS, RECHECK_SLOW_MS: RECHECK_SLOW_MS, READ_MS: READ_MS
    };
}
