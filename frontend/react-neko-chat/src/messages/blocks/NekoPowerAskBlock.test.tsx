import { act, fireEvent, render } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { ChatScreenVisibilityProvider, useChatScreenVisibility } from '../ChatScreenVisibility';
import CompactNekoPowerAskPrompt, {
  CompactAskOrRecommendationPrompt, NEKOPOWER_ASK_NOTICE_MS, pendingNekoPowerAsk,
} from '../../compact/prompts/CompactNekoPowerAskPrompt';
import MessageBlockView from '../MessageBlockView';
import { NEKOPOWER_ASK_SETTLE_MS, askView, useNekoPowerAskDrafts } from './NekoPowerAskBlock';
import { parseChatMessage } from '../../message-schema';
import type { ChatMessage, MessageAction } from '../../message-schema';

const LONG = `cd D:/blog && npm run build -- ${'--flag '.repeat(30)}--last`;
const permission = { kind: 'permission', id: 'q1', category: 'run_command', options: ['always', 'session', 'once', 'deny'],
  detail: { command: 'npm test' }, line: 'run the command npm test', line_cut: false };
const confirmation = { kind: 'confirmation', id: 'q2', question: 'Send it to the group?' };
const oneQuestion = { kind: 'questions', id: 'q3',
  questions: [{ id: 'theme', question: 'Which theme?', options: [{ label: 'Light', description: 'matches the logo' }, { label: 'Dark' }] }] };
const twoQuestions = { kind: 'questions', id: 'q4', questions: [
  { id: 'same', question: 'Deploy where?', options: ['Vercel', 'Not now'] },
  { id: 'same', question: 'Which tags?', options: ['a', 'b', 'Not now'], multi_select: true },
] };
const inWords = { kind: 'report', id: 'q5', question: 'Which file do I keep?', details: 'three have that name' };

function ask(question: Record<string, unknown>, over: Record<string, unknown> = {}, taskId = 'c1'): ChatMessage {
  return parseChatMessage({
    id: `nekopower-ask-${taskId}-${String(question.id)}`, role: 'system', author: 'NekoPower', time: '12:00',
    blocks: [{ type: 'nekopower_ask', taskId, questionId: String(question.id), title: 'build the site', question, state: 'pending', ...over }],
  });
}
function show(message: ChatMessage, presentation: 'card' | 'bubble' = 'card') {
  const given: Array<Record<string, unknown> | undefined> = [];
  const onAction = (_: ChatMessage, action: MessageAction) => {
    expect(action.action).toBe('nekopower_ask_answer');
    given.push(action.payload);
  };
  const view = render(<MessageBlockView block={message.blocks[0]} message={message} onAction={onAction} presentation={presentation} />);
  return { ...view, given, at: (selector: string) => view.container.querySelector(selector) as HTMLElement };
}

afterEach(() => { vi.useRealTimers(); vi.unstubAllGlobals(); });

describe('what a NekoPower commission asks, as a card of the chat', () => {
  it.each(['card', 'bubble'] as const)('shows the complete role action in a scrollable %s', presentation => {
    const question = 'plugin:notes / save\n' + JSON.stringify({ title: '海'.repeat(1600) + '-END' });
    const view = show(ask({ id: 'long', kind: 'confirmation', category: 'tool_arguments', question }, {}, 'role-action:long'), presentation);
    const details = view.at('.nekopower-ask-whole');
    expect(details.textContent).toBe(question);
    expect(details.tabIndex).toBe(0);
  });

  it('renders structured permission wording with cutMark, role, and content_to from UI locale without consuming legacy lines', () => {
    const dict: Record<string, string> = {
      'agent.ask.permissions.cutMark': ' …[中间省略，未完整显示]… ',
      'agent.ask.permissions.wordings.run_command': '运行命令 {{detail}}',
      'agent.ask.permissions.wordings.open_session': '{{by}} 启动一只{{role}}：{{detail}}',
      'agent.ask.permissions.wordings.managed_delivery_content': '交付给模型看的内容 {{detail}}',
      'agent.taskHud.roles.shadow': '副本',
    };
    vi.stubGlobal('t', (key: string) => (Object.prototype.hasOwnProperty.call(dict, key) ? dict[key] : key));

    // Cut command with subject_parts + content_to_parts + legacy lines (must ignore legacy lines).
    const cutCmd = {
      kind: 'permission',
      id: 'q8',
      category: 'run_command',
      options: ['always', 'session', 'once', 'deny'],
      wording: 'run_command',
      subject: 'curl https://a … tail',
      subject_cut: true,
      subject_parts: ['curl https://a', 'tail'],
      content_to: 'model-a … end',
      content_to_cut: true,
      content_to_parts: ['model-a', 'end'],
      line: 'run the command curl https://a ... tail · deliver content to the model model-a ... end',
      line_cut: true,
      lines: { 'zh-CN': { line: 'LEGACY LINES SHOULD BE IGNORED', line_cut: false } },
      detail: { command: 'curl https://a ... full ... tail', content_to: 'model-a ... full ... end' },
    };
    const parsedCut = askView(cutCmd);
    expect(parsedCut.line).toBe(
      '运行命令 curl https://a …[中间省略，未完整显示]… tail · 交付给模型看的内容 model-a …[中间省略，未完整显示]… end',
    );
    expect(parsedCut.lineCut).toBe(true);
    expect(parsedCut.needsWhole).toBe(true);

    // Role lookup + whitespace collapsing on by/member/into.
    const openShadow = {
      kind: 'permission',
      id: 'q8b',
      category: 'open_session',
      options: ['once', 'deny'],
      wording: 'open_session',
      subject: 'check logs',
      subject_cut: false,
      line: 'Boss starts a Copy: check logs',
      line_cut: false,
      detail: { by: '  Boss\n  Cat  ', preset: 'shadow' },
    };
    expect(askView(openShadow).line).toBe('Boss Cat 启动一只副本：check logs');

    // Literal braces and replacement tokens inside commands must remain verbatim under both raw and interpolating window.t.
    const braceCmd = {
      kind: 'permission',
      id: 'q8c',
      category: 'run_command',
      options: ['once', 'deny'],
      wording: 'run_command',
      subject: "echo '{detail}' {{by}} $&",
      subject_cut: false,
      line: "run the command echo '{detail}' {{by}} $&",
      line_cut: false,
      detail: { command: "echo '{detail}' {{by}} $&", by: 'Boss' },
    };
    const plainCmd = {
      kind: 'permission',
      id: 'q8d',
      category: 'run_command',
      options: ['once', 'deny'],
      wording: 'run_command',
      subject: 'npm test',
      subject_cut: false,
      line: 'run the command npm test',
      line_cut: false,
      detail: { command: 'npm test' },
    };
    expect(askView(braceCmd).line).toBe("运行命令 echo '{detail}' {{by}} $&");
    expect(askView(plainCmd).line).toBe('运行命令 npm test');

    // Also verify with an i18next-style window.t that performs {{var}} interpolation itself before returning.
    vi.stubGlobal('t', (key: string, opts?: Record<string, unknown>) => {
      if (!Object.prototype.hasOwnProperty.call(dict, key)) return key;
      let raw = dict[key];
      if (opts && typeof opts === 'object') {
        raw = raw.replace(/\{\{([a-zA-Z0-9_]+)\}\}/g, (m, k) => (k in opts ? String(opts[k]) : m));
      }
      return raw;
    });
    expect(askView(braceCmd).line).toBe("运行命令 echo '{detail}' {{by}} $&");
    expect(askView(plainCmd).line).toBe('运行命令 npm test');

    // Missing wording key or absent wording smoothly falls back to single-language English `line`.
    const unknownWording = {
      ...openShadow,
      wording: 'future_untranslated_wording',
    };
    expect(askView(unknownWording).line).toBe('Boss starts a Copy: check logs');
    expect(askView({ ...openShadow, wording: undefined }).line).toBe('Boss starts a Copy: check logs');
  });

  it('localizes structured Plan Approval cards and submits stable option values instead of translated labels', () => {
    const dict: Record<string, string> = {
      'agent.ask.planApproval.header': '方案审批',
      'agent.ask.planApproval.titleWithSteps': '方案审批：{{title}}（共 {{steps}} 步）',
      'agent.ask.planApproval.approveKeepLabel': '批准并保留上下文（推荐）',
      'agent.ask.planApproval.approveKeepDesc': '解除写锁并沿用当前探索上下文实施此方案。',
      'agent.ask.planApproval.approveClearLabel': '批准并清空探索上下文',
      'agent.ask.planApproval.approveClearDesc': '解除写锁并清空杂乱探索历史后干净开始实施。',
      'agent.ask.planApproval.reviseLabel': '要求修改方案',
      'agent.ask.planApproval.reviseDesc': '保持方案模式，先修改再改文件。',
    };
    vi.stubGlobal('t', (key: string) => (Object.prototype.hasOwnProperty.call(dict, key) ? dict[key] : key));

    const structuredPlan = {
      kind: 'questions',
      id: 'q-plan-struct',
      plan_approval: true,
      plan_title: '重构鉴权',
      plan_steps: 3,
      plan_path: 'plans/auth.md',
      plan_text: '# Plan\n1. Step A\n2. Step B\n3. Step C',
      header: 'Plan Approval',
      header_key: 'agent.ask.planApproval.header',
      question: 'Plan Approval: Refactor auth (3 steps)',
      question_key: 'agent.ask.planApproval.titleWithSteps',
      question_params: { title: '重构鉴权', steps: 3 },
      questions: [{
        id: 'plan_decision',
        header: 'Plan Approval',
        header_key: 'agent.ask.planApproval.header',
        question: 'Plan Approval: Refactor auth (3 steps)',
        question_key: 'agent.ask.planApproval.titleWithSteps',
        question_params: { title: '重构鉴权', steps: 3 },
        options: [
          {
            value: 'approve_keep',
            label: 'Approve and keep context (Recommended)',
            label_key: 'agent.ask.planApproval.approveKeepLabel',
            description: 'Keep context.',
            description_key: 'agent.ask.planApproval.approveKeepDesc',
            role: 'approve',
          },
          {
            value: 'approve_clear',
            label: 'Approve and clear exploration context',
            label_key: 'agent.ask.planApproval.approveClearLabel',
            description: 'Clear context.',
            description_key: 'agent.ask.planApproval.approveClearDesc',
            role: 'approve',
          },
          {
            value: 'revise',
            label: 'Request revisions',
            label_key: 'agent.ask.planApproval.reviseLabel',
            description: 'Revise first.',
            description_key: 'agent.ask.planApproval.reviseDesc',
            role: 'revise',
          },
        ],
      }],
    };

    const view = askView(structuredPlan);
    expect(view.questions[0].header).toBe('方案审批');
    expect(view.questions[0].text).toBe('方案审批：重构鉴权（共 3 步）');
    expect(view.questions[0].options.map(o => [o.value, o.label, o.description])).toEqual([
      ['approve_keep', '批准并保留上下文（推荐）', '解除写锁并沿用当前探索上下文实施此方案。'],
      ['approve_clear', '批准并清空探索上下文', '解除写锁并清空杂乱探索历史后干净开始实施。'],
      ['revise', '要求修改方案', '保持方案模式，先修改再改文件。'],
    ]);

    const shown = show(ask(structuredPlan), 'card');
    expect(shown.at('.nekopower-ask-line').textContent).toBe('方案审批：重构鉴权（共 3 步）');
    const keepBtn = shown.at('[data-option="approve_keep"]');
    expect(keepBtn.textContent).toContain('批准并保留上下文（推荐）');
    expect(keepBtn.textContent).toContain('解除写锁并沿用当前探索上下文实施此方案。');
    fireEvent.click(keepBtn);
    expect(shown.given).toEqual([{ taskId: 'c1', questionId: 'q-plan-struct', selected: { 0: ['approve_keep'] }, text: '' }]);
    shown.unmount();

    // Missing plan_text still enables revise option matched purely via `value: 'revise'` (without `role`).
    const valueOnlyRevise = show(ask({
      ...structuredPlan,
      id: 'q-plan-empty-val',
      plan_text: '',
      questions: [{
        ...structuredPlan.questions[0],
        options: structuredPlan.questions[0].options.map(({ role: _role, ...rest }) => rest),
      }],
    }), 'card');
    expect((valueOnlyRevise.at('[data-option="approve_keep"]') as HTMLButtonElement).disabled).toBe(true);
    expect((valueOnlyRevise.at('[data-option="approve_clear"]') as HTMLButtonElement).disabled).toBe(true);
    const reviseBtn = valueOnlyRevise.at('[data-option="revise"]') as HTMLButtonElement;
    expect(reviseBtn.disabled).toBe(false);
    fireEvent.click(reviseBtn);
    expect(valueOnlyRevise.given).toEqual([{ taskId: 'c1', questionId: 'q-plan-empty-val', selected: { 0: ['revise'] }, text: '' }]);
    valueOnlyRevise.unmount();
  });

  it('resolves title_key and question_key via frontend i18n with interpolation params', () => {
    const dict: Record<string, (p?: Record<string, unknown>) => string> = {
      'agent.ask.enableNekoPowerTitle': () => '打开喵能力',
      'agent.ask.enableNekoPowerQuestion': (p) => `${String(p?.name ?? '')}想打开喵能力，同意吗？`,
    };
    vi.stubGlobal('t', (key: string, params?: Record<string, unknown>) => (dict[key] ? dict[key](params) : key));
    const localizedConfirmation = {
      kind: 'confirmation',
      id: 'enable-1',
      title_key: 'agent.ask.enableNekoPowerTitle',
      question: 'Lan wants to switch NekoPower on.',
      question_key: 'agent.ask.enableNekoPowerQuestion',
      question_params: { name: 'Lan' },
    };
    expect(askView(localizedConfirmation).line).toBe('Lan想打开喵能力，同意吗？');
    const { at } = show(ask(localizedConfirmation, { title: 'Switch NekoPower on' }));
    expect(at('.nekopower-ask-head span').textContent).toBe('打开喵能力');
    expect(at('.nekopower-ask-line').textContent).toBe('Lan想打开喵能力，同意吗？');
  });

  it('reads the kinds of question, and when all of what it would do has to be opened first', () => {
    expect([permission, confirmation, oneQuestion, inWords].map(question => askView(question).shape))
      .toEqual(['permission', 'confirmation', 'questions', 'words']);
    expect(askView(permission).needsWhole).toBe(false);
    // Too long to read at a glance, more than one line, or cut in the line that says it.
    expect(askView({ ...permission, detail: { command: LONG } }).needsWhole).toBe(true);
    expect(askView({ ...permission, detail: { command: 'a\nb' } }).needsWhole).toBe(true);
    expect(askView({ ...permission, line_cut: true }).needsWhole).toBe(true);
    // By where each question stands: the model gave both the same id.
    expect(askView(twoQuestions).questions.map(item => [item.id, item.multi])).toEqual([['0', false], ['1', true]]);
    expect(askView(inWords).line).toBe('Which file do I keep? three have that name');
  });

  it('approves with a button, taking a sentence along and never the sentence alone', () => {
    const { given, at } = show(ask(permission));
    expect(at('.nekopower-ask-line').textContent).toBe('run the command npm test');
    expect([...at('.nekopower-ask').querySelectorAll('[data-choice]')].map(node => node.getAttribute('data-choice')))
      .toEqual(['always', 'session', 'once', 'deny']);
    fireEvent.change(at('[data-ask-input]'), { target: { value: 'use pnpm' } });
    // Words alone would be read as a refusal: there is no button for them, and Enter sends nothing.
    expect(at('[data-ask-send]')).toBeNull();
    fireEvent.submit(at('.nekopower-ask-say'));
    expect(given).toEqual([]);
    fireEvent.click(at('[data-choice="deny"]'));
    expect(given).toEqual([{ taskId: 'c1', questionId: 'q1', choice: 'deny', note: 'use pnpm' }]);
  });

  it('offers an approval that holds for more than this once only with all of the command in view', () => {
    const { at, given } = show(ask({ ...permission, detail: { command: LONG }, line: 'run the command cd D:/blog … --flag', line_cut: true }));
    const choices = () => [...at('.nekopower-ask').querySelectorAll('[data-choice]')].map(node => node.getAttribute('data-choice'));
    expect(choices()).toEqual(['once', 'deny']);
    expect(at('.nekopower-ask-whole')).toBeNull();
    expect(at('.nekopower-ask-hint')).toBeTruthy();
    fireEvent.click(at('[data-ask-whole]'));
    expect(at('.nekopower-ask-whole').textContent).toBe(LONG);
    expect(choices()).toEqual(['always', 'session', 'once', 'deny']);
    expect(at('.nekopower-ask-hint')).toBeNull();
    fireEvent.click(at('[data-choice="always"]'));
    expect(given[0]).toMatchObject({ choice: 'always' });
  });

  it('shows the packages a plugin locks whole from the start, as "once" installs every one of them', () => {
    const packages = Array.from({ length: 60 }, (_, index) => `pkg${index} 1.0`).join(', ');
    const deps = { kind: 'permission', id: 'q6', category: 'plugin_dependencies', options: ['once', 'deny'],
      detail: { tool: 'plugin_run', title: `weather_now: ${packages}` }, line: 'install these Python packages … pkg59 1.0', line_cut: true };
    const { at } = show(ask(deps));
    expect(at('.nekopower-ask-whole').textContent).toBe(`weather_now: ${packages}`);
    // Any other approval whose line is cut stays folded until it is opened.
    const other = show(ask({ ...permission, id: 'q7', detail: { command: LONG }, line: 'run the command cd D:/blog … --flag', line_cut: true }));
    expect(other.at('.nekopower-ask-whole')).toBeNull();
  });

  it('asks for the command to be opened above the composer, where its line is clamped, though it is whole on the card', () => {
    const uncut = { ...permission, detail: { command: LONG }, line: `run the command ${LONG}`, line_cut: false };
    const choices = (view: ReturnType<typeof show>) => [...view.container.querySelectorAll('[data-choice]')].map(node => node.getAttribute('data-choice'));
    const card = show(ask(uncut));
    expect(choices(card)).toEqual(['always', 'session', 'once', 'deny']);
    expect(card.at('[data-ask-whole]')).toBeNull();
    card.unmount();
    const bubble = show(ask(uncut), 'bubble');
    expect(choices(bubble)).toEqual(['once', 'deny']);
    fireEvent.click(bubble.at('[data-ask-whole]'));
    expect(choices(bubble)).toEqual(['always', 'session', 'once', 'deny']);
  });

  it('opens what a line left out of a request that names no command, and offers no wider approval where it cannot', () => {
    const handed = { kind: 'permission', id: 'q8', category: 'open_session', options: ['always', 'session', 'once', 'deny'],
      detail: { tool: 'hand_over', title: 'a very long title that the line cut' }, line: 'start another familiar: a very … cut', line_cut: true };
    const choices = (view: ReturnType<typeof show>) => [...view.container.querySelectorAll('[data-choice]')].map(node => node.getAttribute('data-choice'));
    const card = show(ask(handed));
    expect(choices(card)).toEqual(['once', 'deny']);
    fireEvent.click(card.at('[data-ask-whole]'));
    expect(card.at('.nekopower-ask-whole').textContent).toBe('a very long title that the line cut');
    expect(choices(card)).toEqual(['always', 'session', 'once', 'deny']);
    card.unmount();
    const bare = show(ask({ ...handed, detail: {} }));
    expect(choices(bare)).toEqual(['once', 'deny']);
    expect(bare.at('[data-ask-whole]')).toBeNull();
    expect(bare.at('.nekopower-ask-hint').textContent).toContain('NekoPower window');
    bare.unmount();
    // Above the composer as well, where the line is clamped besides.
    const floating = show(ask({ ...handed, detail: {} }), 'bubble');
    expect(choices(floating)).toEqual(['once', 'deny']);
    expect(floating.at('[data-ask-whole]')).toBeNull();
  });

  it('leaves out the line for a sentence where nothing could take one', () => {
    const { at } = show(ask(permission, { noNote: true }));
    expect(at('[data-ask-input]')).toBeNull();
    expect(at('[data-choice="once"]')).toBeTruthy();
  });

  it.each(['card', 'bubble'] as const)('limits a role action to the two explicit buttons (%s)', presentation => {
    const { given, at } = show(ask(confirmation, {}, 'role-action:q2'), presentation);
    expect(at('[data-ask-input]')).toBeNull();
    fireEvent.click(at('[data-confirm="yes"]'));
    fireEvent.click(at('[data-confirm="no"]'));
    expect(given.map(each => each?.choice)).toEqual(['yes', 'no']);
  });

  it('answers a plugin that wants confirmation with yes or no, or in words', () => {
    const { given, at } = show(ask(confirmation));
    fireEvent.click(at('[data-confirm="yes"]'));
    fireEvent.change(at('[data-ask-input]'), { target: { value: 'only the first two' } });
    fireEvent.click(at('[data-confirm="no"]'));
    fireEvent.click(at('[data-ask-send]'));
    expect(given.map(each => [each?.choice, each?.text])).toEqual([['yes', ''], ['no', 'only the first two'], [undefined, 'only the first two']]);
  });

  it('answers one question that offers one pick by pressing it, and several by picking then sending', () => {
    const quick = show(ask(oneQuestion));
    expect(quick.at('[data-option="Light"]').textContent).toContain('matches the logo');
    fireEvent.click(quick.at('[data-option="Dark"]'));
    expect(quick.given).toEqual([{ taskId: 'c1', questionId: 'q3', selected: { 0: ['Dark'] }, text: '' }]);
    quick.unmount();

    const { given, at } = show(ask(twoQuestions));
    const option = (question: string, label: string) => at(`[data-question="${question}"] [data-option="${label}"]`);
    expect((at('[data-ask-send]') as HTMLButtonElement).disabled).toBe(true);
    fireEvent.click(option('0', 'Vercel'));
    fireEvent.click(option('0', 'Not now'));
    fireEvent.click(option('1', 'a'));
    fireEvent.click(option('1', 'Not now'));
    fireEvent.click(option('1', 'a'));
    expect(given).toEqual([]);
    expect(option('0', 'Not now').getAttribute('aria-pressed')).toBe('true');
    expect(option('0', 'Vercel').getAttribute('aria-pressed')).toBe('false');
    fireEvent.click(at('[data-ask-send]'));
    expect(given).toEqual([{ taskId: 'c1', questionId: 'q4', selected: { 0: ['Not now'], 1: ['Not now'] }, text: '' }]);
  });

  it('shows what is asked where the questions offer nothing to pick', () => {
    const plain = { kind: 'questions', id: 'q6', questions: [{ id: 'a', question: 'Which folder holds the photos?' }, { id: 'b', question: 'And the videos?' }] };
    const { at, given, container } = show(ask(plain));
    expect([...container.querySelectorAll('.nekopower-ask-line')].map(line => line.textContent))
      .toEqual(['1. Which folder holds the photos?', '2. And the videos?']);
    expect(at('[data-option]')).toBeNull();
    fireEvent.change(at('[data-ask-input]'), { target: { value: 'D:/Camera for both' } });
    fireEvent.click(at('[data-ask-send]'));
    expect(given).toEqual([{ taskId: 'c1', questionId: 'q6', text: 'D:/Camera for both' }]);
  });

  it('says how the answer fared, and takes no more once it is given or the question is over', () => {
    const sending = show(ask(permission, { state: 'sending' }));
    expect((sending.at('[data-choice="once"]') as HTMLButtonElement).disabled).toBe(true);
    fireEvent.click(sending.at('[data-choice="once"]'));
    expect(sending.given).toEqual([]);
    sending.unmount();

    const answered = show(ask(permission, { state: 'answered', answer: 'Just this once', notice: 'The sentence you added was not delivered.' }));
    expect(answered.at('[data-choice]')).toBeNull();
    expect(answered.at('[data-ask-input]')).toBeNull();
    expect(answered.at('.nekopower-ask-result').textContent).toBe('Answered: Just this once');
    expect(answered.at('.nekopower-ask-notice').textContent).toBe('The sentence you added was not delivered.');
    answered.unmount();

    const closed = show(ask(oneQuestion, { state: 'closed' }));
    expect(closed.at('[data-option]')).toBeNull();
    expect(closed.at('.nekopower-ask-result').textContent).toBe('This question is over');
    closed.unmount();
    // Why it is over is said in its place, where there is something to say.
    const late = show(ask(oneQuestion, { state: 'closed', notice: 'Not delivered' }));
    expect(late.at('.nekopower-ask-result')).toBeNull();
    expect(late.at('.nekopower-ask-notice').textContent).toBe('Not delivered');
  });

  it('is not answered from a page that only shows it', () => {
    const message = ask(confirmation);
    const pressed = vi.fn();
    const view = render(<MessageBlockView block={message.blocks[0]} message={message} onAction={pressed} interactive={false} />);
    fireEvent.click(view.container.querySelector('[data-confirm="yes"]')!);
    expect(pressed).not.toHaveBeenCalled();
  });
});

describe('the question above the composer of the compact chat', () => {
  const other = parseChatMessage({ id: 'm1', role: 'assistant', author: 'Neko', time: '12:00', blocks: [{ type: 'text', text: 'hello' }] });

  it('is the latest one still to be answered', () => {
    const first = ask(permission);
    const second = ask(confirmation, {}, 'c2');
    expect(pendingNekoPowerAsk([other])).toBeNull();
    expect(pendingNekoPowerAsk([first, other, second])?.message.id).toBe(second.id);
    expect(pendingNekoPowerAsk([first, ask(confirmation, { state: 'answered' }, 'c2'), other])?.message.id).toBe(first.id);
    expect(pendingNekoPowerAsk([ask(permission, { state: 'closed' })])).toBeNull();
    // One whose answer is on its way stays where it is until that is in.
    expect(pendingNekoPowerAsk([ask(permission, { state: 'sending' })])?.block.state).toBe('sending');
  });

  it('holds the buttons of the next question back as well when there was a moment with none in between', () => {
    vi.useFakeTimers();
    const within = (messages: ChatMessage[]) => (
      <ChatScreenVisibilityProvider messages={messages}>
        <CompactAskOrRecommendationPrompt messages={messages} />
      </ChatScreenVisibilityProvider>
    );
    const view = render(within([ask(permission)]));
    const once = () => view.container.querySelector('[data-choice="once"]') as HTMLButtonElement;
    expect(once().disabled).toBe(false);
    // Answered: nothing floats. Then the task asks the next thing.
    view.rerender(within([ask(permission, { state: 'answered' })]));
    expect(view.container.querySelector('#compact-nekopower-ask-prompt')).toBeNull();
    view.rerender(within([ask(permission, { state: 'answered' }), ask({ ...permission, id: 'q9' })]));
    expect(once().disabled).toBe(true);
    act(() => { vi.advanceTimersByTime(NEKOPOWER_ASK_SETTLE_MS); });
    expect(once().disabled).toBe(false);
  });

  it('keeps what there is to say of an answer in view for a while, where there is no list of messages to read it in', () => {
    vi.useFakeTimers();
    const within = (messages: ChatMessage[]) => (
      <ChatScreenVisibilityProvider messages={messages}>
        <CompactAskOrRecommendationPrompt messages={messages} />
      </ChatScreenVisibilityProvider>
    );
    const floating = () => view.container.querySelector('#compact-nekopower-ask-prompt');
    const view = render(within([ask(permission)]));
    // Taken, but the sentence added to it was not: said, with nothing left to press.
    view.rerender(within([ask(permission, { state: 'answered', answer: 'Just this once', notice: 'The sentence you added was not delivered.' })]));
    expect(floating()?.textContent).toContain('The sentence you added was not delivered.');
    expect(floating()?.querySelector('[data-choice]')).toBeNull();
    act(() => { vi.advanceTimersByTime(NEKOPOWER_ASK_NOTICE_MS - 100); });
    expect(floating()).toBeTruthy();
    act(() => { vi.advanceTimersByTime(200); });
    expect(floating()).toBeNull();

    // Too late: said as well. The next question takes its place at once.
    view.rerender(within([ask({ ...permission, id: 'q7' })]));
    view.rerender(within([ask({ ...permission, id: 'q7' }, { state: 'closed', notice: 'Not delivered' })]));
    expect(floating()?.textContent).toContain('Not delivered');
    view.rerender(within([ask({ ...permission, id: 'q7' }, { state: 'closed', notice: 'Not delivered' }), ask(confirmation)]));
    expect(floating()?.textContent).not.toContain('Not delivered');
    expect(floating()?.querySelector('[data-confirm="yes"]')).toBeTruthy();

    // Answered with nothing to say of it: gone at once, as before.
    view.rerender(within([ask(confirmation, { state: 'answered', answer: 'Yes' })]));
    expect(floating()).toBeNull();
  });

  it('keeps what was typed and picked for a question that gives way to another and comes back', () => {
    const within = (messages: ChatMessage[]) => (
      <ChatScreenVisibilityProvider messages={messages}>
        <CompactAskOrRecommendationPrompt messages={messages} />
      </ChatScreenVisibilityProvider>
    );
    const first = ask(twoQuestions, {}, 'd1');
    const view = render(within([first]));
    const at = (selector: string) => view.container.querySelector(selector) as HTMLElement;
    fireEvent.click(at('[data-question="1"] [data-option="b"]'));
    fireEvent.change(at('[data-ask-input]'), { target: { value: 'half a sentence' } });
    // Another task asks: its question floats instead, with nothing of the first one's in it.
    view.rerender(within([first, ask(inWords, {}, 'd2')]));
    expect((at('[data-ask-input]') as HTMLInputElement).value).toBe('');
    // Answered: the first one is back, as it was left.
    view.rerender(within([first, ask(inWords, { state: 'answered', answer: 'x' }, 'd2')]));
    expect((at('[data-ask-input]') as HTMLInputElement).value).toBe('half a sentence');
    expect(at('[data-question="1"] [data-option="b"]').getAttribute('aria-pressed')).toBe('true');
    // Sent, and another one's floats before the answer is back. The answer is not taken (it
    // failed), and the question waits again: with what was put into it.
    view.rerender(within([ask(twoQuestions, { state: 'sending' }, 'd1')]));
    view.rerender(within([ask(twoQuestions, { state: 'sending' }, 'd1'), ask(inWords, {}, 'd3')]));
    view.rerender(within([first, ask(inWords, { state: 'answered', answer: 'x' }, 'd3')]));
    expect((at('[data-ask-input]') as HTMLInputElement).value).toBe('half a sentence');
    expect(at('[data-question="1"] [data-option="b"]').getAttribute('aria-pressed')).toBe('true');
    // Once it is over (its card among the messages says so), nothing of it is kept for a card that is drawn again.
    view.rerender(within([]));
    show(ask(twoQuestions, { state: 'closed' }, 'd1')).unmount();
    view.rerender(within([first]));
    expect((at('[data-ask-input]') as HTMLInputElement).value).toBe('');
    expect(at('[data-question="1"] [data-option="b"]').getAttribute('aria-pressed')).toBe('false');
  });

  it('lets go of what was typed for a question that is over without its card being drawn so, or whose chat was emptied', () => {
    // The chat, which holds the messages: it says which questions are left.
    function Chat({ messages }: { messages: ChatMessage[] }) {
      useNekoPowerAskDrafts(messages);
      return (
        <ChatScreenVisibilityProvider messages={messages}>
          <CompactAskOrRecommendationPrompt messages={messages} />
        </ChatScreenVisibilityProvider>
      );
    }
    const first = ask(twoQuestions, {}, 'e1');
    const view = render(<Chat messages={[first]} />);
    const input = () => view.container.querySelector('[data-ask-input]') as HTMLInputElement;
    const type = (value: string) => fireEvent.change(input(), { target: { value } });
    // While it waits, giving way to another one and coming back keeps what was put into it.
    type('half a sentence');
    // Pushed out of the chat by newer messages while it still waits (the chat keeps its latest),
    // and put back: as it was left.
    const newer = ask(inWords, { state: 'answered', answer: 'x' }, 'e9');
    view.rerender(<Chat messages={[newer]} />);
    view.rerender(<Chat messages={[newer, first]} />);
    expect(input().value).toBe('half a sentence');
    view.rerender(<Chat messages={[first, ask(inWords, {}, 'e2')]} />);
    view.rerender(<Chat messages={[first, ask(inWords, { state: 'answered', answer: 'x' }, 'e2')]} />);
    expect(input().value).toBe('half a sentence');
    // The same while its answer is on its way, which then is not taken.
    view.rerender(<Chat messages={[ask(twoQuestions, { state: 'sending' }, 'e1')]} />);
    view.rerender(<Chat messages={[ask(twoQuestions, { state: 'sending' }, 'e1'), ask(inWords, {}, 'e3')]} />);
    view.rerender(<Chat messages={[first, ask(inWords, { state: 'answered', answer: 'x' }, 'e3')]} />);
    expect(input().value).toBe('half a sentence');
    // Sent and taken: above the composer its card is taken away without being drawn as answered.
    view.rerender(<Chat messages={[ask(twoQuestions, { state: 'sending' }, 'e1')]} />);
    view.rerender(<Chat messages={[ask(twoQuestions, { state: 'answered', answer: 'x' }, 'e1')]} />);
    expect(view.container.querySelector('#compact-nekopower-ask-prompt')).toBeNull();
    view.rerender(<Chat messages={[first]} />);
    expect(input().value).toBe('');
    type('half a sentence');
    // Over (taken back, answered elsewhere) with nothing to say of it: above the composer its card
    // is taken away and never drawn as closed.
    view.rerender(<Chat messages={[ask(twoQuestions, { state: 'closed' }, 'e1')]} />);
    expect(view.container.querySelector('#compact-nekopower-ask-prompt')).toBeNull();
    view.rerender(<Chat messages={[first]} />);
    expect(input().value).toBe('');
    // The chat emptied: the same.
    type('once more');
    view.rerender(<Chat messages={[]} />);
    view.rerender(<Chat messages={[first]} />);
    expect(input().value).toBe('');
    // But not of one whose answer is on its way as the chat is emptied: its card is put back, and
    // where the answer is not taken the question waits again as it was left.
    type('on its way');
    view.rerender(<Chat messages={[ask(twoQuestions, { state: 'sending' }, 'e1')]} />);
    view.rerender(<Chat messages={[]} />);
    view.rerender(<Chat messages={[first]} />);
    expect(input().value).toBe('on its way');
  });

  it('does not send what is half typed with the Enter that picks a word being composed', () => {
    const shown = show(ask(inWords));
    const input = shown.at('[data-ask-input]');
    fireEvent.change(input, { target: { value: '最新的' } });
    // The Enter of an input method: kept from the form (which would send on it), however the browser says so.
    expect(fireEvent.keyDown(input, { key: 'Enter', isComposing: true })).toBe(false);
    expect(fireEvent.keyDown(input, { key: 'Enter', keyCode: 229 })).toBe(false);
    fireEvent.compositionStart(input);
    expect(fireEvent.keyDown(input, { key: 'Enter' })).toBe(false);
    fireEvent.submit(input.closest('form') as HTMLFormElement);
    expect(shown.given).toEqual([]);
    // Once the word is in, Enter is the form's again.
    fireEvent.compositionEnd(input);
    expect(fireEvent.keyDown(input, { key: 'Enter' })).toBe(true);
    fireEvent.submit(input.closest('form') as HTMLFormElement);
    expect(shown.given.length).toBe(1);
    // Nor is it kept from sending for good where the end of a word is never told: the line was left.
    fireEvent.compositionStart(input);
    fireEvent.blur(input);
    fireEvent.submit(input.closest('form') as HTMLFormElement);
    expect(shown.given.length).toBe(2);
  });

  it('says which folder a command is to be run in, where it names one', () => {
    const elsewhere = { ...permission, detail: { command: 'rm -rf dist', cwd: 'D:/another/project' } };
    for (const presentation of ['card', 'bubble'] as const) {
      const shown = show(ask(elsewhere), presentation);
      expect(shown.at('[data-ask-cwd]').textContent).toContain('D:/another/project');
      shown.unmount();
    }
    // None where the command names none, nor for what is no approval.
    const plain = show(ask(permission));
    expect(plain.at('[data-ask-cwd]')).toBeNull();
    plain.unmount();
    expect(show(ask({ ...confirmation, detail: { cwd: 'D:/x' } })).at('[data-ask-cwd]')).toBeNull();
  });

  it('draws what an approval is asked for whole above the composer where nothing there opens all of it', () => {
    const line = (question: Record<string, unknown>) => {
      const shown = show(ask(question), 'bubble');
      const name = shown.at('.nekopower-ask-line').className;
      shown.unmount();
      return name;
    };
    expect(line(permission)).toContain('nekopower-ask-line-whole');
    // Kept short where all of it can be opened first, and what is no approval.
    expect(line({ ...permission, detail: { command: 'x'.repeat(200) } })).not.toContain('nekopower-ask-line-whole');
    expect(line(confirmation)).not.toContain('nekopower-ask-line-whole');
    // Cut by the host, with nothing here to open all of it by: what there is, is not cut again.
    expect(line({ ...permission, detail: {}, line: 'run the command npm te…', line_cut: true })).toContain('nekopower-ask-line-whole');
  });

  it('does not float a question the screen hides, and keeps nothing else from being shown for it', () => {
    function Clear() {
      const { clearScreen } = useChatScreenVisibility();
      return <button data-clear="true" onClick={clearScreen}>clear</button>;
    }
    const messages = [ask(permission)];
    const view = render(
      <ChatScreenVisibilityProvider messages={messages}>
        <Clear />
        <CompactAskOrRecommendationPrompt messages={messages} />
      </ChatScreenVisibilityProvider>,
    );
    expect(view.container.querySelector('#compact-nekopower-ask-prompt')).toBeTruthy();
    fireEvent.click(view.container.querySelector('[data-clear]')!);
    // The screen was cleared: the question is not brought back above the composer.
    expect(view.container.querySelector('#compact-nekopower-ask-prompt')).toBeNull();
  });

  it('holds its buttons back for a moment when another question takes the place of the one shown', () => {
    vi.useFakeTimers();
    const given: unknown[] = [];
    const onAction = (_: ChatMessage, action: MessageAction) => given.push(action.payload);
    const first = ask(permission);
    const view = render(<CompactNekoPowerAskPrompt messages={[first]} onAction={onAction} />);
    const once = () => view.container.querySelector('[data-choice="once"]') as HTMLButtonElement;
    // The first one shown is answered at once.
    expect(once().disabled).toBe(false);
    expect(view.container.querySelector('#compact-nekopower-ask-prompt')?.getAttribute('data-compact-hit-region')).toBe('true');
    const next = ask({ ...permission, id: 'q9', line: 'run the command rm -rf dist' });
    view.rerender(<CompactNekoPowerAskPrompt messages={[ask(permission, { state: 'answered' }), next]} onAction={onAction} />);
    expect(view.container.querySelector('.nekopower-ask-line')?.textContent).toBe('run the command rm -rf dist');
    // The press that was on its way to the last question does not approve this one.
    expect(once().disabled).toBe(true);
    fireEvent.click(once());
    expect(given).toEqual([]);
    act(() => { vi.advanceTimersByTime(NEKOPOWER_ASK_SETTLE_MS); });
    expect(once().disabled).toBe(false);
    fireEvent.click(once());
    expect(given).toEqual([{ taskId: 'c1', questionId: 'q9', choice: 'once', note: '' }]);
    view.rerender(<CompactNekoPowerAskPrompt messages={[other]} onAction={onAction} />);
    expect(view.container.querySelector('#compact-nekopower-ask-prompt')).toBeNull();
  });

  it('shows full plan_text by default before approval and disables options when collapsed', () => {
    const planAsk = {
      kind: 'questions',
      id: 'q-plan',
      plan_approval: true,
      plan_path: 'plans/refactor.md',
      plan_summary: 'Approve this plan?',
      plan_text: '# Refactor Plan\n1. Split module\n2. Add tests',
      questions: [{ id: '0', question: 'Approve this plan?\n\n# Refactor Plan\n1. Split module\n2. Add tests', options: ['Approve', 'Cancel'] }],
    };
    for (const presentation of ['card', 'bubble'] as const) {
      const shown = show(ask(planAsk), presentation);
      expect(shown.at('[data-ask-plan-path]').textContent).toBe('plans/refactor.md');
      // Pending plan approval shows complete plan text immediately by default.
      expect(shown.at('[data-ask-plan-text]').textContent).toContain('# Refactor Plan');
      expect((shown.at('[data-option="Approve"]') as HTMLButtonElement).disabled).toBe(false);
      // Collapsing hides plan text and blocks approval buttons until expanded again.
      fireEvent.click(shown.at('[data-ask-plan="toggle"]'));
      expect(shown.at('[data-ask-plan-text]')).toBeNull();
      expect((shown.at('[data-option="Approve"]') as HTMLButtonElement).disabled).toBe(true);
      fireEvent.click(shown.at('[data-ask-plan="toggle"]'));
      expect(shown.at('[data-ask-plan-text]').textContent).toContain('# Refactor Plan');
      expect((shown.at('[data-option="Approve"]') as HTMLButtonElement).disabled).toBe(false);
      shown.unmount();
    }
    // Answered historical cards collapse plan_text by default while remaining inspectable on toggle.
    const answered = show(ask(planAsk, { state: 'answered', answer: 'Approve' }));
    expect(answered.at('[data-ask-plan-text]')).toBeNull();
    fireEvent.click(answered.at('[data-ask-plan="toggle"]'));
    expect(answered.at('[data-ask-plan-text]').textContent).toContain('Split module');
    answered.unmount();

    // Missing plan_text on plan_approval blocks approval & free-text send while keeping revise answerable.
    const missingPlan = show(
      ask({
        kind: 'questions',
        id: 'q-plan-empty',
        plan_approval: true,
        plan_path: 'plans/missing.md',
        plan_summary: 'Approve missing plan?',
        plan_text: '',
        questions: [{
          id: '0',
          question: 'Approve missing plan?',
          options: [
            { label: 'Approve', description: 'Run plan', role: 'approve' },
            { label: 'Revise', description: 'Ask for changes', role: 'revise' },
          ],
        }],
      }),
      'card',
    );
    expect((missingPlan.at('[data-option="Approve"]') as HTMLButtonElement).disabled).toBe(true);
    expect((missingPlan.at('[data-ask-input]') as HTMLInputElement).disabled).toBe(true);
    const reviseBtn = missingPlan.at('[data-option="Revise"]') as HTMLButtonElement;
    expect(reviseBtn.disabled).toBe(false);
    fireEvent.click(reviseBtn);
    expect(missingPlan.given).toHaveLength(1);
    expect(missingPlan.given[0]?.selected).toEqual({ '0': ['Revise'] });
    missingPlan.unmount();
  });

  it('requires full cron_schedule payload to stay open before offering once approval in card and bubble modes', () => {
    const cronAsk = {
      kind: 'permission',
      id: 'q-cron',
      category: 'cron_schedule',
      options: ['once', 'deny'],
      line: 'Manage scheduled tasks: create "Daily" ...',
      line_cut: true,
      detail: {
        tool: 'cron',
        title: 'create "Daily"',
        command: 'action: create\nname: Daily\nprompt: Hidden middle payload here',
      },
    };
    for (const presentation of ['card', 'bubble'] as const) {
      const shown = show(ask(cronAsk), presentation);
      // Full bound cron spec is expanded by default before once can be clicked.
      expect(shown.at('.nekopower-ask-whole').textContent).toContain('Hidden middle payload here');
      expect(shown.at('[data-choice="once"]')).not.toBeNull();
      // Collapsing hides the once approval button while keeping deny available.
      fireEvent.click(shown.at('[data-ask-whole="toggle"]'));
      expect(shown.at('.nekopower-ask-whole')).toBeNull();
      expect(shown.at('[data-choice="once"]')).toBeNull();
      expect(shown.at('[data-choice="deny"]')).not.toBeNull();
      // Re-opening restores once approval.
      fireEvent.click(shown.at('[data-ask-whole="toggle"]'));
      expect(shown.at('.nekopower-ask-whole').textContent).toContain('Hidden middle payload here');
      expect(shown.at('[data-choice="once"]')).not.toBeNull();
      shown.unmount();
    }
    // Fail-closed: if detail.command is missing, once is never offered.
    const missing = show(ask({ ...cronAsk, detail: { tool: 'cron', title: 'create' } }), 'card');
    expect(missing.at('[data-choice="once"]')).toBeNull();
    expect(missing.at('[data-choice="deny"]')).not.toBeNull();
    missing.unmount();
  });

  it('renders setting_change warnings, default-expanded persona diffs, compact hit regions, and strips always', () => {
    const dict: Record<string, (p?: Record<string, unknown>) => string> = {
      'agent.ask.settings.title': () => 'Change setting',
      'agent.ask.settings.settingKeys.character.persona_preset': () => 'Persona preset',
      'agent.ask.settings.uiLocations.character_editor': () => 'Character Card Manager',
      'agent.ask.settings.conflicts.custom_prompt_conflicts_with_preset': (p) =>
        `Conflicts with custom prompt; edit in ${String(p?.location ?? '')}`,
      'agent.ask.settings.conflicts.proactive_main_switch_off': () =>
        'Proactive Chat is currently turned off.',
    };
    vi.stubGlobal('t', (key: string, params?: Record<string, unknown>) => (dict[key] ? dict[key](params) : key));

    const personaSettingAsk = {
      kind: 'permission',
      id: 'q-setting-1',
      category: 'self_persona',
      title_key: 'agent.ask.settings.title',
      choices: ['always', 'session', 'once', 'deny'],
      question: 'Switch persona preset to Energetic?',
      detail: {
        setting_change: {
          setting_key: 'character.persona_preset',
          risk: 'persona',
          via: 'tool',
          target_name: 'Lan',
          restarts_session: true,
          clears_recent_history: true,
          conflict_warnings: [
            { code: 'custom_prompt_conflicts_with_preset', ui_location_id: 'character_editor' },
            { code: 'proactive_main_switch_off' },
          ],
          diffs: [
            { field: 'character.persona_preset', before: 'line 1\nline 2', after: 'energetic\npreset' },
          ],
        },
      },
    };

    const parsed = askView(personaSettingAsk);
    expect(parsed.shape).toBe('permission');
    expect(parsed.options).toEqual(['once', 'deny']);
    expect(parsed.line).toBe('Persona preset · Lan: line 1\nline 2 → energetic\npreset');
    expect(parsed.settingChange?.isPersona).toBe(true);

    for (const presentation of ['card', 'bubble'] as const) {
      const shown = show(ask(personaSettingAsk, {}, 'self-settings:Lan:q-setting-1'), presentation);
      expect(shown.at('.nekopower-ask-head span').textContent).toBe('Change setting');
      // Structured setting cards omit the duplicate raw question.line paragraph above the card.
      expect(shown.container.querySelector('.nekopower-ask-line')).toBeNull();
      expect(shown.at('.nekopower-ask-setting-key').textContent).toBe('Persona preset · Lan');
      expect([...shown.container.querySelectorAll('[data-choice]')].map(n => n.getAttribute('data-choice')))
        .toEqual(['once', 'deny']);
      // Warning banners rendered for conflict_warnings, restarts_session, and clears_recent_history.
      expect(shown.at('[data-setting-warning="custom_prompt_conflicts_with_preset"]').textContent)
        .toContain('Character Card Manager');
      expect(shown.at('[data-setting-warning="proactive_main_switch_off"]').textContent)
        .toContain('Proactive Chat is currently turned off.');
      expect(shown.at('[data-setting-warning="restarts_session"]')).toBeTruthy();
      expect(shown.at('[data-setting-warning="clears_recent_history"]')).toBeTruthy();
      // Persona diffs are expanded by default, preserve newlines, and collapse via toggle button.
      expect(shown.at('[data-ask-setting-diffs]')).toBeTruthy();
      expect(shown.at('[data-setting-diff-before] code').textContent).toBe('line 1\nline 2');
      expect(shown.at('[data-setting-diff-after] code').textContent).toBe('energetic\npreset');
      const toggle = shown.at('[data-ask-setting-diff="toggle"]');
      expect(toggle).toBeTruthy();
      if (presentation === 'bubble') {
        expect(toggle.getAttribute('data-compact-hit-region')).toBe('true');
      }
      fireEvent.click(toggle);
      expect(shown.at('[data-ask-setting-diffs]')).toBeNull();
      fireEvent.click(toggle);
      expect(shown.at('[data-ask-setting-diffs]')).toBeTruthy();
      // Self-settings cards must never render familiar CommissionDetail links (which would 404).
      expect(shown.container.querySelector('[data-ask-open-detail]')).toBeNull();
      shown.unmount();
    }

    // Long non-persona diff stays expanded by default whenever an approve choice is offered,
    // and can still be collapsed/re-expanded manually; deny-only long diffs collapse by default.
    const longSettingAsk = {
      kind: 'permission',
      id: 'q-setting-long',
      category: 'self_setting',
      options: [],
      choices: ['once', 'deny'],
      line: 'Update voice setting?',
      detail: {
        setting_change: {
          setting_key: 'character.voice_id',
          risk: 'medium',
          via: 'tool',
          restarts_session: true,
          clears_recent_history: false,
          conflict_warnings: [],
          diffs: [{ field: 'character.voice_id', before: 'a'.repeat(100), after: 'b'.repeat(100) }],
        },
      },
    };
    const longShown = show(ask(longSettingAsk, {}, 'self-settings:Lan:q-setting-long'), 'card');
    expect(longShown.container.querySelector('.nekopower-ask-line')).toBeNull();
    expect(longShown.at('.nekopower-ask-setting-key').textContent).toBe('character.voice_id');
    expect([...longShown.container.querySelectorAll('[data-choice]')].map(n => n.getAttribute('data-choice')))
      .toEqual(['once', 'deny']);
    expect(longShown.at('[data-ask-setting-diffs]')).toBeTruthy();
    fireEvent.click(longShown.at('[data-ask-setting-diff="toggle"]'));
    expect(longShown.at('[data-ask-setting-diffs]')).toBeNull();
    fireEvent.click(longShown.at('[data-ask-setting-diff="toggle"]'));
    expect(longShown.at('[data-ask-setting-diffs]')).toBeTruthy();
    longShown.unmount();

    const denyOnlyLong = show(ask({ ...longSettingAsk, id: 'q-setting-deny-only', options: ['deny'], choices: undefined }, {}, 'self-settings:Lan:q-setting-deny-only'), 'card');
    expect(denyOnlyLong.at('[data-ask-setting-diffs]')).toBeNull();
    denyOnlyLong.unmount();

    // Missing diffs on self_persona disables approval while keeping deny clickable.
    const emptyPersona = show(ask({
      ...personaSettingAsk,
      id: 'q-setting-empty-diff',
      detail: {
        setting_change: {
          ...personaSettingAsk.detail.setting_change,
          diffs: [],
        },
      },
    }, {}, 'self-settings:Lan:q-setting-empty-diff'), 'card');
    expect((emptyPersona.at('[data-choice="once"]') as HTMLButtonElement).disabled).toBe(true);
    expect((emptyPersona.at('[data-choice="deny"]') as HTMLButtonElement).disabled).toBe(false);
    expect(emptyPersona.at('[data-setting-warning="diff_missing"]')).toBeTruthy();
    emptyPersona.unmount();
  });

  it('formats raw bool, null default, before_inherited, and preset_id values via UI locale without rendering backend line', () => {
    const dict: Record<string, string> = {
      'agent.ask.settings.title': '修改设置',
      'agent.ask.settings.valueOn': '开启',
      'agent.ask.settings.valueOff': '关闭',
      'agent.ask.settings.defaultValue': '默认',
      'agent.ask.settings.settingKeys.autoMemoryRecallEnabled': '记忆自动召回',
      'agent.ask.settings.settingKeys.character.language_preference': '角色语言偏好',
      'agent.ask.settings.settingKeys.character.persona_preset': '人设预设',
      'memory.characterSelection.frail_younger_sister.name': '病弱妹妹',
      'memory.characterSelection.frail_younger_sister.name_male': '病弱弟弟',
    };
    vi.stubGlobal('t', (key: string, arg?: unknown) => {
      // i18next's `context`: `name` + `male` -> `name_male`.
      const inContext = `${key}_${(arg as { context?: string } | undefined)?.context}`;
      if (Object.prototype.hasOwnProperty.call(dict, inContext)) return dict[inContext];
      if (Object.prototype.hasOwnProperty.call(dict, key)) return dict[key];
      if (typeof arg === 'string') return arg;
      if (arg && typeof arg === 'object' && typeof (arg as Record<string, unknown>).defaultValue === 'string') {
        return String((arg as Record<string, unknown>).defaultValue);
      }
      return key;
    });

    const boolShown = show(ask({
      kind: 'permission',
      id: 'q-bool-zh',
      category: 'self_setting',
      title_key: 'agent.ask.settings.title',
      options: ['once', 'deny'],
      line: 'Change autoMemoryRecallEnabled: on -> off',
      question: 'Change autoMemoryRecallEnabled: on -> off',
      detail: {
        setting_change: {
          setting_key: 'autoMemoryRecallEnabled',
          risk: 'medium',
          restarts_session: false,
          clears_recent_history: false,
          conflict_warnings: [],
          diffs: [{ field: 'autoMemoryRecallEnabled', before: true, after: false }],
        },
      },
    }, { title: 'Confirm setting change' }, 'self-settings:Lan:q-bool-zh'), 'card');
    expect(boolShown.at('.nekopower-ask-head span').textContent).toBe('修改设置');
    expect(boolShown.container.querySelector('.nekopower-ask-line')).toBeNull();
    expect(boolShown.at('.nekopower-ask-setting-key').textContent).toBe('记忆自动召回');
    expect(boolShown.at('[data-setting-diff-before] code').textContent).toBe('开启');
    expect(boolShown.at('[data-setting-diff-after] code').textContent).toBe('关闭');
    expect(boolShown.container.textContent).not.toContain('Change autoMemoryRecallEnabled');
    boolShown.unmount();

    const inheritedView = askView({
      kind: 'permission',
      id: 'q-inh-zh',
      category: 'self_setting',
      options: ['once', 'deny'],
      line: 'Change character.language_preference: default (zh-CN) -> zh-CN',
      detail: {
        setting_change: {
          setting_key: 'character.language_preference',
          risk: 'medium',
          target_name: 'Lan',
          diffs: [{ field: 'character.language_preference', before: 'zh-CN', before_inherited: true, after: 'zh-CN' }],
        },
      },
    });
    expect(inheritedView.settingChange?.diffs[0]).toEqual({
      field: 'character.language_preference',
      before: '默认 (zh-CN)',
      after: 'zh-CN',
    });
    expect(inheritedView.line).toBe('角色语言偏好 · Lan: 默认 (zh-CN) → zh-CN');

    const presetView = (target_gender?: string) => askView({
      kind: 'permission',
      id: 'q-preset-zh',
      category: 'self_persona',
      options: ['once', 'deny'],
      line: 'Change character.persona_preset: default -> frail_younger_sister',
      detail: {
        setting_change: {
          setting_key: 'character.persona_preset',
          risk: 'persona',
          target_name: 'Lan',
          target_gender,
          diffs: [{ field: 'character.persona_preset', before: null, after: 'frail_younger_sister' }],
        },
      },
    });
    expect(presetView().settingChange?.diffs[0]).toEqual({
      field: 'character.persona_preset',
      before: '默认',
      after: '病弱妹妹',
    });
    expect(presetView('female').line).toBe('人设预设 · Lan: 默认 → 病弱妹妹');
    expect(presetView('male').line).toBe('人设预设 · Lan: 默认 → 病弱弟弟');
  });

  it('fills default conflict locations, falls back to backend message when location is missing, and scopes questionText precedence to self-settings', () => {
    const words: Record<string, string> = {
      'agent.ask.settings.uiLocations.privacy': 'Privacy Mode',
      'agent.ask.settings.conflicts.privacy_mode_blocks_vision': 'Turn off Privacy Mode in {{location}}.',
      'agent.ask.settings.conflicts.custom_loc_only': 'Edit manually in {{location}}.',
    };
    vi.stubGlobal('t', (key: string, arg?: unknown) => {
      const params = arg && typeof arg === 'object' ? (arg as Record<string, unknown>) : null;
      const fallback = typeof arg === 'string' ? arg : (typeof params?.defaultValue === 'string' ? params.defaultValue : key);
      const tpl = Object.prototype.hasOwnProperty.call(words, key) ? words[key] : fallback;
      return String(tpl).replace(/\{\{(\w+)\}\}/g, (_, name: string) =>
        params && Object.prototype.hasOwnProperty.call(params, name) ? String(params[name]) : '');
    });

    const locAsk = {
      kind: 'permission',
      id: 'q-loc-fallback',
      category: 'self_setting',
      options: ['once', 'deny'],
      question: 'Enable vision?',
      detail: {
        setting_change: {
          setting_key: 'proactive.vision_enabled',
          risk: 'medium',
          conflict_warnings: [
            { code: 'privacy_mode_blocks_vision' },
            { code: 'custom_loc_only', message: 'Voice session is currently starting; try again soon.' },
          ],
          diffs: [{ field: 'proactive.vision_enabled', before: false, after: true }],
        },
      },
    };
    const shown = show(ask(locAsk, {}, 'self-settings:Lan:q-loc-fallback'), 'card');
    expect(shown.at('[data-setting-warning="privacy_mode_blocks_vision"]').textContent)
      .toBe('Turn off Privacy Mode in Privacy Mode.');
    expect(shown.at('[data-setting-warning="custom_loc_only"]').textContent)
      .toBe('Voice session is currently starting; try again soon.');
    shown.unmount();

    // Non-self-setting permission card keeps command/whole precedence over questionText.
    const cmdView = askView({
      kind: 'permission',
      id: 'q-cmd-prec',
      options: ['once', 'deny'],
      question: 'Friendly prompt text',
      detail: { command: 'rm -rf ./tmp' },
    });
    expect(cmdView.line).toBe('rm -rf ./tmp');

    // Empty options array falls back to choices on regular permission asks too.
    const choiceFallback = askView({
      kind: 'permission',
      id: 'q-empty-opts',
      options: [],
      choices: ['once', 'deny'],
      detail: { command: 'echo ok' },
    });
    expect(choiceFallback.options).toEqual(['once', 'deny']);
  });

  it('never renders familiar CommissionDetail deep links for self-settings:* or domain=self_settings cards', () => {
    const onOpenPowerDetail = vi.fn();
    const cases: Array<{ taskId: string; question: Record<string, unknown> }> = [
      {
        taskId: 'self-settings:Lan:q-plan',
        question: {
          kind: 'questions',
          id: 'self-settings:q-plan',
          domain: 'self_settings',
          plan_approval: true,
          plan_text: 'Preset details',
          warning: 'Irreversible history reset',
          diff_items: [{ field: 'persona_preset', old: 'default', new: 'gentle' }],
          questions: [{ id: '0', question: 'Apply?', options: [{ label: 'Approve', role: 'approve' }, { label: 'Cancel', role: 'revise' }] }],
        },
      },
      {
        taskId: 'self-settings:Lan:q-cut',
        question: {
          kind: 'permission',
          id: 'q-cut',
          category: 'self_setting',
          options: ['once', 'deny'],
          line: 'Change interface language?',
          line_cut: true,
          detail: {},
        },
      },
    ];

    for (const item of cases) {
      const message = ask(item.question, {}, item.taskId);
      const rendered = render(
        <MessageBlockView
          block={message.blocks[0]}
          message={message}
          onOpenPowerDetail={onOpenPowerDetail}
          presentation="card"
        />,
      );
      expect(rendered.container.querySelector('[data-ask-open-detail]')).toBeNull();
      expect(onOpenPowerDetail).not.toHaveBeenCalled();
      rendered.unmount();
    }
  });

  it('renders messenger governance Q<id> approval card in both full and compact surfaces without CommissionDetail links', () => {
    const onOpenPowerDetail = vi.fn();
    const govQuestion = {
      kind: 'permission',
      id: 'Q11223344',
      domain: 'messenger_governance',
      category: 'limit_raise',
      options: ['once', 'deny'],
      line: 'Raise dialogue_external_max_requests by +3',
      detail: {
        approval_id: 'Q11223344',
        approval_kind: 'limit_raise',
        action_kind: 'limit_raise',
        target_scope: 'ext_qq_group-1234',
        ultra_high_risk_category: '',
        desktop_only: false,
        limit_key: 'dialogue_external_max_requests',
        delta: 3,
        proposed_effective: 9,
        unit: 'requests',
        reason: 'Active group discussion',
      },
    };
    const msg = ask(govQuestion, {}, 'approval:Q11223344');

    const full = render(
      <MessageBlockView
        block={msg.blocks[0]}
        message={msg}
        onOpenPowerDetail={onOpenPowerDetail}
        presentation="card"
      />,
    );
    expect(full.container.querySelector('[data-ask-governance="true"]')).toBeTruthy();
    const limitText = full.container.querySelector('[data-governance-limit="true"]')?.textContent ?? '';
    expect(limitText).toContain('+3');
    expect(limitText).toContain('9 requests');
    expect(limitText).toContain('at request time');
    expect(full.container.querySelector('[data-governance-duration="true"]')?.textContent).toContain('until UTC midnight');
    expect(full.container.querySelector('[data-ask-open-detail]')).toBeNull();
    full.unmount();

    const longRaiseQuestion = {
      ...govQuestion,
      id: 'Q11223345',
      detail: {
        ...govQuestion.detail,
        approval_id: 'Q11223345',
        duration_hours: 720,
      },
    };
    const longMsg = ask(longRaiseQuestion, {}, 'approval:Q11223345');
    const longFull = render(
      <MessageBlockView
        block={longMsg.blocks[0]}
        message={longMsg}
        onOpenPowerDetail={onOpenPowerDetail}
        presentation="card"
      />,
    );
    expect(longFull.container.querySelector('[data-governance-duration="true"]')?.textContent).toContain('720h');
    longFull.unmount();

    const compact = show(msg, 'bubble');
    const onceBtn = compact.at('[data-choice="once"]');
    expect(onceBtn.getAttribute('data-compact-hit-region')).toBe('true');
    fireEvent.click(onceBtn);
    expect(compact.given).toEqual([
      { taskId: 'approval:Q11223344', questionId: 'Q11223344', choice: 'once', note: '' },
    ]);
  });
});
