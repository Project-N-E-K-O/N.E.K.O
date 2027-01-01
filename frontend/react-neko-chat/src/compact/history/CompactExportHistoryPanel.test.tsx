import { act, fireEvent, render, renderHook, screen, waitFor } from '@testing-library/react';
import CompactExportHistoryPanel, { isCompactExportMessageSelectable } from '../../messages/ExportHistoryPanel';
import { useCompactHistory } from './useCompactHistory';
import { parseChatMessage } from '../../message-schema';
import compactChatStyles from '../../styles.css?inline';

const message = parseChatMessage({
  id: 'compact-export-message',
  role: 'assistant',
  author: 'Neko',
  time: '10:00',
  createdAt: 1,
  blocks: [{ type: 'text', text: 'Export me.' }],
  status: 'sent',
});

function createPanelProps(overrides: Partial<Parameters<typeof CompactExportHistoryPanel>[0]> = {}) {
  return {
    messages: [message],
    selectedIds: new Set([message.id]),
    selectedCount: 1,
    selectableCount: 1,
    autoScrollToBottom: false,
    previewOpen: true,
    controlsOpen: true,
    choiceLayerAbove: false,
    failedStatusLabel: 'Failed',
    onAutoScrollToBottomChange: vi.fn(),
    onToggleMessage: vi.fn(),
    onSelectAll: vi.fn(),
    onClearSelection: vi.fn(),
    onInvertSelection: vi.fn(),
    onRequestPreview: vi.fn(),
    onClosePreview: vi.fn(),
    onBuildPreview: vi.fn().mockResolvedValue({
      previewKind: 'document',
      previewDocument: '<!doctype html><html><body>Preview</body></html>',
    }),
    onCopyExport: vi.fn(),
    onDownloadExport: vi.fn(),
    ...overrides,
  };
}

function renderPanel(overrides: Partial<Parameters<typeof CompactExportHistoryPanel>[0]> = {}) {
  return render(<CompactExportHistoryPanel {...createPanelProps(overrides)} />);
}

describe('CompactExportHistoryPanel', () => {
  it('marks message bubbles and the export preview for the character-vision capture mask (#3474)', () => {
    // The compact history panel itself is transparent and overlaps the avatar,
    // so only the visible content is marked, not the panel box.
    const list = renderPanel({ previewOpen: false });
    const anchor = list.container.querySelector('.compact-export-history-anchor');
    expect(anchor).not.toHaveAttribute('data-neko-capture-mask');
    const bubbles = list.container.querySelectorAll('.compact-export-history-bubble');
    expect(bubbles.length).toBeGreaterThan(0);
    bubbles.forEach((bubble) => expect(bubble).toHaveAttribute('data-neko-capture-mask', 'history'));
    list.unmount();

    const preview = renderPanel({ previewOpen: true });
    expect(preview.container.querySelector('.compact-export-preview-region')).toHaveAttribute('data-neko-capture-mask', 'history');
  });

  it('keeps visit peer messages visually distinct from both the user and the local assistant', () => {
    const visitPeerMessage = parseChatMessage({
      id: 'visit-peer-message',
      role: 'tool',
      author: 'Guest Neko',
      time: '10:01',
      createdAt: 2,
      blocks: [{ type: 'text', text: 'I came to visit.' }],
      status: 'sent',
    });
    const { container } = renderPanel({
      messages: [message, visitPeerMessage],
      selectedIds: new Set(),
      selectedCount: 0,
      selectableCount: 2,
      previewOpen: false,
      visibilityState: 'open',
    });

    const row = container.querySelector('[data-compact-export-history-message-id="visit-peer-message"]');
    expect(row).toHaveClass('is-visit-peer');
    // Local assistant -> visit peer is a visual speaker switch, not one assistant group.
    expect(row).toHaveAttribute('data-compact-history-group', 'switch');
  });

  it('shows one picture per run of lines from the same speaker, and a letter when there is none', () => {
    const line = (id: string, role: string, author: string, avatarUrl?: string) => parseChatMessage({
      id, role, author, avatarUrl, time: '10:02', createdAt: 3, blocks: [{ type: 'text', text: id }], status: 'sent',
    });
    const messages = [
      line('her-1', 'assistant', 'Neko', '/her.png'), line('her-2', 'assistant', 'Neko', '/her.png'),
      line('me-1', 'user', 'Cheng → Neko', '/me.webp'), line('me-2', 'user', 'Cheng → Guest Cat', '/me.webp'),
      line('guest-cat', 'tool', 'Guest Cat'), line('guest-human', 'tool', 'Guest Human'),
      line('notice', 'system', 'System'),
    ];
    const { container } = renderPanel({ messages, selectedIds: new Set(), selectedCount: 0,
      selectableCount: messages.length, previewOpen: false, visibilityState: 'open' });
    const avatar = (id: string) => container
      .querySelector(`[data-compact-export-history-message-id="${id}"] .compact-export-history-avatar`);

    expect(avatar('her-1')).toBeNull();
    expect(avatar('her-2')?.querySelector('img')).toHaveAttribute('src', '/her.png');
    expect(avatar('me-1')).toBeNull();
    expect(avatar('me-2')?.querySelector('img')).toHaveAttribute('src', '/me.webp');
    // Two different guests in a row are two speakers.
    expect(avatar('guest-cat')).toHaveTextContent('G');
    expect(avatar('guest-human')).toHaveTextContent('G');
    expect(avatar('notice')).toBeNull();
    // A picture sits outside the masked bubble, so a screen capture has to mask it too.
    expect(avatar('me-2')).toHaveAttribute('data-neko-capture-mask', 'history');
    expect(avatar('me-2')).toHaveAttribute('aria-hidden', 'true');
  });

  it('counts only visible recommendations while preserving dialogue and selection guards', () => {
    const hidden = ['chat', 'news'].map(category => parseChatMessage({ ...message, id: `hidden-${category}`, blocks: [{
      type: 'proactive_recommendation', recommendationId: '19f3bbca-a275-43d4-923d-1b2ceee91943',
      category, state: 'pending', content: { title: '', source: '', url: '' },
    }] }));
    const visible = parseChatMessage({ ...message, id: 'visible-recommendation', blocks: [{
      type: 'proactive_recommendation', recommendationId: '19f3bbca-a275-43d4-923d-1b2ceee91943',
      category: 'vision', state: 'pending', content: { title: 'Look at the sky', source: '', url: '' },
    }] });
    const dialogue = parseChatMessage({ ...hidden[0], id: 'mixed-dialogue', blocks: [...hidden[0].blocks, ...message.blocks] });
    const messages = [...hidden, visible, dialogue, message, { ...message, id: 'sending', status: 'sending' as const }];
    const selectable = messages.filter(isCompactExportMessageSelectable);
    expect(selectable.map(item => item.id)).toEqual(['visible-recommendation', 'mixed-dialogue', message.id]);
    const { container } = renderPanel({ messages, selectedIds: new Set(selectable.map(item => item.id)),
      selectedCount: selectable.length, selectableCount: selectable.length, previewOpen: false });
    expect(container.querySelectorAll('.compact-export-history-bubble[role="button"]')).toHaveLength(3);
    for (const item of hidden) {
      expect(container.querySelector(`[data-compact-export-history-message-id="${item.id}"]`)).toBeNull();
    }
  });
  it('omits retired proactive placeholder rows while preserving actual dialogue', () => {
    const placeholder = parseChatMessage({ ...message, id: 'retired-topic', blocks: [{
      type: 'proactive_recommendation', recommendationId: '19f3bbca-a275-43d4-923d-1b2ceee91943',
      category: 'chat', state: 'accepted', content: { title: '', source: '', url: '' },
    }] });
    const { container } = renderPanel({ messages: [placeholder, message], controlsOpen: false, previewOpen: false });
    expect(container.querySelector('[data-compact-export-history-message-id="retired-topic"]')).toBeNull();
    expect(container.querySelector('.proactive-recommendation')).toBeNull();
    expect(screen.getByText('Export me.')).toBeInTheDocument();
  });
  it('renders music recommendations inside the existing bubble and routes decisions only outside selection mode', () => {
    const recommendation = parseChatMessage({ ...message, blocks: [{ type: 'music_recommendation',
      recommendationId: '19f3bbca-a275-43d4-923d-1b2ceee91943', state: 'pending',
      track: { name: 'Song', artist: 'Artist', url: '/music.wav', cover: '' } }] });
    const props = createPanelProps({ messages: [recommendation], controlsOpen: false, previewOpen: false,
      visibilityState: 'open', onAction: vi.fn() });
    const view = render(<CompactExportHistoryPanel {...props} />);
    expect(view.container.querySelector('.compact-export-history-bubble .music-recommendation-bubble')).toBeInTheDocument();
    expect(view.container.querySelector('.music-recommendation-card,img')).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: /Listen/ }));
    expect(props.onAction).toHaveBeenLastCalledWith(recommendation, expect.objectContaining({ payload: {
      recommendationId: recommendation.blocks[0].type === 'music_recommendation' && recommendation.blocks[0].recommendationId,
      kind: 'accepted' } }));
    view.rerender(<CompactExportHistoryPanel {...props} controlsOpen />);
    expect(screen.queryByRole('button', { name: /Listen/ })).not.toBeInTheDocument();
  });
  it('keeps image saving enabled in history and preserves message selection mode', () => {
    const imageMessage = parseChatMessage({
      ...message,
      blocks: [{ type: 'image', url: '/media/selfie', alt: 'Selfie' }],
    });
    const props = createPanelProps({
      messages: [imageMessage], previewOpen: false, visibilityState: 'open', controlsOpen: false,
    });
    const { container, rerender } = render(<CompactExportHistoryPanel {...props} />);
    const bubble = container.querySelector('.compact-export-history-bubble');
    expect(bubble).not.toHaveAttribute('aria-disabled', 'true');
    expect(screen.getByRole('button', { name: 'Save image' })).toBeEnabled();

    rerender(<CompactExportHistoryPanel {...props} controlsOpen />);
    expect(screen.queryByRole('button', { name: 'Save image' })).not.toBeInTheDocument();
    expect(bubble).toHaveAttribute('role', 'button');
    expect(bubble).toHaveAttribute('aria-disabled', 'false');
    fireEvent.click(bubble!);
    expect(props.onToggleMessage).toHaveBeenCalledWith(imageMessage.id);
  });

  it('keeps nonselectable image messages accessible with selection controls open', () => {
    const imageMessage = parseChatMessage({
      ...message,
      status: 'sending',
      blocks: [{ type: 'image', url: '/media/selfie', alt: 'Selfie' }],
    });
    const props = createPanelProps({
      messages: [imageMessage], previewOpen: false, visibilityState: 'open', controlsOpen: true,
      selectedIds: new Set(), selectedCount: 0, selectableCount: 0,
    });
    const { container } = render(<CompactExportHistoryPanel {...props} />);
    const bubble = container.querySelector('.compact-export-history-bubble');
    expect(bubble).not.toHaveAttribute('role');
    expect(bubble).not.toHaveAttribute('aria-disabled');
    expect(screen.getByRole('button', { name: 'Save image' })).toHaveAttribute('aria-disabled', 'false');
    fireEvent.click(bubble!);
    expect(props.onToggleMessage).not.toHaveBeenCalled();
  });

  it('shows the history height resize bar only outside preview and wires its hit-region', () => {
    const { container, rerender } = renderPanel({ previewOpen: false, visibilityState: 'open' });
    const bar = container.querySelector('.compact-export-history-resize-bar');
    expect(bar).not.toBeNull();
    expect(bar?.getAttribute('data-compact-hit-region-id')).toBe('history:resize');
    expect(bar?.getAttribute('data-compact-hit-region-kind')).toBe('resize');
    expect(bar?.getAttribute('data-compact-no-drag')).toBe('true');

    rerender(<CompactExportHistoryPanel {...createPanelProps({ previewOpen: true, visibilityState: 'open' })} />);
    expect(container.querySelector('.compact-export-history-resize-bar')).toBeNull();
  });

  it('marks the history resize bar active while dragging', () => {
    const { container } = renderPanel({ previewOpen: false, visibilityState: 'open', historyResizeActive: true });
    expect(container.querySelector('.compact-export-history-resize-bar.is-active')).not.toBeNull();
  });

  it('separates the active resize handle from the content height lock', () => {
    const { container, rerender } = renderPanel({ previewOpen: false, visibilityState: 'open', historyResizeActive: false });
    const anchor = container.querySelector('.compact-export-history-anchor');
    expect(anchor?.getAttribute('data-compact-export-history-resizing')).toBe('false');
    expect(anchor?.getAttribute('data-compact-export-history-content-locked')).toBe('false');
    rerender(<CompactExportHistoryPanel {...createPanelProps({ previewOpen: false, visibilityState: 'open', historyResizeActive: true })} />);
    expect(anchor?.getAttribute('data-compact-export-history-resizing')).toBe('true');
    expect(anchor?.getAttribute('data-compact-export-history-content-locked')).toBe('false');
    rerender(<CompactExportHistoryPanel {...createPanelProps({
      previewOpen: false,
      visibilityState: 'open',
      historyResizeActive: true,
      historyResizeContentLocked: true,
    })} />);
    expect(anchor?.getAttribute('data-compact-export-history-resizing')).toBe('true');
    expect(anchor?.getAttribute('data-compact-export-history-content-locked')).toBe('true');
  });

  it('does not repin scrollTop when releasing the history resize content lock', () => {
    const scrollTopValues: number[] = [];
    const scrollTopByElement = new WeakMap<HTMLElement, number>();
    const scrollHeightDescriptor = Object.getOwnPropertyDescriptor(HTMLElement.prototype, 'scrollHeight');
    const clientHeightDescriptor = Object.getOwnPropertyDescriptor(HTMLElement.prototype, 'clientHeight');
    const scrollTopDescriptor = Object.getOwnPropertyDescriptor(HTMLElement.prototype, 'scrollTop');
    const requestAnimationFrameSpy = vi
      .spyOn(window, 'requestAnimationFrame')
      .mockImplementation(() => 0);

    Object.defineProperty(HTMLElement.prototype, 'scrollHeight', {
      configurable: true,
      get() {
        return this.classList.contains('compact-export-history-scroll') ? 640 : 0;
      },
    });
    Object.defineProperty(HTMLElement.prototype, 'clientHeight', {
      configurable: true,
      get() {
        return this.classList.contains('compact-export-history-scroll') ? 300 : 0;
      },
    });
    Object.defineProperty(HTMLElement.prototype, 'scrollTop', {
      configurable: true,
      get() {
        return scrollTopByElement.get(this) ?? 0;
      },
      set(value: number) {
        scrollTopByElement.set(this, value);
        if (this.classList.contains('compact-export-history-scroll')) {
          scrollTopValues.push(value);
        }
      },
    });

    try {
      const props = createPanelProps({
        previewOpen: false,
        visibilityState: 'open',
        autoScrollToBottom: true,
        historyResizeActive: true,
        historyResizeContentLocked: false,
      });
      const { rerender } = render(<CompactExportHistoryPanel {...props} />);
      scrollTopValues.length = 0;
      expect(scrollTopValues).toHaveLength(0);

      rerender(<CompactExportHistoryPanel {...props} historyResizeContentLocked />);
      expect(scrollTopValues).toEqual([340]);

      scrollTopValues.length = 0;
      rerender(<CompactExportHistoryPanel {...props} historyResizeContentLocked={false} />);
      expect(scrollTopValues).toHaveLength(0);
    } finally {
      if (scrollHeightDescriptor) {
        Object.defineProperty(HTMLElement.prototype, 'scrollHeight', scrollHeightDescriptor);
      } else {
        Reflect.deleteProperty(HTMLElement.prototype, 'scrollHeight');
      }
      if (clientHeightDescriptor) {
        Object.defineProperty(HTMLElement.prototype, 'clientHeight', clientHeightDescriptor);
      } else {
        Reflect.deleteProperty(HTMLElement.prototype, 'clientHeight');
      }
      if (scrollTopDescriptor) {
        Object.defineProperty(HTMLElement.prototype, 'scrollTop', scrollTopDescriptor);
      } else {
        Reflect.deleteProperty(HTMLElement.prototype, 'scrollTop');
      }
      requestAnimationFrameSpy.mockRestore();
    }
  });

  function stubHistoryResize(className = 'compact-export-history-scroll-content') {
    let resize: () => void;
    vi.stubGlobal('ResizeObserver', class {
      constructor(private callback: ResizeObserverCallback) {}
      observe(target: Element) {
        if (target.classList.contains(className)) {
          resize = () => this.callback(
            [{ target, contentRect: { width: 280 } } as ResizeObserverEntry],
            this as unknown as ResizeObserver,
          );
        }
      }
      disconnect() {}
    });
    return () => act(() => resize());
  }

  it.each([true, false])('handles message wrapping before paint with auto-follow set to %s', autoScrollToBottom => {
    const resizeContent = stubHistoryResize();
    try {
      const { container } = renderPanel({ previewOpen: false, visibilityState: 'open', autoScrollToBottom });
      const scroll = container.querySelector<HTMLElement>('.compact-export-history-scroll')!;
      scroll.scrollTop = 120;
      Object.defineProperties(scroll, { scrollHeight: { value: 640 }, clientHeight: { value: 200 } });
      // 换行后内容变高，等到下一帧才跟随会先画出旧消息。
      resizeContent();
      expect(scroll.scrollTop).toBe(autoScrollToBottom ? 440 : 120);
    } finally {
      vi.unstubAllGlobals();
    }
  });

  it.each([
    ['resize', 'scroll'],
    ['resize', 'image'],
    ['surface', 'scroll'],
    ['surface', 'image'],
  ])('keeps following when %s reports a clamp and %s arrives as content grows again', (source, event) => {
    const resizeContent = stubHistoryResize();
    try {
      const props = createPanelProps({ previewOpen: false, visibilityState: 'open', autoScrollToBottom: true });
      const { container } = render(<CompactExportHistoryPanel {...props} />);
      const scroll = container.querySelector<HTMLElement>('.compact-export-history-scroll')!;
      let height = 640;
      Object.defineProperties(scroll, { scrollHeight: { get: () => height }, clientHeight: { value: 200 } });
      resizeContent();
      expect(scroll.scrollTop).toBe(440);

      // 变宽时浏览器把视口限制在新底边。前一次的 scroll 送达前，换行或图片可能再次增高内容。
      height = 540;
      scroll.scrollTop = 340;
      if (source === 'surface') {
        // 图片可能在 ResizeObserver 前补回全部高度，此时没有中间尺寸通知。
        fireEvent(window, new CustomEvent('neko:compact-surface-layout-change', { detail: { width: 480 } }));
      } else {
        resizeContent();
      }
      height = 640;
      if (event === 'scroll') {
        fireEvent.scroll(scroll);
        expect(props.onAutoScrollToBottomChange).toHaveBeenLastCalledWith(true);
        resizeContent();
      } else {
        const image = document.createElement('img');
        scroll.appendChild(image);
        fireEvent.load(image);
      }
      expect(scroll.scrollTop).toBe(440);
      fireEvent.scroll(scroll);
      expect(props.onAutoScrollToBottomChange).toHaveBeenLastCalledWith(true);
    } finally {
      vi.unstubAllGlobals();
    }
  });

  it.each([1, 0.5])('stops following after scrolling up %s px at a time past the bottom threshold', step => {
    const props = createPanelProps({ previewOpen: false, autoScrollToBottom: true });
    const { container, rerender } = render(<CompactExportHistoryPanel {...props} />);
    const scroll = container.querySelector<HTMLElement>('.compact-export-history-scroll')!;
    let height = 640;
    Object.defineProperties(scroll, { scrollHeight: { get: () => height }, clientHeight: { value: 200 } });
    scroll.scrollTop = 440;
    fireEvent.scroll(scroll);
    for (let distance = step; distance <= 30; distance += step) {
      scroll.scrollTop = 440 - distance;
      fireEvent.scroll(scroll);
    }
    expect(props.onAutoScrollToBottomChange).toHaveBeenLastCalledWith(true);
    scroll.scrollTop -= step;
    fireEvent.scroll(scroll);
    expect(props.onAutoScrollToBottomChange).toHaveBeenLastCalledWith(false);

    height += 100;
    rerender(<CompactExportHistoryPanel {...props} messages={[message, { ...message, id: 'new' }]} />);
    expect(scroll.scrollTop).toBe(410 - step);
  });

  it.each(['send', 'open'])('resumes following when the parent batches scrolling up and %s', action => {
    const props = createPanelProps({ previewOpen: false, autoScrollToBottom: true });
    const { result } = renderHook(() => useCompactHistory({
      messages: props.messages,
      compactHistoryOpenRequest: undefined,
      isMessageHidden: () => false,
      theaterActive: false,
      isCompactSurface: true,
    }));
    act(() => result.current.openCompactExportHistory({ persist: false }));
    const { container, rerender } = render(<CompactExportHistoryPanel {...props} {...result.current.panelProps} />);
    const scroll = container.querySelector<HTMLElement>('.compact-export-history-scroll')!;
    Object.defineProperties(scroll, { scrollHeight: { value: 640 }, clientHeight: { value: 200 } });
    scroll.scrollTop = 310;
    act(() => {
      fireEvent.scroll(scroll);
      if (action === 'send') result.current.restoreCompactExportHistoryToBottomForOutgoingMessage();
      else result.current.openCompactExportHistory({ persist: false });
    });
    // 父组件合并了 false → true，只有回底请求发生变化。
    rerender(<CompactExportHistoryPanel {...props} {...result.current.panelProps} />);
    expect(scroll.scrollTop).toBeGreaterThanOrEqual(440);
  });

  it.each([
    { source: 'manual', topBeforeLoad: 310, follow: false },
    { source: 'pending', topBeforeLoad: 310, follow: false },
    { source: 'cumulative', topBeforeLoad: 409, follow: false },
    { source: 'within threshold', topBeforeLoad: 410, follow: true },
    { source: 'auto', topBeforeLoad: 440, follow: true },
  ])('respects $source scrolling while an image loads', async ({ source, topBeforeLoad, follow }) => {
    const props = createPanelProps({ previewOpen: false, visibilityState: 'open', autoScrollToBottom: true });
    const { container } = render(<CompactExportHistoryPanel {...props} />);
    const scroll = container.querySelector<HTMLElement>('.compact-export-history-scroll')!;
    const image = document.createElement('img');
    scroll.appendChild(image);
    let height = 640;
    let top = 0;
    Object.defineProperties(scroll, {
      scrollHeight: { get: () => height },
      clientHeight: { value: 200 },
      scrollTop: { get: () => top, set: (value: number) => { top = Math.min(value, height - 200); } },
    });

    fireEvent.load(image);
    expect(scroll.scrollTop).toBe(440);
    // 图片可能在用户上翻后、浏览器派发 scroll 前加载，也可能在父组件回传新状态前加载。
    if (source !== 'auto') {
      fireEvent.scroll(scroll);
      // 上翻 29px 仍跟随，下一次滚动是否跨过阈值要按累计距离判断。
      if (source === 'cumulative' || source === 'within threshold') {
        scroll.scrollTop = 411;
        fireEvent.scroll(scroll);
        expect(props.onAutoScrollToBottomChange).toHaveBeenLastCalledWith(true);
      }
      scroll.scrollTop = topBeforeLoad;
      if (source === 'manual') fireEvent.scroll(scroll);
    }
    height += 100;
    // 对照组只有前一次钉底产生的 scroll 事件晚到，仍应跟随新底边。
    if (source === 'auto') fireEvent.scroll(scroll);
    fireEvent.load(image);
    const expected = follow ? 540 : topBeforeLoad;
    expect(scroll.scrollTop).toBe(expected);
    await act(async () => {
      await new Promise<void>(resolve => window.requestAnimationFrame(() => resolve()));
    });
    expect(scroll.scrollTop).toBe(expected);
    fireEvent.scroll(scroll);
    expect(props.onAutoScrollToBottomChange).toHaveBeenLastCalledWith(follow);
  });

  it.each([
    { growth: 'resize', next: 'shrink', expectedTop: 440 },
    { growth: 'resize', next: 'message', expectedTop: 460 },
    { growth: 'transition', next: 'message', expectedTop: 460 },
    { growth: 'transition', next: 'scroll', expectedTop: 460 },
    { growth: 'transition', next: 'manual', expectedTop: 300 },
    { growth: 'simultaneous', next: 'message', expectedTop: 380 },
    { growth: 'simultaneous', next: 'scroll', expectedTop: 380 },
    { growth: 'simultaneous', next: 'message', expectedTop: 360 },
    { growth: 'simultaneous', next: 'scroll', expectedTop: 360 },
    { growth: 'resize', next: 'small scroll', expectedTop: 520 },
    { growth: 'transition', next: 'small scroll', expectedTop: 520 },
    { growth: 'before commit', next: 'message', expectedTop: 460 },
    { growth: 'before commit', next: 'small scroll', expectedTop: 520 },
    { growth: 'before commit', next: 'manual', expectedTop: 300 },
  ])('handles $next after viewport growth ($growth), ending at $expectedTop', ({ growth, next, expectedTop }) => {
    const resizeViewport = stubHistoryResize('compact-export-history-scroll');
    const props = createPanelProps({ previewOpen: false, autoScrollToBottom: true });
    const { container, rerender } = render(<CompactExportHistoryPanel {...props} />);
    vi.unstubAllGlobals();
    const scroll = container.querySelector<HTMLElement>('.compact-export-history-scroll')!;
    let height = 200;
    let content = 640;
    let top = 440;
    Object.defineProperties(scroll, {
      clientHeight: { get: () => height },
      // React 提交之前，旧消息仍在 DOM 中。模拟没有任何尺寸或滚动通知的动画帧。
      scrollHeight: { get: () => growth === 'before commit' && scroll.querySelectorAll('article').length === 1
        ? 640 : content },
      scrollTop: { get: () => top, set: (value: number) => { top = Math.min(value, content - height); } },
    });
    const refresh = () => act(() => { window.dispatchEvent(new CustomEvent('neko:compact-interaction-geometry-refresh')); });
    refresh();
    fireEvent.scroll(scroll);
    if (growth === 'simultaneous') {
      // 用户上翻后，内容与视口同次增高。即便恰好停在 360，也没有观察到收紧。
      top = expectedTop;
      height = 280;
    } else {
      if (next === 'small scroll') {
        top -= 29;
        fireEvent.scroll(scroll);
        height += 20;
      } else {
        height = 280;
        top = 360;
      }
      // 视口先增高。拖动会派发布局事件，工具栏 CSS 过渡只会触发尺寸监听。
      if (growth === 'resize') refresh();
      if (growth === 'transition') resizeViewport();
    }
    if (next === 'shrink') {
      height = 200;
      refresh();
    } else {
      if (next === 'manual') top -= 60;
      if (next === 'small scroll') top -= 5;
      content += 100;
      if (next === 'scroll') fireEvent.scroll(scroll);
      rerender(<CompactExportHistoryPanel {...props} messages={[message, { ...message, id: 'new' }]} />);
    }
    expect(scroll.scrollTop).toBe(expectedTop);
    fireEvent.scroll(scroll);
    expect(props.onAutoScrollToBottomChange).toHaveBeenLastCalledWith(expectedTop === content - height);
  });

  it('re-pins the history list to the bottom on geometry refresh only while shrinking and auto-following', () => {
    // 方向化钉底：只有「缩小」（可视窗口高度变小）才强制把可视窗口锚回下端；「增高」方向交给浏览器
    // 自然 clamp（每帧强写 scrollTop 会与正被揭出的上方新气泡重排打架→展开抖动）；非 auto-following 一律不动。
    const scrollTopValues: number[] = [];
    const scrollTopByElement = new WeakMap<HTMLElement, number>();
    // 可控的可视窗口高度，模拟拖动 resize bar 时 clientHeight 的逐帧变化。
    let mockClientHeight = 300;
    const scrollHeightDescriptor = Object.getOwnPropertyDescriptor(HTMLElement.prototype, 'scrollHeight');
    const clientHeightDescriptor = Object.getOwnPropertyDescriptor(HTMLElement.prototype, 'clientHeight');
    const scrollTopDescriptor = Object.getOwnPropertyDescriptor(HTMLElement.prototype, 'scrollTop');

    Object.defineProperty(HTMLElement.prototype, 'scrollHeight', {
      configurable: true,
      // resizing 态内容锚定在 max，scrollHeight 在一次拖动里保持不变。
      get() {
        return this.classList.contains('compact-export-history-scroll') ? 640 : 0;
      },
    });
    Object.defineProperty(HTMLElement.prototype, 'clientHeight', {
      configurable: true,
      get() {
        return this.classList.contains('compact-export-history-scroll') ? mockClientHeight : 0;
      },
    });
    Object.defineProperty(HTMLElement.prototype, 'scrollTop', {
      configurable: true,
      get() {
        return scrollTopByElement.get(this) ?? 0;
      },
      set(value: number) {
        scrollTopByElement.set(this, value);
        if (this.classList.contains('compact-export-history-scroll')) {
          scrollTopValues.push(value);
        }
      },
    });

    try {
      // auto-following off：即便缩小也不该把视口从用户当前滚动位置拽走。
      const { rerender } = renderPanel({ previewOpen: false, visibilityState: 'open', autoScrollToBottom: false });
      scrollTopValues.length = 0;
      mockClientHeight = 200; // 缩小
      act(() => {
        window.dispatchEvent(new CustomEvent('neko:compact-interaction-geometry-refresh'));
      });
      expect(scrollTopValues).not.toContain(440);

      // auto-following on，但方向是「增高」：不强制钉底，交给浏览器自然 clamp（消除展开抖动）。
      // 上一次 refresh 已把方向基线（lastGeometryClientHeight）更新到 200，这里从 200 → 360 是增高。
      rerender(<CompactExportHistoryPanel {...createPanelProps({ previewOpen: false, visibilityState: 'open', autoScrollToBottom: true })} />);
      scrollTopValues.length = 0;
      mockClientHeight = 360; // 增高
      act(() => {
        window.dispatchEvent(new CustomEvent('neko:compact-interaction-geometry-refresh'));
      });
      expect(scrollTopValues).toHaveLength(0);

      // auto-following on，方向是「缩小」：钉底到 scrollHeight - clientHeight = 640 - 200 = 440。
      // 上一帧 refresh 已把基线更新到 360，这里 360 → 200 是缩小。
      scrollTopValues.length = 0;
      mockClientHeight = 200; // 缩小
      act(() => {
        window.dispatchEvent(new CustomEvent('neko:compact-interaction-geometry-refresh'));
      });
      expect(scrollTopValues).toContain(440);
    } finally {
      if (scrollHeightDescriptor) {
        Object.defineProperty(HTMLElement.prototype, 'scrollHeight', scrollHeightDescriptor);
      } else {
        Reflect.deleteProperty(HTMLElement.prototype, 'scrollHeight');
      }
      if (clientHeightDescriptor) {
        Object.defineProperty(HTMLElement.prototype, 'clientHeight', clientHeightDescriptor);
      } else {
        Reflect.deleteProperty(HTMLElement.prototype, 'clientHeight');
      }
      if (scrollTopDescriptor) {
        Object.defineProperty(HTMLElement.prototype, 'scrollTop', scrollTopDescriptor);
      } else {
        Reflect.deleteProperty(HTMLElement.prototype, 'scrollTop');
      }
    }
  });

  it('hides the covered history resize bar without collapsing its layout and restores it after choices close', () => {
    const style = document.createElement('style');
    style.textContent = compactChatStyles;
    document.head.append(style);
    try {
      const props = createPanelProps({ previewOpen: false, visibilityState: 'open' });
      const { container, rerender } = render(<CompactExportHistoryPanel {...props} />);
      const history = container.querySelector('.compact-export-history-anchor');
      const bar = container.querySelector<HTMLElement>('.compact-export-history-resize-bar')!;
      expect(bar).not.toBeNull();
      const layout = () => {
        const computed = window.getComputedStyle(bar);
        return {
          display: computed.display,
          height: computed.height,
          margin: computed.margin,
          flex: computed.flex,
          position: computed.position,
        };
      };
      const initialLayout = layout();
      expect(initialLayout.display).not.toBe('none');
      expect(window.getComputedStyle(bar).visibility).toBe('visible');
      expect(history).not.toHaveAttribute('inert');

      rerender(<CompactExportHistoryPanel {...props} choiceLayerAbove />);
      expect(history).toHaveAttribute('inert');
      expect(window.getComputedStyle(bar).visibility).toBe('hidden');
      expect(layout()).toEqual(initialLayout);
      expect(bar).not.toHaveAttribute('data-compact-hit-region-id');
      expect(bar).not.toHaveAttribute('data-compact-hit-region');
      expect(bar).not.toHaveAttribute('data-compact-hit-region-kind');

      rerender(<CompactExportHistoryPanel {...props} choiceLayerAbove={false} />);
      expect(history).not.toHaveAttribute('inert');
      expect(container.querySelector('.compact-export-history-resize-bar')).toBe(bar);
      expect(window.getComputedStyle(bar).visibility).toBe('visible');
      expect(layout()).toEqual(initialLayout);
      expect(bar).toHaveAttribute('data-compact-hit-region-id', 'history:resize');
      expect(bar).toHaveAttribute('data-compact-hit-region', 'true');
      expect(bar).toHaveAttribute('data-compact-hit-region-kind', 'resize');
    } finally {
      style.remove();
    }
  });

  it('pins the history list to bottom when returning from preview', () => {
    const scrollTopValues: number[] = [];
    const scrollTopByElement = new WeakMap<HTMLElement, number>();
    const scrollHeightDescriptor = Object.getOwnPropertyDescriptor(HTMLElement.prototype, 'scrollHeight');
    const scrollTopDescriptor = Object.getOwnPropertyDescriptor(HTMLElement.prototype, 'scrollTop');

    Object.defineProperty(HTMLElement.prototype, 'scrollHeight', {
      configurable: true,
      get() {
        return this.classList.contains('compact-export-history-scroll') ? 640 : 0;
      },
    });
    Object.defineProperty(HTMLElement.prototype, 'scrollTop', {
      configurable: true,
      get() {
        return scrollTopByElement.get(this) ?? 0;
      },
      set(value: number) {
        scrollTopByElement.set(this, value);
        if (this.classList.contains('compact-export-history-scroll')) {
          scrollTopValues.push(value);
        }
      },
    });

    try {
      const props = createPanelProps({
        autoScrollToBottom: true,
        previewOpen: true,
      });
      const { container, rerender } = render(<CompactExportHistoryPanel {...props} />);

      expect(screen.getByText('Export Preview')).toBeInTheDocument();
      expect(container.querySelector('.compact-export-history-scroll')).toBeNull();

      rerender(<CompactExportHistoryPanel {...props} previewOpen={false} />);

      expect(container.querySelector('.compact-export-history-scroll')).not.toBeNull();
      expect(scrollTopValues).toContain(640);
    } finally {
      if (scrollHeightDescriptor) {
        Object.defineProperty(HTMLElement.prototype, 'scrollHeight', scrollHeightDescriptor);
      } else {
        Reflect.deleteProperty(HTMLElement.prototype, 'scrollHeight');
      }
      if (scrollTopDescriptor) {
        Object.defineProperty(HTMLElement.prototype, 'scrollTop', scrollTopDescriptor);
      } else {
        Reflect.deleteProperty(HTMLElement.prototype, 'scrollTop');
      }
    }
  });

  it('shows the compact history scrollbar while the desktop cursor is over the history area', () => {
    const { container } = renderPanel({
      previewOpen: false,
      visibilityState: 'open',
    });

    const scroll = container.querySelector('.compact-export-history-scroll');
    expect(scroll).not.toBeNull();
    expect(scroll).not.toHaveAttribute('data-compact-scrollbar-visible');

    fireEvent(window, new CustomEvent('neko:compact-history-hover-state-change', {
      detail: { active: true },
    }));
    expect(scroll).toHaveAttribute('data-compact-scrollbar-visible', 'true');

    fireEvent(window, new CustomEvent('neko:compact-history-hover-state-change', {
      detail: { active: false },
    }));
    expect(scroll).not.toHaveAttribute('data-compact-scrollbar-visible');
  });

  it('keeps the scrollbar visible while the desktop cursor remains over transparent history', () => {
    vi.useFakeTimers();

    try {
      const { container } = renderPanel({
        previewOpen: false,
        visibilityState: 'open',
      });

      const scroll = container.querySelector('.compact-export-history-scroll');
      expect(scroll).not.toBeNull();

      fireEvent(window, new CustomEvent('neko:compact-history-hover-state-change', {
        detail: { active: true },
      }));
      expect(scroll).toHaveAttribute('data-compact-scrollbar-visible', 'true');

      fireEvent.wheel(scroll!, { deltaY: 12 });
      act(() => {
        vi.advanceTimersByTime(1200);
      });
      expect(scroll).toHaveAttribute('data-compact-scrollbar-visible', 'true');

      fireEvent(window, new CustomEvent('neko:compact-history-hover-state-change', {
        detail: { active: false },
      }));
      expect(scroll).not.toHaveAttribute('data-compact-scrollbar-visible');
    } finally {
      vi.useRealTimers();
    }
  });

  it('does not render the scrollbar hit area when the history cannot scroll', () => {
    const scrollHeightDescriptor = Object.getOwnPropertyDescriptor(HTMLElement.prototype, 'scrollHeight');
    const clientHeightDescriptor = Object.getOwnPropertyDescriptor(HTMLElement.prototype, 'clientHeight');

    Object.defineProperty(HTMLElement.prototype, 'scrollHeight', {
      configurable: true,
      get() {
        return this.classList.contains('compact-export-history-scroll') ? 240 : 0;
      },
    });
    Object.defineProperty(HTMLElement.prototype, 'clientHeight', {
      configurable: true,
      get() {
        return this.classList.contains('compact-export-history-scroll') ? 240 : 0;
      },
    });

    try {
      const { container } = renderPanel({
        previewOpen: false,
        visibilityState: 'open',
      });

      const scroll = container.querySelector('.compact-export-history-scroll');
      expect(scroll).not.toBeNull();

      fireEvent(window, new CustomEvent('neko:compact-history-hover-state-change', {
        detail: { active: true },
      }));
      expect(scroll).toHaveAttribute('data-compact-scrollbar-visible', 'true');
      expect(container.querySelector('.compact-export-history-scrollbar-hit')).toBeNull();
    } finally {
      if (scrollHeightDescriptor) {
        Object.defineProperty(HTMLElement.prototype, 'scrollHeight', scrollHeightDescriptor);
      } else {
        Reflect.deleteProperty(HTMLElement.prototype, 'scrollHeight');
      }
      if (clientHeightDescriptor) {
        Object.defineProperty(HTMLElement.prototype, 'clientHeight', clientHeightDescriptor);
      } else {
        Reflect.deleteProperty(HTMLElement.prototype, 'clientHeight');
      }
    }
  });

  it('scrolls the compact history list when the visible scrollbar hit area is dragged', () => {
    const scrollTopByElement = new WeakMap<HTMLElement, number>();
    const scrollHeightDescriptor = Object.getOwnPropertyDescriptor(HTMLElement.prototype, 'scrollHeight');
    const clientHeightDescriptor = Object.getOwnPropertyDescriptor(HTMLElement.prototype, 'clientHeight');
    const scrollTopDescriptor = Object.getOwnPropertyDescriptor(HTMLElement.prototype, 'scrollTop');

    Object.defineProperty(HTMLElement.prototype, 'scrollHeight', {
      configurable: true,
      get() {
        return this.classList.contains('compact-export-history-scroll') ? 1000 : 0;
      },
    });
    Object.defineProperty(HTMLElement.prototype, 'clientHeight', {
      configurable: true,
      get() {
        return this.classList.contains('compact-export-history-scroll') ? 250 : 0;
      },
    });
    Object.defineProperty(HTMLElement.prototype, 'scrollTop', {
      configurable: true,
      get() {
        return scrollTopByElement.get(this) ?? 0;
      },
      set(value: number) {
        scrollTopByElement.set(this, value);
      },
    });

    try {
      const { container } = renderPanel({
        previewOpen: false,
        visibilityState: 'open',
      });
      const scroll = container.querySelector<HTMLElement>('.compact-export-history-scroll');
      expect(scroll).not.toBeNull();

      fireEvent(window, new CustomEvent('neko:compact-history-hover-state-change', {
        detail: { active: true },
      }));
      const hit = container.querySelector<HTMLElement>('.compact-export-history-scrollbar-hit');
      expect(hit).not.toBeNull();

      fireEvent.pointerDown(hit!, {
        pointerId: 1,
        pointerType: 'mouse',
        button: 0,
        clientY: 20,
      });
      fireEvent.pointerMove(hit!, {
        pointerId: 1,
        pointerType: 'mouse',
        clientY: 70,
      });
      fireEvent.pointerUp(hit!, {
        pointerId: 1,
        pointerType: 'mouse',
        clientY: 70,
      });

      expect(scroll!.scrollTop).toBeGreaterThan(0);
    } finally {
      if (scrollHeightDescriptor) {
        Object.defineProperty(HTMLElement.prototype, 'scrollHeight', scrollHeightDescriptor);
      } else {
        Reflect.deleteProperty(HTMLElement.prototype, 'scrollHeight');
      }
      if (clientHeightDescriptor) {
        Object.defineProperty(HTMLElement.prototype, 'clientHeight', clientHeightDescriptor);
      } else {
        Reflect.deleteProperty(HTMLElement.prototype, 'clientHeight');
      }
      if (scrollTopDescriptor) {
        Object.defineProperty(HTMLElement.prototype, 'scrollTop', scrollTopDescriptor);
      } else {
        Reflect.deleteProperty(HTMLElement.prototype, 'scrollTop');
      }
    }
  });

  it('handles synchronous preview build failures in the preview error state', async () => {
    renderPanel({
      onBuildPreview: vi.fn(() => {
        throw new Error('sync preview failed');
      }),
    });

    await waitFor(() => {
      expect(screen.getByText('Failed to build the preview.')).toBeInTheDocument();
    });
    // 降级预览的时间须带类名，styles.css 靠它锁住 nowrap，否则继承 anywhere 后会被拆行。
    expect(document.querySelector('.compact-export-preview-meta .compact-export-preview-time')).toHaveTextContent('10:00');
  });

  it('handles rejected export actions without leaving the action pending', async () => {
    const consoleError = vi.spyOn(console, 'error').mockImplementation(() => {});
    const onCopyExport = vi.fn().mockRejectedValue(new Error('copy failed'));

    try {
      renderPanel({ onCopyExport });

      await waitFor(() => {
        expect(screen.getByTitle('Export Preview')).toBeInTheDocument();
      });
      expect(screen.getByTitle('Export Preview')).toHaveAttribute('sandbox', 'allow-scripts');

      const copyButton = screen.getByRole('button', { name: 'Copy to Clipboard' });
      fireEvent.click(copyButton);

      await waitFor(() => {
        expect(screen.getByText('Export failed. Please try again.')).toBeInTheDocument();
      });
      expect(onCopyExport).toHaveBeenCalledWith({
        messageIds: [message.id],
        format: 'image',
        imageStyle: 'neko',
        imageFormat: 'png',
      });
      expect(consoleError).toHaveBeenCalled();
      expect(copyButton).not.toBeDisabled();
    } finally {
      consoleError.mockRestore();
    }
  });

  it('restores Markdown as an export format for preview, copy, and download', async () => {
    const onBuildPreview = vi.fn().mockResolvedValue({
      previewKind: 'document',
      previewDocument: '<!doctype html><html><body>Markdown Preview</body></html>',
    });
    const onCopyExport = vi.fn();
    const onDownloadExport = vi.fn();

    renderPanel({ onBuildPreview, onCopyExport, onDownloadExport });

    await waitFor(() => {
      expect(onBuildPreview).toHaveBeenCalledWith({
        messageIds: [message.id],
        format: 'image',
        imageStyle: 'neko',
        imageFormat: 'png',
      });
    });

    fireEvent.click(screen.getByRole('button', { name: 'Markdown' }));

    await waitFor(() => {
      expect(onBuildPreview).toHaveBeenCalledWith({
        messageIds: [message.id],
        format: 'markdown',
        imageStyle: 'neko',
        imageFormat: 'png',
      });
    });
    expect(screen.queryByRole('button', { name: 'N.E.K.O' })).not.toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: 'Copy to Clipboard' }));
    await waitFor(() => {
      expect(onCopyExport).toHaveBeenCalledWith({
        messageIds: [message.id],
        format: 'markdown',
        imageStyle: 'neko',
        imageFormat: 'png',
      });
    });

    fireEvent.click(screen.getByRole('button', { name: 'Export' }));
    await waitFor(() => {
      expect(onDownloadExport).toHaveBeenCalledWith({
        messageIds: [message.id],
        format: 'markdown',
        imageStyle: 'neko',
        imageFormat: 'png',
      });
    });
  });

  it('clears rejected export action errors when the preview closes', async () => {
    const consoleError = vi.spyOn(console, 'error').mockImplementation(() => {});
    const onCopyExport = vi.fn().mockRejectedValue(new Error('copy failed'));
    const props = createPanelProps({ onCopyExport });

    try {
      const { rerender } = render(<CompactExportHistoryPanel {...props} />);

      await waitFor(() => {
        expect(screen.getByTitle('Export Preview')).toBeInTheDocument();
      });

      fireEvent.click(screen.getByRole('button', { name: 'Copy to Clipboard' }));

      await waitFor(() => {
        expect(screen.getByText('Export failed. Please try again.')).toBeInTheDocument();
      });

      rerender(<CompactExportHistoryPanel {...props} previewOpen={false} />);
      rerender(<CompactExportHistoryPanel {...props} previewOpen />);

      await waitFor(() => {
        expect(screen.getByTitle('Export Preview')).toBeInTheDocument();
      });
      expect(screen.queryByText('Export failed. Please try again.')).not.toBeInTheDocument();
    } finally {
      consoleError.mockRestore();
    }
  });

  it('renders a 凝神 thinking-dots bubble at the tail only while thinking', () => {
    const { container, rerender } = renderPanel({ previewOpen: false, visibilityState: 'open' });
    expect(container.querySelector('.focus-thinking-history-row')).toBeNull();
    rerender(<CompactExportHistoryPanel {...createPanelProps({ previewOpen: false, visibilityState: 'open', thinking: true })} />);
    const row = container.querySelector('.focus-thinking-history-row');
    expect(row).not.toBeNull();
    expect(row?.getAttribute('data-focus-thinking')).toBe('true');
    expect(row?.querySelectorAll('.focus-thinking-dot').length).toBe(3);
  });

  it('does not intercept Enter or Space on inner task_outcome action buttons while keeping row keyboard selection', () => {
    const onToggleMessage = vi.fn();
    const outcomeMessage = parseChatMessage({
      id: 'msg-outcome-kbd',
      role: 'assistant',
      author: 'Neko',
      time: '12:10',
      status: 'sent',
      blocks: [
        { type: 'text', text: 'Task failed.' },
        {
          type: 'task_outcome',
          commissionId: 'c_kbd',
          status: 'failed',
          title: 'Run tests',
          errorPreview: 'AssertionError: failed',
          detailRef: { page: 'commission', commission: 'c_kbd', tab: 'trace' },
        },
      ],
    });
    const { container } = render(
      <CompactExportHistoryPanel
        {...createPanelProps({
          messages: [outcomeMessage],
          selectedIds: new Set(),
          selectedCount: 0,
          selectableCount: 1,
          controlsOpen: true,
          previewOpen: false,
          visibilityState: 'open',
          onToggleMessage,
        })}
      />,
    );

    const errorToggle = container.querySelector('[data-task-outcome-error-toggle]') as HTMLButtonElement;
    expect(errorToggle).toBeTruthy();
    const enterEvent = new KeyboardEvent('keydown', { key: 'Enter', bubbles: true, cancelable: true });
    errorToggle.dispatchEvent(enterEvent);
    expect(enterEvent.defaultPrevented).toBe(false);
    expect(onToggleMessage).not.toHaveBeenCalled();

    const bubble = container.querySelector('[data-compact-export-history-message-id="msg-outcome-kbd"] .compact-export-history-bubble') as HTMLElement;
    expect(bubble).toBeTruthy();
    fireEvent.keyDown(bubble, { key: 'Enter' });
    expect(onToggleMessage).toHaveBeenCalledWith('msg-outcome-kbd');
  });
});
