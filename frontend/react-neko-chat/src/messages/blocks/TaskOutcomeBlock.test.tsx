import { act, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import App, { getCompactMessagePreview } from '../../App';
import { ChatScreenVisibilityProvider } from '../ChatScreenVisibility';
import MessageBlockView from '../MessageBlockView';
import { MinimizedChatMessageReport } from '../MinimizedChatMessageReport';
import { PowerDetailContext } from '../PowerDetailContext';
import SmartTextBlock from './SmartTextBlock';
import {
  parseChatMessage,
  parseChatWindowProps,
  type ChatMessage,
  type TaskOutcomeBlock,
} from '../../message-schema';

function makeOutcomeBlock(overrides: Partial<TaskOutcomeBlock> = {}): TaskOutcomeBlock {
  return {
    type: 'task_outcome',
    commissionId: 'c_8f3a12',
    status: 'completed',
    title: 'Fix login validation',
    familiar: {
      title: 'Coder',
      preset: 'coder',
      level: 4,
      leveled: true,
      reached: 5,
    },
    highlights: ['Changed 3 files', '12 unit tests passed'],
    artifacts: [
      { url: '/api/media/diff-shot.png', caption: 'Before/After', mime: 'image/png' },
      { url: '/console/commissions/c_8f3a12/artifacts/a2/content', caption: 'report.txt', mime: 'text/plain' },
    ],
    detailRef: {
      page: 'commission',
      commission: 'c_8f3a12',
      familiar: 'sess_01',
      project: 'my-web-app',
      tab: 'overview',
    },
    ...overrides,
  };
}

function makeMessage(blocks: unknown[], extra: Record<string, unknown> = {}): ChatMessage {
  return parseChatMessage({
    id: 'msg-outcome-1',
    role: 'assistant',
    author: 'Neko',
    time: '12:00',
    turnId: 't_1',
    blocks,
    ...extra,
  });
}

afterEach(() => {
  vi.useRealTimers();
  vi.restoreAllMocks();
});

describe('task_outcome schema and TaskOutcomeBlock', () => {
  it('preserves spokenStreamText, task_outcome block, and onOpenPowerDetail through Zod schemas', () => {
    const onOpenPowerDetail = vi.fn();
    const block = makeOutcomeBlock();
    const props = parseChatWindowProps({
      messages: [makeMessage([{ type: 'text', text: 'Done!' }, block], { spokenStreamText: 'Short spoken summary' })],
      onOpenPowerDetail,
    });

    expect(props.messages?.[0]?.spokenStreamText).toBe('Short spoken summary');
    expect(props.messages?.[0]?.blocks[1]?.type).toBe('task_outcome');
    expect(typeof props.onOpenPowerDetail).toBe('function');

    props.onOpenPowerDetail?.(block.detailRef);
    expect(onOpenPowerDetail).toHaveBeenCalledWith(block.detailRef);
  });

  it('renders familiar badge, highlights, inline media, error preview toggle, and deep link via context', () => {
    const onOpenPowerDetail = vi.fn();
    const block = makeOutcomeBlock({
      status: 'failed',
      errorPreview: 'line 1\nline 2\nline 3\nline 4\nline 5\nline 6 should be clamped',
    });
    const message = makeMessage([block]);
    const { container } = render(
      <PowerDetailContext.Provider value={onOpenPowerDetail}>
        <MessageBlockView block={message.blocks[0]} message={message} presentation="bubble" />
      </PowerDetailContext.Provider>,
    );

    expect(container.querySelector('[data-task-outcome="c_8f3a12"]')).toBeTruthy();
    expect(container.textContent).toContain('Coder');
    expect(container.textContent).toContain('Lv.5');
    expect(container.textContent).toContain('Changed 3 files');
    expect(container.querySelector('.message-block-image img')).toHaveAttribute('src', '/api/media/diff-shot.png');

    // Error preview starts collapsed and clamps to 5 lines when expanded.
    expect(container.querySelector('[data-task-outcome-error-body]')).toBeNull();
    const errorToggle = container.querySelector('[data-task-outcome-error-toggle]') as HTMLButtonElement;
    expect(errorToggle).toHaveAttribute('data-compact-hit-region', 'true');
    fireEvent.click(errorToggle);
    const errorBody = container.querySelector('[data-task-outcome-error-body]');
    expect(errorBody?.textContent).toContain('line 5');
    expect(errorBody?.textContent).not.toContain('line 6');

    const detailBtn = container.querySelector('[data-task-outcome-open-detail]') as HTMLButtonElement;
    expect(detailBtn).toHaveAttribute('data-compact-hit-region', 'true');
    fireEvent.click(detailBtn);
    expect(onOpenPowerDetail).toHaveBeenCalledWith({
      ...block.detailRef,
      tab: 'trace',
    });
  });

  it('rejects commission detailRef without commission id in schema while completed cards keep configured tab', () => {
    expect(() => parseChatMessage({
      id: 'msg-bad-ref',
      role: 'system',
      author: 'Coder',
      time: '12:00',
      blocks: [makeOutcomeBlock({ detailRef: { page: 'commission', tab: 'overview' } })],
    })).toThrow();

    const onOpenPowerDetail = vi.fn();
    const completedBlock = makeOutcomeBlock({ status: 'completed' });
    const message = makeMessage([completedBlock]);
    const { container } = render(
      <PowerDetailContext.Provider value={onOpenPowerDetail}>
        <MessageBlockView block={message.blocks[0]} message={message} />
      </PowerDetailContext.Provider>,
    );
    fireEvent.click(container.querySelector('[data-task-outcome-open-detail]') as HTMLButtonElement);
    expect(onOpenPowerDetail).toHaveBeenCalledWith(completedBlock.detailRef);

    // Failed outcome whose detailRef points to familiar page still navigates to commission trace tab
    onOpenPowerDetail.mockClear();
    const failedFamiliarBlock = makeOutcomeBlock({
      commissionId: 'c_fam_fail',
      status: 'failed',
      detailRef: { page: 'familiar', familiar: 'f1' },
    });
    const failedFamiliarMessage = makeMessage([failedFamiliarBlock]);
    const { container: failedContainer } = render(
      <PowerDetailContext.Provider value={onOpenPowerDetail}>
        <MessageBlockView block={failedFamiliarMessage.blocks[0]} message={failedFamiliarMessage} />
      </PowerDetailContext.Provider>,
    );
    fireEvent.click(failedContainer.querySelector('[data-task-outcome-open-detail]') as HTMLButtonElement);
    expect(onOpenPowerDetail).toHaveBeenCalledWith({
      page: 'commission',
      commission: 'c_fam_fail',
      familiar: 'f1',
      tab: 'trace',
    });
  });

  it('renders only allowlisted raster images inline and degrades SVG or missing-mime artifacts to safe deep-link buttons', () => {
    const onOpenPowerDetail = vi.fn();
    const block = makeOutcomeBlock({
      artifacts: [
        { url: '/api/media/photo.jpg', caption: 'Photo', mime: 'image/jpeg; charset=binary' },
        { url: '/api/media/vector.svg', caption: 'Vector diagram', mime: 'image/svg+xml' },
        { url: '/api/media/unknown.bin', caption: 'Unknown attachment' },
        { url: '/api/media/report.html', caption: 'HTML page', mime: 'text/html' },
      ],
    });
    const message = makeMessage([block]);
    const { container } = render(
      <PowerDetailContext.Provider value={onOpenPowerDetail}>
        <MessageBlockView block={message.blocks[0]} message={message} />
      </PowerDetailContext.Provider>,
    );

    const imgs = container.querySelectorAll('.message-block-image img');
    expect(imgs).toHaveLength(1);
    expect(imgs[0]).toHaveAttribute('src', '/api/media/photo.jpg');

    const fileButtons = Array.from(container.querySelectorAll('.task-outcome-artifact-file')) as HTMLButtonElement[];
    expect(fileButtons).toHaveLength(3);
    expect(fileButtons.map((btn) => btn.textContent?.trim())).toEqual([
      'Vector diagram',
      'Unknown attachment',
      'HTML page',
    ]);
    // 「在外部打开」那个箭头是登记表的 external 图标，不再是文字 ↗
    for (const btn of fileButtons) {
      expect(btn.querySelector('svg[data-nk-icon="external"]')).not.toBeNull();
    }

    fireEvent.click(fileButtons[0]);
    expect(onOpenPowerDetail).toHaveBeenCalledWith({
      ...block.detailRef,
      tab: 'artifacts',
    });
  });

  it('preserves uiNotice through Zod schema and localizes highlights, errorPreview, and compact preview in active UI language', () => {
    const dict: Record<string, string> = {
      'agent.hudNotice.taskFailed.hostRestart': '喵能力中途重启了，这件事没有办完。',
      'agent.hudNotice.usageLimitStopped': '已达单件用量上限（已用 {{used}} token），任务已停止。',
    };
    vi.stubGlobal('t', (key: string) => (Object.prototype.hasOwnProperty.call(dict, key) ? dict[key] : key));
    try {
      const usageBlock = makeOutcomeBlock({
        commissionId: 'c-usage-limit',
        status: 'blocked',
        title: 'Refactor billing',
        highlights: ['This task reached the usage limit set for one...'],
        errorPreview: 'This task reached the usage limit set for one task (5M tokens used).',
        uiNotice: {
          parts: [{
            key: 'agent.hudNotice.usageLimitStopped',
            params: { used: '5M' },
            fallback: 'This task reached the usage limit set for one task (5M tokens used).',
          }],
        },
      });
      const parsedMsg = makeMessage([usageBlock]);
      const parsedBlock = parsedMsg.blocks[0] as TaskOutcomeBlock;
      expect(parsedBlock.uiNotice?.parts).toHaveLength(1);

      const { container } = render(
        <MessageBlockView block={parsedBlock} message={parsedMsg} presentation="card" />,
      );
      expect(container.querySelector('.task-outcome-chip')?.textContent).toBe('已达单件用量上限（已用 5M token），任务已停止。');
      expect(container.textContent).not.toContain('This task reached the usage limit');

      // Single independent highlight is preserved alongside localized uiNotice.
      const independentHighlightMsg = makeMessage([makeOutcomeBlock({
        commissionId: 'c-usage-checkpoint',
        status: 'blocked',
        title: 'Refactor billing',
        highlights: ['已保存检查点'],
        uiNotice: usageBlock.uiNotice,
      })]);
      const checkpointView = render(
        <MessageBlockView block={independentHighlightMsg.blocks[0]} message={independentHighlightMsg} presentation="card" />,
      );
      const checkpointChips = Array.from(checkpointView.container.querySelectorAll('.task-outcome-chip')).map((n) => n.textContent);
      expect(checkpointChips).toEqual(['已达单件用量上限（已用 5M token），任务已停止。', '已保存检查点']);
      checkpointView.unmount();

      fireEvent.click(container.querySelector('[data-task-outcome-error-toggle]') as HTMLButtonElement);
      expect(container.querySelector('[data-task-outcome-error-body]')?.textContent).toBe('已达单件用量上限（已用 5M token），任务已停止。');

      // Compact capsule / minimized preview also prefers localized uiNotice over English fallback highlight.
      const preview = getCompactMessagePreview([parsedMsg]);
      expect(preview?.text).toBe('Refactor billing · 已达单件用量上限（已用 5M token），任务已停止。');

      // Host restart uiNotice with no highlights still surfaces localized chip and error preview.
      const restartMsg = makeMessage([makeOutcomeBlock({
        commissionId: 'c-host-restart',
        status: 'failed',
        title: 'Deploy site',
        highlights: undefined,
        errorPreview: 'NekoPower restarted in the middle of this, so it was not finished.',
        uiNotice: {
          parts: [{
            key: 'agent.hudNotice.taskFailed.hostRestart',
            fallback: 'NekoPower restarted in the middle of this, so it was not finished.',
          }],
        },
      })]);
      const restartView = render(
        <MessageBlockView block={restartMsg.blocks[0]} message={restartMsg} presentation="card" />,
      );
      expect(restartView.container.querySelector('.task-outcome-chip')?.textContent).toBe('喵能力中途重启了，这件事没有办完。');
      fireEvent.click(restartView.container.querySelector('[data-task-outcome-error-toggle]') as HTMLButtonElement);
      expect(restartView.container.querySelector('[data-task-outcome-error-body]')?.textContent).toBe('喵能力中途重启了，这件事没有办完。');
      restartView.unmount();

      // Missing locale key smoothly falls back to embedded English fallback.
      vi.stubGlobal('t', (key: string) => key);
      const fallbackView = render(
        <MessageBlockView block={parsedBlock} message={parsedMsg} presentation="card" />,
      );
      expect(fallbackView.container.querySelector('.task-outcome-chip')?.textContent)
        .toBe('This task reached the usage limit set for one task (5M tokens used).');
      fallbackView.unmount();
    } finally {
      vi.unstubAllGlobals();
    }
  });
});

describe('NekoPowerAskBlock deep link upgrades', () => {
  it('upgrades wideBlocked into a clickable deep link button calling onOpenPowerDetail', () => {
    const onOpenPowerDetail = vi.fn();
    const message = parseChatMessage({
      id: 'nekopower-ask-c9-q1',
      role: 'system',
      author: 'NekoPower',
      time: '12:00',
      blocks: [{
        type: 'nekopower_ask',
        taskId: 'c9',
        questionId: 'q1',
        title: 'Run long script',
        state: 'pending',
        question: {
          kind: 'permission',
          id: 'q1',
          category: 'open_session',
          options: ['always', 'session', 'once', 'deny'],
          detail: {},
          line: 'start another familiar: cut …',
          line_cut: true,
        },
      }],
    });

    const { container } = render(
      <MessageBlockView
        block={message.blocks[0]}
        message={message}
        onOpenPowerDetail={onOpenPowerDetail}
      />,
    );

    const wideBtn = container.querySelector('[data-ask-open-detail="wide-blocked"]') as HTMLButtonElement;
    expect(wideBtn).toBeTruthy();
    expect(wideBtn.classList.contains('nekopower-ask-hint')).toBe(true);
    fireEvent.click(wideBtn);
    expect(onOpenPowerDetail).toHaveBeenCalledWith({
      page: 'commission',
      commission: 'c9',
      tab: 'overview',
    });
  });

  it('shows a deep link button on plan approval cards targeting tab=plan', () => {
    const onOpenPowerDetail = vi.fn();
    const message = parseChatMessage({
      id: 'nekopower-ask-c10-q2',
      role: 'system',
      author: 'NekoPower',
      time: '12:00',
      blocks: [{
        type: 'nekopower_ask',
        taskId: 'c10',
        questionId: 'q2',
        title: 'Refactor auth',
        state: 'pending',
        question: {
          kind: 'questions',
          id: 'q2',
          plan_approval: true,
          plan_text: '# Plan\n1. Update login\n2. Add tests',
          questions: [{
            id: '0',
            question: 'Approve this plan?',
            options: [{ label: 'Approve', role: 'approve' }, { label: 'Revise', role: 'revise' }],
          }],
        },
      }],
    });

    const { container } = render(
      <MessageBlockView
        block={message.blocks[0]}
        message={message}
        onOpenPowerDetail={onOpenPowerDetail}
      />,
    );

    const planBtn = container.querySelector('[data-ask-open-detail="plan"]') as HTMLButtonElement;
    expect(planBtn).toBeTruthy();
    fireEvent.click(planBtn);
    expect(onOpenPowerDetail).toHaveBeenCalledWith({
      page: 'commission',
      commission: 'c10',
      tab: 'plan',
    });
  });
});

describe('SmartTextBlock code copy button', () => {
  it('copies fenced code block content to clipboard', async () => {
    vi.useFakeTimers();
    const writeText = vi.fn().mockResolvedValue(undefined);
    Object.defineProperty(navigator, 'clipboard', {
      configurable: true,
      value: { writeText },
    });

    const { container } = render(<SmartTextBlock text={'```ts\nconst answer = 42;\n```'} />);
    const copyBtn = container.querySelector('[data-code-copy="true"]') as HTMLButtonElement;
    expect(copyBtn).toBeTruthy();

    await act(async () => {
      fireEvent.click(copyBtn);
    });
    expect(writeText).toHaveBeenCalledWith('const answer = 42;');
    expect(copyBtn.textContent).toBe('Copied');

    act(() => {
      vi.advanceTimersByTime(1900);
    });
    expect(copyBtn.textContent).toBe('Copy');
  });

  it('never renders copy header for inline code while still supporting language-less fenced blocks', () => {
    const { container: inlineContainer } = render(<SmartTextBlock text={'Use `token` inside a paragraph.'} />);
    expect(inlineContainer.querySelector('[data-code-copy]')).toBeNull();
    expect(inlineContainer.querySelector('.message-code-header')).toBeNull();
    expect(inlineContainer.querySelector('code.message-markdown-inline-code')?.textContent).toBe('token');

    const { container: fenceContainer } = render(<SmartTextBlock text={'```\nplain fenced block\n```'} />);
    expect(fenceContainer.querySelector('[data-code-copy="true"]')).toBeTruthy();
    expect(fenceContainer.querySelector('pre code')?.textContent).toBe('plain fenced block');
  });
});

describe('MinimizedChatMessageReport & Compact caption blind-spot fixes', () => {
  // compact 条里她那一行有两层同样的字：单行显示的那层，和量折行用的那层（aria-hidden），只认单行那层
  const CAPSULE_TEXT = '.compact-chat-capsule-text';

  it('reports standalone system task_outcome and image cards in minimized preview', () => {
    const onChange = vi.fn();
    const systemOutcome = parseChatMessage({
      id: 'task-outcome-d1',
      role: 'system',
      author: 'Coder',
      time: '12:01',
      blocks: [makeOutcomeBlock()],
    });

    const ui = render(
      <ChatScreenVisibilityProvider messages={[systemOutcome]}>
        <MinimizedChatMessageReport messages={[systemOutcome]} onChange={onChange} />
      </ChatScreenVisibilityProvider>,
    );

    expect(onChange).toHaveBeenLastCalledWith({
      key: 'message:task-outcome-d1',
      text: 'Fix login validation · Changed 3 files',
    });

    const systemImage = parseChatMessage({
      id: 'task-media-1',
      role: 'system',
      author: 'Painter',
      time: '12:02',
      blocks: [{ type: 'image', url: '/api/media/shot.png', alt: 'Chart preview' }],
    });
    ui.rerender(
      <ChatScreenVisibilityProvider messages={[systemOutcome, systemImage]}>
        <MinimizedChatMessageReport messages={[systemOutcome, systemImage]} onChange={onChange} />
      </ChatScreenVisibilityProvider>,
    );
    expect(onChange).toHaveBeenLastCalledWith({
      key: 'message:task-media-1',
      text: 'Chart preview',
    });
  });

  it('prefers spokenStreamText over raw body text in Compact caption and minimized preview', () => {
    vi.useFakeTimers();
    const onMinimizedChatMessageChange = vi.fn();
    const streamingMsg = parseChatMessage({
      id: 'msg-split-1',
      role: 'assistant',
      author: 'Neko',
      time: '12:03',
      turnId: 'turn-split',
      status: 'streaming',
      spokenStreamText: 'Brief spoken summary only',
      blocks: [{ type: 'text', text: 'Very long full markdown body with ```code``` blocks' }],
    });

    const { container } = render(
      <App
        chatSurfaceMode="compact"
        messages={[streamingMsg]}
        onMinimizedChatMessageChange={onMinimizedChatMessageChange}
      />,
    );

    expect(onMinimizedChatMessageChange).toHaveBeenLastCalledWith({
      key: 'turn:turn-split',
      text: 'Brief spoken summary only',
    });
    act(() => {
      vi.advanceTimersByTime(6000);
    });
    act(() => {
      vi.advanceTimersByTime(6000);
    });
    const capsuleText = container.querySelector('.compact-chat-capsule-text')?.textContent ?? '';
    expect(capsuleText).toContain('Brief spoken summary only');
    expect(capsuleText).not.toContain('Very long full markdown body');
  });

  it('surfaces latest standalone task_outcome summary in Compact capsule when not streaming', () => {
    vi.useFakeTimers();
    const standaloneOutcome = parseChatMessage({
      id: 'task-outcome-d2',
      role: 'system',
      author: 'Coder',
      time: '12:05',
      status: 'sent',
      blocks: [makeOutcomeBlock({ title: 'Build release', highlights: ['Artifact ready'] })],
    });

    render(<App chatSurfaceMode="compact" messages={[standaloneOutcome]} />);
    expect(screen.getByText(/Build release/, { selector: CAPSULE_TEXT })).toBeInTheDocument();
  });

  it('merges spokenStreamText per segment without dropping prefix-similar distinct segments on the same turnId', () => {
    // 1. Single split segment with muted earlier bubble (spokenStreamText='') + active spoken bubble + subsequent normal segment
    const segA1Muted = parseChatMessage({
      id: 'msg-seg-a1',
      role: 'assistant',
      author: 'Neko',
      time: '12:06',
      turnId: 'turn-multi',
      status: 'sent',
      spokenStreamText: '',
      blocks: [{ type: 'text', text: 'Segment A raw UI part 1' }],
    });
    const segA2 = parseChatMessage({
      id: 'msg-seg-a2',
      role: 'assistant',
      author: 'Neko',
      time: '12:06',
      turnId: 'turn-multi',
      status: 'sent',
      spokenStreamText: 'Segment A summary',
      blocks: [{ type: 'text', text: 'Segment A very long markdown body' }],
    });
    const segB = parseChatMessage({
      id: 'msg-seg-b',
      role: 'assistant',
      author: 'Neko',
      time: '12:06',
      turnId: 'turn-multi',
      status: 'streaming',
      blocks: [{ type: 'text', text: 'Segment B live reply' }],
    });

    const preview = getCompactMessagePreview([segA1Muted, segA2, segB]);
    expect(preview?.isStreaming).toBe(true);
    expect(preview?.fullText).toBe('Segment A summary Segment B live reply');

    // 2. Distinct spoken segments whose texts share a prefix ("Done" + "Done again") must both be preserved
    const segDone1 = parseChatMessage({
      id: 'msg-done-1',
      role: 'assistant',
      author: 'Neko',
      time: '12:06',
      turnId: 'turn-prefix',
      status: 'sent',
      spokenStreamText: 'Done',
      blocks: [{ type: 'text', text: 'Long body 1' }],
    });
    const segDone2 = parseChatMessage({
      id: 'msg-done-2',
      role: 'assistant',
      author: 'Neko',
      time: '12:06',
      turnId: 'turn-prefix',
      status: 'streaming',
      spokenStreamText: 'Done again',
      blocks: [{ type: 'text', text: 'Long body 2' }],
    });
    const prefixPreview = getCompactMessagePreview([segDone1, segDone2]);
    expect(prefixPreview?.isStreaming).toBe(true);
    expect(prefixPreview?.fullText).toBe('Done Done again');
  });

  it('lets a newer standalone task_outcome replace an ended compact caption and ended streaming gap', () => {
    vi.useFakeTimers();
    const priorReply = parseChatMessage({
      id: 'msg-prior',
      role: 'assistant',
      author: 'Neko',
      time: '12:07',
      turnId: 'turn-ended',
      status: 'sent',
      blocks: [{ type: 'text', text: 'Old finished reply' }],
    });
    const standaloneOutcome = parseChatMessage({
      id: 'task-outcome-newer',
      role: 'system',
      author: 'Coder',
      time: '12:08',
      status: 'sent',
      blocks: [makeOutcomeBlock({ title: 'Fresh background result', highlights: ['All checks passed'] })],
    });

    const ui = render(<App chatSurfaceMode="compact" messages={[priorReply]} />);
    act(() => {
      vi.advanceTimersByTime(100);
    });
    act(() => {
      window.dispatchEvent(new CustomEvent('neko-assistant-turn-start', { detail: { turnId: 'turn-ended' } }));
    });
    act(() => {
      window.dispatchEvent(new CustomEvent('neko-compact-caption-update', {
        detail: { turnId: 'turn-ended', segmentId: 'seg-1', text: 'Old finished reply' },
      }));
      vi.advanceTimersByTime(100);
    });

    // While caption is still streaming, it retains priority over a standalone outcome.
    ui.rerender(<App chatSurfaceMode="compact" messages={[priorReply, standaloneOutcome]} />);
    expect(screen.queryByText(/Fresh background result/)).toBeNull();

    // Once turn-end arrives, the newer standalone task_outcome replaces the ended caption and ended gap immediately.
    act(() => {
      window.dispatchEvent(new CustomEvent('neko-assistant-turn-end', { detail: { turnId: 'turn-ended' } }));
    });
    expect(screen.getByText(/Fresh background result/, { selector: CAPSULE_TEXT })).toBeInTheDocument();

    // Advancing timers further must keep the full standalone summary intact without resetting/truncating it.
    act(() => {
      vi.advanceTimersByTime(500);
    });
    expect(screen.getByText(/Fresh background result/, { selector: CAPSULE_TEXT })).toBeInTheDocument();
  });

  it('lets a same-turn attached task_outcome replace the ended compact caption and ended streaming gap after turn-end', () => {
    vi.useFakeTimers();
    const sameTurnStreaming = parseChatMessage({
      id: 'msg-same-turn',
      role: 'assistant',
      author: 'Neko',
      time: '12:08',
      turnId: 'turn-same',
      status: 'streaming',
      spokenStreamText: 'I finished checking the build.',
      blocks: [
        { type: 'text', text: 'Detailed markdown report omitted from compact caption' },
        makeOutcomeBlock({ title: 'Same-turn build', highlights: ['Done cleanly'] }),
      ],
    });
    const sameTurnFinished = parseChatMessage({
      id: 'msg-same-turn',
      role: 'assistant',
      author: 'Neko',
      time: '12:08',
      turnId: 'turn-same',
      status: 'sent',
      spokenStreamText: 'I finished checking the build.',
      blocks: [
        { type: 'text', text: 'Detailed markdown report omitted from compact caption' },
        makeOutcomeBlock({ title: 'Same-turn build', highlights: ['Done cleanly'] }),
      ],
    });

    const ui = render(<App chatSurfaceMode="compact" messages={[sameTurnStreaming]} />);
    act(() => {
      window.dispatchEvent(new CustomEvent('neko-assistant-turn-start', { detail: { turnId: 'turn-same' } }));
    });
    act(() => {
      window.dispatchEvent(new CustomEvent('neko-compact-caption-update', {
        detail: { turnId: 'turn-same', segmentId: 'seg-1', text: 'I finished checking the build.' },
      }));
      vi.advanceTimersByTime(100);
    });

    // While the caption is still active, it retains priority over the same-turn rich companion summary.
    ui.rerender(<App chatSurfaceMode="compact" messages={[sameTurnFinished]} />);
    expect(screen.queryByText(/Same-turn build/)).toBeNull();

    // A sentence-level turn-ending must NOT prematurely swap to the same-turn task_outcome summary between sentences.
    act(() => {
      window.dispatchEvent(new CustomEvent('neko-assistant-turn-ending', { detail: { turnId: 'turn-same' } }));
      vi.advanceTimersByTime(100);
    });
    expect(screen.queryByText(/Same-turn build/)).toBeNull();

    // Next sentence caption chunk continues seamlessly without flashing the outcome summary.
    act(() => {
      window.dispatchEvent(new CustomEvent('neko-compact-caption-update', {
        detail: { turnId: 'turn-same', segmentId: 'seg-2', text: 'Here are the details.' },
      }));
      vi.advanceTimersByTime(100);
    });
    expect(screen.queryByText(/Same-turn build/)).toBeNull();

    // Once turn-end arrives for the same turnId, the attached task_outcome replaces the ended caption and bypasses the ended gap.
    act(() => {
      window.dispatchEvent(new CustomEvent('neko-assistant-turn-end', { detail: { turnId: 'turn-same' } }));
    });
    const capsuleAfterEnd = ui.container.querySelector('.compact-chat-capsule-text')?.textContent ?? '';
    expect(capsuleAfterEnd).toContain('Same-turn build · Done cleanly');
    expect(capsuleAfterEnd).not.toContain('Detailed markdown report');

    act(() => {
      vi.advanceTimersByTime(500);
    });
    expect(ui.container.querySelector('.compact-chat-capsule-text')?.textContent ?? '')
      .toContain('Same-turn build · Done cleanly');
  });

  it('merges spokenStreamText with non-text companion summaries while keeping muted text excluded', () => {
    vi.useFakeTimers();
    const mutedWithOutcome = parseChatMessage({
      id: 'msg-muted-outcome',
      role: 'assistant',
      author: 'Neko',
      time: '12:09',
      turnId: 'turn-muted-outcome',
      status: 'sent',
      spokenStreamText: '',
      blocks: [
        { type: 'text', text: 'Muted raw UI body that must stay hidden' },
        makeOutcomeBlock({ title: 'Deploy build', highlights: ['Uploaded 2 artifacts'] }),
      ],
    });
    const mutedPreview = getCompactMessagePreview([mutedWithOutcome]);
    expect(mutedPreview?.isRichCompanion).toBe(true);
    expect(mutedPreview?.text).toBe('Deploy build · Uploaded 2 artifacts');
    expect(mutedPreview?.text).not.toContain('Muted raw UI body');

    const { unmount } = render(<App chatSurfaceMode="compact" messages={[mutedWithOutcome]} />);
    expect(screen.getByText(/Deploy build · Uploaded 2 artifacts/, { selector: CAPSULE_TEXT })).toBeInTheDocument();
    expect(screen.queryByText(/Muted raw UI body/)).toBeNull();
    unmount();

    const spokenWithOutcome = parseChatMessage({
      id: 'msg-spoken-outcome',
      role: 'assistant',
      author: 'Neko',
      time: '12:10',
      turnId: 'turn-spoken-outcome',
      status: 'sent',
      spokenStreamText: 'All checked for you',
      blocks: [
        { type: 'text', text: 'Long raw markdown table omitted from compact caption' },
        makeOutcomeBlock({ title: 'Lint check', highlights: ['Zero errors'] }),
      ],
    });
    const spokenPreview = getCompactMessagePreview([spokenWithOutcome]);
    expect(spokenPreview?.isRichCompanion).toBe(true);
    expect(spokenPreview?.text).toBe('All checked for you Lint check · Zero errors');
    expect(spokenPreview?.text).not.toContain('Long raw markdown table');

    const mutedTextOnly = parseChatMessage({
      id: 'msg-muted-text-only',
      role: 'assistant',
      author: 'Neko',
      time: '12:11',
      turnId: 'turn-muted-only',
      status: 'sent',
      spokenStreamText: '',
      blocks: [{ type: 'text', text: 'Muted body only' }],
    });
    expect(getCompactMessagePreview([mutedTextOnly])).toBeNull();
  });

  it('omits uiNotice prefix_text from highlights/preview and keeps distinct errorPreview alongside localized uiNotice', () => {
    const dict: Record<string, string> = {
      'agent.hudNotice.treeLanded.files': '已将 {{count}} 个文件落地到工作目录。',
      'agent.hudNotice.treeNotLanded.conflicts': '改动未能落地到项目目录。',
    };
    vi.stubGlobal('t', (key: string) => (Object.prototype.hasOwnProperty.call(dict, key) ? dict[key] : key));
    try {
      const landedMsg = makeMessage([makeOutcomeBlock({
        commissionId: 'c-tree-outcome',
        status: 'completed',
        title: 'Refactor auth',
        highlights: ['Fixed token refresh', 'Added unit tests'],
        uiNotice: {
          prefix_text: '# Detailed Markdown Report\n\nLong raw body that must not become a highlight chip.',
          joiner: '\n\n',
          parts: [{
            key: 'agent.hudNotice.treeLanded.files',
            params: { count: 2 },
            fallback: 'Landed 2 files.',
          }],
        },
      })]);
      const landedView = render(
        <MessageBlockView block={landedMsg.blocks[0]} message={landedMsg} presentation="card" />,
      );
      const landedChips = Array.from(landedView.container.querySelectorAll('.task-outcome-chip')).map((n) => n.textContent);
      expect(landedChips).toEqual(['Fixed token refresh', 'Added unit tests', '已将 2 个文件落地到工作目录。']);
      expect(landedView.container.textContent).not.toContain('# Detailed Markdown Report');
      expect(getCompactMessagePreview([landedMsg])?.text).toBe('Refactor auth · Fixed token refresh');
      landedView.unmount();

      // When has_prefix completed highlights only duplicate the English fallback of uiNotice,
      // compact preview deduplicates them just like the card and shows the localized notice.
      const dedupedPreviewMsg = makeMessage([makeOutcomeBlock({
        commissionId: 'c-tree-dedup-preview',
        status: 'completed',
        title: 'Refactor auth',
        highlights: ['Landed 2 files.'],
        uiNotice: {
          has_prefix: true,
          parts: [{
            key: 'agent.hudNotice.treeLanded.files',
            params: { count: 2 },
            fallback: 'Landed 2 files.',
          }],
        },
      })]);
      expect(getCompactMessagePreview([dedupedPreviewMsg])?.text).toBe('Refactor auth · 已将 2 个文件落地到工作目录。');

      const blockedMsg = makeMessage([makeOutcomeBlock({
        commissionId: 'c-tree-blocked',
        status: 'blocked',
        title: 'Apply patch',
        highlights: ['Updated config'],
        errorPreview: 'Merge conflict in config/settings.py',
        uiNotice: {
          prefix_text: '# Report\n\nRaw report body',
          joiner: '\n\n',
          parts: [{
            key: 'agent.hudNotice.treeNotLanded.conflicts',
            fallback: 'Changes were not landed.',
          }],
        },
      })]);
      const blockedView = render(
        <MessageBlockView block={blockedMsg.blocks[0]} message={blockedMsg} presentation="card" />,
      );
      const blockedChips = Array.from(blockedView.container.querySelectorAll('.task-outcome-chip')).map((n) => n.textContent);
      expect(blockedChips).toEqual(['改动未能落地到项目目录。', 'Updated config']);
      fireEvent.click(blockedView.container.querySelector('[data-task-outcome-error-toggle]') as HTMLButtonElement);
      const errBody = blockedView.container.querySelector('[data-task-outcome-error-body]')?.textContent;
      expect(errBody).toContain('改动未能落地到项目目录。');
      expect(errBody).toContain('Merge conflict in config/settings.py');
      expect(errBody).not.toContain('# Report');
      blockedView.unmount();
    } finally {
      vi.unstubAllGlobals();
    }
  });
});
