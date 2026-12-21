import { act, render, waitFor } from '@testing-library/react';
import App from '../App';
import { getChatCompanionEmptyStateFallback, getChatEmptyStateFallback } from './chat-copy';
import { parseChatMessage } from '../message-schema';

describe('compact speech and captions', () => {
  const DEFAULT_CHAT_EMPTY_STATE_FALLBACK = getChatEmptyStateFallback('en');
  const DEFAULT_CHAT_COMPANION_EMPTY_STATE_FALLBACK = getChatCompanionEmptyStateFallback('en');

  const historyKey = 'neko.reactChatWindow.compactExportHistoryOpen';
  beforeEach(() => {
    // Keep the history visible when checking the caption against the original bubbles.
    window.localStorage.setItem(historyKey, 'true');
  });
  afterEach(() => {
    window.localStorage.removeItem(historyKey);
    vi.unstubAllGlobals();
    document.body.classList.remove('yui-guide-standalone-input-shield-active');
  });

  // jsdom 没有布局：给她那一行的单行层、可视区量出来的宽度打桩（App 每次渲染后按它们算往左挪多少）
  const stubCompactSpeechOverflow = (root: ParentNode, lineWidth: number, viewWidth: number) => {
    const line = root.querySelector('.compact-chat-capsule-text') as HTMLElement;
    const view = root.querySelector('.compact-chat-speech-view') as HTMLElement;
    Object.defineProperty(line, 'scrollWidth', { configurable: true, value: lineWidth });
    Object.defineProperty(view, 'clientWidth', { configurable: true, value: viewWidth });
  };
  const expectCompactSpeechTail = (root: ParentNode, overflow: number) => {
    const speech = root.querySelector('.compact-chat-speech') as HTMLElement;
    const line = root.querySelector('.compact-chat-capsule-text') as HTMLElement;
    const view = root.querySelector('.compact-chat-speech-view') as HTMLElement;
    expect(speech).toHaveAttribute('data-speech-view', 'tail');
    expect(line.style.getPropertyValue('--compact-speech-shift')).toBe(`${-overflow}px`);
    expect(view.style.getPropertyValue('--compact-speech-fade-l')).toBe('22px');
    expect(view.style.getPropertyValue('--compact-speech-fade-r')).toBe('0px');
  };

  it('keeps revealing the final assistant tail after the same streaming message settles', async () => {
    vi.useFakeTimers();
    const fullStreamingText = '这是一段很长很长很长很长很长很长很长很长很长很长的正在说的话，不应该丢掉最后几个字';
    const streamingAssistantMessage = parseChatMessage({
      id: 'assistant-compact-streaming-tail-follow',
      role: 'assistant',
      author: 'Neko',
      time: '10:01',
      createdAt: 2,
      blocks: [{ type: 'text', text: fullStreamingText }],
      status: 'streaming',
    });
    const settledAssistantMessage = parseChatMessage({
      ...streamingAssistantMessage,
      status: 'sent',
    });

    try {
      const { container, rerender } = render(
        <App chatSurfaceMode="compact" composerHidden messages={[streamingAssistantMessage]} />,
      );

      act(() => {
        window.dispatchEvent(new CustomEvent('neko-speech-playback-state', {
          detail: {
            active: true,
            audioContextTime: 0,
            playbackStartAudioTime: 0,
            playbackEndAudioTime: 10,
            updatedAt: Date.now(),
          },
        }));
      });

      await act(async () => {
        await vi.advanceTimersByTimeAsync(1000);
      });

      const buttonBeforeSettle = container.querySelector('.compact-chat-capsule-text');
      expect(buttonBeforeSettle).not.toBeNull();
      expect(buttonBeforeSettle?.textContent?.length ?? 0).toBeGreaterThan(0);
      expect(buttonBeforeSettle?.textContent?.length ?? 0).toBeLessThan(fullStreamingText.length);

      rerender(
        <App chatSurfaceMode="compact" composerHidden messages={[settledAssistantMessage]} />,
      );

      await act(async () => {
        await vi.advanceTimersByTimeAsync(11000);
      });

      expect(container.querySelector('.compact-chat-capsule-text')).toHaveTextContent(fullStreamingText);
    } finally {
      vi.useRealTimers();
    }
  });

  it('does not use historical assistant or user messages as compact speech preview text', () => {
    const assistantMessage = parseChatMessage({
      id: 'assistant-compact-priority',
      role: 'assistant',
      author: 'Neko',
      time: '10:00',
      createdAt: 1,
      blocks: [{ type: 'text', text: '先看我这边的引导内容' }],
    });
    const userMessage = parseChatMessage({
      id: 'user-compact-priority',
      role: 'user',
      author: 'You',
      time: '10:01',
      createdAt: 2,
      blocks: [{ type: 'text', text: '这是我刚刚发出的内容' }],
    });

    const { container } = render(
      <App chatSurfaceMode="compact" composerHidden messages={[assistantMessage, userMessage]} />,
    );

    expect(container.querySelector('.compact-chat-capsule-text')).toHaveTextContent(DEFAULT_CHAT_COMPANION_EMPTY_STATE_FALLBACK);
    expect(container.querySelector('.compact-chat-capsule-text')).not.toHaveTextContent('先看我这边的引导内容');
    expect(container.querySelector('.compact-chat-capsule-text')).not.toHaveTextContent('这是我刚刚发出的内容');
  });

  it('does not reveal streaming compact text before speech playback starts', () => {
    const streamingText = '这是猫娘正在说的一整段内容，用来确认紧凑态显示当前流式消息时不会先把尾端省略掉。'.repeat(3);
    const message = parseChatMessage({
      id: 'assistant-compact-streaming-full',
      role: 'assistant',
      author: 'Neko',
      time: '10:01',
      createdAt: 2,
      blocks: [{ type: 'text', text: streamingText }],
      status: 'streaming',
    });

    const { container } = render(<App chatSurfaceMode="compact" composerHidden messages={[message]} />);

    const preview = container.querySelector('.compact-chat-capsule-text');
    expect(preview).toHaveAttribute('data-compact-preview-streaming', 'true');
    expect(preview?.textContent ?? '').toBe('');
  });

  it('hides compact empty-state copy when the tutorial takes chat buttons', async () => {
    const { container } = render(<App chatSurfaceMode="compact" composerHidden messages={[]} />);

    const preview = container.querySelector('.compact-chat-capsule-text');
    expect(preview).not.toBeNull();
    expect(preview).toHaveTextContent(DEFAULT_CHAT_COMPANION_EMPTY_STATE_FALLBACK);

    act(() => {
      document.body.classList.add('yui-guide-standalone-input-shield-active');
    });

    await waitFor(() => {
      expect(preview?.textContent ?? '').toBe('');
    });
    expect(preview).not.toHaveTextContent(DEFAULT_CHAT_COMPANION_EMPTY_STATE_FALLBACK);
  });

  it('keeps tutorial guide streaming text fully readable in the compact capsule', () => {
    const initialText = '先点这里打开对话。';
    const updatedText = '先点这里打开对话，然后输入一句问候，后面这一长串教程台词也要自动向左滚动，让最新内容进入胶囊可视区域。';
    const initialMessage = parseChatMessage({
      id: 'yui-guide-chat-compact-input',
      role: 'assistant',
      author: 'YUI',
      time: '10:01',
      createdAt: 2,
      blocks: [{ type: 'text', text: initialText }],
      status: 'streaming',
    });
    const updatedMessage = parseChatMessage({
      ...initialMessage,
      blocks: [{ type: 'text', text: updatedText }],
    });

    const { container, rerender } = render(
      <App chatSurfaceMode="compact" composerHidden messages={[initialMessage]} />,
    );

    const preview = container.querySelector('.compact-chat-capsule-text') as HTMLSpanElement;
    expect(preview).not.toBeNull();
    stubCompactSpeechOverflow(container, 320, 100);
    expect(preview).toHaveAttribute('data-compact-preview-streaming', 'false');
    expect(preview).toHaveAttribute('data-compact-preview-scrollable', 'true');
    expect(preview).toHaveTextContent(initialText);

    rerender(<App chatSurfaceMode="compact" composerHidden messages={[updatedMessage]} />);

    expect(container.querySelector('.compact-chat-capsule-text')).toHaveTextContent(updatedText);
    // 引导台词逐字出来时显示句尾：单行那一层整段往左挪，左边渐隐
    expectCompactSpeechTail(container, 220);
  });

  it('does not replay tutorial guide text animation when a later stream patch arrives', async () => {
    vi.useFakeTimers();
    try {
      const partialText = '这一句已经显示到中段。';
      const fullText = '这一句已经显示到中段。后面继续追加的教程台词应该直接接上当前流式文本，而不是先回到开头再快速滚动。';
      const partialMessage = parseChatMessage({
        id: 'yui-guide-progressive-compact-line',
        role: 'assistant',
        author: 'YUI',
        time: '10:01',
        createdAt: 2,
        blocks: [{ type: 'text', text: partialText }],
        status: 'streaming',
      });
      const fullMessage = parseChatMessage({
        ...partialMessage,
        blocks: [{ type: 'text', text: fullText }],
      });

      const { container, rerender } = render(
        <App chatSurfaceMode="compact" composerHidden messages={[partialMessage]} />,
      );

      await act(async () => {
        await vi.advanceTimersByTimeAsync(120);
      });
      expect(container.querySelector('.compact-chat-capsule-text')).toHaveTextContent(partialText);

      rerender(<App chatSurfaceMode="compact" composerHidden messages={[fullMessage]} />);

      expect(container.querySelector('.compact-chat-capsule-text')).toHaveTextContent(fullText);
    } finally {
      vi.useRealTimers();
    }
  });

  it('shows tutorial guide streaming text in the compact capsule immediately', () => {
    const guideText = '这里是新手教程台词，应该直接进入胶囊预览，不等待普通助手语音播放状态。'.repeat(2);
    const message = parseChatMessage({
      id: 'yui-guide-day1-line-1',
      role: 'assistant',
      author: '林悠怡',
      time: '10:01',
      createdAt: 2,
      blocks: [{ type: 'text', text: guideText }],
      status: 'streaming',
    });

    const { container } = render(<App chatSurfaceMode="compact" composerHidden messages={[message]} />);

    const preview = container.querySelector('.compact-chat-capsule-text');
    expect(preview).toHaveAttribute('data-compact-preview-streaming', 'false');
    expect(preview).toHaveAttribute('data-compact-preview-scrollable', 'true');
    expect(preview).toHaveTextContent(guideText);
  });

  it('does not merge the previous tutorial guide line into the next compact capsule line', () => {
    const firstText = '上一句教程台词已经播放完。';
    const secondText = '这一句教程台词刚开始流式播放，胶囊里只能看到这一句。';
    const firstMessage = parseChatMessage({
      id: 'yui-guide-day1-line-1',
      role: 'assistant',
      author: '林悠怡',
      time: '10:01',
      createdAt: 2,
      blocks: [{ type: 'text', text: firstText }],
      status: 'sent',
    });
    const secondMessage = parseChatMessage({
      id: 'yui-guide-day1-line-2',
      role: 'assistant',
      author: '林悠怡',
      time: '10:01',
      createdAt: 3,
      blocks: [{ type: 'text', text: secondText }],
      status: 'streaming',
    });

    const { container } = render(
      <App chatSurfaceMode="compact" composerHidden messages={[firstMessage, secondMessage]} />,
    );

    const preview = container.querySelector('.compact-chat-capsule-text');
    expect(preview).toHaveTextContent(secondText);
    expect(preview).not.toHaveTextContent(firstText);
  });

  it('auto-scrolls long tutorial guide text to the latest capsule text', () => {
    const firstText = '这是新手教程胶囊里一段较长的台词，刚出现时应该跟随到末尾。';
    const secondText = `${firstText}后面继续补充更长的说明，胶囊文本需要向左滚动来露出最新内容。`;
    const firstMessage = parseChatMessage({
      id: 'yui-guide-scroll-line',
      role: 'assistant',
      author: '林悠怡',
      time: '10:01',
      createdAt: 2,
      blocks: [{ type: 'text', text: firstText }],
      status: 'streaming',
    });
    const secondMessage = parseChatMessage({
      ...firstMessage,
      blocks: [{ type: 'text', text: secondText }],
    });

    const { container, rerender } = render(
      <App chatSurfaceMode="compact" composerHidden messages={[firstMessage]} />,
    );
    const preview = container.querySelector('.compact-chat-capsule-text') as HTMLSpanElement;
    expect(preview).not.toBeNull();
    stubCompactSpeechOverflow(container, 420, 120);

    rerender(<App chatSurfaceMode="compact" composerHidden messages={[secondMessage]} />);

    expectCompactSpeechTail(container, 300);
    expect(preview).toHaveTextContent(secondText);
  });

  it('falls back to revealing compact streaming text when playback state never arrives', async () => {
    vi.useFakeTimers();
    const streamingText = '主动搭话进入紧凑态时，即使语音播放状态没有及时到达，也应该显示这段文本。';
    const message = parseChatMessage({
      id: 'assistant-compact-streaming-proactive-fallback',
      role: 'assistant',
      author: 'Neko',
      time: '10:01',
      createdAt: 2,
      blocks: [{ type: 'text', text: streamingText }],
      status: 'streaming',
    });

    try {
      const { container } = render(<App chatSurfaceMode="compact" composerHidden messages={[message]} />);

      expect(container.querySelector('.compact-chat-capsule-text')?.textContent ?? '').toBe('');

      await act(async () => {
        await vi.advanceTimersByTimeAsync(1400);
      });

      const visibleLength = container.querySelector('.compact-chat-capsule-text')?.textContent?.length ?? 0;
      expect(visibleLength).toBeGreaterThan(0);
      expect(visibleLength).toBeLessThan(streamingText.length);
      expect(container.querySelector('.compact-chat-capsule-text')).toHaveTextContent(
        streamingText.slice(0, visibleLength),
      );
    } finally {
      vi.useRealTimers();
    }
  });

  it('keeps proactive compact speech focused on the current turn instead of an old assistant reply', async () => {
    vi.useFakeTimers();
    const previousAssistantText = '上一轮猫娘已经说完的话，不应该混进这次主动搭话。';
    const currentProactiveText = '现在主动搭话正在说的新内容，紧凑框应该从这里开始显示。';
    const previousAssistantMessage = parseChatMessage({
      id: 'assistant-compact-previous-turn',
      role: 'assistant',
      author: 'Neko',
      time: '10:00',
      createdAt: 1,
      blocks: [{ type: 'text', text: previousAssistantText }],
      status: 'sent',
    });
    const currentProactiveMessage = parseChatMessage({
      id: 'assistant-compact-current-proactive',
      role: 'assistant',
      author: 'Neko',
      time: '10:02',
      createdAt: 60000,
      blocks: [{ type: 'text', text: currentProactiveText }],
      status: 'streaming',
    });

    try {
      const { container } = render(
        <App chatSurfaceMode="compact" composerHidden messages={[previousAssistantMessage, currentProactiveMessage]} />,
      );

      await act(async () => {
        await vi.advanceTimersByTimeAsync(1400);
      });

      const previewText = container.querySelector('.compact-chat-capsule-text')?.textContent ?? '';
      expect(previewText.length).toBeGreaterThan(0);
      expect(previewText).toBe(currentProactiveText.slice(0, previewText.length));
      expect(previewText).not.toContain(previousAssistantText.slice(0, 4));
    } finally {
      vi.useRealTimers();
    }
  });

  it('drops the ordinary assistant preview when theater takes over the capsule', async () => {
    const previousAssistantText = '这是进入小剧场之前残留的猫娘回复。';
    const previousAssistantMessage = parseChatMessage({
      id: 'assistant-before-theater',
      role: 'assistant',
      author: 'Neko',
      time: '10:00',
      createdAt: 1,
      blocks: [{ type: 'text', text: previousAssistantText }],
      status: 'streaming',
    });
    const { container, rerender } = render(
      <App chatSurfaceMode="compact" messages={[previousAssistantMessage]} />,
    );

    await waitFor(() => {
      expect(container.querySelector('.compact-chat-capsule-text')?.textContent?.length ?? 0).toBeGreaterThan(0);
    });
    const visibleOrdinaryPreview = container.querySelector('.compact-chat-capsule-text')?.textContent ?? '';
    expect(previousAssistantText.startsWith(visibleOrdinaryPreview)).toBe(true);

    rerender(
      <App
        chatSurfaceMode="compact"
        messages={[previousAssistantMessage]}
        theaterPresentation={{
          active: true,
          phase: 'loading',
          history: [],
          suggestedInputs: [],
        }}
      />,
    );

    await waitFor(() => {
      expect(container.querySelector('.compact-chat-capsule-text')).not.toHaveTextContent(visibleOrdinaryPreview);
    });
  });

  it('keeps the compact caption moving forward when a new bubble joins the same turn instead of replaying it', async () => {
    vi.useFakeTimers();
    const firstBubbleText = '猫娘先说出来的第一段内容，紧凑输入条会逐字显示这一句。';
    const secondBubbleText = '紧接着猫娘又补了第二段，字幕应该接着往后追加而不是从头重播。';
    const makeBubble = (id: string, text: string, status: 'streaming' | 'sent', createdAt: number) =>
      parseChatMessage({
        id,
        role: 'assistant',
        author: 'Neko',
        time: '10:01',
        createdAt,
        blocks: [{ type: 'text', text }],
        status,
      });

    try {
      const firstStreaming = makeBubble('assistant-compact-turn-bubble-1', firstBubbleText, 'streaming', 2);
      const { container, rerender } = render(
        <App chatSurfaceMode="compact" composerHidden messages={[firstStreaming]} />,
      );

      await act(async () => {
        await vi.advanceTimersByTimeAsync(1400);
      });

      const revealedBefore = container.querySelector('.compact-chat-capsule-text')?.textContent ?? '';
      expect(revealedBefore.length).toBeGreaterThan(0);
      expect(firstBubbleText.startsWith(revealedBefore)).toBe(true);

      // Same turn (createdAt within the merge window): the merged preview re-keys
      // to the new bubble's id, but the caption must keep the already-revealed
      // prefix and continue, not rewind to empty and replay the whole turn.
      const firstSent = makeBubble('assistant-compact-turn-bubble-1', firstBubbleText, 'sent', 2);
      const secondStreaming = makeBubble('assistant-compact-turn-bubble-2', secondBubbleText, 'streaming', 5);
      rerender(<App chatSurfaceMode="compact" composerHidden messages={[firstSent, secondStreaming]} />);

      await act(async () => {
        await vi.advanceTimersByTimeAsync(50);
      });

      const revealedAfter = container.querySelector('.compact-chat-capsule-text')?.textContent ?? '';
      const combinedText = `${firstBubbleText} ${secondBubbleText}`;
      // Did not replay from zero, and what stays on screen is a forward
      // continuation of what was already revealed.
      expect(revealedAfter.length).toBeGreaterThanOrEqual(revealedBefore.length);
      expect(revealedAfter.startsWith(revealedBefore)).toBe(true);
      expect(combinedText.startsWith(revealedAfter)).toBe(true);

      // And it keeps moving forward into the appended bubble — proving the
      // caption source switched to the merged turn rather than freezing on the
      // first bubble's revealed prefix.
      await act(async () => {
        await vi.advanceTimersByTimeAsync(8000);
      });

      const revealedLater = container.querySelector('.compact-chat-capsule-text')?.textContent ?? '';
      expect(revealedLater.length).toBeGreaterThan(firstBubbleText.length);
      expect(combinedText.startsWith(revealedLater)).toBe(true);
    } finally {
      vi.useRealTimers();
    }
  });

  it('keeps appending when a new bubble joins a speech-revealed turn with no further playback signal', async () => {
    vi.useFakeTimers();
    const firstBubbleText = '第一段由语音播放揭示完。';
    const secondBubbleText = '第二段同 turn 追加，但这次没有任何播放状态或不可用事件到达。';
    const makeBubble = (id: string, text: string, status: 'streaming' | 'sent', createdAt: number) =>
      parseChatMessage({
        id,
        role: 'assistant',
        author: 'Neko',
        time: '10:01',
        createdAt,
        blocks: [{ type: 'text', text }],
        status,
      });

    try {
      const firstStreaming = makeBubble('assistant-compact-speech-turn-bubble-1', firstBubbleText, 'streaming', 2);
      const { container, rerender } = render(
        <App chatSurfaceMode="compact" composerHidden messages={[firstStreaming]} />,
      );

      // First bubble is revealed by real speech playback (not the fallback path).
      act(() => {
        window.dispatchEvent(new CustomEvent('neko-speech-playback-state', {
          detail: {
            active: true,
            audioContextTime: 0,
            playbackStartAudioTime: 0,
            playbackEndAudioTime: 1,
            updatedAt: Date.now(),
          },
        }));
      });
      await act(async () => {
        await vi.advanceTimersByTimeAsync(1500);
      });
      // Playback ends — the first bubble settles to its full text.
      act(() => {
        window.dispatchEvent(new CustomEvent('neko-speech-playback-state', {
          detail: {
            active: false,
            audioContextTime: 1,
            playbackStartAudioTime: 0,
            playbackEndAudioTime: 1,
            updatedAt: Date.now(),
          },
        }));
      });
      await act(async () => {
        await vi.advanceTimersByTimeAsync(100);
      });
      const revealedBefore = container.querySelector('.compact-chat-capsule-text')?.textContent ?? '';
      expect(revealedBefore.length).toBeGreaterThan(0);

      // Same-turn bubble arrives, but NO further playback state and NO
      // speech-unavailable event. The fallback safety net must still reveal the
      // appended text instead of freezing on the seeded prefix.
      const firstSent = makeBubble('assistant-compact-speech-turn-bubble-1', firstBubbleText, 'sent', 2);
      const secondStreaming = makeBubble('assistant-compact-speech-turn-bubble-2', secondBubbleText, 'streaming', 5);
      rerender(<App chatSurfaceMode="compact" composerHidden messages={[firstSent, secondStreaming]} />);

      // The same-turn append should start moving immediately from the seeded
      // prefix instead of waiting for the fallback safety timer.
      await act(async () => {
        await vi.advanceTimersByTimeAsync(250);
      });
      const revealedImmediately = container.querySelector('.compact-chat-capsule-text')?.textContent ?? '';
      expect(revealedImmediately.length).toBeGreaterThan(revealedBefore.length);
      expect(`${firstBubbleText} ${secondBubbleText}`.startsWith(revealedImmediately)).toBe(true);

      await act(async () => {
        await vi.advanceTimersByTimeAsync(8000);
      });

      const revealedLater = container.querySelector('.compact-chat-capsule-text')?.textContent ?? '';
      expect(revealedLater.length).toBeGreaterThan(firstBubbleText.length);
      expect(`${firstBubbleText} ${secondBubbleText}`.startsWith(revealedLater)).toBe(true);
    } finally {
      vi.useRealTimers();
    }
  });

  it('uses compact caption events as the live same-turn display source without waiting for message bubbles', async () => {
    vi.useFakeTimers();
    const firstCaption = '第一句由紧凑字幕事件直接驱动显示。';
    const secondCaption = '第二句只通过同 turn 字幕事件追加，不等待历史气泡入队。';

    try {
      const { container } = render(<App chatSurfaceMode="compact" composerHidden messages={[]} />);

      act(() => {
        window.dispatchEvent(new CustomEvent('neko-assistant-turn-start', {
          detail: {
            turnId: 'compact-caption-event-turn',
            source: 'test',
          },
        }));
        window.dispatchEvent(new CustomEvent('neko-compact-caption-update', {
          detail: {
            turnId: 'compact-caption-event-turn',
            segmentId: 'compact-caption-event-turn:segment:1',
            text: firstCaption,
          },
        }));
        window.dispatchEvent(new CustomEvent('neko-speech-playback-state', {
          detail: {
            active: true,
            turnId: 'compact-caption-event-turn',
            playbackTurnId: 'compact-caption-event-turn',
            audioContextTime: 0,
            playbackStartAudioTime: 0,
            playbackEndAudioTime: 1,
            updatedAt: Date.now(),
          },
        }));
      });
      await act(async () => {
        await vi.advanceTimersByTimeAsync(1500);
      });

      const revealedBefore = container.querySelector('.compact-chat-capsule-text')?.textContent ?? '';
      expect(revealedBefore.length).toBeGreaterThan(0);
      expect(firstCaption.startsWith(revealedBefore)).toBe(true);

      act(() => {
        window.dispatchEvent(new CustomEvent('neko-compact-caption-update', {
          detail: {
            turnId: 'compact-caption-event-turn',
            segmentId: 'compact-caption-event-turn:segment:2',
            text: secondCaption,
          },
        }));
      });
      await act(async () => {
        await vi.advanceTimersByTimeAsync(250);
      });

      const revealedAfter = container.querySelector('.compact-chat-capsule-text')?.textContent ?? '';
      const mergedCaption = `${firstCaption} ${secondCaption}`;
      expect(revealedAfter.length).toBeGreaterThan(revealedBefore.length);
      expect(revealedAfter.startsWith(revealedBefore)).toBe(true);
      expect(mergedCaption.startsWith(revealedAfter)).toBe(true);
    } finally {
      vi.useRealTimers();
    }
  });

  it('waits where the caption leaves a table out until her voice has read it', async () => {
    vi.useFakeTimers();
    const turnId = 'compact-caption-table-turn';
    const before = '三家店的布丁我都比过了。';
    const after = '我最想去河边那家，你呢？';
    const table = 40;
    const start = Date.now();
    const send = (name: string, detail: Record<string, unknown>) => window.dispatchEvent(new CustomEvent(name, { detail: { turnId, ...detail } }));
    const seconds = (before.length + table + after.length) / 5;
    const beat = () => send('neko-speech-playback-state', {
      active: true, playbackTurnId: turnId, audioContextTime: (Date.now() - start) / 1000,
      playbackStartAudioTime: 0, playbackEndAudioTime: seconds, updatedAt: Date.now(),
    });
    try {
      const { container } = render(<App chatSurfaceMode="compact" composerHidden messages={[]} />);
      act(() => {
        send('neko-assistant-turn-start', { source: 'test' });
        send('neko-compact-caption-update', { segmentId: 's0', text: '来。' });
        send('neko-compact-caption-update', { segmentId: 's1', text: `${before} ${after}`, pauses: [{ at: before.length, spoken: table }] });
        beat();
      });
      const shownAfter = async (ms: number) => {
        for (const until = start + ms; Date.now() < until;) {
          await act(async () => { await vi.advanceTimersByTimeAsync(200); });
          act(beat);
        }
        return container.querySelector('.compact-chat-capsule-text')?.textContent ?? '';
      };
      // The words before the table keep up with her voice instead of being spread over the whole reply.
      const early = await shownAfter(1600);
      expect(early.length).toBeGreaterThanOrEqual(6);
      expect(await shownAfter(4000)).toBe(`来。 ${before}`);
      expect(await shownAfter((before.length + table) * 200)).toBe(`来。 ${before}`);
      const later = await shownAfter((before.length + table) * 200 + 2400);
      expect(later.length).toBeGreaterThan(before.length + 5);
      expect(`来。 ${before} ${after}`.startsWith(later)).toBe(true);
    } finally {
      vi.useRealTimers();
    }
  });

  it('keeps waiting for the table when the audio runs dry, but not for good', async () => {
    vi.useFakeTimers();
    const turnId = 'compact-caption-table-gap';
    const send = (name: string, detail: Record<string, unknown>) => act(() => {
      window.dispatchEvent(new CustomEvent(name, { detail: { turnId, ...detail } }));
    });
    const beat = (active: boolean, at: number) => send('neko-speech-playback-state', {
      active, ended: false, playbackTurnId: turnId, audioContextTime: at,
      playbackStartAudioTime: 0, playbackEndAudioTime: 1, updatedAt: Date.now(),
    });
    try {
      const { container } = render(<App chatSurfaceMode="compact" composerHidden messages={[]} />);
      const shown = async (ms: number) => {
        await act(async () => { await vi.advanceTimersByTimeAsync(ms); });
        return container.querySelector('.compact-chat-capsule-text')?.textContent ?? '';
      };
      send('neko-assistant-turn-start', { source: 'test' });
      send('neko-compact-caption-update', { segmentId: 's1', text: '好。 你挑一个吧，我都可以的。', pauses: [{ at: 2, spoken: 40 }] });
      for (let at = 0; at < 1; at += 0.2) {
        beat(true, at);
        await shown(200);
      }
      beat(false, 1);
      expect(await shown(3000)).toBe('好。');
      expect((await shown(5000)).length).toBeGreaterThan(5);
    } finally {
      vi.useRealTimers();
    }
  });

  // 大模型的字是一小段一小段连着来的，间隔远小于露一个字要的 125 毫秒。
  // 每来一段单独走一次 act：外层套一个大 act 的话，中间的更新会攒到最后才一起渲染，测不出来一段就打断一次的问题
  const createDenseCaption = (turnId: string, text: string, everyMs: number) => {
    let length = 0;
    let elapsed = 0;
    const push = () => act(() => {
      length = Math.min(text.length, length + 2);
      window.dispatchEvent(new CustomEvent('neko-compact-caption-update', {
        detail: { turnId, segmentId: `${turnId}:segment:1`, text: text.slice(0, length) },
      }));
    });
    act(() => {
      window.dispatchEvent(new CustomEvent('neko-assistant-turn-start', { detail: { turnId, source: 'test' } }));
    });
    push();
    return async (untilMs: number) => {
      while (elapsed < untilMs) {
        const step = Math.min(everyMs - (elapsed % everyMs), untilMs - elapsed);
        await act(async () => { await vi.advanceTimersByTimeAsync(step); });
        elapsed += step;
        if (elapsed % everyMs === 0) push();
      }
    };
  };
  const DENSE_CAPTION = '字一段接一段地来，中间隔得比露出一个字还短，聊天条也要一直往前走，不能停在原地等她把话全部写完。'.repeat(4);

  it.each([50, 80, 100])('keeps revealing at the readable clock while caption text arrives every %d ms', async (everyMs) => {
    vi.useFakeTimers();
    const turnId = `compact-dense-voiced-${everyMs}`;
    try {
      const { container } = render(<App chatSurfaceMode="compact" composerHidden messages={[]} />);
      const visible = () => container.querySelector('.compact-chat-capsule-text')?.textContent ?? '';
      const streamUntil = createDenseCaption(turnId, DENSE_CAPTION, everyMs);

      // 声音还没出来，字不抢在前面
      await streamUntil(400);
      expect(visible()).toBe('');

      act(() => {
        window.dispatchEvent(new CustomEvent('neko-speech-playback-state', {
          detail: {
            active: true,
            turnId,
            playbackTurnId: turnId,
            audioContextTime: 0,
            playbackStartAudioTime: 0,
            playbackEndAudioTime: 1,
            updatedAt: Date.now(),
          },
        }));
      });
      for (let second = 1; second <= 3; second += 1) {
        await streamUntil(400 + second * 1000);
        expect(visible().length).toBeGreaterThanOrEqual(second * 8 - 1);
        expect(visible().length).toBeLessThanOrEqual(second * 8);
      }
      expect(DENSE_CAPTION.startsWith(visible())).toBe(true);
    } finally {
      vi.useRealTimers();
    }
  });

  it('starts revealing 700 ms after the first text when no speech arrives, even if text keeps coming', async () => {
    vi.useFakeTimers();
    try {
      const { container } = render(<App chatSurfaceMode="compact" composerHidden messages={[]} />);
      const visibleLength = () => container.querySelector('.compact-chat-capsule-text')?.textContent?.length ?? 0;
      const streamUntil = createDenseCaption('compact-dense-silent', DENSE_CAPTION, 80);

      await streamUntil(680);
      expect(visibleLength()).toBe(0);
      // 到点先露一个字，之后每秒 8 个
      await streamUntil(2700);
      expect(visibleLength()).toBeGreaterThanOrEqual(16);
      expect(visibleLength()).toBeLessThanOrEqual(17);
    } finally {
      vi.useRealTimers();
    }
  });

  it('keeps walking while the chat is folded, so unfolding mid-sentence lands where she is', async () => {
    vi.useFakeTimers();
    try {
      const { container, rerender } = render(<App chatSurfaceMode="compact" composerHidden messages={[]} />);
      const streamUntil = createDenseCaption('compact-dense-folded', DENSE_CAPTION, 80);
      await streamUntil(300);
      rerender(<App chatSurfaceMode="minimized" composerHidden messages={[]} />);
      await streamUntil(2700);
      rerender(<App chatSurfaceMode="compact" composerHidden messages={[]} />);
      await act(async () => { await vi.advanceTimersByTimeAsync(16); });
      const visibleLength = container.querySelector('.compact-chat-capsule-text')?.textContent?.length ?? 0;
      expect(visibleLength).toBeGreaterThanOrEqual(16);
      expect(visibleLength).toBeLessThanOrEqual(17);
    } finally {
      vi.useRealTimers();
    }
  });

  const sendCaption = (turnId: string, text: string) => window.dispatchEvent(new CustomEvent('neko-compact-caption-update', {
    detail: { turnId, segmentId: `${turnId}:segment:1`, text },
  }));
  const sendPlayback = (turnId: string, active: boolean, ended = !active) => window.dispatchEvent(new CustomEvent('neko-speech-playback-state', {
    detail: {
      active,
      ended,
      turnId,
      playbackTurnId: turnId,
      audioContextTime: active ? 0 : 1,
      playbackStartAudioTime: 0,
      playbackEndAudioTime: 1,
      updatedAt: Date.now(),
    },
  }));

  it('paces text that arrives after the voice has stopped instead of jumping over the pause', async () => {
    vi.useFakeTimers();
    const turnId = 'compact-caption-after-voice';
    const firstPart = '前半句已经念完了。';
    const fullText = `${firstPart}停了好一会儿，后半句才接着来，应该照样一个字一个字地露出来。`;
    try {
      const { container } = render(<App chatSurfaceMode="compact" composerHidden messages={[]} />);
      const visible = () => container.querySelector('.compact-chat-capsule-text')?.textContent ?? '';
      act(() => {
        window.dispatchEvent(new CustomEvent('neko-assistant-turn-start', { detail: { turnId, source: 'test' } }));
        sendCaption(turnId, firstPart);
        sendPlayback(turnId, true);
      });
      await act(async () => { await vi.advanceTimersByTimeAsync(500); });
      expect(visible().length).toBeLessThan(firstPart.length);
      // 声音停了：已经到的字一次露完
      act(() => { sendPlayback(turnId, false); });
      await act(async () => { await vi.advanceTimersByTimeAsync(3000); });
      expect(visible()).toBe(firstPart);

      act(() => { sendCaption(turnId, fullText); });
      await act(async () => { await vi.advanceTimersByTimeAsync(1000); });
      const revealed = visible().length - firstPart.length;
      expect(revealed).toBeGreaterThanOrEqual(7);
      expect(revealed).toBeLessThanOrEqual(8);
    } finally {
      vi.useRealTimers();
    }
  });

  it.each(['compact', 'minimized'] as const)('keeps its pace through a gap in the voice and shows the rest only when she is through (%s)', async (surface) => {
    vi.useFakeTimers();
    const turnId = `compact-voice-gap-${surface}`;
    try {
      const { container, rerender } = render(<App chatSurfaceMode="compact" composerHidden messages={[]} />);
      const visible = () => container.querySelector('.compact-chat-capsule-text')?.textContent ?? '';
      const show = (mode: 'compact' | 'minimized') => rerender(<App chatSurfaceMode={mode} composerHidden messages={[]} />);
      const run = (ms: number) => act(async () => { await vi.advanceTimersByTimeAsync(ms); });
      act(() => {
        window.dispatchEvent(new CustomEvent('neko-assistant-turn-start', { detail: { turnId, source: 'test' } }));
        sendCaption(turnId, DENSE_CAPTION.slice(0, 100));
      });
      show(surface);
      act(() => { sendPlayback(turnId, true); });
      await run(1000);
      // 下一句还没合成出来，声音断了一秒；这期间又来了字
      act(() => { sendPlayback(turnId, false, false); });
      await run(500);
      act(() => { sendCaption(turnId, DENSE_CAPTION.slice(0, 140)); });
      await run(500);
      act(() => { sendPlayback(turnId, true); });
      await run(1000);
      show('compact');
      expect(visible().length).toBeGreaterThanOrEqual(22);
      expect(visible().length).toBeLessThanOrEqual(24);

      // 又断了一下，这次后面没有了，过一会儿才知道
      show(surface);
      act(() => { sendPlayback(turnId, false, false); });
      await run(250);
      act(() => { sendCaption(turnId, DENSE_CAPTION.slice(0, 160)); });
      await run(250);
      show('compact');
      expect(visible().length).toBeLessThanOrEqual(28);
      show(surface);
      act(() => { sendPlayback(turnId, false); });
      await run(50);
      show('compact');
      expect(visible()).toBe(DENSE_CAPTION.slice(0, 160));
    } finally {
      vi.useRealTimers();
    }
  });

  it('shows the rest when audio that names no turn stops, since nothing will say it has ended', async () => {
    vi.useFakeTimers();
    const text = DENSE_CAPTION.slice(0, 60);
    try {
      const { container } = render(<App chatSurfaceMode="compact" composerHidden messages={[]} />);
      const visible = () => container.querySelector('.compact-chat-capsule-text')?.textContent ?? '';
      act(() => {
        window.dispatchEvent(new CustomEvent('neko-assistant-turn-start', { detail: { turnId: 'compact-nameless-voice', source: 'test' } }));
        sendCaption('compact-nameless-voice', text);
        sendPlayback('', true);
      });
      await act(async () => { await vi.advanceTimersByTimeAsync(1000); });
      expect(visible().length).toBeGreaterThanOrEqual(7);
      expect(visible().length).toBeLessThanOrEqual(8);
      act(() => { sendPlayback('', false, false); });
      await act(async () => { await vi.advanceTimersByTimeAsync(50); });
      expect(visible()).toBe(text);
    } finally {
      vi.useRealTimers();
    }
  });

  it('keeps its pace when a new bubble joins the turn in a gap, and still finishes with her voice', async () => {
    vi.useFakeTimers();
    const turnId = 'compact-gap-then-bubble';
    const firstText = DENSE_CAPTION.slice(0, 60);
    const secondText = DENSE_CAPTION.slice(60, 120);
    const bubble = (id: string, text: string, status: 'streaming' | 'sent') => parseChatMessage({
      id, role: 'assistant', author: 'Neko', time: '10:01', createdAt: 2, turnId, blocks: [{ type: 'text', text }], status,
    });
    try {
      const { container, rerender } = render(
        <App chatSurfaceMode="compact" composerHidden messages={[bubble('gap-bubble-1', firstText, 'streaming')]} />,
      );
      const visible = () => container.querySelector('.compact-chat-capsule-text')?.textContent ?? '';
      act(() => { sendPlayback(turnId, true); });
      await act(async () => { await vi.advanceTimersByTimeAsync(1000); });
      act(() => {
        sendPlayback(turnId, false, false);
        rerender(
          <App
            chatSurfaceMode="compact"
            composerHidden
            messages={[bubble('gap-bubble-1', firstText, 'sent'), bubble('gap-bubble-2', secondText, 'streaming')]}
          />,
        );
      });
      await act(async () => { await vi.advanceTimersByTimeAsync(1000); });
      expect(visible().length).toBeGreaterThanOrEqual(14);
      expect(visible().length).toBeLessThanOrEqual(16);
      act(() => { sendPlayback(turnId, false); });
      await act(async () => { await vi.advanceTimersByTimeAsync(50); });
      expect(visible()).toBe(`${firstText} ${secondText}`);
    } finally {
      vi.useRealTimers();
    }
  });

  it('shows everything at once when the voice stops while the chat is folded, even if it had started by itself', async () => {
    vi.useFakeTimers();
    const turnId = 'compact-folded-voice';
    try {
      const { container, rerender } = render(<App chatSurfaceMode="compact" composerHidden messages={[]} />);
      act(() => {
        window.dispatchEvent(new CustomEvent('neko-assistant-turn-start', { detail: { turnId, source: 'test' } }));
        sendCaption(turnId, DENSE_CAPTION);
      });
      rerender(<App chatSurfaceMode="minimized" composerHidden messages={[]} />);
      // 声音来得晚，过了 700 毫秒先自己走；声音来了以后改由声音带着
      await act(async () => { await vi.advanceTimersByTimeAsync(1000); });
      act(() => { sendPlayback(turnId, true); });
      await act(async () => { await vi.advanceTimersByTimeAsync(1000); });
      act(() => { sendPlayback(turnId, false); });
      await act(async () => { await vi.advanceTimersByTimeAsync(50); });
      rerender(<App chatSurfaceMode="compact" composerHidden messages={[]} />);
      expect(container.querySelector('.compact-chat-capsule-text')?.textContent).toBe(DENSE_CAPTION);
    } finally {
      vi.useRealTimers();
    }
  });

  it('shows what had arrived when the voice stops, even if more text or the settlement lands before the next frame', async () => {
    vi.useFakeTimers();
    const before = DENSE_CAPTION.slice(0, 60);
    try {
      for (const next of ['text', 'settled'] as const) {
        const turnId = `compact-stop-then-${next}`;
        const { container, unmount } = render(<App chatSurfaceMode="compact" composerHidden messages={[]} />);
        const visible = () => container.querySelector('.compact-chat-capsule-text')?.textContent ?? '';
        act(() => {
          window.dispatchEvent(new CustomEvent('neko-assistant-turn-start', { detail: { turnId, source: 'test' } }));
          sendCaption(turnId, before);
          sendPlayback(turnId, true);
        });
        await act(async () => { await vi.advanceTimersByTimeAsync(1000); });
        expect(visible().length).toBeLessThanOrEqual(8);
        act(() => {
          sendPlayback(turnId, false);
          if (next === 'text') sendCaption(turnId, DENSE_CAPTION.slice(0, 120));
          else window.dispatchEvent(new CustomEvent('neko-assistant-turn-ending', { detail: { turnId, source: 'test' } }));
        });
        await act(async () => { await vi.advanceTimersByTimeAsync(50); });
        expect(visible()).toBe(before);
        // 停了以后才来的字照样一个一个露
        await act(async () => { await vi.advanceTimersByTimeAsync(1000); });
        const after = visible().length - before.length;
        expect(after).toBeGreaterThanOrEqual(next === 'text' ? 7 : 0);
        expect(after).toBeLessThanOrEqual(next === 'text' ? 8 : 0);
        unmount();
      }
    } finally {
      vi.useRealTimers();
    }
  });

  it('shows what had arrived when the voice stops, even if a new bubble joins the turn before the next frame', async () => {
    vi.useFakeTimers();
    const turnId = 'compact-stop-then-bubble';
    const firstText = DENSE_CAPTION.slice(0, 60);
    const bubble = (id: string, text: string, status: 'streaming' | 'sent') => parseChatMessage({
      id, role: 'assistant', author: 'Neko', time: '10:01', createdAt: 2, turnId, blocks: [{ type: 'text', text }], status,
    });
    try {
      const { container, rerender } = render(
        <App chatSurfaceMode="compact" composerHidden messages={[bubble('stop-bubble-1', firstText, 'streaming')]} />,
      );
      act(() => { sendPlayback(turnId, true); });
      await act(async () => { await vi.advanceTimersByTimeAsync(1000); });
      act(() => {
        sendPlayback(turnId, false);
        rerender(
          <App
            chatSurfaceMode="compact"
            composerHidden
            messages={[bubble('stop-bubble-1', firstText, 'sent'), bubble('stop-bubble-2', '后一个气泡接着来。', 'streaming')]}
          />,
        );
      });
      await act(async () => { await vi.advanceTimersByTimeAsync(50); });
      expect(container.querySelector('.compact-chat-capsule-text')?.textContent).toBe(firstText);
    } finally {
      vi.useRealTimers();
    }
  });

  // 窗口被挡住或最小化时浏览器不给新的一帧：先攒着，调一次返回的函数才走一帧
  const holdFrames = () => {
    const frames = new Map<number, FrameRequestCallback>();
    let frameId = 0;
    vi.spyOn(window, 'requestAnimationFrame').mockImplementation(callback => {
      frameId += 1;
      frames.set(frameId, callback);
      return frameId;
    });
    vi.spyOn(window, 'cancelAnimationFrame').mockImplementation(id => { frames.delete(id); });
    return () => act(() => {
      const due = [...frames.values()];
      frames.clear();
      due.forEach(callback => callback(performance.now()));
    });
  };

  it('shows the line when the voice came and went while the folded chat was getting no frames', async () => {
    vi.useFakeTimers();
    const turnId = 'compact-voice-without-frames';
    try {
      const { container, rerender } = render(<App chatSurfaceMode="minimized" composerHidden messages={[]} />);
      const runFrame = holdFrames();
      act(() => {
        window.dispatchEvent(new CustomEvent('neko-assistant-turn-start', { detail: { turnId, source: 'test' } }));
        sendCaption(turnId, DENSE_CAPTION);
      });
      await act(async () => { await vi.advanceTimersByTimeAsync(300); });
      act(() => { sendPlayback(turnId, true); });
      await act(async () => { await vi.advanceTimersByTimeAsync(1000); });
      act(() => { sendPlayback(turnId, false); });
      await act(async () => { await vi.advanceTimersByTimeAsync(1000); });
      rerender(<App chatSurfaceMode="compact" composerHidden messages={[]} />);
      runFrame();
      runFrame();
      expect(container.querySelector('.compact-chat-capsule-text')?.textContent).toBe(DENSE_CAPTION);
    } finally {
      vi.restoreAllMocks();
      vi.useRealTimers();
    }
  });

  it('does not spend the time it sat fully shown on text that arrives later', async () => {
    vi.useFakeTimers();
    const turnId = 'compact-caught-up';
    const firstPart = '先来一小句。';
    try {
      const { container } = render(<App chatSurfaceMode="compact" composerHidden messages={[]} />);
      const visible = () => container.querySelector('.compact-chat-capsule-text')?.textContent ?? '';
      act(() => {
        window.dispatchEvent(new CustomEvent('neko-assistant-turn-start', { detail: { turnId, source: 'test' } }));
        sendCaption(turnId, firstPart);
        sendPlayback(turnId, true);
      });
      await act(async () => { await vi.advanceTimersByTimeAsync(1500); });
      expect(visible()).toBe(firstPart);

      // 声音还在放，窗口被挡住两秒没有新的一帧，这期间又来了字
      const runFrame = holdFrames();
      await act(async () => { await vi.advanceTimersByTimeAsync(2000); });
      act(() => { sendCaption(turnId, `${firstPart}${DENSE_CAPTION}`); });
      runFrame();
      expect(visible()).toBe(firstPart);
      await act(async () => { await vi.advanceTimersByTimeAsync(130); });
      runFrame();
      expect(visible().length).toBe(firstPart.length + 1);
    } finally {
      vi.restoreAllMocks();
      vi.useRealTimers();
    }
  });

  it('replaces compact caption updates for the same segment instead of repeating prefixes', async () => {
    vi.useFakeTimers();
    const firstCaption = '第一句。';
    const secondPartialCaption = '第二句。';
    const secondFullCaption = '第二句话补全。';
    const mergedCaption = `${firstCaption} ${secondFullCaption}`;

    try {
      const { container } = render(<App chatSurfaceMode="compact" composerHidden messages={[]} />);

      act(() => {
        window.dispatchEvent(new CustomEvent('neko-assistant-turn-start', {
          detail: {
            turnId: 'compact-caption-segment-turn',
            source: 'test',
          },
        }));
        window.dispatchEvent(new CustomEvent('neko-compact-caption-update', {
          detail: {
            turnId: 'compact-caption-segment-turn',
            segmentId: 'compact-caption-segment-turn:segment:1',
            text: firstCaption,
          },
        }));
        window.dispatchEvent(new CustomEvent('neko-compact-caption-update', {
          detail: {
            turnId: 'compact-caption-segment-turn',
            segmentId: 'compact-caption-segment-turn:segment:2',
            text: secondPartialCaption,
          },
        }));
        window.dispatchEvent(new CustomEvent('neko-compact-caption-update', {
          detail: {
            turnId: 'compact-caption-segment-turn',
            segmentId: 'compact-caption-segment-turn:segment:2',
            text: secondFullCaption,
          },
        }));
      });

      await act(async () => {
        await vi.advanceTimersByTimeAsync(0);
      });

      act(() => {
        window.dispatchEvent(new CustomEvent('neko-assistant-speech-unavailable', {
          detail: {
            turnId: 'compact-caption-segment-turn',
            source: 'test',
          },
        }));
      });

      await act(async () => {
        await vi.advanceTimersByTimeAsync(3000);
      });

      const previewText = container.querySelector('.compact-chat-capsule-text')?.textContent ?? '';
      expect(previewText).toBe(mergedCaption);
      expect(previewText).not.toContain(`${secondPartialCaption} ${secondFullCaption}`);
    } finally {
      vi.useRealTimers();
    }
  });

  it('reveals compact streaming text when assistant speech is unavailable', async () => {
    vi.useFakeTimers();
    const streamingText = '语音不可用时，紧凑态仍然应该用文本速度显示猫娘正在说的内容。';
    const message = parseChatMessage({
      id: 'assistant-compact-streaming-speech-unavailable',
      role: 'assistant',
      author: 'Neko',
      time: '10:01',
      createdAt: 2,
      blocks: [{ type: 'text', text: streamingText }],
      status: 'streaming',
    });

    try {
      const { container } = render(<App chatSurfaceMode="compact" composerHidden messages={[message]} />);

      expect(container.querySelector('.compact-chat-capsule-text')?.textContent ?? '').toBe('');

      act(() => {
        window.dispatchEvent(new CustomEvent('neko-assistant-speech-unavailable', {
          detail: {
            code: 'TTS_CONNECTION_FAILED',
            source: 'tts_status',
          },
        }));
      });
      await act(async () => {
        await vi.advanceTimersByTimeAsync(1000);
      });

      const visibleLength = container.querySelector('.compact-chat-capsule-text')?.textContent?.length ?? 0;
      expect(visibleLength).toBeGreaterThan(0);
      expect(visibleLength).toBeLessThan(streamingText.length);
      expect(container.querySelector('.compact-chat-capsule-text')).toHaveTextContent(
        streamingText.slice(0, visibleLength),
      );
    } finally {
      vi.useRealTimers();
    }
  });

  it('reveals streaming compact text from actual speech playback at a readable clock', async () => {
    vi.useFakeTimers();
    const streamingText = '猫娘正在按语音播放进度显示这一整段内容。';
    const message = parseChatMessage({
      id: 'assistant-compact-streaming-progress',
      role: 'assistant',
      author: 'Neko',
      time: '10:01',
      createdAt: 2,
      blocks: [{ type: 'text', text: streamingText }],
      status: 'streaming',
    });

    try {
      const { container } = render(<App chatSurfaceMode="compact" composerHidden messages={[message]} />);

      act(() => {
        window.dispatchEvent(new CustomEvent('neko-speech-playback-state', {
          detail: {
            active: true,
            audioContextTime: 0,
            playbackStartAudioTime: 0,
            playbackEndAudioTime: 1,
            updatedAt: Date.now(),
          },
        }));
      });

      await act(async () => {
        await vi.advanceTimersByTimeAsync(1000);
      });

      const visibleLength = container.querySelector('.compact-chat-capsule-text')?.textContent?.length ?? 0;
      expect(visibleLength).toBeGreaterThanOrEqual(7);
      expect(visibleLength).toBeLessThanOrEqual(8);
      expect(container.querySelector('.compact-chat-capsule-text')).toHaveTextContent(
        streamingText.slice(0, visibleLength),
      );
    } finally {
      vi.useRealTimers();
    }
  });

  it('ignores speech playback state from a different assistant turn', async () => {
    vi.useFakeTimers();
    const streamingText = '当前 turn 的语音播放状态才能推动这段紧凑字幕。';
    const message = parseChatMessage({
      id: 'assistant-compact-streaming-progress-turn',
      role: 'assistant',
      author: 'Neko',
      time: '10:01',
      createdAt: 2,
      turnId: 'compact-current-playback-turn',
      blocks: [{ type: 'text', text: streamingText }],
      status: 'streaming',
    });

    try {
      const { container } = render(<App chatSurfaceMode="compact" composerHidden messages={[message]} />);

      act(() => {
        window.dispatchEvent(new CustomEvent('neko-speech-playback-state', {
          detail: {
            active: true,
            turnId: 'compact-previous-playback-turn',
            playbackTurnId: 'compact-previous-playback-turn',
            audioContextTime: 0,
            playbackStartAudioTime: 0,
            playbackEndAudioTime: 5,
            updatedAt: Date.now(),
          },
        }));
      });
      await act(async () => {
        await vi.advanceTimersByTimeAsync(500);
      });

      expect(container.querySelector('.compact-chat-capsule-text')?.textContent ?? '').toBe('');

      act(() => {
        window.dispatchEvent(new CustomEvent('neko-speech-playback-state', {
          detail: {
            active: true,
            turnId: 'compact-current-playback-turn',
            playbackTurnId: 'compact-current-playback-turn',
            audioContextTime: 0,
            playbackStartAudioTime: 0,
            playbackEndAudioTime: 1,
            updatedAt: Date.now(),
          },
        }));
      });

      await act(async () => {
        await vi.advanceTimersByTimeAsync(1000);
      });

      const visibleLength = container.querySelector('.compact-chat-capsule-text')?.textContent?.length ?? 0;
      expect(visibleLength).toBeGreaterThan(0);
      expect(container.querySelector('.compact-chat-capsule-text')).toHaveTextContent(
        streamingText.slice(0, visibleLength),
      );
    } finally {
      vi.useRealTimers();
    }
  });

  it('restores the compact empty state when active-route sync opens after the game turn starts', async () => {
    vi.useFakeTimers();
    const gameLine = '哈，这球终于被我拿下了！';
    const gameMessage = parseChatMessage({
      id: 'assistant-badminton-exit-line',
      role: 'assistant',
      author: 'YUI',
      time: '12:23',
      createdAt: 2,
      turnId: 'badminton-exit-turn',
      blocks: [{ type: 'text', text: gameLine }],
      status: 'streaming',
    });

    try {
      const { container, rerender } = render(<App chatSurfaceMode="compact" messages={[]} />);

      await act(async () => {
        await vi.advanceTimersByTimeAsync(1000);
      });
      expect(container.querySelector('.compact-chat-capsule-text')).toHaveTextContent(
        DEFAULT_CHAT_EMPTY_STATE_FALLBACK,
      );

      act(() => {
        window.dispatchEvent(new CustomEvent('neko-assistant-turn-start', {
          detail: {
            turnId: 'badminton-exit-turn',
            source: 'visible_assistant_bubble',
            meta: {
              source: 'game_route',
              kind: 'badminton',
              session_id: 'badminton-session',
              mirror: {
                kind: 'badminton',
                session_id: 'badminton-session',
                event: {},
              },
            },
          },
        }));
        window.dispatchEvent(new CustomEvent('neko-game-window-state-change', {
          detail: {
            action: 'opened',
            gameType: 'badminton',
            sessionId: 'badminton-session',
          },
        }));
      });
      rerender(<App chatSurfaceMode="compact" messages={[gameMessage]} />);
      await act(async () => {
        await vi.advanceTimersByTimeAsync(20);
      });
      expect(container.querySelector('.compact-chat-capsule-text')?.textContent ?? '').toBe('');

      act(() => {
        window.dispatchEvent(new CustomEvent('neko-game-window-state-change', {
          detail: {
            action: 'closed',
            gameType: 'badminton',
            sessionId: 'badminton-session',
          },
        }));
      });
      await act(async () => {
        await vi.advanceTimersByTimeAsync(1000);
      });

      expect(container.querySelector('.compact-chat-capsule-text')).toHaveTextContent(
        DEFAULT_CHAT_EMPTY_STATE_FALLBACK,
      );
      expect(container.querySelector('.compact-chat-capsule-text')).not.toHaveTextContent(gameLine);
    } finally {
      vi.useRealTimers();
    }
  });

  it('restores the compact empty state from an identity-less reconnect close for a tracked game', async () => {
    vi.useFakeTimers();
    const gameLine = '比赛已经结束啦！';

    try {
      const { container } = render(<App chatSurfaceMode="compact" messages={[]} />);

      act(() => {
        window.dispatchEvent(new CustomEvent('neko-assistant-turn-start', {
          detail: {
            turnId: 'reconnected-badminton-turn',
            source: 'assistant_response_first_chunk',
            meta: {
              source: 'game_route',
              kind: 'badminton',
              session_id: 'reconnected-badminton-session',
              mirror: {
                kind: 'badminton',
                session_id: 'reconnected-badminton-session',
                event: {},
              },
            },
          },
        }));
        window.dispatchEvent(new CustomEvent('neko-compact-caption-update', {
          detail: {
            turnId: 'reconnected-badminton-turn',
            segmentId: 'reconnected-badminton-turn:segment:1',
            text: gameLine,
          },
        }));
        window.dispatchEvent(new CustomEvent('neko-assistant-speech-unavailable', {
          detail: {
            turnId: 'reconnected-badminton-turn',
            source: 'test',
          },
        }));
      });
      await act(async () => {
        await vi.advanceTimersByTimeAsync(3000);
      });
      expect(container.querySelector('.compact-chat-capsule-text')?.textContent ?? '').not.toBe('');

      act(() => {
        window.dispatchEvent(new CustomEvent('neko-game-window-state-change', {
          detail: {
            action: 'closed',
            gameType: '',
            sessionId: '',
          },
        }));
      });
      await act(async () => {
        await vi.advanceTimersByTimeAsync(1000);
      });

      expect(container.querySelector('.compact-chat-capsule-text')).toHaveTextContent(
        DEFAULT_CHAT_EMPTY_STATE_FALLBACK,
      );
      expect(container.querySelector('.compact-chat-capsule-text')).not.toHaveTextContent(gameLine);
    } finally {
      vi.useRealTimers();
    }
  });

  it('restores the compact empty state after a text-less assistant turn fully ends', async () => {
    vi.useFakeTimers();

    try {
      const { container } = render(<App chatSurfaceMode="compact" messages={[]} />);

      act(() => {
        window.dispatchEvent(new CustomEvent('neko-assistant-turn-start', {
          detail: {
            turnId: 'badminton-postgame-turn',
            source: 'test',
          },
        }));
        window.dispatchEvent(new CustomEvent('neko-assistant-turn-ending', {
          detail: {
            turnId: 'badminton-postgame-turn',
            source: 'turn_end_flush',
          },
        }));
        window.dispatchEvent(new CustomEvent('neko-assistant-turn-end', {
          detail: {
            turnId: 'badminton-postgame-turn',
            source: 'turn_end',
          },
        }));
      });
      await act(async () => {
        await vi.advanceTimersByTimeAsync(1000);
      });

      expect(container.querySelector('.compact-chat-capsule-text')).toHaveTextContent(
        DEFAULT_CHAT_EMPTY_STATE_FALLBACK,
      );
    } finally {
      vi.useRealTimers();
    }
  });

  it('does not bind an ordinary assistant caption to a stale active game session', async () => {
    vi.useFakeTimers();
    const normalLine = '这是一条与小游戏无关的正常回复。';

    try {
      const { container } = render(<App chatSurfaceMode="compact" messages={[]} />);

      act(() => {
        window.dispatchEvent(new CustomEvent('neko-game-window-state-change', {
          detail: {
            action: 'opened',
            gameType: 'badminton',
            sessionId: 'stale-game-session',
          },
        }));
        window.dispatchEvent(new CustomEvent('neko-assistant-turn-start', {
          detail: {
            turnId: 'ordinary-assistant-turn',
            source: 'assistant_response_first_chunk',
          },
        }));
        window.dispatchEvent(new CustomEvent('neko-compact-caption-update', {
          detail: {
            turnId: 'ordinary-assistant-turn',
            segmentId: 'ordinary-assistant-turn:segment:1',
            text: normalLine,
          },
        }));
        window.dispatchEvent(new CustomEvent('neko-assistant-speech-unavailable', {
          detail: {
            turnId: 'ordinary-assistant-turn',
            source: 'test',
          },
        }));
      });
      await act(async () => {
        await vi.advanceTimersByTimeAsync(3000);
      });
      const visibleBeforeSync = container.querySelector('.compact-chat-capsule-text')?.textContent ?? '';
      expect(visibleBeforeSync.length).toBeGreaterThan(0);
      expect(normalLine.startsWith(visibleBeforeSync)).toBe(true);

      act(() => {
        window.dispatchEvent(new CustomEvent('neko-game-window-state-change', {
          detail: {
            action: 'closed',
            gameType: '',
            sessionId: '',
          },
        }));
      });
      await act(async () => {
        await vi.advanceTimersByTimeAsync(100);
      });

      const visibleAfterSync = container.querySelector('.compact-chat-capsule-text')?.textContent ?? '';
      expect(visibleAfterSync.length).toBeGreaterThanOrEqual(visibleBeforeSync.length);
      expect(normalLine.startsWith(visibleAfterSync)).toBe(true);

      act(() => {
        window.dispatchEvent(new CustomEvent('neko-game-window-state-change', {
          detail: {
            action: 'opened',
            gameType: 'badminton',
            sessionId: 'overlapping-game-session',
          },
        }));
        window.dispatchEvent(new CustomEvent('neko-game-window-state-change', {
          detail: {
            action: 'closed',
            gameType: 'badminton',
            sessionId: 'overlapping-game-session',
          },
        }));
      });
      await act(async () => {
        await vi.advanceTimersByTimeAsync(100);
      });

      const visibleAfterRealClose = container.querySelector('.compact-chat-capsule-text')?.textContent ?? '';
      expect(visibleAfterRealClose.length).toBeGreaterThanOrEqual(visibleAfterSync.length);
      expect(normalLine.startsWith(visibleAfterRealClose)).toBe(true);
    } finally {
      vi.useRealTimers();
    }
  });

  it('does not flash the previous sentence when the next assistant sentence streams under a new turn id', async () => {
    vi.useFakeTimers();
    const firstSentence = '第一句话已经说完了，不能在第二句话开始时闪回来。';
    const secondSentence = '第二句话现在开始说，紧凑字幕只能显示这句的前缀。';
    const firstStreaming = parseChatMessage({
      id: 'assistant-compact-segment-first',
      role: 'assistant',
      author: 'Neko',
      time: '10:01',
      createdAt: 2,
      turnId: 'compact-first-segment-turn',
      blocks: [{ type: 'text', text: firstSentence }],
      status: 'streaming',
    });
    const firstSent = parseChatMessage({
      ...firstStreaming,
      status: 'sent',
    });
    const secondStreaming = parseChatMessage({
      id: 'assistant-compact-segment-second',
      role: 'assistant',
      author: 'Neko',
      time: '10:02',
      createdAt: 5,
      turnId: 'compact-second-segment-turn',
      blocks: [{ type: 'text', text: secondSentence }],
      status: 'streaming',
    });

    try {
      const { container, rerender } = render(
        <App chatSurfaceMode="compact" composerHidden messages={[firstStreaming]} />,
      );

      act(() => {
        window.dispatchEvent(new CustomEvent('neko-speech-playback-state', {
          detail: {
            active: true,
            turnId: 'compact-first-segment-turn',
            playbackTurnId: 'compact-first-segment-turn',
            audioContextTime: 0,
            playbackStartAudioTime: 0,
            playbackEndAudioTime: 1,
            updatedAt: Date.now(),
          },
        }));
      });
      await act(async () => {
        await vi.advanceTimersByTimeAsync(1500);
      });
      const visibleBeforeFirstSettle = container.querySelector('.compact-chat-capsule-text')?.textContent ?? '';
      expect(visibleBeforeFirstSettle.length).toBeGreaterThan(0);

      act(() => {
        window.dispatchEvent(new CustomEvent('neko-assistant-turn-ending', {
          detail: {
            turnId: 'compact-first-segment-turn',
            source: 'test',
          },
        }));
      });
      rerender(<App chatSurfaceMode="compact" composerHidden messages={[firstSent]} />);
      await act(async () => {
        await vi.advanceTimersByTimeAsync(20);
      });

      // 声音还在放，攒到一半的那个字可以接着露出来，但已经露出来的不能丢、也不能整句跳出来
      const visibleAfterFirstSettle = container.querySelector('.compact-chat-capsule-text')?.textContent ?? '';
      expect(firstSentence.startsWith(visibleAfterFirstSettle)).toBe(true);
      expect(visibleAfterFirstSettle.length - visibleBeforeFirstSettle.length).toBeGreaterThanOrEqual(0);
      expect(visibleAfterFirstSettle.length - visibleBeforeFirstSettle.length).toBeLessThanOrEqual(1);

      act(() => {
        window.dispatchEvent(new CustomEvent('neko-assistant-turn-start', {
          detail: {
            turnId: 'compact-second-segment-turn',
            source: 'test',
          },
        }));
      });
      rerender(<App chatSurfaceMode="compact" composerHidden messages={[firstSent]} />);
      await act(async () => {
        await vi.advanceTimersByTimeAsync(20);
      });

      expect(container.querySelector('.compact-chat-capsule-text')?.textContent ?? '').toBe('');

      rerender(<App chatSurfaceMode="compact" composerHidden messages={[firstSent, secondStreaming]} />);
      act(() => {
        window.dispatchEvent(new CustomEvent('neko-speech-playback-state', {
          detail: {
            active: true,
            turnId: 'compact-second-segment-turn',
            playbackTurnId: 'compact-second-segment-turn',
            audioContextTime: 0,
            playbackStartAudioTime: 0,
            playbackEndAudioTime: 1,
            updatedAt: Date.now(),
          },
        }));
      });
      await act(async () => {
        await vi.advanceTimersByTimeAsync(100);
      });

      const previewText = container.querySelector('.compact-chat-capsule-text')?.textContent ?? '';
      expect(previewText).not.toContain(firstSentence.slice(0, 6));
      expect(secondSentence.startsWith(previewText)).toBe(true);
    } finally {
      vi.useRealTimers();
    }
  });

  it('does not use a stale streaming message from an older turn during a new-turn gap', async () => {
    vi.useFakeTimers();
    const previousTurnText = '上一轮残留的 streaming 气泡绝不能在新分句空窗里闪出来。';
    const firstSentence = '当前第一句话刚说完，等待第二句话。';
    const secondSentence = '当前第二句话开始后才可以显示这里。';
    const stalePreviousStreaming = parseChatMessage({
      id: 'assistant-compact-stale-previous-streaming',
      role: 'assistant',
      author: 'Neko',
      time: '09:59',
      createdAt: 1,
      turnId: 'compact-stale-previous-turn',
      blocks: [{ type: 'text', text: previousTurnText }],
      status: 'streaming',
    });
    const firstSent = parseChatMessage({
      id: 'assistant-compact-current-first-sent',
      role: 'assistant',
      author: 'Neko',
      time: '10:01',
      createdAt: 2,
      turnId: 'compact-current-first-turn',
      blocks: [{ type: 'text', text: firstSentence }],
      status: 'sent',
    });
    const secondStreaming = parseChatMessage({
      id: 'assistant-compact-current-second-streaming',
      role: 'assistant',
      author: 'Neko',
      time: '10:02',
      createdAt: 3,
      turnId: 'compact-current-second-turn',
      blocks: [{ type: 'text', text: secondSentence }],
      status: 'streaming',
    });

    try {
      const { container, rerender } = render(
        <App chatSurfaceMode="compact" composerHidden messages={[stalePreviousStreaming, firstSent]} />,
      );

      act(() => {
        window.dispatchEvent(new CustomEvent('neko-assistant-turn-ending', {
          detail: {
            turnId: 'compact-current-first-turn',
            source: 'test',
          },
        }));
      });
      await act(async () => {
        await vi.advanceTimersByTimeAsync(20);
      });

      expect(container.querySelector('.compact-chat-capsule-text')?.textContent ?? '').toBe('');
      expect(container.querySelector('.compact-chat-capsule-text')).not.toHaveTextContent(previousTurnText);

      act(() => {
        window.dispatchEvent(new CustomEvent('neko-assistant-turn-start', {
          detail: {
            turnId: 'compact-current-second-turn',
            source: 'test',
          },
        }));
      });
      rerender(<App chatSurfaceMode="compact" composerHidden messages={[stalePreviousStreaming, firstSent]} />);
      await act(async () => {
        await vi.advanceTimersByTimeAsync(20);
      });

      expect(container.querySelector('.compact-chat-capsule-text')?.textContent ?? '').toBe('');
      expect(container.querySelector('.compact-chat-capsule-text')).not.toHaveTextContent(previousTurnText);

      rerender(<App chatSurfaceMode="compact" composerHidden messages={[stalePreviousStreaming, firstSent, secondStreaming]} />);
      act(() => {
        window.dispatchEvent(new CustomEvent('neko-speech-playback-state', {
          detail: {
            active: true,
            turnId: 'compact-current-second-turn',
            playbackTurnId: 'compact-current-second-turn',
            audioContextTime: 0,
            playbackStartAudioTime: 0,
            playbackEndAudioTime: 1,
            updatedAt: Date.now(),
          },
        }));
      });
      await act(async () => {
        await vi.advanceTimersByTimeAsync(1000);
      });

      const previewText = container.querySelector('.compact-chat-capsule-text')?.textContent ?? '';
      expect(previewText).not.toContain(previousTurnText.slice(0, 8));
      expect(secondSentence.startsWith(previewText)).toBe(true);
      expect(previewText.length).toBeGreaterThan(0);
    } finally {
      vi.useRealTimers();
    }
  });

  it('keeps the same-turn compact caption merged after the turn-ending boundary', async () => {
    vi.useFakeTimers();
    const firstSentence = '同一轮第一句话已经结束。';
    const secondSentence = '同一轮第二句话延迟进入队列后才应该显示。';
    const firstStreaming = parseChatMessage({
      id: 'assistant-compact-same-turn-first-streaming',
      role: 'assistant',
      author: 'Neko',
      time: '10:01',
      createdAt: 2,
      turnId: 'compact-same-delayed-turn',
      blocks: [{ type: 'text', text: firstSentence }],
      status: 'streaming',
    });
    const firstSent = parseChatMessage({
      ...firstStreaming,
      status: 'sent',
    });
    const secondStreaming = parseChatMessage({
      id: 'assistant-compact-same-turn-second-streaming',
      role: 'assistant',
      author: 'Neko',
      time: '10:02',
      createdAt: 3,
      turnId: 'compact-same-delayed-turn',
      blocks: [{ type: 'text', text: secondSentence }],
      status: 'streaming',
    });

    try {
      const { container, rerender } = render(
        <App chatSurfaceMode="compact" composerHidden messages={[firstStreaming]} />,
      );

      act(() => {
        window.dispatchEvent(new CustomEvent('neko-speech-playback-state', {
          detail: {
            active: true,
            turnId: 'compact-same-delayed-turn',
            playbackTurnId: 'compact-same-delayed-turn',
            audioContextTime: 0,
            playbackStartAudioTime: 0,
            playbackEndAudioTime: 1,
            updatedAt: Date.now(),
          },
        }));
      });
      await act(async () => {
        await vi.advanceTimersByTimeAsync(1000);
      });
      const visibleBeforeFirstSettle = container.querySelector('.compact-chat-capsule-text')?.textContent ?? '';
      expect(visibleBeforeFirstSettle.length).toBeGreaterThan(0);

      act(() => {
        window.dispatchEvent(new CustomEvent('neko-assistant-turn-ending', {
          detail: {
            turnId: 'compact-same-delayed-turn',
            source: 'test',
          },
        }));
      });
      rerender(<App chatSurfaceMode="compact" composerHidden messages={[firstSent]} />);
      await act(async () => {
        await vi.advanceTimersByTimeAsync(20);
      });

      expect(container.querySelector('.compact-chat-capsule-text')?.textContent ?? '').toBe(visibleBeforeFirstSettle);

      rerender(<App chatSurfaceMode="compact" composerHidden messages={[firstSent, secondStreaming]} />);
      act(() => {
        window.dispatchEvent(new CustomEvent('neko-speech-playback-state', {
          detail: {
            active: true,
            turnId: 'compact-same-delayed-turn',
            playbackTurnId: 'compact-same-delayed-turn',
            audioContextTime: 0,
            playbackStartAudioTime: 0,
            playbackEndAudioTime: 1,
            updatedAt: Date.now(),
          },
        }));
      });
      await act(async () => {
        await vi.advanceTimersByTimeAsync(1000);
      });

      const previewText = container.querySelector('.compact-chat-capsule-text')?.textContent ?? '';
      const mergedText = `${firstSentence} ${secondSentence}`;
      expect(mergedText.startsWith(previewText)).toBe(true);
      expect(previewText.length).toBeGreaterThan(0);
      expect(container.querySelector('[data-compact-export-history-message-id="assistant-compact-same-turn-first-streaming"]')).not.toBeNull();
      expect(container.querySelector('[data-compact-export-history-message-id="assistant-compact-same-turn-second-streaming"]')).not.toBeNull();
    } finally {
      vi.useRealTimers();
    }
  });

  it('ignores speech-unavailable events from a different assistant turn', async () => {
    vi.useFakeTimers();
    const streamingText = '当前 turn 的语音不可用事件才能触发紧凑字幕兜底。';
    const message = parseChatMessage({
      id: 'assistant-compact-streaming-unavailable-turn',
      role: 'assistant',
      author: 'Neko',
      time: '10:01',
      createdAt: 2,
      turnId: 'compact-current-unavailable-turn',
      blocks: [{ type: 'text', text: streamingText }],
      status: 'streaming',
    });

    try {
      const { container } = render(<App chatSurfaceMode="compact" composerHidden messages={[message]} />);

      act(() => {
        window.dispatchEvent(new CustomEvent('neko-assistant-speech-unavailable', {
          detail: {
            turnId: 'compact-previous-unavailable-turn',
            source: 'test',
          },
        }));
      });
      await act(async () => {
        await vi.advanceTimersByTimeAsync(500);
      });

      expect(container.querySelector('.compact-chat-capsule-text')?.textContent ?? '').toBe('');

      act(() => {
        window.dispatchEvent(new CustomEvent('neko-assistant-speech-unavailable', {
          detail: {
            turnId: 'compact-current-unavailable-turn',
            source: 'test',
          },
        }));
      });
      await act(async () => {
        await vi.advanceTimersByTimeAsync(1000);
      });

      const visibleLength = container.querySelector('.compact-chat-capsule-text')?.textContent?.length ?? 0;
      expect(visibleLength).toBeGreaterThan(0);
      expect(container.querySelector('.compact-chat-capsule-text')).toHaveTextContent(
        streamingText.slice(0, visibleLength),
      );
    } finally {
      vi.useRealTimers();
    }
  });

  it('does not move compact speech text backwards when the scheduled audio window grows', async () => {
    vi.useFakeTimers();
    const streamingText = '这段文字用于确认后续音频片段延长总播放窗口时，已经显示的文字不会倒退。';
    const message = parseChatMessage({
      id: 'assistant-compact-streaming-monotonic',
      role: 'assistant',
      author: 'Neko',
      time: '10:01',
      createdAt: 2,
      blocks: [{ type: 'text', text: streamingText }],
      status: 'streaming',
    });

    try {
      const { container } = render(<App chatSurfaceMode="compact" composerHidden messages={[message]} />);

      act(() => {
        window.dispatchEvent(new CustomEvent('neko-speech-playback-state', {
          detail: {
            active: true,
            audioContextTime: 0,
            playbackStartAudioTime: 0,
            playbackEndAudioTime: 10,
            updatedAt: Date.now(),
          },
        }));
      });

      await act(async () => {
        await vi.advanceTimersByTimeAsync(1000);
      });

      const firstVisibleLength = container.querySelector('.compact-chat-capsule-text')?.textContent?.length ?? 0;
      expect(firstVisibleLength).toBeGreaterThan(0);

      act(() => {
        window.dispatchEvent(new CustomEvent('neko-speech-playback-state', {
          detail: {
            active: true,
            audioContextTime: 1,
            playbackStartAudioTime: 0,
            playbackEndAudioTime: 20,
            updatedAt: Date.now(),
          },
        }));
      });

      expect(container.querySelector('.compact-chat-capsule-text')?.textContent?.length ?? 0)
        .toBeGreaterThanOrEqual(firstVisibleLength);
    } finally {
      vi.useRealTimers();
    }
  });

  it('does not reveal a long compact speech text too quickly during a short early audio window', async () => {
    const streamingText = '这是一段比较长的猫娘台词，用来确认音频刚开始只排程了很短一小段时，文字不会突然全部快速打出来。'.repeat(2);
    const message = parseChatMessage({
      id: 'assistant-compact-streaming-short-window',
      role: 'assistant',
      author: 'Neko',
      time: '10:01',
      createdAt: 2,
      blocks: [{ type: 'text', text: streamingText }],
      status: 'streaming',
    });

    const { container } = render(<App chatSurfaceMode="compact" composerHidden messages={[message]} />);

    act(() => {
      window.dispatchEvent(new CustomEvent('neko-speech-playback-state', {
        detail: {
          active: true,
          audioContextTime: 0.2,
          playbackStartAudioTime: 0,
          playbackEndAudioTime: 0.2,
          updatedAt: Date.now(),
        },
      }));
    });

    const readableDuration = streamingText.length / 8;
    const expectedLength = Math.ceil(streamingText.length * (0.2 / readableDuration));
    await waitFor(() => {
      expect(container.querySelector('.compact-chat-capsule-text')).toHaveTextContent(
        streamingText.slice(0, expectedLength),
      );
      expect(container.querySelector('.compact-chat-capsule-text')?.textContent?.length).toBeLessThan(streamingText.length);
    });
  });

  it('keeps the completed streaming text visible after speech playback ends', async () => {
    vi.useFakeTimers();
    const streamingText = '这句话已经跟随语音显示完成，语音结束后仍然应该留在紧凑对话框里。';
    const message = parseChatMessage({
      id: 'assistant-compact-streaming-finished',
      role: 'assistant',
      author: 'Neko',
      time: '10:01',
      createdAt: 2,
      blocks: [{ type: 'text', text: streamingText }],
      status: 'streaming',
    });

    try {
      const { container } = render(<App chatSurfaceMode="compact" composerHidden messages={[message]} />);

      act(() => {
        window.dispatchEvent(new CustomEvent('neko-speech-playback-state', {
          detail: {
            active: true,
            audioContextTime: 0,
            playbackStartAudioTime: 0,
            playbackEndAudioTime: 10,
            updatedAt: Date.now(),
          },
        }));
      });

      await act(async () => {
        await vi.advanceTimersByTimeAsync(11000);
      });

      act(() => {
        window.dispatchEvent(new CustomEvent('neko-speech-playback-state', {
          detail: {
            active: false,
            audioContextTime: 10,
            playbackStartAudioTime: 0,
            playbackEndAudioTime: 10,
            updatedAt: Date.now(),
          },
        }));
      });
      await act(async () => {
        await vi.advanceTimersByTimeAsync(20);
      });

      expect(container.querySelector('.compact-chat-capsule-text')).toHaveTextContent(streamingText);

      act(() => {
        window.dispatchEvent(new CustomEvent('neko-speech-playback-state', {
          detail: {
            active: false,
            audioContextTime: 10,
            playbackStartAudioTime: 0,
            playbackEndAudioTime: 10,
            updatedAt: Date.now(),
          },
        }));
      });

      expect(container.querySelector('.compact-chat-capsule-text')).toHaveTextContent(streamingText);
    } finally {
      vi.useRealTimers();
    }
  });

  it('combines consecutive streaming assistant messages as one compact speech text', async () => {
    vi.useFakeTimers();
    const firstStreamingMessage = parseChatMessage({
      id: 'assistant-compact-streaming-combined-1',
      role: 'assistant',
      author: 'Neko',
      time: '10:01',
      createdAt: 2,
      blocks: [{ type: 'text', text: '第一段不要被切走。' }],
      status: 'streaming',
    });
    const secondStreamingMessage = parseChatMessage({
      id: 'assistant-compact-streaming-combined-2',
      role: 'assistant',
      author: 'Neko',
      time: '10:01',
      createdAt: 3,
      blocks: [{ type: 'text', text: '第二段应该接在后面。' }],
      status: 'streaming',
    });
    const combinedText = '第一段不要被切走。 第二段应该接在后面。';

    try {
      const { container } = render(
        <App chatSurfaceMode="compact" composerHidden messages={[firstStreamingMessage, secondStreamingMessage]} />,
      );

      act(() => {
        window.dispatchEvent(new CustomEvent('neko-speech-playback-state', {
          detail: {
            active: true,
            audioContextTime: 0,
            playbackStartAudioTime: 0,
            playbackEndAudioTime: 10,
            updatedAt: Date.now(),
          },
        }));
      });

      await act(async () => {
        await vi.advanceTimersByTimeAsync(11000);
      });

      expect(container.querySelector('.compact-chat-capsule-text')).toHaveTextContent(combinedText);
    } finally {
      vi.useRealTimers();
    }
  });

  it('keeps the settled first assistant sentence with the active streaming sentence in compact speech text', async () => {
    vi.useFakeTimers();
    const firstSettledMessage = parseChatMessage({
      id: 'assistant-compact-streaming-mixed-1',
      role: 'assistant',
      author: 'Neko',
      time: '10:01',
      createdAt: 2,
      blocks: [{ type: 'text', text: '第一句话已经先显示出来。' }],
      status: 'sent',
    });
    const secondStreamingMessage = parseChatMessage({
      id: 'assistant-compact-streaming-mixed-2',
      role: 'assistant',
      author: 'Neko',
      time: '10:01',
      createdAt: 3,
      blocks: [{ type: 'text', text: '第二句话还在继续播报。' }],
      status: 'streaming',
    });
    const combinedText = '第一句话已经先显示出来。 第二句话还在继续播报。';

    try {
      const { container } = render(
        <App chatSurfaceMode="compact" composerHidden messages={[firstSettledMessage, secondStreamingMessage]} />,
      );

      act(() => {
        window.dispatchEvent(new CustomEvent('neko-speech-playback-state', {
          detail: {
            active: true,
            audioContextTime: 0,
            playbackStartAudioTime: 0,
            playbackEndAudioTime: 10,
            updatedAt: Date.now(),
          },
        }));
      });

      await act(async () => {
        await vi.advanceTimersByTimeAsync(11000);
      });

      expect(container.querySelector('.compact-chat-capsule-text')).toHaveTextContent(combinedText);
    } finally {
      vi.useRealTimers();
    }
  });

  it('keeps compact speech mode when the latest streaming tail settles in a multi-message turn', async () => {
    vi.useFakeTimers();
    const firstSettledMessage = parseChatMessage({
      id: 'assistant-compact-streaming-tail-settle-1',
      role: 'assistant',
      author: 'Neko',
      time: '10:01',
      createdAt: 2,
      blocks: [{ type: 'text', text: '第一句话已经稳定。' }],
      status: 'sent',
    });
    const secondStreamingMessage = parseChatMessage({
      id: 'assistant-compact-streaming-tail-settle-2',
      role: 'assistant',
      author: 'Neko',
      time: '10:01',
      createdAt: 3,
      blocks: [{ type: 'text', text: '第二句话仍在播报，所以不能提前切回普通截断预览。'.repeat(3) }],
      status: 'streaming',
    });
    const secondSentMessage = parseChatMessage({
      ...secondStreamingMessage,
      status: 'sent',
    });

    try {
      const { container, rerender } = render(
        <App chatSurfaceMode="compact" composerHidden messages={[firstSettledMessage, secondStreamingMessage]} />,
      );

      act(() => {
        window.dispatchEvent(new CustomEvent('neko-speech-playback-state', {
          detail: {
            active: true,
            audioContextTime: 0,
            playbackStartAudioTime: 0,
            playbackEndAudioTime: 10,
            updatedAt: Date.now(),
          },
        }));
      });
      await act(async () => {
        await vi.advanceTimersByTimeAsync(1000);
      });

      const visibleBeforeSettle = container.querySelector('.compact-chat-capsule-text')?.textContent ?? '';
      expect(visibleBeforeSettle.length).toBeGreaterThan(0);

      rerender(<App chatSurfaceMode="compact" composerHidden messages={[firstSettledMessage, secondSentMessage]} />);

      const preview = container.querySelector('.compact-chat-capsule-text');
      expect(preview).toHaveAttribute('data-compact-preview-streaming', 'true');
      expect(preview?.textContent).toBe(visibleBeforeSettle);
      expect(preview?.textContent?.endsWith('...')).toBe(false);
    } finally {
      vi.useRealTimers();
    }
  });

  it('does not use a settled assistant message as compact speech preview text', () => {
    const settledText = '这是猫娘已经说完的一整段内容，用来确认紧凑态在非流式状态下仍然保持有限预览，不重新变成长聊天框。'.repeat(3);
    const message = parseChatMessage({
      id: 'assistant-compact-settled-bounded',
      role: 'assistant',
      author: 'Neko',
      time: '10:01',
      createdAt: 2,
      blocks: [{ type: 'text', text: settledText }],
      status: 'sent',
    });

    const { container } = render(<App chatSurfaceMode="compact" composerHidden messages={[message]} />);

    const preview = container.querySelector('.compact-chat-capsule-text');
    expect(preview).toHaveAttribute('data-compact-preview-streaming', 'false');
    expect(preview).toHaveTextContent(DEFAULT_CHAT_COMPANION_EMPTY_STATE_FALLBACK);
    expect(preview).not.toHaveTextContent(settledText.slice(0, 20));
  });

  it('keeps compact speech display active when a playing message settles from streaming to sent', async () => {
    vi.useFakeTimers();
    const streamingText = '猫娘这一整句还在播报中，消息状态提前变成已发送时也不能闪回旧版普通预览。'.repeat(2);
    const streamingMessage = parseChatMessage({
      id: 'assistant-compact-streaming-settles',
      role: 'assistant',
      author: 'Neko',
      time: '10:01',
      createdAt: 2,
      blocks: [{ type: 'text', text: streamingText }],
      status: 'streaming',
    });
    const sentMessage = parseChatMessage({
      ...streamingMessage,
      status: 'sent',
    });

    try {
      const { container, rerender } = render(<App chatSurfaceMode="compact" composerHidden messages={[streamingMessage]} />);

      act(() => {
        window.dispatchEvent(new CustomEvent('neko-speech-playback-state', {
          detail: {
            active: true,
            audioContextTime: 0,
            playbackStartAudioTime: 0,
            playbackEndAudioTime: 10,
            updatedAt: Date.now(),
          },
        }));
      });
      await act(async () => {
        await vi.advanceTimersByTimeAsync(1000);
      });

      const visibleBeforeSettle = container.querySelector('.compact-chat-capsule-text')?.textContent ?? '';
      expect(visibleBeforeSettle.length).toBeGreaterThan(0);

      rerender(<App chatSurfaceMode="compact" composerHidden messages={[sentMessage]} />);

      const preview = container.querySelector('.compact-chat-capsule-text');
      expect(preview).toHaveAttribute('data-compact-preview-streaming', 'true');
      expect(preview?.textContent).toBe(visibleBeforeSettle);
      expect(preview?.textContent?.endsWith('...')).toBe(false);

      await act(async () => {
        await vi.advanceTimersByTimeAsync(11000);
      });

      expect(preview).toHaveTextContent(streamingText);
    } finally {
      vi.useRealTimers();
    }
  });

  it('keeps the latest streaming tail visible when the compact preview grows', async () => {
    vi.useFakeTimers();
    const firstStreamingText = '前半段已经正常显示，后半段正在继续';
    const finalStreamingText = `${firstStreamingText}，最后几个字也要进入可视区域`;
    const firstStreamingMessage = parseChatMessage({
      id: 'assistant-compact-streaming-tail',
      role: 'assistant',
      author: 'Neko',
      time: '10:01',
      createdAt: 2,
      blocks: [{ type: 'text', text: firstStreamingText }],
      status: 'streaming',
    });
    const finalStreamingMessage = parseChatMessage({
      ...firstStreamingMessage,
      blocks: [{ type: 'text', text: finalStreamingText }],
    });

    try {
      const { container, rerender } = render(
        <App chatSurfaceMode="compact" composerHidden messages={[firstStreamingMessage]} />,
      );
      const preview = container.querySelector('.compact-chat-capsule-text') as HTMLSpanElement;
      expect(preview).not.toBeNull();
      stubCompactSpeechOverflow(container, 320, 100);

      rerender(
        <App chatSurfaceMode="compact" composerHidden messages={[finalStreamingMessage]} />,
      );
      act(() => {
        window.dispatchEvent(new CustomEvent('neko-speech-playback-state', {
          detail: {
            active: true,
            audioContextTime: 0,
            playbackStartAudioTime: 0,
            playbackEndAudioTime: 10,
            updatedAt: Date.now(),
          },
        }));
      });

      await act(async () => {
        await vi.advanceTimersByTimeAsync(11000);
      });

      expectCompactSpeechTail(container, 220);
      expect(preview).toHaveTextContent(finalStreamingText);
    } finally {
      vi.useRealTimers();
    }
  });
});
