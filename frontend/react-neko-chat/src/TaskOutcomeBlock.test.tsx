import { act, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import App from './App';
import { ChatScreenVisibilityProvider } from './ChatScreenVisibility';
import MessageBlockView from './MessageBlockView';
import { MinimizedChatMessageReport } from './MinimizedChatMessageReport';
import { PowerDetailContext } from './PowerDetailContext';
import SmartTextBlock from './SmartTextBlock';
import {
  parseChatMessage,
  parseChatWindowProps,
  type ChatMessage,
  type TaskOutcomeBlock,
} from './message-schema';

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
    expect(onOpenPowerDetail).toHaveBeenCalledWith(block.detailRef);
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
      'Vector diagram ↗',
      'Unknown attachment ↗',
      'HTML page ↗',
    ]);

    fireEvent.click(fileButtons[0]);
    expect(onOpenPowerDetail).toHaveBeenCalledWith({
      ...block.detailRef,
      tab: 'artifacts',
    });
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
});

describe('MinimizedChatMessageReport & Compact caption blind-spot fixes', () => {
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
    expect(container.querySelector('.compact-chat-capsule-text')).toBeTruthy();
  });

  it('surfaces latest standalone task_outcome summary in Compact capsule when not streaming', () => {
    const standaloneOutcome = parseChatMessage({
      id: 'task-outcome-d2',
      role: 'system',
      author: 'Coder',
      time: '12:05',
      status: 'sent',
      blocks: [makeOutcomeBlock({ title: 'Build release', highlights: ['Artifact ready'] })],
    });

    render(<App chatSurfaceMode="compact" messages={[standaloneOutcome]} />);
    expect(screen.getByText(/Build release/)).toBeInTheDocument();
  });
});
