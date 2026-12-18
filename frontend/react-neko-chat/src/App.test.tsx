import { useState } from 'react';
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import App, {
  COMPACT_EXPORT_HISTORY_VISIBILITY_ANIMATION_MS,
} from './App';
import {
  COMPACT_HISTORY_SCROLLBAR_VISIBLE_MS,
  computeCompactHistoryEnterDelay,
  computeCompactHistoryExitDelay,
} from './CompactExportHistoryPanel';
import MessageList from './MessageList';
import { ACTIVE_AVATAR_TOOLS_STORAGE_KEY, ACTIVE_AVATAR_TOOLS_STORAGE_KEYS } from './avatarTools';
import { COMPACT_TOOLBAR_STORAGE_KEY } from './compactToolbarItems';
import { getChatCompanionEmptyStateFallback, getChatEmptyStateFallback } from './chat-copy';
import { parseChatMessage, parseChatWindowProps, type CompactChatState } from './message-schema';
import compactChatStyles from './styles.css?raw';

// 收放的动画在「减少动效」下直接到位：只关心点了球以后请没请宿主收起的用例用它，不等动画
function foldInstantly() {
  vi.stubGlobal('matchMedia', (query: string) => ({
    matches: query.includes('prefers-reduced-motion'),
    media: query,
    onchange: null,
    addEventListener: () => {},
    removeEventListener: () => {},
    addListener: () => {},
    removeListener: () => {},
    dispatchEvent: () => false,
  }));
}

// 受控的紧凑条：宿主收到「换状态」就真的换过去，测试看到的是换过去以后的界面
function ControlledCompactApp({ onCompactChatStateChange }: { onCompactChatStateChange: (next: CompactChatState) => void }) {
  const [compactChatState, setCompactChatState] = useState<CompactChatState>('input');
  return (
    <App
      chatSurfaceMode="compact"
      compactChatState={compactChatState}
      onCompactChatStateChange={(next) => {
        onCompactChatStateChange(next);
        setCompactChatState(next);
      }}
    />
  );
}

describe('App', () => {
  afterEach(() => { vi.unstubAllGlobals(); });
  const COMPACT_EXPORT_HISTORY_OPEN_STORAGE_KEY = 'neko.reactChatWindow.compactExportHistoryOpen';
  const COMPACT_HISTORY_HEIGHT_STORAGE_KEY = 'neko.reactChatWindow.compactHistorySlotHeight';
  const COMPACT_INPUT_TOOL_WHEEL_INDEX_STORAGE_KEY = 'neko.reactChatWindow.compactInputToolWheelIndex';
  const DEFAULT_CHAT_EMPTY_STATE_FALLBACK = getChatEmptyStateFallback('en');
  const DEFAULT_CHAT_COMPANION_EMPTY_STATE_FALLBACK = getChatCompanionEmptyStateFallback('en');
  const LOCAL_STORAGE_KEYS_TO_RESET = [
  COMPACT_TOOLBAR_STORAGE_KEY,
    COMPACT_EXPORT_HISTORY_OPEN_STORAGE_KEY,
    COMPACT_HISTORY_HEIGHT_STORAGE_KEY,
    COMPACT_INPUT_TOOL_WHEEL_INDEX_STORAGE_KEY,
    ACTIVE_AVATAR_TOOLS_STORAGE_KEY,
    ACTIVE_AVATAR_TOOLS_STORAGE_KEYS.full,
  ];

  beforeEach(() => {
    LOCAL_STORAGE_KEYS_TO_RESET.forEach(key => {
      window.localStorage.removeItem(key);
    });
    // 历史 UI 用例需要历史区默认展开：无偏好一律折叠（「历史首启默认」A/B 已退役），测试里直接给一个
    // 显式持久化「开」偏好，让历史区同步展开（默认折叠行为另有专门用例覆盖）。
    window.localStorage.setItem(COMPACT_EXPORT_HISTORY_OPEN_STORAGE_KEY, 'true');
    delete window.__NEKO_REACT_CHAT_ASSET_VERSION__;
    delete (window as Window & { NekoGameSystem?: unknown }).NekoGameSystem;
    delete (window as Window & { live2dManager?: unknown }).live2dManager;
    delete (window as Window & { __nekoDesktopCompactLayout?: unknown }).__nekoDesktopCompactLayout;
    document.body.style.pointerEvents = '';
    document.body.classList.remove('electron-chat-window');
    document.body.classList.remove('neko-electron-runtime');
    document.body.classList.remove('yui-guide-chat-buttons-disabled');
    document.body.classList.remove('yui-guide-standalone-input-shield-active');
  });

  const getCompactToolDrawer = () => document.body.querySelector<HTMLElement>('.compact-input-tool-drawer');
  // 用户自己摆过的那一串
  const seedToolbar = (ids: string[]) => {
    window.localStorage.setItem(COMPACT_TOOLBAR_STORAGE_KEY, JSON.stringify(ids));
  };
  const readToolbar = () => JSON.parse(window.localStorage.getItem(COMPACT_TOOLBAR_STORAGE_KEY) || 'null');
  const shownToolIds = () => Array.from(getCompactToolDrawer()!.querySelectorAll('[data-compact-tool-id]'))
    .map(button => button.getAttribute('data-compact-tool-id'));
  // 那一串开着时：进「整理」，返回候选面板里「管理、自制道具」那颗
  const enterArrange = () => {
    fireEvent.click(screen.getByRole('button', { name: 'Arrange' }));
    return screen.getByRole('button', { name: 'Manage, make props' }) as HTMLButtonElement;
  };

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

  // 放出那一串圆钮：点右边圆钮（平时是加号），等它们挂好
  const openCompactInputTools = async () => {
    try {
      vi.useFakeTimers();
      if (getCompactToolDrawer()?.getAttribute('data-compact-input-tool-drawer-open') !== 'true') {
        fireEvent.click(screen.getByRole('button', { name: '更多工具' }));
      }
      await act(async () => {
        await vi.advanceTimersByTimeAsync(400);
      });
    } finally {
      vi.useRealTimers();
    }
    const drawer = getCompactToolDrawer();
    expect(drawer).toHaveAttribute('data-compact-input-tool-drawer-open', 'true');
    expect(drawer).not.toHaveAttribute('data-compact-input-tool-drawer-settling');
  };

  const clickCompactExportTool = async () => {
    await openCompactInputTools();
    const exportButton = document.body.querySelector<HTMLButtonElement>('.compact-input-tool-item-export');
    expect(exportButton).not.toBeNull();
    expect(exportButton).not.toBeDisabled();
    fireEvent.click(exportButton!);
    return exportButton!;
  };

  it('selects locale-aware chat empty state fallbacks', () => {
    expect(getChatEmptyStateFallback('zh-CN')).toBe('现在开始跟我聊天吧！');
    expect(getChatEmptyStateFallback('zh-TW')).toBe('現在開始跟我聊天吧！');
    expect(getChatEmptyStateFallback('zh-HK')).toBe('現在開始跟我聊天吧！');
    expect(getChatEmptyStateFallback('zh-MO')).toBe('現在開始跟我聊天吧！');
    expect(getChatEmptyStateFallback('zh-Hant')).toBe('現在開始跟我聊天吧！');
    expect(getChatEmptyStateFallback('en-US')).toBe('Start chatting with me now!');
    expect(getChatCompanionEmptyStateFallback('zh-CN')).toBe('（我就在这陪着你哦）');
    expect(getChatCompanionEmptyStateFallback('zh-TW')).toBe('（我就在這陪著你喔）');
    expect(getChatCompanionEmptyStateFallback('zh-HK')).toBe('（我就在這陪著你喔）');
    expect(getChatCompanionEmptyStateFallback('zh-MO')).toBe('（我就在這陪著你喔）');
    expect(getChatCompanionEmptyStateFallback('zh-Hant')).toBe('（我就在這陪著你喔）');
    expect(getChatCompanionEmptyStateFallback('en-US')).toBe("(I'm right here with you.)");
  });

  const mockHoverCapableMatchMedia = (hoverCapable = true) => {
    window.matchMedia = vi.fn().mockImplementation((query: string) => ({
      matches: hoverCapable && query === '(hover: hover) and (pointer: fine)',
      media: query,
      onchange: null,
      addListener: vi.fn(),
      removeListener: vi.fn(),
      addEventListener: vi.fn(),
      removeEventListener: vi.fn(),
      dispatchEvent: vi.fn(),
    }));
  };

  const mockMobileMatchMedia = (mobile = true) => {
    window.matchMedia = vi.fn().mockImplementation((query: string) => ({
      matches: mobile && query === '(max-width: 820px)',
      media: query,
      onchange: null,
      addListener: vi.fn(),
      removeListener: vi.fn(),
      addEventListener: vi.fn(),
      removeEventListener: vi.fn(),
      dispatchEvent: vi.fn(),
    }));
  };

  type DesktopCompactLayoutForTest = {
    windowBounds: { x: number; y: number; width: number; height: number };
    workArea: { x: number; y: number; width: number; height: number };
  };

  const installDesktopCompactLayout = (
    layout: DesktopCompactLayoutForTest,
    viewport: { width: number; height: number },
  ) => {
    const originalMatchMedia = window.matchMedia;
    const originalInnerWidth = window.innerWidth;
    const originalInnerHeight = window.innerHeight;
    const desktopWindow = window as typeof window & {
      __nekoDesktopCompactLayout?: DesktopCompactLayoutForTest | null;
    };
    const originalDesktopLayout = desktopWindow.__nekoDesktopCompactLayout;

    mockMobileMatchMedia(false);
    Object.defineProperty(window, 'innerWidth', { configurable: true, value: viewport.width });
    Object.defineProperty(window, 'innerHeight', { configurable: true, value: viewport.height });
    desktopWindow.__nekoDesktopCompactLayout = layout;

    return {
      setLayout(nextLayout: DesktopCompactLayoutForTest) {
        desktopWindow.__nekoDesktopCompactLayout = nextLayout;
      },
      get layout() {
        return desktopWindow.__nekoDesktopCompactLayout;
      },
      restore() {
        desktopWindow.__nekoDesktopCompactLayout = originalDesktopLayout;
        window.matchMedia = originalMatchMedia;
        Object.defineProperty(window, 'innerWidth', { configurable: true, value: originalInnerWidth });
        Object.defineProperty(window, 'innerHeight', { configurable: true, value: originalInnerHeight });
      },
    };
  };

  const renderInputApp = (
    props: React.ComponentProps<typeof App> = {},
  ) => render(<App compactChatState="input" {...props} />);
  const pressEnter = (target: Element, options: { shiftKey?: boolean } = {}) => {
    fireEvent.keyDown(target, {
      key: 'Enter',
      code: 'Enter',
      shiftKey: options.shiftKey ?? false,
    });
    fireEvent.keyUp(target, {
      key: 'Enter',
      code: 'Enter',
      shiftKey: options.shiftKey ?? false,
    });
  };
  const queryAvatarToolVisualOverlay = () => document.body.querySelector<HTMLElement>('.avatar-tool-visual-overlay');
  const queryAvatarToolImpactEffect = () => document.body.querySelector<HTMLElement>(
    '.avatar-tool-visual-overlay-hammer, .avatar-tool-impact-effect',
  );
  const queryAvatarToolImpactPointerImage = () => document.body.querySelector<HTMLImageElement>(
    '.avatar-tool-visual-overlay-hammer.is-compact .avatar-tool-visual-overlay-image-hammer, .avatar-tool-impact-effect.is-compact .avatar-tool-impact-effect-pointer-image',
  );
  const tapAvatarTool = (clientX: number, clientY: number, pointerId = 1) => {
    fireEvent.pointerDown(window, { button: 0, pointerId, clientX, clientY });
    fireEvent.pointerUp(window, { pointerId, clientX, clientY });
  };
  const installLive2dBoundsMock = () => {
    const testWindow = window as Window & { live2dManager?: unknown };
    const hadLive2dManager = Object.prototype.hasOwnProperty.call(testWindow, 'live2dManager');
    const previousLive2dManager = testWindow.live2dManager;

    testWindow.live2dManager = {
      currentModel: {},
      getModelScreenBounds: () => ({
        left: 100,
        right: 200,
        top: 100,
        bottom: 200,
        width: 100,
        height: 100,
      }),
    };

    return () => {
      if (hadLive2dManager) {
        testWindow.live2dManager = previousLive2dManager;
      } else {
        delete testWindow.live2dManager;
      }
    };
  };

  const installVisibleLive2dBoundsMock = () => {
    const live2dContainer = document.createElement('div');
    live2dContainer.id = 'live2d-container';
    Object.defineProperty(live2dContainer, 'getClientRects', {
      configurable: true,
      value: () => [{ width: 100, height: 100 }],
    });
    document.body.appendChild(live2dContainer);
    const restoreLive2dManager = installLive2dBoundsMock();
    return () => {
      restoreLive2dManager();
      live2dContainer.remove();
    };
  };

  it('renders compact subtitle capsule by default while keeping the tool button visible', () => {
    render(<App />);

    expect(screen.queryByPlaceholderText('Type a message...')).toBeNull();
    expect(document.body.querySelector('.compact-chat-stage-default')).not.toBeNull();
    expect(document.body.querySelector('.compact-chat-capsule-button')).not.toBeNull();
    expect(document.body.querySelector('.compact-chat-capsule-text')).toHaveTextContent(DEFAULT_CHAT_EMPTY_STATE_FALLBACK);
    expect(screen.getByRole('button', { name: '更多工具' })).toBeInTheDocument();
    expect(document.body.querySelector('.compact-input-tool-drawer')).not.toBeNull();
  });

  it('dispatches the full layout for chatSurfaceMode="full"', () => {
    // The dispatcher routes `full` to the isolated FullChatSurface, which shows
    // the full history list + full composer instead of the compact surface.
    const message = parseChatMessage({
      id: 'm-full',
      role: 'assistant',
      author: 'Neko',
      time: '12:00',
      blocks: [{ type: 'text', text: 'hello from full' }],
    });
    const { container } = render(<App chatSurfaceMode="full" messages={[message]} />);

    // Full surface: history list + full composer with the persistent textarea.
    expect(container.querySelector('.message-list')).not.toBeNull();
    expect(screen.getByPlaceholderText('Type a message...')).toBeInTheDocument();
    expect(container.querySelector('.composer-bottom-bar')).not.toBeNull();

    // Compact surface must NOT mount — the two subtrees are mutually exclusive.
    expect(container.querySelector('.compact-chat-surface-shell')).toBeNull();
    expect(container.querySelector('.compact-chat-stage')).toBeNull();
  });

  it('hides the full composer and tools when composerHidden is true', () => {
    const message = parseChatMessage({
      id: 'm-full-hidden',
      role: 'assistant',
      author: 'Neko',
      time: '12:01',
      blocks: [{ type: 'text', text: 'goodbye state' }],
    });
    const { container } = render(<App chatSurfaceMode="full" composerHidden messages={[message]} />);

    expect(container.querySelector('.message-list')).not.toBeNull();
    expect(screen.queryByPlaceholderText('Type a message...')).toBeNull();
    expect(container.querySelector('.composer-panel')).toBeNull();
    expect(container.querySelector('.composer-bottom-tools')).toBeNull();
    expect(container.querySelector('.send-button-circle')).toBeNull();
  });

  it.each(['through a hidden capsule', 'directly from cat input'])(
    'reveals the compact welcome caption without flashing when returning %s',
    async (returnPath) => {
      vi.useFakeTimers();
      try {
        const leavingOrReturning = parseChatWindowProps({
          chatSurfaceMode: 'compact',
          composerHidden: true,
          goodbyeComposerHidden: true,
        });
        const { container, rerender } = render(<App compactChatState="input" />);
        const caption = () => container.querySelector('.compact-chat-capsule-text');

        rerender(<App {...leavingOrReturning} />);
        expect(caption()).toBeEmptyDOMElement();

        rerender(<App compactChatState="input" goodbyeComposerHidden catLocalTextOnly />);
        expect(screen.getByPlaceholderText('Type a message...')).toBeInTheDocument();
        await act(async () => { await vi.advanceTimersByTimeAsync(1000); });

        if (returnPath === 'through a hidden capsule') {
          rerender(<App {...leavingOrReturning} />);
          expect(caption()).toBeEmptyDOMElement();
        }

        rerender(<App />);
        expect(caption()).toBeEmptyDOMElement();
        await act(async () => { await vi.advanceTimersByTimeAsync(18); });
        expect(caption()?.textContent).toBe(DEFAULT_CHAT_EMPTY_STATE_FALLBACK.slice(0, 1));
        await act(async () => { await vi.advanceTimersByTimeAsync(1000); });
        expect(caption()?.textContent).toBe(DEFAULT_CHAT_EMPTY_STATE_FALLBACK);
      } finally {
        vi.useRealTimers();
      }
    },
  );

  it('keeps compact cat chat text-only and in input state after submit', () => {
    foldInstantly();
    const onComposerSubmit = vi.fn();
    const onCompactMinimizeRequest = vi.fn();
    const { container } = renderInputApp({
      catLocalTextOnly: true,
      composerAttachments: [{ id: 'pending-cat-image', url: 'data:image/png;base64,AA==' }],
      choicePrompt: {
        source: 'mini_game_invite',
        options: [{ choice: 'accept', label: 'Accept' }],
      },
      onComposerSubmit,
      onCompactMinimizeRequest,
    });

    const input = screen.getByPlaceholderText('Type a message...');
    expect(screen.queryByRole('button', { name: '更多工具' })).toBeNull();
    expect(container.querySelector('.composer-attachment-viewport')).toBeNull();
    expect(document.body.querySelector('.composer-choice-layer')).toBeNull();

    fireEvent.change(input, { target: { value: '  你好  ' } });
    fireEvent.click(screen.getByRole('button', { name: 'Send' }));

    expect(onComposerSubmit).toHaveBeenCalledWith({ text: '你好', submitMethod: 'button' });
    expect(screen.getByPlaceholderText('Type a message...')).toBeInTheDocument();
    expect(container.querySelector('[data-compact-chat-state="input"]')).not.toBeNull();

    fireEvent.click(container.querySelector('.compact-chat-minimize-ball') as HTMLButtonElement);
    expect(onCompactMinimizeRequest).toHaveBeenCalledTimes(1);
  });

  it.each(['loading', 'evaluating'] as const)('shows three waiting dots only until theater generation finishes (%s)', (phase) => {
    const { rerender } = renderInputApp({
      theaterPresentation: { active: true, phase, history: [] },
    });
    const dots = screen.getByRole('status', { name: 'Preparing the next reply…' });
    expect(dots.querySelectorAll('.focus-thinking-dot')).toHaveLength(3);
    expect(screen.queryByPlaceholderText('No suggested options this time~')).toBeNull();
    rerender(<App chatSurfaceMode="compact" compactChatState="input"
      theaterPresentation={{ active: true, phase: 'performing', history: [] }} />);
    expect(screen.queryByRole('status', { name: 'Preparing the next reply…' })).toBeNull();
    rerender(<App chatSurfaceMode="compact" compactChatState="input"
      theaterPresentation={{ active: false, phase: 'inactive' }} />);
    expect(document.querySelector('.focus-thinking-history-row')).toBeNull();
  });

  it('shows the no-suggestions placeholder without filling the theater draft', () => {
    const props = { chatSurfaceMode: 'compact' as const, compactChatState: 'input' as const };
    const { rerender } = render(<App {...props}
      theaterPresentation={{ active: true, phase: 'awaiting_player', suggestedInputs: [] }} />);
    const input = screen.getByRole('textbox', { name: 'Type a message...' });
    expect(input).toHaveAttribute('placeholder', 'No suggested options this time~');
    expect(input).toHaveValue('');
    fireEvent.change(input, { target: { value: '我想问一个问题。' } });
    expect(input).toHaveValue('我想问一个问题。');
    for (const presentation of [
      { active: true, phase: 'performing' as const },
      { active: true, phase: 'awaiting_player' as const, suggestedInputs: ['继续。'] },
      { active: true, phase: 'awaiting_player' as const, errorMessage: 'Please retry' },
      { active: true, phase: 'ended' as const, sessionEnded: true },
      { active: false, phase: 'inactive' as const },
    ]) {
      rerender(<App {...props} theaterPresentation={presentation} />);
      expect(screen.queryByPlaceholderText('No suggested options this time~')).toBeNull();
    }
  });

  it('routes theater drafts through the dedicated callback before cat-local chat', () => {
    const onComposerSubmit = vi.fn();
    const onTheaterSubmit = vi.fn();
    renderInputApp({
      catLocalTextOnly: true,
      theaterPresentation: {
        active: true,
        phase: 'awaiting_player',
        history: [],
        suggestedInputs: [],
      },
      onComposerSubmit,
      onTheaterSubmit,
    });

    const input = screen.getByRole('textbox', { name: 'Type a message...' });
    fireEvent.change(input, { target: { value: '  推开教室门  ' } });
    fireEvent.click(screen.getByRole('button', { name: 'Send' }));

    expect(onTheaterSubmit).toHaveBeenCalledWith('推开教室门');
    expect(onComposerSubmit).not.toHaveBeenCalled();
  });

  it('keeps the theater draft when the dedicated callback is unavailable', () => {
    const onComposerSubmit = vi.fn();
    renderInputApp({
      theaterPresentation: {
        active: true,
        phase: 'awaiting_player',
        history: [],
        suggestedInputs: [],
      },
      onComposerSubmit,
    });

    const input = screen.getByRole('textbox', { name: 'Type a message...' });
    fireEvent.change(input, { target: { value: '等待剧场宿主就绪' } });
    fireEvent.click(screen.getByRole('button', { name: 'Send' }));

    expect(onComposerSubmit).not.toHaveBeenCalled();
    expect(input).toHaveValue('等待剧场宿主就绪');
  });

  it.each(['awaiting_player', 'performing'] as const)('only shows ready theater options with a selection callback during %s', (phase) => {
    const props = {
      theaterPresentation: { active: true, phase, suggestedInputs: ['推开教室门'] },
    };
    const { container, rerender } = render(<App {...props} />);
    expect(document.querySelector('.composer-galgame-option')).toBeNull();
    const onTheaterSuggestedInputSelect = vi.fn();
    rerender(<App {...props} onTheaterSuggestedInputSelect={onTheaterSuggestedInputSelect} />);
    fireEvent.click(document.querySelector('.composer-galgame-option')!);
    expect(onTheaterSuggestedInputSelect).toHaveBeenCalledExactlyOnceWith('推开教室门');
    expect(container.querySelectorAll('.composer-input').length).toBeLessThanOrEqual(1);
    rerender(<App {...props} />);
    expect(document.querySelector('.composer-galgame-option')).toBeNull();
  });

  it('lets the player draft and send during theater playback without entering ordinary chat', () => {
    const onTheaterSubmit = vi.fn(), onComposerSubmit = vi.fn();
    renderInputApp({
      theaterPresentation: { active: true, phase: 'performing' },
      onTheaterSubmit, onComposerSubmit,
    });
    const input = screen.getByPlaceholderText('Type a message...');
    expect(input).not.toHaveAttribute('readonly');
    fireEvent.change(input, { target: { value: '我已经看完了，继续。' } });
    pressEnter(input);
    expect(onTheaterSubmit).toHaveBeenCalledExactlyOnceWith('我已经看完了，继续。');
    expect(onComposerSubmit).not.toHaveBeenCalled();
  });

  it.each([false, true])('has no full-reply button during theater playback (ended=%s)', (sessionEnded) => {
    renderInputApp({ theaterPresentation: { active: true, phase: 'performing', sessionEnded } });
    expect(screen.queryByRole('button', { name: 'Show full reply' })).toBeNull();
    expect(document.querySelectorAll('.compact-theater-history-header-row button')).toHaveLength(1);
    expect(screen.getByRole('button', { name: sessionEnded ? 'Return to stories' : 'End performance' })).toBeInTheDocument();
    expect(screen.getByRole('textbox', { name: 'Type a message...' })).toHaveProperty('readOnly', sessionEnded);
  });

  it.each(['evaluating', 'ended'] as const)(
    'locks the open theater composer during %s and preserves its draft', (phase) => {
      const onTheaterSubmit = vi.fn();
      const onComposerSubmit = vi.fn();
      const props = { compactChatState: 'input' as const, onTheaterSubmit, onComposerSubmit };
      const { rerender } = render(<App {...props} theaterPresentation={{ active: true, phase: 'awaiting_player' }} />);
      const input = screen.getByRole('textbox', { name: 'Type a message...' });
      fireEvent.change(input, { target: { value: '留在这里等她' } });
      rerender(<App {...props} theaterPresentation={{ active: true, phase }} />);

      expect(input).toHaveAttribute('readonly');
      expect(screen.getByRole('button', { name: 'Send' })).toBeDisabled();
      fireEvent.change(input, { target: { value: '不能写入的草稿' } });
      pressEnter(input);
      fireEvent.submit(input.closest('form')!);
      expect(onTheaterSubmit).not.toHaveBeenCalled();
      expect(onComposerSubmit).not.toHaveBeenCalled();
      expect(input).toHaveValue('留在这里等她');

      rerender(<App {...props} theaterPresentation={{ active: true, phase: 'awaiting_player' }} />);
      expect(input).not.toHaveAttribute('readonly');
      pressEnter(input);
      expect(onTheaterSubmit).toHaveBeenCalledExactlyOnceWith('留在这里等她');
    },
  );

  it('keeps theater history accessible when the composer becomes disabled', () => {
    window.localStorage.setItem(COMPACT_EXPORT_HISTORY_OPEN_STORAGE_KEY, 'false');
    const props = { chatSurfaceMode: 'compact' as const, compactChatState: 'input' as const };
    const { container, rerender } = render(
      <App {...props} theaterPresentation={{ active: true, phase: 'awaiting_player' }} />,
    );
    const handle = container.querySelector<HTMLButtonElement>('.compact-history-visibility-handle');
    expect(handle).toHaveAttribute('aria-expanded', 'true');
    expect(handle).toBeDisabled();
    fireEvent.click(handle!);
    expect(handle).toHaveAttribute('aria-expanded', 'true');

    rerender(<App {...props} composerDisabled theaterPresentation={{ active: true, phase: 'performing' }} />);
    expect(handle).toHaveAttribute('aria-expanded', 'true');
    expect(container.querySelector('.compact-export-history-anchor')).not.toBeNull();
  });

  it('restores a theater IME draft on blur without overwriting the ordinary draft', () => {
    const onTheaterSubmit = vi.fn();
    const onComposerSubmit = vi.fn();
    const props = { compactChatState: 'input' as const, onTheaterSubmit, onComposerSubmit };
    const { rerender } = render(<App {...props} />);
    const input = screen.getByPlaceholderText('Type a message...');
    fireEvent.change(input, { target: { value: 'ordinary draft' } });
    rerender(<App {...props} theaterPresentation={{ active: true, phase: 'awaiting_player' }} />);
    fireEvent.change(input, { target: { value: '等待她回应' } });
    fireEvent.compositionStart(input);
    fireEvent.keyDown(input, { key: 'Enter', code: 'Enter', isComposing: true });
    fireEvent.input(input, { target: { value: '等待她回应\n' }, inputType: 'insertLineBreak' });
    fireEvent.blur(input);
    expect(input).toHaveValue('等待她回应');
    expect(onTheaterSubmit).not.toHaveBeenCalled();
    expect(onComposerSubmit).not.toHaveBeenCalled();
    rerender(<App {...props} />);
    expect(input).toHaveValue('ordinary draft');
  });

  it('restores the pre-theater ordinary draft only once across full and compact remounts', () => {
    // 剧场结束后宿主的 viewProps 会一直保留这份恢复协议；full/compact 切换重挂组件时不能再次填回。
    const ended = {
      active: false,
      phase: 'inactive' as const,
      history: [],
      suggestedInputs: [],
      ordinaryDraftRestore: { id: 'ordinary_restore_compact_exit', text: '晚饭吃什么' },
    };
    const { rerender } = render(
      <App chatSurfaceMode="compact" compactChatState="input" theaterPresentation={ended} />,
    );
    const compactInput = screen.getByPlaceholderText('Type a message...');
    expect(compactInput).toHaveValue('晚饭吃什么');
    fireEvent.change(compactInput, { target: { value: '' } });

    rerender(<App chatSurfaceMode="full" theaterPresentation={ended} />);
    expect(screen.getByPlaceholderText('Type a message...')).toHaveValue('');
    rerender(<App chatSurfaceMode="compact" compactChatState="input" theaterPresentation={ended} />);
    expect(screen.getByPlaceholderText('Type a message...')).toHaveValue('');
  });

  it('delivers the ordinary draft to the full surface when the theater exit restores full mode', () => {
    const restore = { id: 'ordinary_restore_full_exit', text: '明天去哪玩' };
    const { rerender } = render(
      <App
        chatSurfaceMode="compact"
        compactChatState="input"
        theaterPresentation={{ active: true, phase: 'awaiting_player', ordinaryDraftRestore: restore }}
      />,
    );
    // 演绎期间胶囊输入框属于剧场，不能提前消费普通草稿。
    expect(screen.getByRole('textbox', { name: 'Type a message...' })).toHaveValue('');

    rerender(
      <App
        chatSurfaceMode="full"
        theaterPresentation={{ active: false, phase: 'inactive', ordinaryDraftRestore: restore }}
      />,
    );
    expect(screen.getByRole('textbox', { name: 'Type a message...' })).toHaveValue('明天去哪玩');
    rerender(
      <App
        chatSurfaceMode="compact"
        compactChatState="input"
        theaterPresentation={{ active: false, phase: 'inactive', ordinaryDraftRestore: restore }}
      />,
    );
    expect(screen.getByRole('textbox', { name: 'Type a message...' })).toHaveValue('');
  });

  it('keeps the ordinary draft separate from the temporary compact cat draft', () => {
    const onComposerSubmit = vi.fn();
    const { rerender } = render(
      <App compactChatState="input" onComposerSubmit={onComposerSubmit} />,
    );
    fireEvent.change(screen.getByPlaceholderText('Type a message...'), {
      target: { value: 'normal draft' },
    });

    rerender(
      <App compactChatState="input" catLocalTextOnly onComposerSubmit={onComposerSubmit} />,
    );
    expect(screen.getByPlaceholderText('Type a message...')).toHaveValue('');
    fireEvent.change(screen.getByPlaceholderText('Type a message...'), {
      target: { value: 'cat draft' },
    });
    fireEvent.click(screen.getByRole('button', { name: 'Send' }));
    expect(onComposerSubmit).toHaveBeenLastCalledWith({ text: 'cat draft', submitMethod: 'button' });

    rerender(
      <App compactChatState="input" onComposerSubmit={onComposerSubmit} />,
    );
    expect(screen.getByPlaceholderText('Type a message...')).toHaveValue('normal draft');
  });

  it('keeps full cat chat text-only while preserving the message surface', () => {
    const onComposerSubmit = vi.fn();
    const { container } = render(
      <App
        chatSurfaceMode="full"
        catLocalTextOnly
        composerAttachments={[{ id: 'pending-full-cat-image', url: 'data:image/png;base64,AA==' }]}
        galgameModeEnabled
        galgameOptions={[{ label: 'A', text: 'normal option' }]}
        onComposerSubmit={onComposerSubmit}
      />,
    );

    expect(container.querySelector('.message-list')).not.toBeNull();
    expect(container.querySelector('.composer-bottom-tools')).toBeNull();
    expect(container.querySelector('.composer-attachments')).toBeNull();
    expect(container.querySelector('.composer-choice-layer')).toBeNull();

    const input = screen.getByPlaceholderText('Type a message...');
    fireEvent.change(input, { target: { value: '喵一下' } });
    fireEvent.click(screen.getByRole('button', { name: 'Send' }));

    expect(onComposerSubmit).toHaveBeenCalledWith({ text: '喵一下', submitMethod: 'button' });
  });

  it('marks a plain Enter submission from the full chat surface', () => {
    const onComposerSubmit = vi.fn();
    render(<App chatSurfaceMode="full" onComposerSubmit={onComposerSubmit} />);

    const input = screen.getByPlaceholderText('Type a message...');
    fireEvent.change(input, { target: { value: 'full Enter send' } });
    fireEvent.keyDown(input, { key: 'Enter', code: 'Enter' });

    expect(onComposerSubmit).toHaveBeenCalledWith({
      text: 'full Enter send',
      submitMethod: 'enter',
    });
  });

  it('keeps the ordinary full-chat draft separate from the temporary cat draft', () => {
    const onComposerSubmit = vi.fn();
    const { rerender } = render(
      <App chatSurfaceMode="full" onComposerSubmit={onComposerSubmit} />,
    );
    fireEvent.change(screen.getByPlaceholderText('Type a message...'), {
      target: { value: 'normal full draft' },
    });

    rerender(
      <App chatSurfaceMode="full" catLocalTextOnly onComposerSubmit={onComposerSubmit} />,
    );
    expect(screen.getByPlaceholderText('Type a message...')).toHaveValue('');
    fireEvent.change(screen.getByPlaceholderText('Type a message...'), {
      target: { value: 'full cat draft' },
    });
    fireEvent.click(screen.getByRole('button', { name: 'Send' }));
    expect(onComposerSubmit).toHaveBeenLastCalledWith({ text: 'full cat draft', submitMethod: 'button' });

    rerender(
      <App chatSurfaceMode="full" onComposerSubmit={onComposerSubmit} />,
    );
    expect(screen.getByPlaceholderText('Type a message...')).toHaveValue('normal full draft');
  });

  it('uses the shared release runtime and catalog from the full chat menu', async () => {
    const restoreLive2dBounds = installVisibleLive2dBoundsMock();
    const onAvatarInteraction = vi.fn();
    const onAvatarToolStateChange = vi.fn();

    try {
      render(
        <App
          chatSurfaceMode="full"
          onAvatarInteraction={onAvatarInteraction}
          onAvatarToolStateChange={onAvatarToolStateChange}
        />,
      );

      fireEvent.click(screen.getByRole('button', { name: 'Emoji' }));
      const toolGroup = screen.getByRole('group', { name: 'Tool icons' });
      expect(Array.from(toolGroup.querySelectorAll<HTMLButtonElement>('.composer-icon-button[data-avatar-tool-id]'))
        .map(button => button.getAttribute('aria-label'))).toEqual(['棒棒糖', '猫爪', '锤子']);
      fireEvent.click(screen.getByRole('button', { name: '棒棒糖' }));

      fireEvent.pointerDown(window, {
        button: 0,
        pointerId: 7,
        clientX: 150,
        clientY: 150,
      });
      expect(onAvatarInteraction).not.toHaveBeenCalled();

      fireEvent.pointerUp(window, {
        button: 0,
        pointerId: 7,
        clientX: 150,
        clientY: 150,
      });
      expect(onAvatarInteraction).toHaveBeenCalledTimes(1);
      expect(onAvatarInteraction).toHaveBeenCalledWith(expect.objectContaining({
        toolId: 'lollipop',
        actionId: 'offer',
      }));

      fireEvent.click(screen.getByRole('button', { name: '取消道具' }));
      await waitFor(() => expect(onAvatarToolStateChange).toHaveBeenLastCalledWith(expect.objectContaining({
        active: false,
        toolId: null,
      })));
    } finally {
      restoreLive2dBounds();
    }
  });

  it('lets the full chat configure the avatar tools shown in its emoji menu', async () => {
    const onAvatarToolStateChange = vi.fn();
    const { container } = render(
      <App
        chatSurfaceMode="full"
        assistantName="Neko"
        onAvatarToolStateChange={onAvatarToolStateChange}
      />,
    );

    fireEvent.click(screen.getByRole('button', { name: 'Emoji' }));
    const toolGroup = screen.getByRole('group', { name: 'Tool icons' });
    expect(toolGroup.querySelectorAll('[data-avatar-tool-id]')).toHaveLength(3);
    expect(toolGroup).toHaveAttribute('data-avatar-tool-button-count', '4');
    expect(toolGroup.querySelector('.full-avatar-tool-settings-divider')).toBeNull();
    expect(screen.getByRole('button', { name: 'Edit quick tools' })).toHaveClass(
      'composer-icon-button',
      'full-avatar-tool-settings-button',
    );

    fireEvent.click(screen.getByRole('button', { name: 'Edit quick tools' }));
    const dialog = await screen.findByRole('dialog', { name: 'Manage tools' });
    expect(dialog.querySelector('[data-avatar-tool-library-id="rps"]')).not.toBeNull();

    fireEvent.click(dialog.querySelector('.avatar-tool-manager-remove') as HTMLButtonElement);
    fireEvent.click(dialog.querySelector('[data-avatar-tool-library-id="rps"]') as HTMLButtonElement);
    fireEvent.click(dialog.querySelector('.avatar-tool-manager-action.primary') as HTMLButtonElement);

    await waitFor(() => expect(screen.queryByRole('dialog', { name: 'Manage tools' })).toBeNull());
    expect(Array.from(toolGroup.querySelectorAll<HTMLElement>('[data-avatar-tool-id]'))
      .map(button => button.dataset.avatarToolId)).toEqual(['rps', 'fist', 'hammer']);
    expect(JSON.parse(window.localStorage.getItem(ACTIVE_AVATAR_TOOLS_STORAGE_KEYS.full) || '[]'))
      .toEqual(['rps', 'fist', 'hammer']);

    fireEvent.click(container.querySelector('[data-avatar-tool-id="rps"]') as HTMLButtonElement);
    await waitFor(() => expect(onAvatarToolStateChange).toHaveBeenLastCalledWith(expect.objectContaining({
      active: true,
      toolId: 'rps',
      roundChoiceResultLabels: expect.objectContaining({
        avatar_win: 'Neko wins',
      }),
    })));
  });

  it('loads a local avatar tool into Full and exposes the shared create/edit entries', async () => {
    const localToolId = 'local-12345678-1234-4123-8123-123456789abc';
    const onAvatarToolStateChange = vi.fn();
    (window as Window & { __NEKO_MULTI_WINDOW__?: boolean }).__NEKO_MULTI_WINDOW__ = true;
    window.localStorage.setItem(ACTIVE_AVATAR_TOOLS_STORAGE_KEYS.full, JSON.stringify([localToolId]));
    const fetchMock = vi.fn().mockImplementation(() => Promise.resolve(new Response(JSON.stringify({
      ok: true,
      items: [{
        id: localToolId,
        recordVersion: 2, revision: '2-123',
        name: 'Feather',
        changeMode: 'click-advance',
        defaultUrl: `/user_avatar_tools/${localToolId}/default.png?v=1`,
        changeUrls: [
          `/user_avatar_tools/${localToolId}/change-000.png?v=1`,
          `/user_avatar_tools/${localToolId}/change-001.png?v=1`,
        ],
        normalSoundUrl: `/user_avatar_tools/${localToolId}/normal.mp3?v=1`,
        special: {
          probability: 0.1,
          imageUrl: `/user_avatar_tools/${localToolId}/special.png?v=1`,
          soundUrl: `/user_avatar_tools/${localToolId}/special.mp3?v=1`,
        },
      }],
      limits: {
        maxTools: 20,
        maxNameChars: 20,
        maxMeaningChars: 100,
              maxChangeImages: 16,
              maxImages: 17,
              maxInteractions: 16,
              maxLinks: 32,
              maxDelayMs: 600000,
        maxImageBytes: 10_000_000,
        maxImagePixels: 16_000_000,
        maxAudioBytes: 10_000_000,
        maxAudioDurationMs: 60_000,
        maxTotalBytes: 100_000_000,
      },
    }), { status: 200, headers: { 'Content-Type': 'application/json' } })));
    vi.stubGlobal('fetch', fetchMock);

    try {
      render(
        <App
          chatSurfaceMode="full"
          onAvatarToolStateChange={onAvatarToolStateChange}
        />,
      );

      await waitFor(() => expect(fetchMock).toHaveBeenCalled());
      fireEvent.click(screen.getByRole('button', { name: 'Emoji' }));
      const localToolButton = await screen.findByRole('button', { name: 'Feather' });
      fireEvent.click(localToolButton);

      await waitFor(() => expect(onAvatarToolStateChange).toHaveBeenLastCalledWith(expect.objectContaining({
        active: true,
        toolId: localToolId,
        desktopContract: expect.objectContaining({
          wireVersion: 1,
          definition: expect.objectContaining({
            id: localToolId,
            definitionVersion: 2,
            visual: expect.objectContaining({
              frames: expect.arrayContaining([
                expect.objectContaining({ pointerImagePath: expect.stringContaining('/default.png?v=1') }),
                expect.objectContaining({ pointerImagePath: expect.stringContaining('/change-001.png?v=1') }),
              ]),
            }),
            interaction: expect.objectContaining({
              profile: expect.objectContaining({
                imageChange: { kind: 'click-advance' },
                chance: expect.objectContaining({ probability: 0.1 }),
              }),
            }),
          }),
        }),
      })));

      fireEvent.click(screen.getByRole('button', { name: 'Emoji: Feather' }));
      fireEvent.click(await screen.findByRole('button', { name: 'Emoji' }));
      fireEvent.click(screen.getByRole('button', { name: 'Edit quick tools' }));
      const dialog = await screen.findByRole('dialog', { name: 'Manage tools' });
      expect(dialog.querySelector(`[data-avatar-tool-library-id="${localToolId}"]`)).not.toBeNull();
      expect(dialog.querySelector('[data-avatar-tool-create]')).not.toBeNull();
      expect(dialog.querySelector('.avatar-tool-manager-modify')).not.toBeNull();
      expect(dialog.querySelector('.avatar-tool-manager-delete')).toBeNull();
    } finally {
      vi.unstubAllGlobals();
      delete (window as Window & { __NEKO_MULTI_WINDOW__?: boolean }).__NEKO_MULTI_WINDOW__;
    }
  });

  it('never rewrites Full local slots from the best-effort catalog list', async () => {
    const localToolId = 'local-12345678-1234-4123-8123-123456789abc';
    const stored = JSON.stringify([localToolId, 'fist']);
    window.localStorage.setItem(ACTIVE_AVATAR_TOOLS_STORAGE_KEYS.full, stored);
    let listCount = 0;
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      if (String(input).endsWith(`/api/avatar-tools/${localToolId}`)) {
        return new Response(JSON.stringify({ ok: false, error_code: 'record_invalid' }), {
          status: 404,
          headers: { 'Content-Type': 'application/json' },
        });
      }
      listCount += 1;
      if (listCount === 1) throw new Error('offline');
      return new Response(JSON.stringify({
        ok: true,
        items: [],
        limits: {
          maxTools: 20,
          maxNameChars: 20,
          maxMeaningChars: 100,
          maxChangeImages: 16,
          maxImages: 17,
          maxInteractions: 16,
          maxLinks: 32,
          maxDelayMs: 600000,
          maxImageBytes: 10_000_000,
          maxImagePixels: 16_000_000,
          maxAudioBytes: 10_000_000,
          maxAudioDurationMs: 60_000,
          maxTotalBytes: 100_000_000,
        },
      }), { status: 200, headers: { 'Content-Type': 'application/json' } });
    });
    vi.stubGlobal('fetch', fetchMock);

    try {
      render(<App chatSurfaceMode="full" />);
      await waitFor(() => expect(listCount).toBe(1));
      expect(window.localStorage.getItem(ACTIVE_AVATAR_TOOLS_STORAGE_KEYS.full)).toBe(stored);

      act(() => window.dispatchEvent(new Event('focus')));
      await waitFor(() => expect(listCount).toBe(2));
      await waitFor(() => expect(fetchMock.mock.calls.some(([input]) => (
        String(input).endsWith(`/api/avatar-tools/${localToolId}`)
      ))).toBe(true));

      // 加载成功后内存里不再渲染这个槽位……
      fireEvent.click(screen.getByRole('button', { name: 'Emoji' }));
      const toolGroup = await screen.findByRole('group', { name: 'Tool icons' });
      await waitFor(() => expect(
        toolGroup.querySelector(`[data-avatar-tool-id="${localToolId}"]`),
      ).toBeNull());
      // ……对照：内置道具照常渲染，否则上面那条只是「工具栏根本没画」的假绿。
      expect(Array.from(toolGroup.querySelectorAll<HTMLElement>('[data-avatar-tool-id]'))
        .map(button => button.dataset.avatarToolId)).toEqual(['fist']);

      // localStorage 不回写：list_items 会跳过校验失败的道具，「不在列表里」
      // ≠「道具不存在」。详情明确是 record_invalid 而非 tool_not_found，不能
      // 永久抹掉用户的槽位。
      expect(window.localStorage.getItem(ACTIVE_AVATAR_TOOLS_STORAGE_KEYS.full)).toBe(stored);
    } finally {
      vi.unstubAllGlobals();
    }
  });

  it('clears a hidden Full slot after refresh and detail both prove the tool was deleted', async () => {
    const localToolId = 'local-12345678-1234-4123-8123-123456789abc';
    const stored = JSON.stringify([localToolId, 'fist']);
    const limits = {
      maxTools: 64,
      maxNameChars: 20,
      maxMeaningChars: 100,
      maxChangeImages: 16,
      maxImages: 17,
      maxInteractions: 16,
      maxLinks: 32,
      maxDelayMs: 600000,
      maxImageBytes: 8_388_608,
      maxImagePixels: 16_000_000,
      maxAudioBytes: 5_242_880,
      maxAudioDurationMs: 10_000,
      maxTotalBytes: 268_435_456,
    };
    const localItem = {
      id: localToolId,
      recordVersion: 2, revision: '2-100',
      name: 'Feather',
      changeMode: 'press-swap',
      defaultUrl: `/user_avatar_tools/${localToolId}/default.png?v=1`,
      changeUrls: [`/user_avatar_tools/${localToolId}/change-000.png?v=1`],
    };
    let listCount = 0;
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.endsWith(`/api/avatar-tools/${localToolId}`)) {
        return new Response(JSON.stringify({ ok: false, error_code: 'tool_not_found' }), {
          status: 404,
          headers: { 'Content-Type': 'application/json' },
        });
      }
      listCount += 1;
      return new Response(JSON.stringify({
        ok: true,
        items: listCount === 1 ? [localItem] : [],
        limits,
      }), { status: 200, headers: { 'Content-Type': 'application/json' } });
    });
    window.localStorage.setItem(ACTIVE_AVATAR_TOOLS_STORAGE_KEYS.full, stored);
    vi.stubGlobal('fetch', fetchMock);
    const onAvatarToolStateChange = vi.fn();

    try {
      render(<App chatSurfaceMode="full" onAvatarToolStateChange={onAvatarToolStateChange} />);
      await waitFor(() => expect(listCount).toBe(1));
      expect(window.localStorage.getItem(ACTIVE_AVATAR_TOOLS_STORAGE_KEYS.full)).toBe(stored);
      fireEvent.click(screen.getByRole('button', { name: 'Emoji' }));
      fireEvent.click(await screen.findByRole('button', { name: 'Feather' }));
      await waitFor(() => expect(onAvatarToolStateChange).toHaveBeenLastCalledWith(expect.objectContaining({
        active: true,
        toolId: localToolId,
      })));

      act(() => window.dispatchEvent(new Event('focus')));

      await waitFor(() => expect(
        JSON.parse(window.localStorage.getItem(ACTIVE_AVATAR_TOOLS_STORAGE_KEYS.full) || '[]'),
      ).toEqual(['fist']));
      expect(fetchMock.mock.calls.some(([input]) => (
        String(input).endsWith(`/api/avatar-tools/${localToolId}`)
      ))).toBe(true);
      await waitFor(() => expect(onAvatarToolStateChange).toHaveBeenLastCalledWith(expect.objectContaining({
        active: false,
        toolId: null,
      })));
    } finally {
      vi.unstubAllGlobals();
    }
  });

  it('publishes only the strict desktop descriptor from the full chat surface', async () => {
    (window as Window & { __NEKO_MULTI_WINDOW__?: boolean }).__NEKO_MULTI_WINDOW__ = true;
    const onAvatarInteraction = vi.fn();
    const onAvatarToolStateChange = vi.fn();

    try {
      render(
        <App
          chatSurfaceMode="full"
          onAvatarInteraction={onAvatarInteraction}
          onAvatarToolStateChange={onAvatarToolStateChange}
        />,
      );
      fireEvent.click(screen.getByRole('button', { name: 'Emoji' }));
      fireEvent.click(screen.getByRole('button', { name: '猫爪' }));

      await waitFor(() => expect(onAvatarToolStateChange).toHaveBeenLastCalledWith(expect.objectContaining({
        active: true,
        toolId: 'fist',
        desktopContract: expect.objectContaining({
          wireVersion: 1,
          definition: expect.objectContaining({ id: 'fist' }),
        }),
      })));
      const activePayload = onAvatarToolStateChange.mock.calls[
        onAvatarToolStateChange.mock.calls.length - 1
      ]?.[0];
      expect(activePayload).not.toHaveProperty('tool');
      expect(activePayload).not.toHaveProperty('cursorClientX');
      expect(document.body.querySelector('.avatar-tool-visual-overlay')).toBeNull();

      fireEvent.pointerDown(window, { button: 0, pointerId: 9, clientX: 150, clientY: 150 });
      fireEvent.pointerUp(window, { button: 0, pointerId: 9, clientX: 150, clientY: 150 });
      expect(onAvatarInteraction).not.toHaveBeenCalled();

      fireEvent.click(screen.getByRole('button', { name: 'Emoji: 猫爪' }));
      await waitFor(() => expect(onAvatarToolStateChange).toHaveBeenLastCalledWith(expect.objectContaining({
        active: false,
        toolId: null,
      })));
    } finally {
      delete (window as Window & { __NEKO_MULTI_WINDOW__?: boolean }).__NEKO_MULTI_WINDOW__;
    }
  });

  it('deactivates a full chat avatar tool when the tutorial shield takes control', async () => {
    const onAvatarToolStateChange = vi.fn();
    render(<App chatSurfaceMode="full" onAvatarToolStateChange={onAvatarToolStateChange} />);
    fireEvent.click(screen.getByRole('button', { name: 'Emoji' }));
    fireEvent.click(screen.getByRole('button', { name: '锤子' }));
    await waitFor(() => expect(onAvatarToolStateChange).toHaveBeenLastCalledWith(expect.objectContaining({
      active: true,
      toolId: 'hammer',
    })));

    act(() => {
      document.body.classList.add('yui-guide-standalone-input-shield-active');
    });

    await waitFor(() => expect(onAvatarToolStateChange).toHaveBeenLastCalledWith(expect.objectContaining({
      active: false,
      toolId: null,
    })));
  });

  it('enters compact input from the subtitle capsule when used uncontrolled', () => {
    const { container } = render(<App chatSurfaceMode="compact" />);

    // 未受控：初始是字幕胶囊，没有输入框
    expect(container.querySelector('.compact-chat-capsule-button')).not.toBeNull();
    expect(container.querySelector('.composer-input')).toBeNull();

    fireEvent.click(container.querySelector('.compact-chat-capsule-button') as HTMLButtonElement);

    // 点击胶囊后内部 state 兜底切到输入态，输入框出现
    expect(container.querySelector('.composer-input')).not.toBeNull();
    expect(container.querySelector('.app-shell')).toHaveAttribute('data-compact-chat-state', 'input');
  });

  it('keeps compact capsule clicks from entering input while the tutorial locks chat buttons', () => {
    act(() => {
      document.body.classList.add('yui-guide-standalone-input-shield-active');
    });
    const onCompactChatStateChange = vi.fn();
    const { container } = render(
      <App chatSurfaceMode="compact" onCompactChatStateChange={onCompactChatStateChange} />,
    );

    fireEvent.click(container.querySelector('.compact-chat-capsule-button') as HTMLButtonElement);

    expect(container.querySelector('.composer-input')).toBeNull();
    expect(container.querySelector('.app-shell')).toHaveAttribute('data-compact-chat-state', 'default');
    expect(onCompactChatStateChange).not.toHaveBeenCalled();
  });

  it('keeps compact text input and keyboard submit locked while the tutorial shield is active', async () => {
    const onComposerSubmit = vi.fn();
    render(
      <App
        chatSurfaceMode="compact"
        compactChatState="input"
        onComposerSubmit={onComposerSubmit}
      />,
    );

    const input = screen.getByPlaceholderText('Type a message...');
    fireEvent.change(input, { target: { value: 'Keyboard bypass attempt' } });
    expect(input).toHaveValue('Keyboard bypass attempt');

    act(() => {
      document.body.classList.add('yui-guide-standalone-input-shield-active');
    });
    await waitFor(() => {
      expect(input).toHaveAttribute('readonly');
    });

    fireEvent.change(input, { target: { value: 'Changed while locked' } });
    fireEvent.keyDown(input, { key: 'Enter', code: 'Enter' });

    expect(input).toHaveValue('Keyboard bypass attempt');
    expect(onComposerSubmit).not.toHaveBeenCalled();
    expect(screen.getByRole('button', { name: 'Send' })).toBeDisabled();
  });

  it('exposes explicit surface mode state on the rendered shell', () => {
    const { container } = render(<App chatSurfaceMode="compact" compactChatState="input" />);

    const appShell = container.querySelector('.app-shell');
    const chatWindow = container.querySelector('.chat-window');
    const compactStage = container.querySelector('.compact-chat-stage');

    expect(appShell).toHaveAttribute('data-chat-surface-mode', 'compact');
    expect(appShell).toHaveAttribute('data-compact-chat-state', 'input');
    expect(chatWindow).toHaveClass('chat-surface-mode-compact');
    expect(compactStage).toHaveAttribute('data-compact-chat-state', 'input');
  });

  it('declares compact drag surface and no-drag controls in compact states only', () => {
    const { container, rerender } = render(<App chatSurfaceMode="compact" compactChatState="input" />);

    expect(container.querySelector('.compact-chat-surface-shell .compact-chat-drag-handle')).toBeNull();
    expect(container.querySelectorAll('.compact-chat-surface-shell .compact-chat-resize-handle')).toHaveLength(2);
    expect(container.querySelector('.compact-chat-surface-shell')).not.toHaveAttribute('data-compact-geometry-item');
    expect(container.querySelector('[data-compact-geometry-part="inputBody"]')).toHaveAttribute('data-compact-geometry-item', 'input');
    expect(container.querySelector('[data-compact-geometry-part="inputBody"]')).toHaveAttribute('data-compact-geometry-owner', 'surface');
    expect(container.querySelector('[data-compact-drag-surface="true"]')).toHaveAttribute('data-compact-geometry-owner', 'surface');
    expect(container.querySelector('[data-compact-geometry-item="dragHandle"]')).toBeNull();
    expect(container.querySelector('.composer-input')).toHaveAttribute('data-compact-no-drag', 'true');
    expect(container.querySelector('.compact-input-tool-toggle')).toHaveAttribute('data-compact-no-drag', 'true');
    expect(container.querySelector('[data-compact-resize-side="left"]')).toHaveAttribute('data-compact-geometry-item', 'resizeHandle');
    expect(container.querySelector('[data-compact-resize-side="left"]')).toHaveAttribute('data-compact-no-drag', 'true');
    expect(container.querySelector('[data-compact-resize-side="right"]')).toHaveAttribute('data-compact-geometry-item', 'resizeHandle');
    expect(container.querySelector('[data-compact-resize-side="right"]')).toHaveAttribute('data-compact-no-drag', 'true');
    const stableSurfaceShell = container.querySelector('.compact-chat-surface-shell');
    const stableSurfaceFrame = container.querySelector('.compact-chat-surface-frame');

    rerender(<App chatSurfaceMode="compact" compactChatState="input" composerHidden />);
    expect(container.querySelector('.compact-chat-surface-shell .compact-chat-drag-handle')).toBeNull();
    expect(container.querySelectorAll('.compact-chat-surface-shell .compact-chat-resize-handle')).toHaveLength(2);
    expect(container.querySelector('.compact-chat-surface-shell')).not.toHaveAttribute('data-compact-geometry-item');
    expect(container.querySelector('[data-compact-geometry-part="capsuleBody"]')).toHaveAttribute('data-compact-geometry-item', 'capsule');
    expect(container.querySelector('[data-compact-geometry-part="capsuleBody"]')).toHaveAttribute('data-compact-geometry-owner', 'surface');
    expect(container.querySelector('[data-compact-drag-surface="true"]')).toHaveAttribute('data-compact-geometry-part', 'capsuleBody');
    expect(container.querySelector('.compact-chat-surface-shell')).toBe(stableSurfaceShell);
    expect(container.querySelector('.compact-chat-surface-frame')).toBe(stableSurfaceFrame);

    rerender(<App chatSurfaceMode="minimized" />);
    expect(container.querySelector('.compact-chat-drag-handle')).toBeNull();
    expect(container.querySelector('.compact-chat-resize-handle')).toBeNull();
    expect(container.querySelector('[data-compact-geometry-owner="surface"]')).toBeNull();
  });

  it('lets compact surface resize from the visible edges without collapsing input or firing tools', async () => {
    const onCompactChatStateChange = vi.fn();
    const onComposerImportImage = vi.fn();
    const resizeRequests: Array<{
      side: string;
      width: number;
      phase: string;
      screenRect?: { left: number; top: number; width: number; height: number; right: number; bottom: number };
    }> = [];
    const handleResizeRequest = (event: Event) => {
      resizeRequests.push((event as CustomEvent).detail);
    };
    window.addEventListener('neko:compact-surface-resize-request', handleResizeRequest);
    const { container } = render(
      <App
        chatSurfaceMode="compact"
        compactChatState="input"
        onCompactChatStateChange={onCompactChatStateChange}
        onComposerImportImage={onComposerImportImage}
      />,
    );

    try {
      const rightHandle = container.querySelector<HTMLDivElement>('[data-compact-resize-side="right"]');
      expect(rightHandle).not.toBeNull();
      fireEvent.pointerDown(rightHandle!, {
        pointerId: 21,
        clientX: 430,
        screenX: 430,
        button: 0,
        buttons: 1,
        pointerType: 'mouse',
      });
      fireEvent.pointerMove(rightHandle!, {
        pointerId: 21,
        clientX: 560,
        screenX: 560,
        buttons: 1,
        pointerType: 'mouse',
      });

      await waitFor(() => {
        expect(document.documentElement.style.getPropertyValue('--compact-surface-resize-width')).toBe('560px');
      });
      expect((container.querySelector('.compact-chat-surface-shell') as HTMLElement).style
        .getPropertyValue('--compact-surface-resize-width')).toBe('560px');
      expect(resizeRequests).toEqual([
        expect.objectContaining({
          side: 'right',
          width: 430,
          phase: 'start',
          screenRect: expect.objectContaining({ left: 0, width: 430, right: 430 }),
        }),
        expect.objectContaining({
          side: 'right',
          width: 560,
          phase: 'move',
          screenRect: expect.objectContaining({ left: 0, width: 560, right: 560 }),
        }),
      ]);

      fireEvent.pointerUp(rightHandle!, {
        pointerId: 21,
        clientX: 560,
        screenX: 560,
        buttons: 0,
        pointerType: 'mouse',
      });

      await waitFor(() => {
        expect(document.documentElement.style.getPropertyValue('--compact-surface-resize-width')).toBe('');
      });
      expect((container.querySelector('.compact-chat-surface-shell') as HTMLElement).style
        .getPropertyValue('--compact-surface-resize-width')).toBe('');
      expect(resizeRequests).toEqual([
        expect.objectContaining({
          side: 'right',
          width: 430,
          phase: 'start',
          screenRect: expect.objectContaining({ left: 0, width: 430, right: 430 }),
        }),
        expect.objectContaining({
          side: 'right',
          width: 560,
          phase: 'move',
          screenRect: expect.objectContaining({ left: 0, width: 560, right: 560 }),
        }),
        expect.objectContaining({
          side: 'right',
          width: 560,
          phase: 'end',
          screenRect: expect.objectContaining({ left: 0, width: 560, right: 560 }),
        }),
      ]);

      fireEvent.pointerDown(rightHandle!, {
        pointerId: 22,
        clientX: 560,
        screenX: 560,
        button: 0,
        buttons: 1,
        pointerType: 'mouse',
      });
      fireEvent.pointerMove(rightHandle!, {
        pointerId: 22,
        clientX: 240,
        screenX: 240,
        buttons: 1,
        pointerType: 'mouse',
      });

      await waitFor(() => {
        expect(document.documentElement.style.getPropertyValue('--compact-surface-resize-width')).toBe('180px');
      });
      fireEvent.pointerUp(rightHandle!, {
        pointerId: 22,
        clientX: 240,
        screenX: 240,
        buttons: 0,
        pointerType: 'mouse',
      });

      await waitFor(() => {
        expect(document.documentElement.style.getPropertyValue('--compact-surface-resize-width')).toBe('');
      });

      expect(onCompactChatStateChange).not.toHaveBeenCalledWith('default');
      expect(onComposerImportImage).not.toHaveBeenCalled();
      expect(container.querySelector('[data-compact-geometry-part="inputBody"]')).not.toBeNull();

      const leftHandle = container.querySelector<HTMLDivElement>('[data-compact-resize-side="left"]');
      expect(leftHandle).not.toBeNull();
      fireEvent.pointerDown(leftHandle!, {
        pointerId: 23,
        clientX: 180,
        screenX: 500,
        button: 0,
        buttons: 1,
        pointerType: 'mouse',
      });
      fireEvent.pointerMove(leftHandle!, {
        pointerId: 23,
        clientX: 180,
        screenX: 380,
        buttons: 1,
        pointerType: 'mouse',
      });

      await waitFor(() => {
        expect(document.documentElement.style.getPropertyValue('--compact-surface-resize-width')).toBe('550px');
      });
      expect(resizeRequests.slice(-2)).toEqual([
        expect.objectContaining({
          side: 'left',
          width: 430,
          phase: 'start',
          screenRect: expect.objectContaining({ left: 0, width: 430, right: 430 }),
        }),
        expect.objectContaining({
          side: 'left',
          width: 550,
          phase: 'move',
          screenRect: expect.objectContaining({ left: -120, width: 550, right: 430 }),
        }),
      ]);
      fireEvent.pointerUp(leftHandle!, {
        pointerId: 23,
        clientX: 180,
        screenX: 380,
        buttons: 0,
        pointerType: 'mouse',
      });
    } finally {
      window.removeEventListener('neko:compact-surface-resize-request', handleResizeRequest);
    }
  });

  it('starts compact input resize from the visible frame width instead of the carrier shell width', () => {
    const resizeRequests: Array<{
      side: string;
      width: number;
      phase: string;
      screenRect?: { left: number; top: number; width: number; height: number; right: number; bottom: number };
    }> = [];
    const handleResizeRequest = (event: Event) => {
      resizeRequests.push((event as CustomEvent).detail);
    };
    window.addEventListener('neko:compact-surface-resize-request', handleResizeRequest);
    const desktopWindow = window as typeof window & { __nekoDesktopCompactLayout?: unknown };
    const originalDesktopLayout = desktopWindow.__nekoDesktopCompactLayout;
    desktopWindow.__nekoDesktopCompactLayout = {
      windowBounds: { x: 0, y: 0, width: 760, height: 80 },
      surfaceScreenRect: { left: 0, top: -80, right: 720, bottom: -26, width: 720, height: 54 },
    };
    const getBoundingClientRectSpy = vi
      .spyOn(HTMLElement.prototype, 'getBoundingClientRect')
      .mockImplementation(function mockCompactSurfaceStartWidth(this: HTMLElement) {
        if (this.classList.contains('compact-chat-surface-shell')) {
          return {
            x: 0,
            y: 0,
            top: 0,
            left: 0,
            right: 720,
            bottom: 60,
            width: 720,
            height: 60,
            toJSON: () => ({}),
          } as DOMRect;
        }
        if (this.classList.contains('compact-chat-surface-frame')) {
          return {
            x: 0,
            y: 0,
            top: 12,
            left: 0,
            right: 430,
            bottom: 66,
            width: 430,
            height: 54,
            toJSON: () => ({}),
          } as DOMRect;
        }
        return {
          x: 0,
          y: 0,
          top: 0,
          left: 0,
          right: 0,
          bottom: 0,
          width: 0,
          height: 0,
          toJSON: () => ({}),
        } as DOMRect;
      });
    const { container } = render(<App chatSurfaceMode="compact" compactChatState="input" />);

    try {
      const leftHandle = container.querySelector<HTMLDivElement>('[data-compact-resize-side="left"]');
      expect(leftHandle).not.toBeNull();
      fireEvent.pointerDown(leftHandle!, {
        pointerId: 41,
        clientX: 0,
        screenX: 0,
        button: 0,
        buttons: 1,
        pointerType: 'mouse',
      });

      expect(document.documentElement.style.getPropertyValue('--compact-surface-resize-width')).toBe('');
      expect(resizeRequests).toEqual([
        expect.objectContaining({
          side: 'left',
          width: 430,
          phase: 'start',
          screenRect: expect.objectContaining({
            left: 0,
            top: 12,
            width: 430,
            height: 54,
            right: 430,
            bottom: 66,
          }),
        }),
      ]);
      fireEvent.pointerUp(leftHandle!, {
        pointerId: 41,
        clientX: 0,
        screenX: 0,
        buttons: 0,
        pointerType: 'mouse',
      });
    } finally {
      getBoundingClientRectSpy.mockRestore();
      desktopWindow.__nekoDesktopCompactLayout = originalDesktopLayout;
      window.removeEventListener('neko:compact-surface-resize-request', handleResizeRequest);
    }
  });

  it('keeps compact history collapsed by default, including after the tutorial ends (retired A/B stays retired)', () => {
    window.localStorage.removeItem(COMPACT_EXPORT_HISTORY_OPEN_STORAGE_KEY);
    // 存量用户 localStorage 里可能残留已退役实验的 'open' 分组值——它不能再触发自动展开。
    window.localStorage.setItem('neko.experiment.compactHistoryDefault', 'open');
    const telemetry = vi.fn(() => true);
    (window as unknown as { appTelemetry?: { counter: (n: string, v?: number, d?: Record<string, unknown>) => boolean } }).appTelemetry = { counter: telemetry };
    try {
      const message = parseChatMessage({
        id: 'assistant-gate-1', role: 'assistant', author: 'Neko', time: '10:00', createdAt: 1,
        blocks: [{ type: 'text', text: 'hi' }], status: 'sent',
      });
      const { container } = render(
        <App chatSurfaceMode="compact" compactChatState="input" messages={[message]} />,
      );
      // 无显式偏好 → 折叠
      expect(container.querySelector('.compact-export-history-anchor')).toBeNull();
      // 教程完成也不再套用任何变体：保持折叠、不上报曝光、不动残留分组值
      act(() => {
        window.dispatchEvent(new Event('neko:tutorial-completed'));
      });
      expect(container.querySelector('.compact-export-history-anchor')).toBeNull();
      expect(telemetry).not.toHaveBeenCalled();
      expect(window.localStorage.getItem('neko.experiment.compactHistoryDefault')).toBe('open');
    } finally {
      delete (window as unknown as { appTelemetry?: unknown }).appTelemetry;
      window.localStorage.removeItem('neko.experiment.compactHistoryDefault');
    }
  });

  it('keeps proactive memes inside chat history instead of floating above the compact input', () => {
    window.localStorage.setItem(COMPACT_EXPORT_HISTORY_OPEN_STORAGE_KEY, 'false');
    const meme = parseChatMessage({
      id: 'meme-history-only',
      role: 'assistant',
      author: 'Neko',
      time: '10:00',
      createdAt: 1,
      blocks: [{ type: 'image', url: '/api/meme/proxy-image?url=history-only', alt: 'history meme' }],
      status: 'sent',
    });

    const { container } = render(
      <App chatSurfaceMode="compact" compactChatState="input" messages={[meme]} />,
    );

    expect(container.querySelector('.compact-meme-overlay')).toBeNull();
    expect(container.querySelector('[data-compact-export-history-message-id="meme-history-only"]')).toBeNull();
  });

  it('renders proactive memes inside compact history when it is open', () => {
    const meme = parseChatMessage({
      id: 'meme-visible-in-history',
      role: 'assistant',
      author: 'Neko',
      time: '10:00',
      createdAt: 1,
      blocks: [{ type: 'image', url: '/api/meme/proxy-image?url=history', alt: 'history meme' }],
      status: 'sent',
    });

    const { container } = render(
      <App chatSurfaceMode="compact" compactChatState="input" messages={[meme]} />,
    );

    expect(container.querySelector('.compact-meme-overlay')).toBeNull();
    const historyImage = container.querySelector(
      '[data-compact-export-history-message-id="meme-visible-in-history"] .message-block-image img',
    );
    expect(historyImage).toHaveAttribute('src', '/api/meme/proxy-image?url=history');
  });

  it('defaults compact history open and preserves history controls through visibility toggles', async () => {
    seedToolbar(['screenshot', 'export']);
    const onExportConversationClick = vi.fn();
    const message = parseChatMessage({
      id: 'assistant-history-1',
      role: 'assistant',
      author: 'Neko',
      time: '10:00',
      createdAt: 1,
      blocks: [{ type: 'text', text: 'History should open inline.' }],
      status: 'sent',
    });

    const { container } = render(
      <App
        chatSurfaceMode="compact"
        compactChatState="input"
        messages={[message]}
        onExportConversationClick={onExportConversationClick}
      />,
    );

    expect(onExportConversationClick).not.toHaveBeenCalled();
    expect(container.querySelector('.compact-export-history-anchor')).not.toBeNull();
    expect(container.querySelector('.compact-export-history-anchor')).toHaveAttribute('data-compact-geometry-hit-scope', 'children');
    expect(container.querySelector('.compact-export-history-anchor')).not.toHaveAttribute('data-compact-hit-region');
    expect(container.querySelector('.compact-export-history-scroll')).toHaveAttribute('data-compact-hit-region', 'true');
    expect(container.querySelector('.compact-export-history-scroll')).toHaveAttribute('data-compact-hit-region-id', 'history:scroll');
    expect(container.querySelector('.compact-export-history-scroll')).toHaveAttribute('data-compact-hit-region-kind', 'scroll');
    expect(container.querySelector('.compact-export-history-bubble')).toHaveAttribute('data-compact-hit-region', 'true');
    expect(container.querySelector('.compact-export-history-bubble')).toHaveAttribute('data-compact-hit-region-id', 'history:message:assistant-history-1');
    expect(container.querySelector('.compact-export-history-bubble')).toHaveAttribute('data-compact-hit-region-kind', 'message');
    expect(container.querySelectorAll('#music-player-mount')).toHaveLength(1);
    expect(container.querySelector('.compact-music-player-mount#music-player-mount')).not.toBeNull();
    expect(container.querySelector('.compact-music-player-mount')).toHaveAttribute('data-music-player-mount', 'compact-surface');
    expect(container.querySelector('.compact-music-player-mount')).toHaveAttribute('data-compact-music-player-visibility', 'open');
    expect(container.querySelector('.compact-music-player-mount')).not.toHaveAttribute('aria-hidden');
    expect(container.querySelector('.compact-music-player-mount')).toHaveAttribute('data-compact-geometry-item', 'musicPlayer');
    expect(container.querySelector('.compact-music-player-mount')).toHaveAttribute('data-compact-geometry-hit-scope', 'children');
    expect(container.querySelector('.composer-panel #music-player-mount')).toBeNull();
    expect(container.querySelector('.compact-export-history-panel #music-player-mount')).toBeNull();
    expect(container.querySelector('.compact-export-history-music-mount')).toBeNull();
    expect(container.querySelector('.compact-export-history-controls')).toBeNull();
    expect(container.querySelector('.compact-history-visibility-handle')).toHaveAttribute('data-compact-geometry-item', 'historyHandle');
    expect(container.querySelector('.compact-history-visibility-handle')).toHaveAttribute('aria-expanded', 'true');
    expect(container.querySelector('.compact-export-history-message')).toHaveAttribute('role', 'listitem');
    expect(container.querySelector('.compact-export-history-message')).not.toHaveAttribute('aria-pressed');
    expect(container.querySelector('.compact-export-history-bubble')).not.toHaveAttribute('role');
    expect(container.querySelector('.compact-export-history-bubble')).not.toHaveAttribute('aria-pressed');
    expect(container.querySelector('.compact-export-history-bubble')).not.toHaveAttribute('aria-disabled');
    expect(container.querySelector('.compact-export-history-bubble')).toHaveAttribute('tabindex', '-1');
    expect(window.localStorage.getItem(COMPACT_EXPORT_HISTORY_OPEN_STORAGE_KEY)).toBe('true');

    const exportButton = await clickCompactExportTool();
    expect(container.querySelector('.compact-export-history-bubble')).toHaveAttribute('role', 'button');
    expect(container.querySelector('.compact-export-history-bubble')).toHaveAttribute('aria-pressed', 'false');
    expect(container.querySelector('.compact-export-history-bubble')).toHaveAttribute('aria-disabled', 'false');
    expect(container.querySelector('.compact-export-history-bubble')).toHaveAttribute('tabindex', '0');
    expect(container.querySelector('.compact-export-history-controls')).toHaveAttribute('data-compact-hit-region-id', 'history:controls');
    expect(exportButton).toHaveAttribute('aria-pressed', 'true');

    vi.useFakeTimers();
    try {
      const scroll = container.querySelector<HTMLElement>('.compact-export-history-scroll')!;
      expect(scroll).not.toHaveAttribute('data-compact-scrollbar-visible');
      fireEvent.mouseEnter(scroll);
      expect(scroll).not.toHaveAttribute('data-compact-scrollbar-visible');
      fireEvent.wheel(scroll, { deltaY: 80 });
      expect(scroll).toHaveAttribute('data-compact-scrollbar-visible', 'true');
      await act(async () => {
        await vi.advanceTimersByTimeAsync(COMPACT_HISTORY_SCROLLBAR_VISIBLE_MS);
      });
      expect(scroll).not.toHaveAttribute('data-compact-scrollbar-visible');

      fireEvent.click(container.querySelector<HTMLButtonElement>('.compact-history-visibility-handle')!);
      expect(container.querySelector('.compact-export-history-anchor')).toHaveAttribute('data-compact-export-history-visibility', 'closing');
      expect(container.querySelector('.compact-music-player-mount')).toHaveAttribute('data-compact-music-player-visibility', 'open');
      expect(container.querySelector('.compact-music-player-mount')).not.toHaveAttribute('aria-hidden');
      expect(container.querySelector('.compact-history-visibility-handle')).toHaveAttribute('aria-expanded', 'false');
      expect(exportButton).toHaveAttribute('aria-pressed', 'false');
      expect(container.querySelector('.compact-export-history-bubble')).not.toHaveAttribute('role');
      expect(container.querySelector('.compact-export-history-bubble')).not.toHaveAttribute('aria-pressed');
      expect(container.querySelector('.compact-export-history-bubble')).not.toHaveAttribute('aria-disabled');
      expect(container.querySelector('.compact-export-history-bubble')).toHaveAttribute('tabindex', '-1');
      expect(container.querySelector('.compact-export-history-bubble')).not.toHaveAttribute('data-compact-hit-region');
      expect(container.querySelector('.compact-export-history-scroll')).not.toHaveAttribute('data-compact-hit-region');
      expect(container.querySelector('.compact-export-history-music-mount')).toBeNull();
      expect(container.querySelector('.compact-export-history-controls')).toHaveAttribute('aria-disabled', 'true');
      expect(container.querySelector('.compact-export-history-controls')).not.toHaveAttribute('data-compact-hit-region');
      container.querySelectorAll<HTMLButtonElement>('.compact-export-history-control').forEach((button) => {
        expect(button).toBeDisabled();
      });
      expect(window.localStorage.getItem(COMPACT_EXPORT_HISTORY_OPEN_STORAGE_KEY)).toBe('false');

      await act(async () => {
        await vi.advanceTimersByTimeAsync(COMPACT_EXPORT_HISTORY_VISIBILITY_ANIMATION_MS);
      });

      expect(container.querySelector('.compact-export-history-anchor')).toBeNull();
      expect(container.querySelectorAll('#music-player-mount')).toHaveLength(1);
      expect(container.querySelector('.compact-music-player-mount#music-player-mount')).not.toBeNull();
      expect(container.querySelector('.compact-music-player-mount')).toHaveAttribute('data-compact-music-player-visibility', 'open');
      expect(container.querySelector('.compact-music-player-mount')).not.toHaveAttribute('aria-hidden');
      expect(container.querySelector('.composer-panel #music-player-mount')).toBeNull();
      expect(container.querySelector('.compact-export-history-panel #music-player-mount')).toBeNull();
      expect(container.querySelector('[data-compact-hit-region-id^="history:"]')).toBeNull();

      fireEvent.click(container.querySelector<HTMLButtonElement>('.compact-history-visibility-handle')!);
      expect(container.querySelector('.compact-export-history-anchor')).not.toBeNull();
      expect(container.querySelector('.compact-export-history-anchor')).toHaveAttribute('data-compact-export-history-visibility', 'open');
      expect(container.querySelector('.compact-export-history-anchor')).toHaveAttribute('data-compact-export-history-open', 'true');
      expect(container.querySelector('.compact-music-player-mount')).toHaveAttribute('data-compact-music-player-visibility', 'open');
      expect(container.querySelector('.compact-music-player-mount')).not.toHaveAttribute('aria-hidden');
      expect(container.querySelector('.compact-export-history-music-mount')).toBeNull();
      expect(container.querySelector('.compact-export-history-controls')).toHaveAttribute('data-compact-hit-region-id', 'history:controls');
      expect(container.querySelector('.compact-history-visibility-handle')).toHaveAttribute('aria-expanded', 'true');
      expect(exportButton).toHaveAttribute('aria-pressed', 'true');
      expect(window.localStorage.getItem(COMPACT_EXPORT_HISTORY_OPEN_STORAGE_KEY)).toBe('true');
    } finally {
      vi.useRealTimers();
    }

    await clickCompactExportTool();
    expect(container.querySelector('.compact-export-history-anchor')).not.toBeNull();
    expect(container.querySelector('.compact-export-history-controls')).toBeNull();
    expect(exportButton).toHaveAttribute('aria-pressed', 'false');
  });

  it('keeps compact history hidden for new conversation messages after the user closes it', async () => {
    const initialMessage = parseChatMessage({
      id: 'assistant-history-before-close',
      role: 'assistant',
      author: 'Neko',
      time: '10:00',
      createdAt: 1,
      blocks: [{ type: 'text', text: 'I am visible before closing.' }],
      status: 'sent',
    });
    const userMessage = parseChatMessage({
      id: 'user-history-after-close',
      role: 'user',
      author: 'You',
      time: '10:01',
      createdAt: 2,
      blocks: [{ type: 'text', text: 'This should not flash while history is closed.' }],
      status: 'sent',
    });
    const assistantMessage = parseChatMessage({
      id: 'assistant-history-after-close',
      role: 'assistant',
      author: 'Neko',
      time: '10:02',
      createdAt: 3,
      blocks: [{ type: 'text', text: 'But it should appear after reopening history.' }],
      status: 'sent',
    });

    vi.useFakeTimers();
    try {
      const { container, rerender } = render(
        <App chatSurfaceMode="compact" compactChatState="input" messages={[initialMessage]} />,
      );
      expect(container.querySelector('[data-compact-export-history-message-id="assistant-history-before-close"]')).not.toBeNull();

      fireEvent.click(container.querySelector<HTMLButtonElement>('.compact-history-visibility-handle')!);
      expect(container.querySelector('.compact-export-history-anchor')).toHaveAttribute('data-compact-export-history-visibility', 'closing');

      rerender(
        <App
          chatSurfaceMode="compact"
          compactChatState="input"
          messages={[initialMessage, userMessage, assistantMessage]}
        />,
      );
      expect(container.querySelector('.compact-export-history-anchor')).toHaveAttribute('data-compact-export-history-visibility', 'closing');
      expect(container.querySelector('[data-compact-export-history-message-id="user-history-after-close"]')).toBeNull();
      expect(container.querySelector('[data-compact-export-history-message-id="assistant-history-after-close"]')).toBeNull();

      await act(async () => {
        await vi.advanceTimersByTimeAsync(COMPACT_EXPORT_HISTORY_VISIBILITY_ANIMATION_MS);
      });
      expect(container.querySelector('.compact-export-history-anchor')).toBeNull();

      rerender(<App chatSurfaceMode="compact" compactChatState="input" messages={[initialMessage, userMessage, assistantMessage]} />);
      expect(container.querySelector('.compact-export-history-anchor')).toBeNull();
      expect(container.querySelector('[data-compact-export-history-message-id="user-history-after-close"]')).toBeNull();
      expect(container.querySelector('[data-compact-export-history-message-id="assistant-history-after-close"]')).toBeNull();

      fireEvent.click(container.querySelector<HTMLButtonElement>('.compact-history-visibility-handle')!);
      expect(container.querySelector('.compact-export-history-anchor')).toHaveAttribute('data-compact-export-history-visibility', 'open');
      expect(container.querySelector('[data-compact-export-history-message-id="user-history-after-close"]')).not.toBeNull();
      expect(container.querySelector('[data-compact-export-history-message-id="assistant-history-after-close"]')).not.toBeNull();
    } finally {
      vi.useRealTimers();
    }
  });

  it('refreshes compact interaction geometry when compact history closes, unmounts, and reopens', async () => {
    const message = parseChatMessage({
      id: 'assistant-history-geometry-refresh',
      role: 'assistant',
      author: 'Neko',
      time: '10:00',
      createdAt: 1,
      blocks: [{ type: 'text', text: 'History geometry should stay fresh.' }],
      status: 'sent',
    });
    const geometryRefreshes: Event[] = [];
    const handleGeometryRefresh = (event: Event) => geometryRefreshes.push(event);
    window.addEventListener('neko:compact-interaction-geometry-refresh', handleGeometryRefresh);
    vi.useFakeTimers();
    let unmount: (() => void) | null = null;
    try {
      const rendered = render(
        <App chatSurfaceMode="compact" compactChatState="input" messages={[message]} />,
      );
      const { container } = rendered;
      unmount = rendered.unmount;
      expect(container.querySelector('.compact-export-history-anchor')).not.toBeNull();
      geometryRefreshes.length = 0;

      await act(async () => {
        fireEvent.click(container.querySelector<HTMLButtonElement>('.compact-history-visibility-handle')!);
      });
      expect(container.querySelector('.compact-export-history-anchor')).toHaveAttribute('data-compact-export-history-visibility', 'closing');
      expect(geometryRefreshes.length).toBeGreaterThan(0);
      const closeRefreshCount = geometryRefreshes.length;

      await act(async () => {
        await vi.advanceTimersByTimeAsync(COMPACT_EXPORT_HISTORY_VISIBILITY_ANIMATION_MS);
      });
      expect(container.querySelector('.compact-export-history-anchor')).toBeNull();
      expect(geometryRefreshes.length).toBeGreaterThan(closeRefreshCount);
      const unmountRefreshCount = geometryRefreshes.length;

      await act(async () => {
        fireEvent.click(container.querySelector<HTMLButtonElement>('.compact-history-visibility-handle')!);
      });
      expect(container.querySelector('.compact-export-history-anchor')).toHaveAttribute('data-compact-export-history-visibility', 'open');
      expect(geometryRefreshes.length).toBeGreaterThan(unmountRefreshCount);
    } finally {
      unmount?.();
      vi.useRealTimers();
      window.removeEventListener('neko:compact-interaction-geometry-refresh', handleGeometryRefresh);
    }
  });

  it('opens and closes compact history from a guide request', async () => {
    const { container, rerender } = render(
      <App chatSurfaceMode="compact" compactChatState="input" />,
    );
    const historyHandle = () => container.querySelector('.compact-history-visibility-handle');

    expect(historyHandle()).toHaveAttribute('aria-expanded', 'true');

    rerender(
      <App
        chatSurfaceMode="compact"
        compactChatState="input"
        compactHistoryOpenRequest={{
          id: 'compact-history-close-guide',
          open: false,
          reason: 'avatar-floating-guide-close-history',
        }}
      />,
    );
    await waitFor(() => {
      expect(historyHandle()).toHaveAttribute('aria-expanded', 'false');
    });

    rerender(
      <App
        chatSurfaceMode="compact"
        compactChatState="input"
        compactHistoryOpenRequest={{
          id: 'compact-history-open-guide',
          open: true,
          reason: 'avatar-floating-guide-open-history',
        }}
      />,
    );
    await waitFor(() => {
      expect(historyHandle()).toHaveAttribute('aria-expanded', 'true');
    });
  });

  it('restores compact inline history from persisted open state after remount', () => {
    seedToolbar(['screenshot', 'export']);
    const message = parseChatMessage({
      id: 'assistant-history-persisted',
      role: 'assistant',
      author: 'Neko',
      time: '10:00',
      createdAt: 1,
      blocks: [{ type: 'text', text: 'Keep history open after refresh.' }],
      status: 'sent',
    });
    window.localStorage.setItem(COMPACT_EXPORT_HISTORY_OPEN_STORAGE_KEY, 'true');

    const { container } = render(
      <App chatSurfaceMode="compact" compactChatState="input" messages={[message]} />,
    );

    expect(container.querySelector('.compact-export-history-anchor')).not.toBeNull();
    expect(container.querySelector('.compact-export-history-controls')).toBeNull();
    expect(container.querySelector('.compact-history-visibility-handle')).toHaveAttribute('aria-expanded', 'true');
    fireEvent.click(screen.getByRole('button', { name: '更多工具' }));
    expect(container.querySelector('.compact-input-tool-item-export')).toHaveAttribute('aria-pressed', 'false');
  });

  it('toggles compact history visibility as soon as the handle is pressed', async () => {
    window.localStorage.setItem(COMPACT_EXPORT_HISTORY_OPEN_STORAGE_KEY, 'false');
    vi.useFakeTimers();

    try {
      const { container } = render(
        <App chatSurfaceMode="compact" compactChatState="input" />,
      );

      const handle = container.querySelector<HTMLButtonElement>('.compact-history-visibility-handle');
      expect(handle).not.toBeNull();
      expect(handle).toHaveAttribute('aria-expanded', 'false');
      expect(container.querySelector('.compact-export-history-anchor')).toBeNull();
      expect(container.querySelectorAll('#music-player-mount')).toHaveLength(1);
      expect(container.querySelector('.compact-music-player-mount#music-player-mount')).not.toBeNull();
      expect(container.querySelector('.compact-music-player-mount')).toHaveAttribute('data-compact-music-player-visibility', 'open');
      expect(container.querySelector('.compact-music-player-mount')).not.toHaveAttribute('aria-hidden');
      expect(container.querySelector('.composer-panel #music-player-mount')).toBeNull();

      fireEvent.pointerDown(handle!, { pointerType: 'mouse', button: 0 });
      expect(handle).toHaveAttribute('aria-expanded', 'true');
      expect(container.querySelector('.compact-export-history-anchor')).not.toBeNull();
      expect(container.querySelectorAll('#music-player-mount')).toHaveLength(1);
      expect(container.querySelector('.compact-export-history-panel #music-player-mount')).toBeNull();
      expect(container.querySelector('.compact-export-history-music-mount')).toBeNull();
      expect(container.querySelector('.compact-music-player-mount')).toHaveAttribute('data-music-player-mount', 'compact-surface');
      expect(container.querySelector('.compact-music-player-mount')).toHaveAttribute('data-compact-music-player-visibility', 'open');
      expect(container.querySelector('.compact-music-player-mount')).not.toHaveAttribute('aria-hidden');
      expect(window.localStorage.getItem(COMPACT_EXPORT_HISTORY_OPEN_STORAGE_KEY)).toBe('true');
      expect(container.querySelector('.app-shell')).toHaveAttribute('data-compact-chat-state', 'input');

      fireEvent.click(handle!);
      expect(handle).toHaveAttribute('aria-expanded', 'true');

      fireEvent.pointerDown(handle!, { pointerType: 'mouse', button: 0 });
      expect(handle).toHaveAttribute('aria-expanded', 'false');
      expect(container.querySelector('.compact-export-history-anchor')).toHaveAttribute('data-compact-export-history-visibility', 'closing');
      expect(container.querySelector('.compact-music-player-mount')).toHaveAttribute('data-compact-music-player-visibility', 'open');
      expect(container.querySelector('.compact-music-player-mount')).not.toHaveAttribute('aria-hidden');
      expect(window.localStorage.getItem(COMPACT_EXPORT_HISTORY_OPEN_STORAGE_KEY)).toBe('false');

      fireEvent.click(handle!);
      expect(handle).toHaveAttribute('aria-expanded', 'false');

      fireEvent.click(handle!);
      expect(handle).toHaveAttribute('aria-expanded', 'true');

      await act(async () => {
        await vi.advanceTimersByTimeAsync(COMPACT_EXPORT_HISTORY_VISIBILITY_ANIMATION_MS);
      });

      expect(container.querySelector('.compact-export-history-anchor')).toHaveAttribute('data-compact-export-history-visibility', 'open');
    } finally {
      vi.useRealTimers();
    }
  });

  it('keeps compact history open when the first press causes the handle to leave before click', () => {
    window.localStorage.setItem(COMPACT_EXPORT_HISTORY_OPEN_STORAGE_KEY, 'false');

    const { container } = render(
      <App chatSurfaceMode="compact" compactChatState="input" />,
    );

    const handle = container.querySelector<HTMLButtonElement>('.compact-history-visibility-handle');
    expect(handle).not.toBeNull();
    expect(handle).toHaveAttribute('aria-expanded', 'false');

    fireEvent.pointerDown(handle!, { pointerType: 'mouse', button: 0, buttons: 1 });
    expect(handle).toHaveAttribute('aria-expanded', 'true');
    expect(container.querySelector('.compact-export-history-anchor')).not.toBeNull();

    fireEvent.pointerLeave(handle!, { pointerType: 'mouse', buttons: 1 });
    fireEvent.click(handle!);

    expect(handle).toHaveAttribute('aria-expanded', 'true');
    expect(container.querySelector('.compact-export-history-anchor')).toHaveAttribute('data-compact-export-history-visibility', 'open');
    expect(window.localStorage.getItem(COMPACT_EXPORT_HISTORY_OPEN_STORAGE_KEY)).toBe('true');
  });

  it('keeps compact export history message actions read-only', async () => {
    seedToolbar(['screenshot', 'export']);
    const onMessageAction = vi.fn();
    const message = parseChatMessage({
      id: 'assistant-history-action-readonly',
      role: 'assistant',
      author: 'Neko',
      time: '10:00',
      createdAt: 1,
      blocks: [
        { type: 'text', text: 'Choose from history only.' },
        {
          type: 'buttons',
          buttons: [
            { id: 'invite', label: 'Invite', action: 'mini_game_invite', variant: 'primary' },
          ],
        },
      ],
      status: 'sent',
    });

    const { container } = render(
      <App
        chatSurfaceMode="compact"
        compactChatState="input"
        messages={[message]}
        onMessageAction={onMessageAction}
      />,
    );

    await clickCompactExportTool();
    const actionButton = container.querySelector<HTMLButtonElement>('.compact-export-history-content .message-action-button');
    expect(actionButton).not.toBeNull();
    expect(actionButton).toBeDisabled();

    fireEvent.click(actionButton!);

    expect(onMessageAction).not.toHaveBeenCalled();
    expect(container.querySelector('.compact-export-history-message')).not.toHaveClass('is-selected');
  });

  it('dispatches message actions from the normal compact history view', () => {
    const onMessageAction = vi.fn();
    const message = parseChatMessage({
      id: 'visit-debrief-actions',
      role: 'system',
      author: 'Neko',
      time: '10:00',
      createdAt: 1,
      blocks: [
        { type: 'text', text: 'Keep this visit in her diary?' },
        {
          type: 'buttons',
          buttons: [
            {
              id: 'diary',
              label: 'Keep as diary',
              action: 'visit_debrief_choice',
              payload: { visit_id: 'AAAAAAAAAAAAAAAAAAAAAA', choice: 'diary' },
            },
            {
              id: 'forget',
              label: 'Forget',
              action: 'visit_debrief_choice',
              variant: 'danger',
              payload: { visit_id: 'AAAAAAAAAAAAAAAAAAAAAA', choice: 'forget' },
            },
          ],
        },
      ],
      status: 'sent',
    });

    const { container } = render(
      <App
        chatSurfaceMode="compact"
        compactChatState="input"
        messages={[message]}
        onMessageAction={onMessageAction}
      />,
    );

    const actionButtons = container.querySelectorAll<HTMLButtonElement>(
      '.compact-export-history-content .message-action-button',
    );
    expect(actionButtons).toHaveLength(2);
    expect(actionButtons[0]).toBeEnabled();
    expect(actionButtons[1]).toBeEnabled();
    expect(actionButtons[0]).toHaveAttribute(
      'data-compact-hit-region-id',
      'history:message-action:visit-debrief-actions:diary',
    );
    expect(actionButtons[1]).toHaveAttribute(
      'data-compact-hit-region-id',
      'history:message-action:visit-debrief-actions:forget',
    );
    expect(actionButtons[0]).toHaveAttribute('data-compact-hit-region-kind', 'message-action');

    fireEvent.click(actionButtons[0]);
    fireEvent.click(actionButtons[1]);

    expect(onMessageAction).toHaveBeenNthCalledWith(
      1,
      expect.objectContaining({ id: 'visit-debrief-actions' }),
      expect.objectContaining({ action: 'visit_debrief_choice', payload: expect.objectContaining({ choice: 'diary' }) }),
    );
    expect(onMessageAction).toHaveBeenNthCalledWith(
      2,
      expect.objectContaining({ id: 'visit-debrief-actions' }),
      expect.objectContaining({ action: 'visit_debrief_choice', payload: expect.objectContaining({ choice: 'forget' }) }),
    );
  });

  it('keeps compact inline history open without an empty state when there are no messages', async () => {
    seedToolbar(['screenshot', 'export']);
    const { container } = render(<App chatSurfaceMode="compact" compactChatState="input" messages={[]} />);

    await clickCompactExportTool();

    expect(container.querySelector('.compact-export-history-anchor')).not.toBeNull();
    expect(container.querySelector('.compact-export-history-empty')).toBeNull();
    expect(container).not.toHaveTextContent('There is no conversation to export yet.');
  });

  it('applies stable casual spacing tokens to compact inline history messages', async () => {
    seedToolbar(['screenshot', 'export']);
    const firstAssistant = parseChatMessage({
      id: 'assistant-history-casual-1',
      role: 'assistant',
      author: 'Neko',
      time: '10:00',
      createdAt: 1,
      blocks: [{ type: 'text', text: 'First old line.' }],
      status: 'sent',
    });
    const secondAssistant = parseChatMessage({
      id: 'assistant-history-casual-2',
      role: 'assistant',
      author: 'Neko',
      time: '10:01',
      createdAt: 2,
      blocks: [{ type: 'text', text: 'Same role should stay visually close.' }],
      status: 'sent',
    });
    const userMessage = parseChatMessage({
      id: 'user-history-casual',
      role: 'user',
      author: 'You',
      time: '10:02',
      createdAt: 3,
      blocks: [{ type: 'text', text: 'Role switch gets a little more air.' }],
      status: 'sent',
    });
    const imageMessage = parseChatMessage({
      id: 'assistant-history-casual-image',
      role: 'assistant',
      author: 'Neko',
      time: '10:03',
      createdAt: 4,
      blocks: [{ type: 'image', url: 'https://example.com/neko.png', alt: 'Neko memory' }],
      status: 'sent',
    });
    const { container, rerender } = render(
      <App chatSurfaceMode="compact" compactChatState="input" messages={[firstAssistant, secondAssistant, userMessage, imageMessage]} />,
    );

    await clickCompactExportTool();

    const first = container.querySelector<HTMLElement>('[data-compact-export-history-message-id="assistant-history-casual-1"]');
    const second = container.querySelector<HTMLElement>('[data-compact-export-history-message-id="assistant-history-casual-2"]');
    const user = container.querySelector<HTMLElement>('[data-compact-export-history-message-id="user-history-casual"]');
    const image = container.querySelector<HTMLElement>('[data-compact-export-history-message-id="assistant-history-casual-image"]');
    expect(first).toHaveAttribute('data-compact-history-group', 'first');
    expect(second).toHaveAttribute('data-compact-history-group', 'same');
    expect(user).toHaveAttribute('data-compact-history-group', 'switch');
    expect(image).toHaveAttribute('data-compact-history-complexity', 'rich');
    // 去随机后：气泡宽度统一（比对话条窄约 48px）、无水平偏移、无旋转——规整不歪扭。
    expect(second?.style.getPropertyValue('--compact-history-bubble-max-ratio')).toBe('calc(100% - 48px)');
    expect(second?.style.getPropertyValue('--compact-history-stagger-x')).toBe('0px');
    expect(user?.style.getPropertyValue('--compact-history-stagger-x')).toBe('0px');
    expect(user?.style.getPropertyValue('--compact-history-rotate')).toBe('0deg');
    const initialHistoryMessageCount = 4;
    expect(first?.style.getPropertyValue('--compact-history-enter-delay')).toBe(
      computeCompactHistoryEnterDelay(0, initialHistoryMessageCount),
    );
    expect(image?.style.getPropertyValue('--compact-history-enter-delay')).toBe(
      computeCompactHistoryEnterDelay(3, initialHistoryMessageCount),
    );
    expect(first?.style.getPropertyValue('--compact-history-exit-delay')).toBe(computeCompactHistoryExitDelay(0));
    expect(image?.style.getPropertyValue('--compact-history-exit-delay')).toBe(computeCompactHistoryExitDelay(3));
    const stableFirstEnterDelay = first?.style.getPropertyValue('--compact-history-enter-delay');
    const stableImageEnterDelay = image?.style.getPropertyValue('--compact-history-enter-delay');
    const stableOffset = second?.style.getPropertyValue('--compact-history-stagger-x');
    const stableWidth = second?.style.getPropertyValue('--compact-history-bubble-max-ratio');
    const stableRotate = second?.style.getPropertyValue('--compact-history-rotate');

    const updatedSecondAssistant = parseChatMessage({
      ...secondAssistant,
      blocks: [{ type: 'text', text: 'Same id changes text but not the casual layout tokens.' }],
    });
    rerender(
      <App
        chatSurfaceMode="compact"
        compactChatState="input"
        messages={[firstAssistant, updatedSecondAssistant, userMessage, imageMessage]}
      />,
    );

    const rerenderedSecond = container.querySelector<HTMLElement>('[data-compact-export-history-message-id="assistant-history-casual-2"]');
    expect(rerenderedSecond?.style.getPropertyValue('--compact-history-stagger-x')).toBe(stableOffset);
    expect(rerenderedSecond?.style.getPropertyValue('--compact-history-bubble-max-ratio')).toBe(stableWidth);
    expect(rerenderedSecond?.style.getPropertyValue('--compact-history-rotate')).toBe(stableRotate);

    const newAssistantMessage = parseChatMessage({
      id: 'assistant-history-casual-new',
      role: 'assistant',
      author: 'Neko',
      time: '10:04',
      createdAt: 5,
      blocks: [{ type: 'text', text: 'A fresh assistant message should not replay old history.' }],
      status: 'sent',
    });
    rerender(
      <App
        chatSurfaceMode="compact"
        compactChatState="input"
        messages={[firstAssistant, updatedSecondAssistant, userMessage, imageMessage, newAssistantMessage]}
      />,
    );

    expect(container.querySelector<HTMLElement>(
      '[data-compact-export-history-message-id="assistant-history-casual-1"]',
    )?.style.getPropertyValue('--compact-history-enter-delay')).toBe(stableFirstEnterDelay);
    expect(container.querySelector<HTMLElement>(
      '[data-compact-export-history-message-id="assistant-history-casual-image"]',
    )?.style.getPropertyValue('--compact-history-enter-delay')).toBe(stableImageEnterDelay);
    expect(container.querySelector<HTMLElement>(
      '[data-compact-export-history-message-id="assistant-history-casual-new"]',
    )?.style.getPropertyValue('--compact-history-enter-delay')).toBe(
      computeCompactHistoryEnterDelay(4, 5),
    );
  });

  it('opens compact inline preview with disabled final actions when nothing is selected', async () => {
    seedToolbar(['screenshot', 'export']);
    const message = parseChatMessage({
      id: 'assistant-history-empty-preview',
      role: 'assistant',
      author: 'Neko',
      time: '10:00',
      createdAt: 1,
      blocks: [{ type: 'text', text: 'Available but not selected.' }],
      status: 'sent',
    });
    const { container } = render(
      <App chatSurfaceMode="compact" compactChatState="input" messages={[message]} />,
    );

    await clickCompactExportTool();
    fireEvent.click(container.querySelector<HTMLButtonElement>('.compact-export-history-export')!);

    expect(container.querySelector('.compact-export-preview-region')).not.toBeNull();
    expect(container.querySelector('.compact-export-preview-empty')).toHaveTextContent('Select at least one message to export.');
    const actions = Array.from(container.querySelectorAll<HTMLButtonElement>('.compact-export-preview-action'));
    expect(actions).toHaveLength(2);
    expect(actions.every((button) => button.disabled)).toBe(true);
  });

  it('marks compact history as controls-collapsed so the scroll region receives the freed height', async () => {
    seedToolbar(['screenshot', 'export']);
    const message = parseChatMessage({
      id: 'assistant-history-controls',
      role: 'assistant',
      author: 'Neko',
      time: '10:00',
      createdAt: 1,
      blocks: [{ type: 'text', text: 'Controls collapse should extend history.' }],
      status: 'sent',
    });
    const { container } = render(
      <App chatSurfaceMode="compact" compactChatState="input" messages={[message]} />,
    );

    await clickCompactExportTool();
    const anchor = container.querySelector('.compact-export-history-anchor');
    expect(anchor).not.toHaveClass('controls-collapsed');

    await clickCompactExportTool();
    expect(anchor).toHaveClass('controls-collapsed');

    await clickCompactExportTool();
    expect(anchor).not.toHaveClass('controls-collapsed');
  });

  it('select all after clear selects only newly visible messages', async () => {
    seedToolbar(['screenshot', 'export']);
    localStorage.setItem('neko.reactChatWindow.compactExportHistoryOpen', 'true');
    const old = parseChatMessage({id:'hidden-export',role:'assistant',author:'Neko',time:'',blocks:[{type:'text',text:'Hidden'}]});
    const fresh = parseChatMessage({id:'new-export',role:'assistant',author:'Neko',time:'',blocks:[{type:'text',text:'Visible'}]});
    const {container, rerender} = render(<App messages={[old]} />);
    fireEvent.click(screen.getByRole('button', {name:'Clear screen'}));
    rerender(<App messages={[old,fresh]} />);
    await clickCompactExportTool();
    fireEvent.click(screen.getByRole('button', {name:'Select All'}));
    expect(container.querySelector('.compact-export-history-count')).toHaveTextContent('1/1');
    expect(container.querySelectorAll('.compact-export-history-message.is-selected')).toHaveLength(1);
    expect(container.querySelector('.compact-export-history-message.is-selected')).toHaveTextContent('Visible');
  });

  it('selects compact history bubbles and reuses the same selection in inline preview', async () => {
    seedToolbar(['screenshot', 'export']);
    const assistantMessage = parseChatMessage({
      id: 'assistant-history-select',
      role: 'assistant',
      author: 'Neko',
      time: '10:00',
      createdAt: 1,
      blocks: [{ type: 'text', text: 'Pick this assistant message.' }],
      status: 'sent',
    });
    const userMessage = parseChatMessage({
      id: 'user-history-select',
      role: 'user',
      author: 'You',
      time: '10:01',
      createdAt: 2,
      blocks: [{ type: 'text', text: 'And this user message.' }],
      status: 'sent',
    });

    const exportWindow = window as typeof window & {
      appChatExport?: {
        buildCompactInlinePreview?: ReturnType<typeof vi.fn>;
      };
    };
    const previousBridge = exportWindow.appChatExport;
    exportWindow.appChatExport = {
      buildCompactInlinePreview: vi.fn().mockResolvedValue({
        previewKind: 'document',
        previewDocument: '<!doctype html><html><body>And this user message.</body></html>',
      }),
    };

    try {
      const { container } = render(
        <App chatSurfaceMode="compact" compactChatState="input" messages={[assistantMessage, userMessage]} />,
      );

      const messages = container.querySelectorAll<HTMLElement>('.compact-export-history-message');
      const bubbles = container.querySelectorAll<HTMLElement>('.compact-export-history-bubble');
      fireEvent.click(bubbles[1]);

      expect(messages[1]).not.toHaveClass('is-selected');
      await clickCompactExportTool();
      fireEvent.click(bubbles[1]);
      expect(messages[1]).toHaveClass('is-selected');
      await clickCompactExportTool();
      expect(messages[1]).not.toHaveClass('is-selected');
      await clickCompactExportTool();
      fireEvent.click(bubbles[1]);
      expect(messages[1]).toHaveClass('is-selected');
      fireEvent.click(container.querySelector<HTMLButtonElement>('.compact-export-history-export')!);

      expect(container.querySelector('.compact-export-preview-region')).not.toBeNull();
      expect(container.querySelector('.compact-export-preview-region')).toHaveAttribute('data-compact-hit-region', 'true');
      expect(container.querySelector('.compact-export-preview-region')).toHaveAttribute('data-compact-hit-region-id', 'history:preview');
      expect(container.querySelector('.compact-export-preview-region')).toHaveAttribute('data-compact-hit-region-kind', 'preview');

      await waitFor(() => {
        expect(container.querySelector<HTMLIFrameElement>('.compact-export-preview-frame')).not.toBeNull();
      });
      expect(exportWindow.appChatExport?.buildCompactInlinePreview).toHaveBeenCalledWith({
        messageIds: ['user-history-select'],
        format: 'image',
        imageStyle: 'neko',
        imageFormat: 'png',
      });
      const frame = container.querySelector<HTMLIFrameElement>('.compact-export-preview-frame');
      expect(frame?.getAttribute('srcdoc')).toContain('And this user message.');
      expect(frame?.getAttribute('srcdoc')).not.toContain('Pick this assistant message.');
    } finally {
      exportWindow.appChatExport = previousBridge;
    }
  });

  it('keeps compact history bubbles selectable by click while leaving text selectable', async () => {
    seedToolbar(['screenshot', 'export']);
    const textMessage = parseChatMessage({
      id: 'assistant-history-selectable-text',
      role: 'assistant',
      author: 'Neko',
      time: '10:00',
      createdAt: 1,
      blocks: [{ type: 'text', text: 'Select this text or click to pick the bubble.' }],
      status: 'sent',
    });

    const { container } = render(
      <App chatSurfaceMode="compact" compactChatState="input" messages={[textMessage]} />,
    );

    await clickCompactExportTool();
    const message = container.querySelector<HTMLElement>('.compact-export-history-message')!;
    const bubble = container.querySelector<HTMLElement>('.compact-export-history-bubble')!;

    // The bubble no longer captures pointers for a drag subsystem, so its text
    // content stays in the DOM and selectable; only onClick / onKeyDown drive
    // the export-selection toggle.
    expect(bubble.textContent).toContain('Select this text or click to pick the bubble.');
    expect(bubble).toHaveAttribute('role', 'button');

    fireEvent.click(bubble);
    expect(message).toHaveClass('is-selected');

    fireEvent.click(bubble);
    expect(message).not.toHaveClass('is-selected');
  });

  it('rebuilds compact inline preview when a selected message updates without changing id', async () => {
    seedToolbar(['screenshot', 'export']);
    const buildCompactInlinePreview = vi.fn().mockResolvedValue({
      previewKind: 'document',
      previewDocument: '<!doctype html><html><body>Preview</body></html>',
    });
    const exportWindow = window as typeof window & {
      appChatExport?: {
        buildCompactInlinePreview?: ReturnType<typeof vi.fn>;
      };
    };
    const previousBridge = exportWindow.appChatExport;
    exportWindow.appChatExport = { buildCompactInlinePreview };

    try {
      const baseMessage = parseChatMessage({
        id: 'assistant-history-streaming-preview',
        role: 'assistant',
        author: 'Neko',
        time: '10:00',
        createdAt: 1,
        blocks: [{ type: 'text', text: 'First preview text.' }],
        status: 'streaming',
      });
      const { container, rerender } = render(
        <App chatSurfaceMode="compact" compactChatState="input" messages={[baseMessage]} />,
      );

      await clickCompactExportTool();
      fireEvent.click(container.querySelector<HTMLElement>('.compact-export-history-bubble')!);
      fireEvent.click(container.querySelector<HTMLButtonElement>('.compact-export-history-export')!);

      await waitFor(() => {
        expect(buildCompactInlinePreview).toHaveBeenCalledTimes(1);
      });

      const updatedMessage = parseChatMessage({
        ...baseMessage,
        blocks: [{ type: 'text', text: 'Updated preview text.' }],
      });
      rerender(<App chatSurfaceMode="compact" compactChatState="input" messages={[updatedMessage]} />);

      await waitFor(() => {
        expect(buildCompactInlinePreview).toHaveBeenCalledTimes(2);
      });
    } finally {
      exportWindow.appChatExport = previousBridge;
    }
  });

  it('runs compact inline export actions through the windowless export bridge', async () => {
    seedToolbar(['screenshot', 'export']);
    const assistantMessage = parseChatMessage({
      id: 'assistant-history-export-action',
      role: 'assistant',
      author: 'Neko',
      time: '10:00',
      createdAt: 1,
      blocks: [{ type: 'text', text: 'Export this compact selection.' }],
      status: 'sent',
    });
    const exportWindow = window as typeof window & {
      appChatExport?: {
        buildCompactInlinePreview?: ReturnType<typeof vi.fn>;
        copyCompactInlineSelection?: ReturnType<typeof vi.fn>;
        downloadCompactInlineSelection?: ReturnType<typeof vi.fn>;
      };
    };
    const previousBridge = exportWindow.appChatExport;
    const buildCompactInlinePreview = vi.fn().mockResolvedValue({
      previewKind: 'document',
      previewDocument: '<!doctype html><html><body>Export this compact selection.</body></html>',
    });
    const copyCompactInlineSelection = vi.fn().mockResolvedValue(undefined);
    const downloadCompactInlineSelection = vi.fn().mockResolvedValue(undefined);
    exportWindow.appChatExport = {
      buildCompactInlinePreview,
      copyCompactInlineSelection,
      downloadCompactInlineSelection,
    };

    try {
      const { container } = render(
        <App chatSurfaceMode="compact" compactChatState="input" messages={[assistantMessage]} />,
      );

      await clickCompactExportTool();
      fireEvent.click(container.querySelector<HTMLElement>('.compact-export-history-bubble')!);
      fireEvent.click(container.querySelector<HTMLButtonElement>('.compact-export-history-export')!);

      const preview = container.querySelector('.compact-export-preview-region');
      expect(preview).not.toBeNull();
      expect(preview).not.toHaveTextContent('Open In Window');
      await waitFor(() => {
        expect(buildCompactInlinePreview).toHaveBeenCalledWith({
          messageIds: ['assistant-history-export-action'],
          format: 'image',
          imageStyle: 'neko',
          imageFormat: 'png',
        });
      });

      fireEvent.click(container.querySelector<HTMLButtonElement>('.compact-export-preview-action')!);
      await waitFor(() => {
        expect(copyCompactInlineSelection).toHaveBeenCalledWith({
          messageIds: ['assistant-history-export-action'],
          format: 'image',
          imageStyle: 'neko',
          imageFormat: 'png',
        });
      });

      fireEvent.click(screen.getByRole('button', { name: 'Image' }));
      fireEvent.click(screen.getByRole('button', { name: 'Fresh' }));
      fireEvent.click(screen.getByRole('button', { name: 'WebP' }));
      await waitFor(() => {
        expect(buildCompactInlinePreview).toHaveBeenCalledWith({
          messageIds: ['assistant-history-export-action'],
          format: 'image',
          imageStyle: 'poster',
          imageFormat: 'webp',
        });
      });
      fireEvent.click(container.querySelector<HTMLButtonElement>('.compact-export-preview-action-primary')!);

      await waitFor(() => {
        expect(downloadCompactInlineSelection).toHaveBeenCalledWith({
          messageIds: ['assistant-history-export-action'],
          format: 'image',
          imageStyle: 'poster',
          imageFormat: 'webp',
        });
      });
    } finally {
      exportWindow.appChatExport = previousBridge;
    }
  });

  it('does not select sending compact history messages', async () => {
    seedToolbar(['screenshot', 'export']);
    const sendingMessage = parseChatMessage({
      id: 'user-history-sending',
      role: 'user',
      author: 'You',
      time: '10:01',
      createdAt: 2,
      blocks: [{ type: 'text', text: 'Still sending.' }],
      status: 'sending',
    });

    const { container } = render(
      <App chatSurfaceMode="compact" compactChatState="input" messages={[sendingMessage]} />,
    );

    await clickCompactExportTool();
    const message = container.querySelector<HTMLElement>('.compact-export-history-message');
    const bubble = container.querySelector<HTMLElement>('.compact-export-history-bubble');
    expect(message).toHaveClass('is-disabled');
    fireEvent.click(bubble!);

    expect(message).not.toHaveClass('is-selected');
  });

  it('shrinks compact history immediately after overdragging past the maximum height', () => {
    const message = parseChatMessage({
      id: 'assistant-history-resize-limit',
      role: 'assistant',
      author: 'Neko',
      time: '10:00',
      createdAt: 1,
      blocks: [{ type: 'text', text: 'Resize me.' }],
      status: 'sent',
    });
    const { container } = render(
      <App chatSurfaceMode="compact" compactChatState="input" messages={[message]} />,
    );
    const resizeBar = container.querySelector<HTMLDivElement>('.compact-export-history-resize-bar');
    expect(resizeBar).not.toBeNull();
    const maxHeight = Math.round(Math.max(120, window.innerHeight * 0.78 - 72));

    fireEvent.pointerDown(resizeBar!, {
      pointerId: 91,
      clientY: 500,
      screenY: 500,
      button: 0,
      buttons: 1,
      pointerType: 'mouse',
    });
    expect(container.querySelector('.compact-export-history-anchor'))
      .toHaveAttribute('data-compact-export-history-resizing', 'true');
    expect(container.querySelector('.compact-export-history-anchor'))
      .toHaveAttribute('data-compact-export-history-content-locked', 'false');
    fireEvent.pointerMove(resizeBar!, {
      pointerId: 91,
      clientY: -500,
      screenY: -500,
      buttons: 1,
      pointerType: 'mouse',
    });
    expect(container.querySelector('.compact-export-history-anchor'))
      .toHaveAttribute('data-compact-export-history-content-locked', 'true');
    expect(document.documentElement.style.getPropertyValue('--compact-history-slot-height')).toBe(`${maxHeight}px`);

    fireEvent.pointerMove(resizeBar!, {
      pointerId: 91,
      clientY: -700,
      screenY: -700,
      buttons: 1,
      pointerType: 'mouse',
    });
    expect(document.documentElement.style.getPropertyValue('--compact-history-slot-height')).toBe(`${maxHeight}px`);

    fireEvent.pointerMove(resizeBar!, {
      pointerId: 91,
      clientY: -660,
      screenY: -660,
      buttons: 1,
      pointerType: 'mouse',
    });
    expect(document.documentElement.style.getPropertyValue('--compact-history-slot-height')).toBe(`${maxHeight - 40}px`);
    fireEvent.pointerUp(resizeBar!, {
      pointerId: 91,
      clientY: -660,
      screenY: -660,
      buttons: 0,
      pointerType: 'mouse',
    });
    expect(container.querySelector('.compact-export-history-anchor'))
      .toHaveAttribute('data-compact-export-history-resizing', 'false');
    expect(container.querySelector('.compact-export-history-anchor'))
      .toHaveAttribute('data-compact-export-history-content-locked', 'false');
    expect(window.localStorage.getItem(COMPACT_HISTORY_HEIGHT_STORAGE_KEY)).toBe(`${maxHeight - 40}`);
  });

  it('keeps the max compact history height after releasing at an overdragged limit', () => {
    const message = parseChatMessage({
      id: 'assistant-history-resize-max-release',
      role: 'assistant',
      author: 'Neko',
      time: '10:00',
      createdAt: 1,
      blocks: [{ type: 'text', text: 'Max me.' }],
      status: 'sent',
    });
    const { container } = render(
      <App chatSurfaceMode="compact" compactChatState="input" messages={[message]} />,
    );
    const resizeBar = container.querySelector<HTMLDivElement>('.compact-export-history-resize-bar');
    expect(resizeBar).not.toBeNull();
    const maxHeight = Math.round(Math.max(120, window.innerHeight * 0.78 - 72));

    fireEvent.pointerDown(resizeBar!, {
      pointerId: 93,
      clientY: 500,
      screenY: 500,
      button: 0,
      buttons: 1,
      pointerType: 'mouse',
    });
    fireEvent.pointerMove(resizeBar!, {
      pointerId: 93,
      clientY: -500,
      screenY: -500,
      buttons: 1,
      pointerType: 'mouse',
    });
    fireEvent.pointerMove(resizeBar!, {
      pointerId: 93,
      clientY: -700,
      screenY: -700,
      buttons: 1,
      pointerType: 'mouse',
    });
    expect(document.documentElement.style.getPropertyValue('--compact-history-slot-height')).toBe(`${maxHeight}px`);
    fireEvent.pointerUp(resizeBar!, {
      pointerId: 93,
      clientY: -700,
      screenY: -700,
      buttons: 0,
      pointerType: 'mouse',
    });

    expect(window.localStorage.getItem(COMPACT_HISTORY_HEIGHT_STORAGE_KEY)).toBe(`${maxHeight}`);
    expect(document.documentElement.style.getPropertyValue('--compact-history-slot-height')).toBe(`${maxHeight}px`);
  });

  it('keeps responsive compact history height when a resize returns to the starting height', () => {
    const message = parseChatMessage({
      id: 'assistant-history-resize-return',
      role: 'assistant',
      author: 'Neko',
      time: '10:00',
      createdAt: 1,
      blocks: [{ type: 'text', text: 'Resize and return.' }],
      status: 'sent',
    });
    const { container } = render(
      <App chatSurfaceMode="compact" compactChatState="input" messages={[message]} />,
    );
    const resizeBar = container.querySelector<HTMLDivElement>('.compact-export-history-resize-bar');
    expect(resizeBar).not.toBeNull();
    const defaultHeight = Math.round(Math.max(120, Math.min(430 * 1.18, window.innerHeight * 0.63)));

    fireEvent.pointerDown(resizeBar!, {
      pointerId: 92,
      clientY: 500,
      screenY: 500,
      button: 0,
      buttons: 1,
      pointerType: 'mouse',
    });
    fireEvent.pointerMove(resizeBar!, {
      pointerId: 92,
      clientY: 460,
      screenY: 460,
      buttons: 1,
      pointerType: 'mouse',
    });
    expect(document.documentElement.style.getPropertyValue('--compact-history-slot-height')).toBe(`${defaultHeight + 40}px`);
    fireEvent.pointerMove(resizeBar!, {
      pointerId: 92,
      clientY: 500,
      screenY: 500,
      buttons: 1,
      pointerType: 'mouse',
    });
    expect(document.documentElement.style.getPropertyValue('--compact-history-slot-height')).toBe(`${defaultHeight}px`);
    fireEvent.pointerUp(resizeBar!, {
      pointerId: 92,
      clientY: 500,
      screenY: 500,
      buttons: 0,
      pointerType: 'mouse',
    });

    expect(window.localStorage.getItem(COMPACT_HISTORY_HEIGHT_STORAGE_KEY)).toBeNull();
    expect(document.documentElement.style.getPropertyValue('--compact-history-slot-height')).toBe('');
  });

  it('reverts compact history height when a resize is canceled', () => {
    const message = parseChatMessage({
      id: 'assistant-history-resize-cancel',
      role: 'assistant',
      author: 'Neko',
      time: '10:00',
      createdAt: 1,
      blocks: [{ type: 'text', text: 'Cancel resize.' }],
      status: 'sent',
    });
    const { container } = render(
      <App chatSurfaceMode="compact" compactChatState="input" messages={[message]} />,
    );
    const resizeBar = container.querySelector<HTMLDivElement>('.compact-export-history-resize-bar');
    expect(resizeBar).not.toBeNull();

    fireEvent.pointerDown(resizeBar!, {
      pointerId: 94,
      clientY: 500,
      screenY: 500,
      button: 0,
      buttons: 1,
      pointerType: 'mouse',
    });
    fireEvent.pointerMove(resizeBar!, {
      pointerId: 94,
      clientY: 440,
      screenY: 440,
      buttons: 1,
      pointerType: 'mouse',
    });
    expect(document.documentElement.style.getPropertyValue('--compact-history-slot-height')).not.toBe('');
    fireEvent.pointerCancel(resizeBar!, {
      pointerId: 94,
      clientY: 440,
      screenY: 440,
      buttons: 0,
      pointerType: 'mouse',
    });

    expect(window.localStorage.getItem(COMPACT_HISTORY_HEIGHT_STORAGE_KEY)).toBeNull();
    expect(document.documentElement.style.getPropertyValue('--compact-history-slot-height')).toBe('');
    expect(container.querySelector('.compact-export-history-anchor'))
      .toHaveAttribute('data-compact-export-history-resizing', 'false');
  });

  it('hides compact inline history outside compact mode and restores it when compact returns', async () => {
    seedToolbar(['screenshot', 'export']);
    const message = parseChatMessage({
      id: 'assistant-history-close',
      role: 'assistant',
      author: 'Neko',
      time: '10:00',
      createdAt: 1,
      blocks: [{ type: 'text', text: 'Close me when full mode returns.' }],
      status: 'sent',
    });

    const { container, rerender } = render(
      <App chatSurfaceMode="compact" compactChatState="input" messages={[message]} />,
    );
    await clickCompactExportTool();
    expect(container.querySelector('.compact-export-history-anchor')).not.toBeNull();

    rerender(<App chatSurfaceMode="minimized" messages={[message]} />);

    expect(container.querySelector('.compact-export-history-anchor')).toBeNull();
    expect(container.querySelector('[data-compact-hit-region-id^="history:"]')).toBeNull();
    expect(container.querySelectorAll('#music-player-mount')).toHaveLength(1);
    expect(container.querySelector('.compact-export-history-panel #music-player-mount')).toBeNull();
    expect(window.localStorage.getItem(COMPACT_EXPORT_HISTORY_OPEN_STORAGE_KEY)).toBe('true');

    rerender(<App chatSurfaceMode="compact" compactChatState="input" messages={[message]} />);

    expect(container.querySelector('.compact-export-history-anchor')).not.toBeNull();
  });

  it('uses compact options state while choices render over the subtitle capsule', () => {
    const { container } = render(
      <App
        chatSurfaceMode="compact"
        compactChatState="default"
        choicePrompt={{
          source: 'mini_game_invite',
          options: [
            { choice: 'accept', label: 'Accept' },
            { choice: 'later', label: 'Later' },
          ],
        }}
      />,
    );

    expect(container.querySelector('.compact-chat-stage-options')).not.toBeNull();
    expect(container.querySelector('.app-shell')).toHaveAttribute('data-compact-chat-state', 'options');
    expect(document.body.querySelector('.compact-chat-choice-anchor')).not.toBeNull();
    expect(container.querySelector('.compact-input-tool-toggle')).not.toBeNull();
  });

  it('does not show the waiting dots after answering a mini-game invite (it is not a chat turn)', async () => {
    vi.useFakeTimers();
    const onChoiceSelect = vi.fn();
    const { container } = render(
      <App
        chatSurfaceMode="compact"
        compactChatState="default"
        onChoiceSelect={onChoiceSelect}
        choicePrompt={{
          source: 'mini_game_invite',
          options: [
            { choice: 'accept', label: 'Accept' },
            { choice: 'decline', label: 'Decline' },
          ],
        }}
      />,
    );
    const decline = Array.from(document.body.querySelectorAll<HTMLButtonElement>('.compact-chat-choice-anchor button'))
      .find(button => /Decline/.test(button.textContent || '') || /Decline/.test(button.getAttribute('aria-label') || ''));
    expect(decline).toBeTruthy();
    fireEvent.click(decline as HTMLButtonElement);
    expect(onChoiceSelect).toHaveBeenCalledTimes(1);
    // 发出去后的「字飞走」那一小段过去以后再看：也不出三个点
    await act(async () => {
      await vi.advanceTimersByTimeAsync(1000);
    });
    expect(container.querySelector('.compact-chat-speech')).not.toHaveAttribute('data-speech-content', 'dots');
    vi.useRealTimers();
  });

  it('marquees overflowing compact galgame option text only while hovered', () => {
    render(
      <App
        chatSurfaceMode="compact"
        galgameModeEnabled
        galgameOptions={[
          { label: 'A', text: 'This generated reply is intentionally much longer than the visible option row' },
          { label: 'B', text: 'Short reply' },
        ]}
      />,
    );

    const options = Array.from(document.body.querySelectorAll<HTMLButtonElement>('.composer-galgame-option'));
    expect(options).toHaveLength(2);
    expect(options[0]).not.toHaveAttribute('title');
    expect(options[1]).not.toHaveAttribute('title');

    const longText = options[0].querySelector<HTMLElement>('.composer-galgame-option-text');
    const longInner = options[0].querySelector<HTMLElement>('.composer-galgame-option-text-inner');
    expect(longText).not.toBeNull();
    expect(longInner).not.toBeNull();
    Object.defineProperty(longText!, 'clientWidth', {
      configurable: true,
      value: 110,
    });
    Object.defineProperty(longInner!, 'scrollWidth', {
      configurable: true,
      value: 260,
    });

    fireEvent.mouseEnter(options[0]);

    expect(options[0]).toHaveAttribute('data-composer-option-marquee', 'true');
    expect(options[0].style.getPropertyValue('--composer-option-marquee-distance')).toBe('178px');
    expect(options[0].style.getPropertyValue('--composer-option-marquee-duration')).toBe('1855ms');

    fireEvent.mouseLeave(options[0]);

    expect(options[0]).not.toHaveAttribute('data-composer-option-marquee');
    expect(options[0].style.getPropertyValue('--composer-option-marquee-distance')).toBe('');

    fireEvent.focus(options[0]);

    expect(options[0]).toHaveAttribute('data-composer-option-marquee', 'true');
    expect(options[0].style.getPropertyValue('--composer-option-marquee-distance')).toBe('178px');
    expect(options[0].style.getPropertyValue('--composer-option-marquee-duration')).toBe('1855ms');

    fireEvent.blur(options[0]);

    expect(options[0]).not.toHaveAttribute('data-composer-option-marquee');
    expect(options[0].style.getPropertyValue('--composer-option-marquee-distance')).toBe('');

    const shortText = options[1].querySelector<HTMLElement>('.composer-galgame-option-text');
    const shortInner = options[1].querySelector<HTMLElement>('.composer-galgame-option-text-inner');
    expect(shortText).not.toBeNull();
    expect(shortInner).not.toBeNull();
    Object.defineProperty(shortText!, 'clientWidth', {
      configurable: true,
      value: 180,
    });
    Object.defineProperty(shortInner!, 'scrollWidth', {
      configurable: true,
      value: 184,
    });

    fireEvent.mouseEnter(options[1]);

    expect(options[1]).not.toHaveAttribute('data-composer-option-marquee');

    fireEvent.focus(options[1]);

    expect(options[1]).not.toHaveAttribute('data-composer-option-marquee');
  });

  it('places compact galgame options below the surface when there is enough viewport space', async () => {
    const originalInnerHeight = window.innerHeight;
    Object.defineProperty(window, 'innerHeight', {
      configurable: true,
      value: 900,
    });

    try {
      const { container } = render(
        <App
          chatSurfaceMode="compact"
          galgameModeEnabled
          galgameOptions={[
            { label: 'A', text: 'Option A' },
            { label: 'B', text: 'Option B' },
          ]}
        />,
      );

      const appShell = container.querySelector('.app-shell');
      const choiceLayer = document.body.querySelector('body > .compact-chat-choice-anchor');
      expect(appShell).not.toBeNull();
      expect(choiceLayer).not.toBeNull();
      expect(container.querySelector('.composer-choice-layer')).toBeNull();
      expect(document.body.querySelectorAll('body > .compact-chat-choice-anchor')).toHaveLength(1);
      expect(choiceLayer).toHaveAttribute('data-compact-geometry-item', 'choice');
      expect(choiceLayer).toHaveAttribute('data-compact-geometry-owner', 'surface');

      Object.defineProperty(appShell!, 'getBoundingClientRect', {
        configurable: true,
        value: () => ({
          x: 0,
          y: 0,
          top: 100,
          left: 0,
          right: 420,
          bottom: 360,
          width: 420,
          height: 260,
          toJSON: () => ({}),
        }),
      });
      Object.defineProperty(choiceLayer!, 'getBoundingClientRect', {
        configurable: true,
        value: () => ({
          x: 0,
          y: 0,
          top: 0,
          left: 0,
          right: 420,
          bottom: 112,
          width: 420,
          height: 112,
          toJSON: () => ({}),
        }),
      });
      Object.defineProperty(choiceLayer!, 'scrollHeight', {
        configurable: true,
        value: 112,
      });

      fireEvent(window, new Event('resize'));

      await waitFor(() => {
        expect(choiceLayer).toHaveAttribute('data-compact-choice-placement', 'below');
      });
    } finally {
      Object.defineProperty(window, 'innerHeight', {
        configurable: true,
        value: originalInnerHeight,
      });
    }
  });

  it('positions compact galgame options after pending screenshot attachments', async () => {
    const originalInnerHeight = window.innerHeight;
    Object.defineProperty(window, 'innerHeight', {
      configurable: true,
      value: 900,
    });

    try {
      const { container } = render(
        <App
          chatSurfaceMode="compact"
          composerAttachments={[
            { id: 'screenshot-1', url: 'data:image/png;base64,aaa', alt: 'Screenshot 1' },
          ]}
          galgameModeEnabled
          galgameOptions={[
            { label: 'A', text: 'Option A' },
            { label: 'B', text: 'Option B' },
          ]}
        />,
      );

      const shell = container.querySelector('.compact-chat-surface-shell');
      const choiceLayer = document.body.querySelector<HTMLElement>('body > .compact-chat-choice-anchor');
      expect(shell).not.toBeNull();
      expect(choiceLayer).not.toBeNull();

      Object.defineProperty(shell!, 'getBoundingClientRect', {
        configurable: true,
        value: () => ({
          x: 0,
          y: 100,
          top: 100,
          left: 24,
          right: 454,
          bottom: 248,
          width: 430,
          height: 148,
          toJSON: () => ({}),
        }),
      });
      Object.defineProperty(choiceLayer!, 'getBoundingClientRect', {
        configurable: true,
        value: () => ({
          x: 0,
          y: 0,
          top: 0,
          left: 0,
          right: 420,
          bottom: 112,
          width: 420,
          height: 112,
          toJSON: () => ({}),
        }),
      });
      Object.defineProperty(choiceLayer!, 'scrollHeight', {
        configurable: true,
        value: 112,
      });

      fireEvent(window, new Event('resize'));

      await waitFor(() => {
        expect(choiceLayer).toHaveAttribute('data-compact-choice-placement', 'below');
        expect(choiceLayer).toHaveStyle({
          '--compact-choice-surface-top': '100px',
          '--compact-choice-surface-left': '24px',
          '--compact-choice-surface-width': '430px',
          '--compact-choice-surface-height': '148px',
        });
      });
    } finally {
      Object.defineProperty(window, 'innerHeight', {
        configurable: true,
        value: originalInnerHeight,
      });
    }
  });

  it('places compact galgame options above the surface when the lower viewport space is insufficient', async () => {
    const originalInnerHeight = window.innerHeight;
    Object.defineProperty(window, 'innerHeight', {
      configurable: true,
      value: 460,
    });

    try {
      const { container } = render(
        <App
          chatSurfaceMode="compact"
          galgameModeEnabled
          galgameOptions={[
            { label: 'A', text: 'Option A' },
            { label: 'B', text: 'Option B' },
          ]}
        />,
      );

      const shell = container.querySelector('.compact-chat-surface-shell');
      const choiceLayer = document.body.querySelector('body > .compact-chat-choice-anchor');
      expect(shell).not.toBeNull();
      expect(choiceLayer).not.toBeNull();

      Object.defineProperty(shell!, 'getBoundingClientRect', {
        configurable: true,
        value: () => ({
          x: 0,
          y: 0,
          top: 100,
          left: 0,
          right: 420,
          bottom: 380,
          width: 420,
          height: 280,
          toJSON: () => ({}),
        }),
      });
      Object.defineProperty(choiceLayer!, 'getBoundingClientRect', {
        configurable: true,
        value: () => ({
          x: 0,
          y: 0,
          top: 0,
          left: 0,
          right: 420,
          bottom: 112,
          width: 420,
          height: 112,
          toJSON: () => ({}),
        }),
      });
      Object.defineProperty(choiceLayer!, 'scrollHeight', {
        configurable: true,
        value: 112,
      });

      fireEvent(window, new Event('resize'));

      await waitFor(() => {
        expect(choiceLayer).toHaveAttribute('data-compact-choice-placement', 'above');
      });
    } finally {
      Object.defineProperty(window, 'innerHeight', {
        configurable: true,
        value: originalInnerHeight,
      });
    }
  });

  it('keeps compact galgame options on the current side near the placement threshold', async () => {
    const originalInnerHeight = window.innerHeight;
    Object.defineProperty(window, 'innerHeight', {
      configurable: true,
      value: 500,
    });

    try {
      const { container } = render(
        <App
          chatSurfaceMode="compact"
          galgameModeEnabled
          galgameOptions={[
            { label: 'A', text: 'Option A' },
            { label: 'B', text: 'Option B' },
          ]}
        />,
      );

      const appShell = container.querySelector('.app-shell');
      const choiceLayer = document.body.querySelector('body > .compact-chat-choice-anchor');
      expect(appShell).not.toBeNull();
      expect(choiceLayer).not.toBeNull();

      Object.defineProperty(appShell!, 'getBoundingClientRect', {
        configurable: true,
        value: () => ({
          x: 0,
          y: 0,
          top: 96,
          left: 0,
          right: 420,
          bottom: 360,
          width: 420,
          height: 264,
          toJSON: () => ({}),
        }),
      });
      Object.defineProperty(choiceLayer!, 'getBoundingClientRect', {
        configurable: true,
        value: () => ({
          x: 0,
          y: 0,
          top: 0,
          left: 0,
          right: 420,
          bottom: 112,
          width: 420,
          height: 112,
          toJSON: () => ({}),
        }),
      });
      Object.defineProperty(choiceLayer!, 'scrollHeight', {
        configurable: true,
        value: 112,
      });

      fireEvent(window, new Event('resize'));

      await waitFor(() => {
        expect(choiceLayer).toHaveAttribute('data-compact-choice-placement', 'above');
      });
    } finally {
      Object.defineProperty(window, 'innerHeight', {
        configurable: true,
        value: originalInnerHeight,
      });
    }
  });

  it('places desktop compact options below when the screen work area has room even if the compact window viewport is short', async () => {
    const originalInnerHeight = window.innerHeight;
    const desktopWindow = window as typeof window & { __nekoDesktopCompactLayout?: unknown };
    const originalDesktopLayout = desktopWindow.__nekoDesktopCompactLayout;
    Object.defineProperty(window, 'innerHeight', {
      configurable: true,
      value: 74,
    });
    desktopWindow.__nekoDesktopCompactLayout = {
      windowBounds: { x: 1043, y: 900, width: 446, height: 74 },
      workArea: { x: 0, y: 0, width: 1440, height: 1400 },
    };

    try {
      const { container } = render(
        <App
          chatSurfaceMode="compact"
          galgameModeEnabled
          galgameOptions={[
            { label: 'A', text: 'Option A' },
            { label: 'B', text: 'Option B' },
          ]}
        />,
      );

      const appShell = container.querySelector('.app-shell');
      const choiceLayer = document.body.querySelector('body > .compact-chat-choice-anchor');
      expect(appShell).not.toBeNull();
      expect(choiceLayer).not.toBeNull();

      Object.defineProperty(appShell!, 'getBoundingClientRect', {
        configurable: true,
        value: () => ({
          x: 0,
          y: 0,
          top: 8,
          left: 8,
          right: 438,
          bottom: 66,
          width: 430,
          height: 58,
          toJSON: () => ({}),
        }),
      });
      Object.defineProperty(choiceLayer!, 'getBoundingClientRect', {
        configurable: true,
        value: () => ({
          x: 0,
          y: 0,
          top: 0,
          left: 0,
          right: 420,
          bottom: 112,
          width: 420,
          height: 112,
          toJSON: () => ({}),
        }),
      });
      Object.defineProperty(choiceLayer!, 'scrollHeight', {
        configurable: true,
        value: 112,
      });

      fireEvent(window, new Event('resize'));

      await waitFor(() => {
        expect(choiceLayer).toHaveAttribute('data-compact-choice-placement', 'below');
      });
    } finally {
      Object.defineProperty(window, 'innerHeight', {
        configurable: true,
        value: originalInnerHeight,
      });
      desktopWindow.__nekoDesktopCompactLayout = originalDesktopLayout;
    }
  });

  it('places desktop compact options above only when the screen work area below the surface is insufficient', async () => {
    const originalInnerHeight = window.innerHeight;
    const desktopWindow = window as typeof window & { __nekoDesktopCompactLayout?: unknown };
    const originalDesktopLayout = desktopWindow.__nekoDesktopCompactLayout;
    Object.defineProperty(window, 'innerHeight', {
      configurable: true,
      value: 74,
    });
    desktopWindow.__nekoDesktopCompactLayout = {
      windowBounds: { x: 1043, y: 1320, width: 446, height: 74 },
      workArea: { x: 0, y: 0, width: 1440, height: 1400 },
    };

    try {
      const { container } = render(
        <App
          chatSurfaceMode="compact"
          galgameModeEnabled
          galgameOptions={[
            { label: 'A', text: 'Option A' },
            { label: 'B', text: 'Option B' },
          ]}
        />,
      );

      const appShell = container.querySelector('.app-shell');
      const choiceLayer = document.body.querySelector('body > .compact-chat-choice-anchor');
      expect(appShell).not.toBeNull();
      expect(choiceLayer).not.toBeNull();

      Object.defineProperty(appShell!, 'getBoundingClientRect', {
        configurable: true,
        value: () => ({
          x: 0,
          y: 0,
          top: 8,
          left: 8,
          right: 438,
          bottom: 66,
          width: 430,
          height: 58,
          toJSON: () => ({}),
        }),
      });
      Object.defineProperty(choiceLayer!, 'getBoundingClientRect', {
        configurable: true,
        value: () => ({
          x: 0,
          y: 0,
          top: 0,
          left: 0,
          right: 420,
          bottom: 112,
          width: 420,
          height: 112,
          toJSON: () => ({}),
        }),
      });
      Object.defineProperty(choiceLayer!, 'scrollHeight', {
        configurable: true,
        value: 112,
      });

      fireEvent(window, new Event('resize'));

      await waitFor(() => {
        expect(choiceLayer).toHaveAttribute('data-compact-choice-placement', 'above');
      });
    } finally {
      Object.defineProperty(window, 'innerHeight', {
        configurable: true,
        value: originalInnerHeight,
      });
      desktopWindow.__nekoDesktopCompactLayout = originalDesktopLayout;
    }
  });

  it('budgets the visit bar when choosing and constraining compact options', async () => {
    const desktopWindow = window as typeof window & { __nekoDesktopCompactLayout?: unknown };
    const originalDesktopLayout = desktopWindow.__nekoDesktopCompactLayout;
    desktopWindow.__nekoDesktopCompactLayout = {
      windowBounds: { x: 0, y: 0, width: 500, height: 400 },
      workArea: { x: 0, y: 0, width: 500, height: 400 },
    };

    try {
      const { container } = render(
        <App
          chatSurfaceMode="compact"
          galgameModeEnabled
          galgameOptions={[
            { label: 'A', text: 'Option A' },
            { label: 'B', text: 'Option B' },
          ]}
          visitBar={{ tone: 'active', badge: '小白 在做客', actions: [{ id: 'recall', label: '送客' }] }}
        />,
      );

      const shell = container.querySelector('.compact-chat-surface-shell');
      const choiceLayer = document.body.querySelector<HTMLElement>('body > .compact-chat-choice-anchor');
      expect(shell).not.toBeNull();
      expect(choiceLayer).not.toBeNull();
      Object.defineProperty(shell!, 'getBoundingClientRect', {
        configurable: true,
        value: () => ({
          x: 0,
          y: 180,
          top: 180,
          left: 0,
          right: 420,
          bottom: 300,
          width: 420,
          height: 120,
          toJSON: () => ({}),
        }),
      });
      Object.defineProperty(choiceLayer!, 'getBoundingClientRect', {
        configurable: true,
        value: () => ({
          x: 0,
          y: 0,
          top: 0,
          left: 0,
          right: 420,
          bottom: 100,
          width: 420,
          height: 100,
          toJSON: () => ({}),
        }),
      });
      Object.defineProperty(choiceLayer!, 'scrollHeight', { configurable: true, value: 100 });
      document.documentElement.style.setProperty('--compact-visit-layer-reserved-block-size', '90px');

      fireEvent(window, new Event('resize'));

      await waitFor(() => {
        expect(choiceLayer).toHaveAttribute('data-compact-choice-placement', 'below');
        expect(choiceLayer!.style.getPropertyValue('--compact-choice-available-block-size')).toBe('84px');
      });
    } finally {
      document.documentElement.style.removeProperty('--compact-visit-layer-reserved-block-size');
      desktopWindow.__nekoDesktopCompactLayout = originalDesktopLayout;
    }
  });

  it('updates compact choice surface vars before applying forced desktop placement', async () => {
    const desktopWindow = window as typeof window & { __nekoDesktopCompactLayout?: unknown };
    const originalDesktopLayout = desktopWindow.__nekoDesktopCompactLayout;
    desktopWindow.__nekoDesktopCompactLayout = {
      compactChoicePlacement: 'above',
    };

    try {
      const { container } = render(
        <App
          chatSurfaceMode="compact"
          galgameModeEnabled
          galgameOptions={[
            { label: 'A', text: 'Option A' },
            { label: 'B', text: 'Option B' },
          ]}
        />,
      );

      const shell = container.querySelector('.compact-chat-surface-shell');
      const choiceLayer = document.body.querySelector<HTMLElement>('body > .compact-chat-choice-anchor');
      expect(shell).not.toBeNull();
      expect(choiceLayer).not.toBeNull();

      Object.defineProperty(shell!, 'getBoundingClientRect', {
        configurable: true,
        value: () => ({
          x: 0,
          y: 0,
          top: 72,
          left: 18,
          right: 448,
          bottom: 154,
          width: 430,
          height: 82,
          toJSON: () => ({}),
        }),
      });

      fireEvent(window, new Event('resize'));

      await waitFor(() => {
        expect(choiceLayer).toHaveAttribute('data-compact-choice-placement', 'above');
        expect(choiceLayer).toHaveStyle({
          '--compact-choice-surface-top': '72px',
          '--compact-choice-surface-left': '18px',
          '--compact-choice-surface-width': '430px',
          '--compact-choice-surface-height': '82px',
        });
        // 壳指定放上方时，历史也要整体让到选项上面（和自己判断放上方时一样写预留量）
        expect(document.documentElement.style.getPropertyValue('--compact-choice-above-reserve')).toMatch(/^\d+px$/);
        expect(document.documentElement.style.getPropertyValue('--compact-choice-above-reserve')).not.toBe('0px');
      });
    } finally {
      desktopWindow.__nekoDesktopCompactLayout = originalDesktopLayout;
      document.documentElement.style.removeProperty('--compact-choice-above-reserve');
    }
  });

  it('syncs compact choice surface vars immediately from desktop layout events', async () => {
    const desktopWindow = window as typeof window & { __nekoDesktopCompactLayout?: unknown };
    const originalDesktopLayout = desktopWindow.__nekoDesktopCompactLayout;
    let unmount: (() => void) | null = null;
    let restoreShellRect: (() => void) | null = null;

    try {
      const rendered = render(
        <App
          chatSurfaceMode="compact"
          galgameModeEnabled
          galgameOptions={[
            { label: 'A', text: 'Option A' },
            { label: 'B', text: 'Option B' },
          ]}
        />,
      );
      const { container } = rendered;
      unmount = rendered.unmount;

      const shell = container.querySelector('.compact-chat-surface-shell');
      const choiceLayer = document.body.querySelector<HTMLElement>('body > .compact-chat-choice-anchor');
      expect(shell).not.toBeNull();
      expect(choiceLayer).not.toBeNull();

      const originalShellRect = shell!.getBoundingClientRect;
      restoreShellRect = () => {
        Object.defineProperty(shell!, 'getBoundingClientRect', {
          configurable: true,
          value: originalShellRect,
        });
      };
      Object.defineProperty(shell!, 'getBoundingClientRect', {
        configurable: true,
        value: () => ({
          x: 0,
          y: 0,
          top: 72,
          left: 18,
          right: 448,
          bottom: 154,
          width: 430,
          height: 82,
          toJSON: () => ({}),
        }),
      });

      const nextLayout = {
        compactChoicePlacement: 'below',
        surface: {
          left: 120,
          top: 260,
          width: 388,
          height: 64,
        },
        windowBounds: { x: 200, y: 100, width: 900, height: 700 },
        workArea: { x: 0, y: 0, width: 1440, height: 900 },
      };
      desktopWindow.__nekoDesktopCompactLayout = nextLayout;

      window.dispatchEvent(new CustomEvent('neko:desktop-compact-layout-change', {
        detail: nextLayout,
      }));

      expect(choiceLayer).toHaveStyle({
        '--compact-choice-surface-left': '120px',
        '--compact-choice-surface-top': '260px',
        '--compact-choice-surface-width': '388px',
        '--compact-choice-surface-height': '64px',
      });
      await waitFor(() => {
        expect(choiceLayer).toHaveStyle({
          '--compact-choice-surface-left': '120px',
          '--compact-choice-surface-top': '260px',
          '--compact-choice-surface-width': '388px',
          '--compact-choice-surface-height': '64px',
        });
      });
    } finally {
      restoreShellRect?.();
      unmount?.();
      desktopWindow.__nekoDesktopCompactLayout = originalDesktopLayout;
    }
  });

  it('repositions compact galgame options when the compact surface moves after opening', async () => {
    const originalInnerHeight = window.innerHeight;
    Object.defineProperty(window, 'innerHeight', {
      configurable: true,
      value: 900,
    });

    let shellBottom = 360;
    const originalGetBoundingClientRect = HTMLElement.prototype.getBoundingClientRect;
    const getBoundingClientRectSpy = vi
      .spyOn(HTMLElement.prototype, 'getBoundingClientRect')
      .mockImplementation(function mockCompactChoiceRects(this: HTMLElement) {
        if (this.classList.contains('compact-chat-surface-shell')) {
          return {
            x: 0,
            y: shellBottom - 260,
            top: shellBottom - 260,
            left: 0,
            right: 420,
            bottom: shellBottom,
            width: 420,
            height: 260,
            toJSON: () => ({}),
          } as DOMRect;
        }
        if (this.classList.contains('compact-chat-choice-anchor')) {
          return {
            x: 0,
            y: 0,
            top: 0,
            left: 0,
            right: 420,
            bottom: 112,
            width: 420,
            height: 112,
            toJSON: () => ({}),
          } as DOMRect;
        }
        return originalGetBoundingClientRect.call(this);
      });

    try {
      const { container } = render(
        <App
          chatSurfaceMode="compact"
          galgameModeEnabled
          galgameOptions={[
            { label: 'A', text: 'Option A' },
            { label: 'B', text: 'Option B' },
          ]}
        />,
      );

      const shell = container.querySelector('.compact-chat-surface-shell');
      const choiceLayer = document.body.querySelector('body > .compact-chat-choice-anchor');
      expect(shell).not.toBeNull();
      expect(choiceLayer).not.toBeNull();

      Object.defineProperty(choiceLayer!, 'scrollHeight', {
        configurable: true,
        value: 112,
      });

      await waitFor(() => {
        expect(choiceLayer).toHaveAttribute('data-compact-choice-placement', 'below');
      });

      shellBottom = 820;
      await act(async () => {
        window.dispatchEvent(new CustomEvent('neko:compact-surface-layout-change', {
          detail: { left: 0, top: shellBottom - 260, width: 420, height: 260 },
        }));
        await new Promise<void>(resolve => {
          window.requestAnimationFrame(() => resolve());
        });
      });

      await waitFor(() => {
        expect(choiceLayer).toHaveAttribute('data-compact-choice-placement', 'above');
      });
    } finally {
      Object.defineProperty(window, 'innerHeight', {
        configurable: true,
        value: originalInnerHeight,
      });
      getBoundingClientRectSpy.mockRestore();
    }
  });

  it('renders compact input without history or extra controls', () => {
    const message = parseChatMessage({
      id: 'assistant-compact-1',
      role: 'assistant',
      author: 'Neko',
      time: '10:00',
      createdAt: 1,
      blocks: [{ type: 'text', text: '今天想让我陪你做什么呢？' }],
    });
    const { container } = render(<App chatSurfaceMode="compact" compactChatState="input" messages={[message]} />);

    expect(container.querySelector('.compact-chat-stage-body-slot')).toHaveAttribute('data-compact-stage-fallback', 'message-list');
    expect(container.querySelector('.message-list')).toBeNull();
    expect(container.querySelector('.compact-chat-capsule-button')).toBeNull();
    expect(container.querySelector('[data-compact-geometry-part="inputBody"]')).not.toBeNull();
    expect(screen.getByPlaceholderText('Type a message...')).toBeInTheDocument();
    expect(container.querySelector('.compact-chat-entry-button')).toBeNull();
    expect(container.querySelector('.compact-chat-tool-btn')).toBeNull();
  });

  it('does not request compact input for an already-input compact surface', () => {
    const onCompactChatStateChange = vi.fn();
    const message = parseChatMessage({
      id: 'assistant-compact-2',
      role: 'assistant',
      author: 'Neko',
      time: '10:00',
      createdAt: 1,
      blocks: [{ type: 'text', text: '可以先说一句你今天想做什么' }],
    });

    render(
      <App
        chatSurfaceMode="compact"
        compactChatState="input"
        messages={[message]}
        onCompactChatStateChange={onCompactChatStateChange}
      />,
    );

    expect(screen.getByPlaceholderText('Type a message...')).toBeInTheDocument();

    expect(onCompactChatStateChange).not.toHaveBeenCalledWith('input');
  });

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

  it('focuses the compact textarea immediately after opening input mode', async () => {
    const message = parseChatMessage({
      id: 'assistant-compact-focus',
      role: 'assistant',
      author: 'Neko',
      time: '10:00',
      createdAt: 1,
      blocks: [{ type: 'text', text: '点开就直接输入吧' }],
    });

    function CompactFocusHarness() {
      const [compactChatState, setCompactChatState] = useState<CompactChatState>('input');
      return (
        <App
          chatSurfaceMode="compact"
          compactChatState={compactChatState}
          messages={[message]}
          onCompactChatStateChange={setCompactChatState}
        />
      );
    }

    render(<CompactFocusHarness />);

    const input = await screen.findByPlaceholderText('Type a message...');
    await waitFor(() => {
      expect(input).toHaveFocus();
    });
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
            source: 'visible_gemini_bubble',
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
            source: 'gemini_response_first_chunk',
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
            source: 'gemini_response_first_chunk',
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

      expect(container.querySelector('.compact-chat-capsule-text')?.textContent ?? '').toBe(visibleBeforeFirstSettle);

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

  it('renders compact input as the same surface with one inline action button', () => {
    const { container } = render(<App chatSurfaceMode="compact" compactChatState="input" />);

    expect(container.querySelector('[data-compact-geometry-part="inputBody"]')).not.toBeNull();
    expect(container.querySelector('[data-compact-geometry-part="inputBody"]')).toHaveAttribute('data-compact-geometry-hit-scope', 'children');
    expect(container.querySelector('.composer-input')).toHaveAttribute('data-compact-hit-region-id', 'input:text');
    expect(container.querySelector('.composer-input')).toHaveAttribute('data-compact-hit-region-kind', 'input-text');
    expect(container.querySelector('.compact-chat-minimize-ball')).toHaveAttribute('data-compact-hit-region-id', 'input:minimize');
    expect(container.querySelector('.compact-chat-minimize-ball')).toHaveAttribute('data-compact-hit-region-kind', 'input-minimize');
    expect(container.querySelector('.compact-input-tool-toggle')).toHaveAttribute('data-compact-hit-region-id', 'input:tool-toggle');
    expect(container.querySelector('.compact-input-tool-toggle')).toHaveAttribute('data-compact-hit-region-kind', 'input-tool-toggle');
    expect(container.querySelector('.compact-chat-capsule-button')).toBeNull();
    expect(container.querySelector('.composer-bottom-bar')).toBeNull();
    expect(container.querySelectorAll('.send-button-circle')).toHaveLength(1);
    const actionButton = screen.getByRole('button', { name: '更多工具' });
    expect(actionButton).toBeInTheDocument();
    // 右边圆钮是同一颗钮在加号、叉、肉垫之间变（画出来的，不用图片）
    expect(actionButton).toHaveAttribute('data-face', 'plus');
    expect(actionButton.querySelector('img')).toBeNull();
    expect(actionButton.querySelector('.compact-orb-paw')).not.toBeNull();
  });

  it('exposes compact capsule inline tool regions before entering input state', () => {
    const { container } = render(<App chatSurfaceMode="compact" compactChatState="default" />);

    expect(container.querySelector('[data-compact-geometry-part="capsuleBody"]')).not.toBeNull();
    expect(container.querySelector('[data-compact-geometry-part="capsuleBody"]')).toHaveAttribute('data-compact-geometry-hit-scope', 'children');
    expect(container.querySelector('.compact-chat-capsule-button')).toHaveAttribute('data-compact-hit-region-id', 'capsule:text');
    expect(container.querySelector('.compact-chat-capsule-button')).toHaveAttribute('data-compact-hit-region-kind', 'capsule-text');
    expect(container.querySelector('.compact-input-tool-toggle')).toHaveAttribute('data-compact-hit-region-id', 'input:tool-toggle');
    expect(container.querySelector('.compact-input-tool-toggle')).toHaveAttribute('data-compact-hit-region-kind', 'input-tool-toggle');
  });

  it('keeps the compact chat surface visible while voice mode hides the composer input', () => {
    const { container } = render(
      <App chatSurfaceMode="compact" compactChatState="input" composerHidden />,
    );

    expect(container.querySelector('.composer-panel')).not.toHaveStyle({ display: 'none' });
    expect(container.querySelector('.compact-chat-surface-shell')).not.toBeNull();
    expect(container.querySelector('.compact-chat-surface-frame')).toHaveAttribute('data-compact-geometry-item', 'capsule');
    expect(container.querySelector('.composer-input')).toBeNull();
    expect(container.querySelector('.compact-chat-capsule-text')).toHaveTextContent(DEFAULT_CHAT_COMPANION_EMPTY_STATE_FALLBACK);
  });

  it('does not expose compact galgame choices while voice mode hides the composer', () => {
    const onGalgameOptionSelect = vi.fn();
    const { container } = render(
      <App
        chatSurfaceMode="compact"
        compactChatState="options"
        composerHidden
        galgameModeEnabled
        galgameOptions={[
          { label: 'A', text: '语音模式下不应该点到这个选项' },
          { label: 'B', text: '这个也不应该出现' },
        ]}
        onGalgameOptionSelect={onGalgameOptionSelect}
      />,
    );

    expect(container.querySelector('.compact-chat-surface-shell')).not.toBeNull();
    expect(container.querySelector('.app-shell')).toHaveAttribute('data-compact-chat-state', 'default');
    expect(container.querySelector('.composer-galgame-slot')).toBeNull();
    expect(container.querySelector('.composer-galgame-option')).toBeNull();
    expect(onGalgameOptionSelect).not.toHaveBeenCalled();
  });

  it('does not request compact input when the compact capsule is clicked in voice mode', () => {
    const onCompactChatStateChange = vi.fn();
    const message = parseChatMessage({
      id: 'assistant-compact-voice-no-input-entry',
      role: 'assistant',
      author: 'Neko',
      time: '10:00',
      createdAt: 1,
      blocks: [{ type: 'text', text: '语音模式下不能进入输入态。' }],
      status: 'sent',
    });
    const { container } = render(
      <App
        chatSurfaceMode="compact"
        composerHidden
        messages={[message]}
        onCompactChatStateChange={onCompactChatStateChange}
      />,
    );

    const capsule = container.querySelector('.compact-chat-capsule-button');
    expect(container.querySelector('.compact-chat-capsule-text')).toHaveTextContent(DEFAULT_CHAT_COMPANION_EMPTY_STATE_FALLBACK);
    expect(capsule).toHaveAttribute('aria-label', DEFAULT_CHAT_COMPANION_EMPTY_STATE_FALLBACK);
    fireEvent.click(capsule as Element);

    expect(container.querySelector('.app-shell')).toHaveAttribute('data-compact-chat-state', 'default');
    expect(container.querySelector('.composer-input')).toBeNull();
    expect(container.querySelector('.compact-input-tool-drawer')).not.toHaveAttribute('data-compact-input-tool-drawer-open', 'true');
    expect(onCompactChatStateChange).not.toHaveBeenCalled();
  });

  it('opens compact input tools from the subtitle capsule without entering input state', () => {
    const onCompactChatStateChange = vi.fn();
    const { container } = render(
      <App
        chatSurfaceMode="compact"
        compactChatState="default"
        onCompactChatStateChange={onCompactChatStateChange}
      />,
    );

    fireEvent.click(screen.getByRole('button', { name: '更多工具' }));

    expect(container.querySelector('.app-shell')).toHaveAttribute('data-compact-chat-state', 'default');
    expect(document.body.querySelector('.compact-input-tool-drawer')).toHaveAttribute('data-compact-input-tool-drawer-open', 'true');
    expect(onCompactChatStateChange).not.toHaveBeenCalledWith('input');
  });

  it('opens compact input tools from the same right-side button without submitting', () => {
    const onComposerSubmit = vi.fn();
    const { container } = render(
      <App
        chatSurfaceMode="compact"
        compactChatState="input"
        onComposerSubmit={onComposerSubmit}
      />,
    );

    const actionButton = screen.getByRole('button', { name: '更多工具' });
    // 这一串是聊天条的一部分，不是弹出层：圆钮没有 aria-haspopup（桌面壳只对带它的圆钮做悬停打开）
    expect(actionButton).not.toHaveAttribute('aria-haspopup');
    expect(actionButton).toHaveAttribute('aria-expanded', 'false');
    expect(actionButton).toHaveAttribute('data-face', 'plus');
    fireEvent.click(actionButton);

    const drawer = container.querySelector('.compact-input-tool-drawer') as HTMLElement;
    const shell = container.querySelector('.compact-chat-surface-shell') as HTMLElement;
    const frame = container.querySelector('.compact-chat-surface-frame');
    const appShell = container.querySelector('.app-shell');
    expect(onComposerSubmit).not.toHaveBeenCalled();
    expect(drawer).not.toBeNull();
    expect(drawer).toHaveAttribute('data-compact-input-tool-drawer-open', 'true');
    // 圆钮的 aria-controls 指得到这一串
    expect(drawer.id).toBe(actionButton.getAttribute('aria-controls'));
    // 挂在玻璃外面、外框里面：跟着条一起走，玻璃不长高
    expect(frame?.contains(drawer)).toBe(false);
    expect(shell.contains(drawer)).toBe(true);
    expect(shell.style.getPropertyValue('--compact-frame-h')).toBe('54px');
    expect(shell).not.toHaveAttribute('data-compact-tall');
    // 自己报一组几何：外面那个框只撑桌面窗口的大小，能点的是里面每颗圆钮。
    // 不能带 data-compact-geometry-item：壳给触屏画输入区域时会把带它的元素整块算进去，空隙就点不穿了
    expect(drawer).toHaveAttribute('data-compact-geometry-owner', 'surface');
    expect(drawer).toHaveAttribute('data-compact-geometry-group', 'toolHangers');
    expect(drawer).toHaveAttribute('data-compact-geometry-hit-scope', 'children');
    expect(drawer).not.toHaveAttribute('data-compact-geometry-item');
    expect(drawer).not.toHaveAttribute('data-compact-hit-region');
    expect(container.querySelector('.compact-input-tool-fan')).toBeNull();
    expect(shell).toHaveAttribute('data-compact-tool-layer-open', 'true');
    expect(appShell).toHaveAttribute('data-compact-tool-layer-open', 'true');
    expect(actionButton).toHaveAttribute('data-face', 'close');
    expect(actionButton).toHaveAttribute('aria-expanded', 'true');
    expect(drawer.querySelectorAll('.compact-input-tool-cell[tabindex="0"]')).toHaveLength(6);
    expect(drawer.querySelectorAll('[data-compact-tool-wheel-slot]')).toHaveLength(0);
    expect(container.querySelectorAll('.send-button-circle')).toHaveLength(1);
  });

  it('gives every hanging button a line icon, a short name tag and the full accessible name', () => {
    seedToolbar(['screenshot', 'import', 'jukebox', 'galgame', 'translate', 'export', 'lollipop', 'fist', 'hammer', 'rps']);
    const { container } = render(
      <App
        chatSurfaceMode="compact"
        compactChatState="input"
        importImageButtonLabel="Import test label"
        screenshotButtonLabel="Screenshot test label"
        translateButtonLabel="Translate test label"
        galgameToggleButtonLabel="Galgame test label"
      />,
    );

    fireEvent.click(screen.getByRole('button', { name: '更多工具' }));

    const drawer = container.querySelector('.compact-input-tool-drawer');
    expect(drawer).toHaveAttribute('data-compact-input-tool-drawer-open', 'true');
    // 名字牌用短名（chat.toolDrawer* 文案），鼠标停上去、焦点走到才出；读屏用宿主给的完整说明
    const expected = [
      ['screenshot', 'Screenshot', 'Screenshot test label', 'screenshot'],
      ['import', 'Image', 'Import test label', 'image-add'],
      ['jukebox', 'Music', 'Jukebox', 'music'],
      ['galgame', 'Ideas', 'Galgame test label', 'choices'],
      ['translate', 'Translate', 'Translate test label', 'translate'],
      ['export', 'Export', 'Export conversation history', 'export'],
      ['lollipop', '棒棒糖', '棒棒糖', 'lollipop'],
      ['fist', '猫爪', '猫爪', 'paw'],
      ['hammer', '锤子', '锤子', 'hammer'],
      ['rps', '猜拳', '猜拳', 'rps'],
    ];
    expected.forEach(([toolId, visible, ariaLabel, icon]) => {
      const cell = drawer?.querySelector(`.compact-input-tool-cell[data-compact-tool-id="${toolId}"]`) as HTMLElement;
      expect(cell).not.toBeNull();
      expect(cell).not.toHaveAttribute('title');
      expect(cell).toHaveAttribute('aria-label', ariaLabel);
      expect(cell.querySelector('svg.nk-icon')).toHaveAttribute('data-nk-icon', icon);
      expect(cell.querySelector('img')).toBeNull();
      fireEvent.pointerOver(cell, { pointerType: 'mouse' });
      expect(container.querySelector('.compact-tool-tag')).toHaveTextContent(visible);
      fireEvent.pointerOut(cell, { pointerType: 'mouse', relatedTarget: document.body });
      expect(container.querySelector('.compact-tool-tag')).toBeNull();
    });
  });

  it('keeps the star of the round button inside the outline of the bar', () => {
    const css = compactChatStyles.replace(/\/\*[\s\S]*?\*\//g, '');
    // 圆钮离外框 6px、和圆角同心：星放在圆钮的盒子里面（不是往外伸 5px），两个尖才不会戳出外框
    const star = css.match(/\n\.compact-orb-star\s*\{([^}]*)\}/)?.[1] ?? '';
    const offset = (name: string) => Number(new RegExp(`\\b${name}:\\s*(-?[\\d.]+)px;`).exec(star)?.[1] ?? NaN);
    expect(offset('top')).toBeGreaterThanOrEqual(0);
    expect(offset('right')).toBeGreaterThanOrEqual(0);
  });

  it('puts the typed line on the same centre line as the ball and the round button', () => {
    const css = compactChatStyles.replace(/\/\*[\s\S]*?\*\//g, '');
    const rule = (selector: string) => css.match(new RegExp(`\\n${selector.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')}\\s*\\{([^}]*)\\}`))?.[1] ?? '';
    // 球、圆钮、小加号都按「减掉外框的描边」摆；打字框和点进去打字的那一块也得这样，不然高一个描边
    const viaStroke = /bottom:\s*calc\(var\(--compact-down\)(?: \+ [^;]*?)? - var\(--nk-stroke\)\);/;
    expect(rule('.compact-chat-minimize-ball')).toMatch(viaStroke);
    expect(rule('.compact-chat-surface-frame .send-button-circle.compact-input-tool-toggle')).toMatch(viaStroke);
    expect(rule('.compact-chat-surface-shell > .compact-chat-surface-frame .composer-input')).toMatch(viaStroke);
    expect(rule('.compact-chat-capsule-button')).toMatch(viaStroke);
  });

  it('keeps the top of an overflowing draft clear of the history handle', () => {
    const css = compactChatStyles.replace(/\/\*[\s\S]*?\*\//g, '');
    const rule = (selector: string) => css.match(new RegExp(`\\n${selector.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')}\\s*\\{([^}]*)\\}`))?.[1] ?? '';
    // 字多到在里面滚：上沿让出把手的位置（13px 以上不显字），往下 5px 渐显，滚到底时 16px 起的第一整行不被切
    const scrolled = rule('.compact-chat-surface-shell > .compact-chat-surface-frame .composer-input[data-scroll-top]');
    expect(scrolled).toMatch(/--compact-mask-t:\s*13px;/);
    expect(scrolled).toMatch(/--compact-mask-t-fade:\s*5px;/);
    expect(rule('.compact-chat-surface-shell > .compact-chat-surface-frame .composer-input')).toContain('var(--compact-mask-t-fade, 10px)');
  });

  it('keeps the placeholder on the font size of the bar, not on fractions of a pixel', () => {
    const css = compactChatStyles.replace(/\/\*[\s\S]*?\*\//g, '');
    const rule = (selector: string) => css.match(new RegExp(`\\n${selector.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')}\\s*\\{([^}]*)\\}`))?.[1] ?? '';
    // 占位字（这里是透明的）跟打的字一个字号。别处给它的 0.85em 算出来不是整数
    expect(rule('.compact-chat-surface-shell > .compact-chat-surface-frame .composer-input::placeholder')).toMatch(/font-size:\s*1em !important;/);
  });

  it('opens compact avatar tool manager near the edit button and supports header dragging', async () => {
    const originalInnerWidth = window.innerWidth;
    const originalInnerHeight = window.innerHeight;
    Object.defineProperty(window, 'innerWidth', { configurable: true, value: 1024 });
    Object.defineProperty(window, 'innerHeight', { configurable: true, value: 768 });

    try {
      render(<App chatSurfaceMode="compact" compactChatState="input" />);

      await openCompactInputTools();
      const editButton = enterArrange();
      Object.defineProperty(editButton, 'getBoundingClientRect', {
        configurable: true,
        value: () => ({
          left: 700,
          top: 600,
          right: 746,
          bottom: 646,
          width: 46,
          height: 46,
          x: 700,
          y: 600,
          toJSON: () => ({}),
        }),
      });

      fireEvent.click(editButton);

      const dialog = screen.getByRole('dialog', { name: 'Manage tools' });
      expect(dialog).toHaveClass('is-positioned');
      expect(dialog).toHaveStyle({
        '--avatar-tool-manager-left': '286px',
        '--avatar-tool-manager-top': '12px',
      });
      // 摆哪几个在条上直接整理：这里没有槽位、不列内置道具、没有「保存」，只剩改自己做的和新做一个
      expect(dialog.querySelectorAll('.avatar-tool-manager-slot')).toHaveLength(0);
      expect(dialog.querySelector('[data-avatar-tool-library-id]')).toBeNull();
      expect(screen.queryByRole('button', { name: 'Save changes' })).toBeNull();
      expect(dialog.querySelector('[data-avatar-tool-create]')).not.toBeNull();

      const header = dialog.querySelector('.avatar-tool-manager-header') as HTMLElement;
      expect(header).not.toBeNull();
      fireEvent.pointerDown(header, {
        pointerId: 31,
        pointerType: 'mouse',
        button: 0,
        buttons: 1,
        clientX: 500,
        clientY: 200,
      });
      fireEvent.pointerMove(header, {
        pointerId: 31,
        pointerType: 'mouse',
        buttons: 1,
        clientX: 530,
        clientY: 230,
      });

      await waitFor(() => {
        expect(dialog).toHaveClass('is-dragging');
        expect(dialog).toHaveStyle({
          '--avatar-tool-manager-left': '316px',
          '--avatar-tool-manager-top': '42px',
        });
      });

      fireEvent.pointerUp(header, {
        pointerId: 31,
        pointerType: 'mouse',
        button: 0,
        clientX: 530,
        clientY: 230,
      });
      expect(dialog).not.toHaveClass('is-dragging');
    } finally {
      Object.defineProperty(window, 'innerWidth', { configurable: true, value: originalInnerWidth });
      Object.defineProperty(window, 'innerHeight', { configurable: true, value: originalInnerHeight });
    }
  });

  it('uses the same expanded avatar tool editor from the full chat surface', async () => {
    const fetchMock = vi.fn().mockResolvedValue(new Response(JSON.stringify({
      ok: true,
      items: [],
      limits: {
        maxTools: 64,
        maxNameChars: 20,
        maxMeaningChars: 100,
        maxChangeImages: 16,
        maxImages: 17,
        maxInteractions: 16,
        maxLinks: 32,
        maxDelayMs: 600000,
        maxImageBytes: 8_388_608,
        maxImagePixels: 16_000_000,
        maxAudioBytes: 5_242_880,
        maxAudioDurationMs: 10_000,
        maxTotalBytes: 268_435_456,
      },
    }), { status: 200, headers: { 'Content-Type': 'application/json' } }));
    vi.stubGlobal('fetch', fetchMock);

    try {
      render(<App chatSurfaceMode="full" />);
      await waitFor(() => expect(fetchMock).toHaveBeenCalled());

      fireEvent.click(screen.getByRole('button', { name: 'Emoji' }));
      fireEvent.click(screen.getByRole('button', { name: 'Edit quick tools' }));
      const createButton = screen.getByRole('button', { name: 'Create tool' });
      await waitFor(() => expect(createButton).not.toBeDisabled());
      fireEvent.click(createButton);

      const workspace = screen.getByRole('dialog', { name: 'Create custom tool' });
      expect(workspace).toHaveClass('avatar-tool-editor-workspace');
      expect(workspace.querySelector('.react-flow')).not.toBeNull();
      expect(screen.queryByRole('dialog', { name: 'Manage tools' })).toBeNull();

      fireEvent.click(screen.getByRole('button', { name: 'Back' }));

      expect(screen.getByRole('dialog', { name: 'Manage tools' })).toBeInTheDocument();
      expect(document.activeElement).toBe(screen.getByRole('button', { name: 'Create tool' }));
    } finally {
      vi.unstubAllGlobals();
    }
  });

  // 编辑器窗口只 postMessage 给自己的 opener；删除还要详情接口明确回 tool_not_found 才算数。
  // 列表请求一律失败，槽位对账不介入，只看编辑器结果这一条路径。
  const deliverEditorDeletedResult = (localToolId: string) => {
    const frame = document.createElement('iframe');
    document.body.appendChild(frame);
    const editor = frame.contentWindow!;
    (editor as unknown as { opener: Window }).opener = window;
    fireEvent(window, new MessageEvent('message', {
      origin: window.location.origin,
      source: editor,
      data: {
        type: 'neko:avatar-tool-editor-result',
        action: 'deleted',
        toolId: localToolId,
      },
    }));
  };
  const stubDeletedToolFetch = (localToolId: string, detailErrorCode = 'tool_not_found') => {
    vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL) => {
      if (String(input).endsWith(`/api/avatar-tools/${localToolId}`)) {
        return new Response(JSON.stringify({ ok: false, error_code: detailErrorCode }), {
          status: 404,
          headers: { 'Content-Type': 'application/json' },
        });
      }
      throw new Error('offline');
    }));
  };

  it('restores the management dialog after a standalone editor result and clears a deleted slot', async () => {
    const localToolId = 'local-12345678-1234-4123-8123-123456789abc';
    window.localStorage.setItem(ACTIVE_AVATAR_TOOLS_STORAGE_KEYS.full, JSON.stringify([localToolId, 'fist']));
    stubDeletedToolFetch(localToolId);
    try {
      render(<App chatSurfaceMode="full" />);

      expect(screen.queryByRole('dialog', { name: 'Manage tools' })).toBeNull();
      deliverEditorDeletedResult(localToolId);

      expect(await screen.findByRole('dialog', { name: 'Manage tools' })).toBeInTheDocument();
      await waitFor(() => expect(
        JSON.parse(window.localStorage.getItem(ACTIVE_AVATAR_TOOLS_STORAGE_KEYS.full) || '[]'),
      ).toEqual(['fist']));
    } finally {
      vi.unstubAllGlobals();
    }
  });

  it('keeps a slot when the editor reports a deletion the server does not confirm', async () => {
    const localToolId = 'local-12345678-1234-4123-8123-123456789abc';
    const stored = JSON.stringify([localToolId, 'fist']);
    window.localStorage.setItem(ACTIVE_AVATAR_TOOLS_STORAGE_KEYS.full, stored);
    stubDeletedToolFetch(localToolId, 'record_invalid');
    try {
      render(<App chatSurfaceMode="full" />);
      deliverEditorDeletedResult(localToolId);

      expect(await screen.findByRole('dialog', { name: 'Manage tools' })).toBeInTheDocument();
      await waitFor(() => expect(fetch).toHaveBeenCalledWith(
        `/api/avatar-tools/${localToolId}`,
        expect.anything(),
      ));
      await act(async () => { await new Promise(resolve => setTimeout(resolve, 0)); });
      expect(window.localStorage.getItem(ACTIVE_AVATAR_TOOLS_STORAGE_KEYS.full)).toBe(stored);
    } finally {
      vi.unstubAllGlobals();
    }
  });

  it.each(['compact', 'full'] as const)(
    'keeps the %s management dialog closed for a standalone editor result in cat local text mode',
    async (chatSurfaceMode) => {
      const localToolId = 'local-12345678-1234-4123-8123-123456789abc';
      const storageKey = ACTIVE_AVATAR_TOOLS_STORAGE_KEYS[chatSurfaceMode];
      window.localStorage.setItem(storageKey, JSON.stringify([localToolId, 'fist']));
      stubDeletedToolFetch(localToolId);
      try {
        const { rerender } = render(<App chatSurfaceMode={chatSurfaceMode} compactChatState="input" catLocalTextOnly />);

        deliverEditorDeletedResult(localToolId);

        await waitFor(() => expect(JSON.parse(window.localStorage.getItem(storageKey) || '[]')).toEqual(['fist']));
        expect(screen.queryByRole('dialog', { name: 'Manage tools' })).toBeNull();

        // Leaving the mode must not surface a dialog the hidden result queued up.
        rerender(<App chatSurfaceMode={chatSurfaceMode} compactChatState="input" />);
        expect(screen.queryByRole('dialog', { name: 'Manage tools' })).toBeNull();
      } finally {
        vi.unstubAllGlobals();
      }
    },
  );

  it('hangs up translate for people who left it on, and keeps it there after it is switched off', async () => {
    const { rerender } = renderInputApp({ chatSurfaceMode: 'compact', translateEnabled: true });
    await openCompactInputTools();
    expect(shownToolIds()).toEqual(['screenshot', 'import', 'jukebox', 'galgame', 'lollipop', 'fist', 'translate']);
    rerender(<App chatSurfaceMode="compact" compactChatState="input" translateEnabled={false} />);
    // 在手底下关掉的：那一颗不跟着没了，还能再打开
    expect(shownToolIds()).toContain('translate');
    // 没动过手就不写盘：以后默认换了，没摆过的人跟着换
    expect(readToolbar()).toBeNull();
  });

  it('does not push translate back on people who arranged their own buttons without it', async () => {
    seedToolbar(['screenshot', 'fist']);
    renderInputApp({ chatSurfaceMode: 'compact', translateEnabled: true });
    await openCompactInputTools();
    expect(shownToolIds()).toEqual(['screenshot', 'fist']);
  });

  it('switches a tool off when it is taken off the bar while on', async () => {
    seedToolbar(['screenshot', 'translate', 'galgame', 'fist']);
    const onTranslateToggle = vi.fn();
    const onGalgameModeToggle = vi.fn();
    const { container } = renderInputApp({
      chatSurfaceMode: 'compact', translateEnabled: true, galgameModeEnabled: false, onTranslateToggle, onGalgameModeToggle,
    });
    await openCompactInputTools();
    enterArrange();
    const translate = container.querySelector('.compact-input-tool-drawer [data-compact-tool-id="translate"]') as HTMLButtonElement;
    fireEvent.keyDown(translate, { key: 'Delete' });
    expect(onTranslateToggle).toHaveBeenCalledTimes(1);
    const galgame = container.querySelector('.compact-input-tool-drawer [data-compact-tool-id="galgame"]') as HTMLButtonElement;
    fireEvent.keyDown(galgame, { key: 'Delete' });
    // 本来就关着的不去碰
    expect(onGalgameModeToggle).not.toHaveBeenCalled();
    expect(readToolbar()).toEqual(['screenshot', 'fist']);
  });

  it('lets Compact put up rps from the tray and pick it up', async () => {
    const onAvatarToolStateChange = vi.fn();
    const { container } = render(
      <App
        chatSurfaceMode="compact"
        compactChatState="input"
        onAvatarToolStateChange={onAvatarToolStateChange}
      />,
    );

    await openCompactInputTools();
    expect(shownToolIds()).toEqual(['screenshot', 'import', 'jukebox', 'galgame', 'lollipop', 'fist']);
    enterArrange();
    fireEvent.click(screen.getByRole('button', { name: 'Put up 猜拳' }));
    expect(shownToolIds()).toEqual(['screenshot', 'import', 'jukebox', 'galgame', 'lollipop', 'fist', 'rps']);
    expect(readToolbar()).toEqual(['screenshot', 'import', 'jukebox', 'galgame', 'lollipop', 'fist', 'rps']);

    // 整理时点一下是拿掉，不会拿起来；退出整理以后才是拿起来
    expect(onAvatarToolStateChange).not.toHaveBeenCalledWith(expect.objectContaining({ active: true }));
    fireEvent.click(screen.getByRole('button', { name: 'Done' }));
    fireEvent.click(container.querySelector('[data-avatar-tool-id="rps"]') as HTMLButtonElement);
    await waitFor(() => expect(onAvatarToolStateChange).toHaveBeenLastCalledWith(expect.objectContaining({
      active: true,
      toolId: 'rps',
    })));
    expect(container.querySelector('[data-avatar-tool-id="rps"]')).toHaveAttribute('aria-pressed', 'true');
  });

  it('keeps a temporarily unavailable local slot when the user saves without touching it', async () => {
    const localToolId = 'local-12345678-1234-4123-8123-123456789abc';
    const stored = JSON.stringify([localToolId, 'fist']);
    window.localStorage.setItem(ACTIVE_AVATAR_TOOLS_STORAGE_KEY, stored);
    const fetchMock = vi.fn().mockResolvedValue(new Response(JSON.stringify({
      ok: true,
      items: [],
      limits: {
        maxTools: 64,
        maxNameChars: 20,
        maxMeaningChars: 100,
        maxChangeImages: 16,
        maxImages: 17,
        maxInteractions: 16,
        maxLinks: 32,
        maxDelayMs: 600000,
        maxImageBytes: 8_388_608,
        maxImagePixels: 16_000_000,
        maxAudioBytes: 5_242_880,
        maxAudioDurationMs: 10_000,
        maxTotalBytes: 268_435_456,
      },
    }), { status: 200, headers: { 'Content-Type': 'application/json' } }));
    vi.stubGlobal('fetch', fetchMock);

    try {
      render(<App chatSurfaceMode="full" />);
      await waitFor(() => expect(fetchMock).toHaveBeenCalled());

      fireEvent.click(screen.getByRole('button', { name: 'Emoji' }));
      fireEvent.click(screen.getByRole('button', { name: 'Edit quick tools' }));
      const dialog = await screen.findByRole('dialog', { name: 'Manage tools' });
      // 用户没碰这个槽位，只是保存了一次。旧实现会把草稿按当前可用性 sanitize
      // 一遍，于是一个只是本轮没出现在列表里的道具被永久冲掉。
      fireEvent.click(dialog.querySelector('.avatar-tool-manager-action.primary') as HTMLButtonElement);
      await waitFor(() => expect(screen.queryByRole('dialog', { name: 'Manage tools' })).toBeNull());

      expect(JSON.parse(window.localStorage.getItem(ACTIVE_AVATAR_TOOLS_STORAGE_KEY) || '[]'))
        .toEqual([localToolId, 'fist']);
    } finally {
      vi.unstubAllGlobals();
    }
  });

  it('never rewrites the hanging buttons from the best-effort catalog list', async () => {
    const localToolId = 'local-12345678-1234-4123-8123-123456789abc';
    const stored = JSON.stringify([localToolId, 'fist']);
    window.localStorage.setItem(COMPACT_TOOLBAR_STORAGE_KEY, stored);
    let listCount = 0;
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      if (String(input).endsWith(`/api/avatar-tools/${localToolId}`)) {
        return new Response(JSON.stringify({ ok: false, error_code: 'record_invalid' }), {
          status: 404,
          headers: { 'Content-Type': 'application/json' },
        });
      }
      listCount += 1;
      if (listCount === 1) throw new Error('offline');
      return new Response(JSON.stringify({
        ok: true,
        items: [],
        limits: {
          maxTools: 64,
          maxNameChars: 20,
          maxMeaningChars: 100,
          maxChangeImages: 16,
          maxImages: 17,
          maxInteractions: 16,
          maxLinks: 32,
          maxDelayMs: 600000,
          maxImageBytes: 8_388_608,
          maxImagePixels: 16_000_000,
          maxAudioBytes: 5_242_880,
          maxAudioDurationMs: 10_000,
          maxTotalBytes: 268_435_456,
        },
      }), { status: 200, headers: { 'Content-Type': 'application/json' } });
    });
    vi.stubGlobal('fetch', fetchMock);

    try {
      const { container } = render(<App chatSurfaceMode="compact" compactChatState="input" />);
      await waitFor(() => expect(listCount).toBe(1));
      expect(window.localStorage.getItem(COMPACT_TOOLBAR_STORAGE_KEY)).toBe(stored);

      act(() => window.dispatchEvent(new Event('focus')));
      await waitFor(() => expect(listCount).toBe(2));
      await waitFor(() => expect(fetchMock.mock.calls.some(([input]) => (
        String(input).endsWith(`/api/avatar-tools/${localToolId}`)
      ))).toBe(true));

      // 加载成功后不再画这一颗……
      await openCompactInputTools();
      await waitFor(() => expect(
        container.querySelector(`[data-avatar-tool-id="${localToolId}"]`),
      ).toBeNull());
      // ……对照：内置道具照常渲染，否则上面那条只是「那一串根本没画」的假绿。
      expect(Array.from(container.querySelectorAll<HTMLElement>('[data-avatar-tool-id]'))
        .map(button => button.dataset.avatarToolId)).toEqual(['fist']);

      // localStorage 不回写：list_items 会跳过校验失败的道具，「不在列表里」
      // ≠「道具不存在」。详情明确是 record_invalid 而非 tool_not_found，不能
      // 永久抹掉用户摆上去的。
      expect(window.localStorage.getItem(COMPACT_TOOLBAR_STORAGE_KEY)).toBe(stored);
    } finally {
      vi.unstubAllGlobals();
    }
  });

  it('forgets a hanging local tool only after detail proves the tool was deleted', async () => {
    const localToolId = 'local-12345678-1234-4123-8123-123456789abc';
    const stored = JSON.stringify([localToolId, 'fist']);
    const limits = {
      maxTools: 64,
      maxNameChars: 20,
      maxMeaningChars: 100,
      maxChangeImages: 16,
      maxImages: 17,
      maxInteractions: 16,
      maxLinks: 32,
      maxDelayMs: 600000,
      maxImageBytes: 8_388_608,
      maxImagePixels: 16_000_000,
      maxAudioBytes: 5_242_880,
      maxAudioDurationMs: 10_000,
      maxTotalBytes: 268_435_456,
    };
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.endsWith(`/api/avatar-tools/${localToolId}`)) {
        return new Response(JSON.stringify({ ok: false, error_code: 'tool_not_found' }), {
          status: 404,
          headers: { 'Content-Type': 'application/json' },
        });
      }
      return new Response(JSON.stringify({ ok: true, items: [], limits }), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      });
    });
    window.localStorage.setItem(COMPACT_TOOLBAR_STORAGE_KEY, stored);
    // 没摆过之前它是从以前的快捷道具来的：那边也摘掉，免得每次打开都去核对一遍
    window.localStorage.setItem(ACTIVE_AVATAR_TOOLS_STORAGE_KEY, stored);
    vi.stubGlobal('fetch', fetchMock);

    try {
      render(<App chatSurfaceMode="compact" compactChatState="input" />);

      await waitFor(() => expect(readToolbar()).toEqual(['fist']));
      expect(JSON.parse(window.localStorage.getItem(ACTIVE_AVATAR_TOOLS_STORAGE_KEY) || '[]')).toEqual(['fist']);
      expect(fetchMock.mock.calls.some(([input]) => (
        String(input).endsWith(`/api/avatar-tools/${localToolId}`)
      ))).toBe(true);
    } finally {
      vi.unstubAllGlobals();
    }
  });

  it('deletes a hanging local tool from Compact and takes it off the bar', async () => {
    const localToolId = 'local-12345678-1234-4123-8123-123456789abc';
    const localItem = {
      id: localToolId,
      recordVersion: 2, revision: '2-200',
      name: 'Feather',
      changeMode: 'press-swap',
      defaultUrl: `/user_avatar_tools/${localToolId}/default.png?v=1`,
      changeUrls: [`/user_avatar_tools/${localToolId}/change-000.png?v=1`],
    };
    const limits = {
      maxTools: 64,
      maxNameChars: 20,
      maxMeaningChars: 100,
      maxChangeImages: 16,
      maxImages: 17,
      maxInteractions: 16,
      maxLinks: 32,
      maxDelayMs: 600000,
      maxImageBytes: 8_388_608,
      maxImagePixels: 16_000_000,
      maxAudioBytes: 5_242_880,
      maxAudioDurationMs: 10_000,
      maxTotalBytes: 268_435_456,
    };
    const localDetail = {
      id: localToolId,
      recordVersion: 2, revision: '2-200',
      name: 'Feather',
      changeMode: 'press-swap',
      defaultImage: {
        resource: 'default.png',
        url: localItem.defaultUrl,
      },
      changeItems: [{
        resource: 'change-000.png',
        url: localItem.changeUrls[0],
        meaning: 'The user touches the feather.',
      }],
    };
    let deleted = false;
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (init?.method === 'DELETE') {
        deleted = true;
        return new Response(JSON.stringify({ ok: true, deletedId: localToolId }), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        });
      }
      if (url.endsWith(`/api/avatar-tools/${localToolId}`)) {
        return new Response(JSON.stringify({ ok: true, detail: localDetail, limits }), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        });
      }
      return new Response(JSON.stringify({
        ok: true,
        items: deleted ? [] : [localItem],
        limits,
      }), { status: 200, headers: { 'Content-Type': 'application/json' } });
    });
    const confirm = vi.spyOn(window, 'confirm').mockReturnValue(true);
    const onAvatarToolStateChange = vi.fn();
    (window as Window & { __NEKO_MULTI_WINDOW__?: boolean }).__NEKO_MULTI_WINDOW__ = true;
    window.localStorage.setItem(ACTIVE_AVATAR_TOOLS_STORAGE_KEY, JSON.stringify([localToolId]));
    vi.stubGlobal('fetch', fetchMock);

    try {
      render(
        <App
          chatSurfaceMode="compact"
          compactChatState="input"
          onAvatarToolStateChange={onAvatarToolStateChange}
        />,
      );
      await waitFor(() => expect(fetchMock).toHaveBeenCalled());
      await openCompactInputTools();
      // 以前自己挑过快捷道具的人：他挑的那一个换掉默认的两个
      const feather = await screen.findByRole('button', { name: 'Feather' });
      expect(shownToolIds()).toEqual(['screenshot', 'import', 'jukebox', 'galgame', localToolId]);
      // 自己做的道具没有线描图标，用它自己的图
      expect(feather.querySelector('.compact-tool-photo img')).toHaveAttribute('src', expect.stringContaining(localItem.defaultUrl));
      fireEvent.click(feather);
      await waitFor(() => expect(onAvatarToolStateChange).toHaveBeenLastCalledWith(expect.objectContaining({
        active: true,
        toolId: localToolId,
      })));

      // 进整理就放下手上的道具
      const manage = enterArrange();
      await waitFor(() => expect(onAvatarToolStateChange).toHaveBeenLastCalledWith(expect.objectContaining({
        active: false,
        toolId: null,
      })));
      fireEvent.click(manage);
      await screen.findByRole('dialog', { name: 'Manage tools' });
      fireEvent.click(screen.getByRole('button', { name: 'Edit Feather' }));
      await screen.findByRole('dialog', { name: 'Edit custom tool' });
      fireEvent.click(screen.getByRole('button', { name: 'Delete tool' }));

      await screen.findByRole('dialog', { name: 'Manage tools' });
      await waitFor(() => expect(document.querySelector(`[data-avatar-tool-edit-id="${localToolId}"]`)).toBeNull());
      await waitFor(() => expect(window.localStorage.getItem(ACTIVE_AVATAR_TOOLS_STORAGE_KEY)).toBe('[]'));
      expect(shownToolIds()).toEqual(['screenshot', 'import', 'jukebox', 'galgame']);
      expect(fetchMock.mock.calls.some(([, init]) => init?.method === 'DELETE')).toBe(true);
      expect(confirm).toHaveBeenCalledTimes(1);
    } finally {
      confirm.mockRestore();
      vi.unstubAllGlobals();
      delete (window as Window & { __NEKO_MULTI_WINDOW__?: boolean }).__NEKO_MULTI_WINDOW__;
    }
  });

  it('sizes compact avatar tool manager against the desktop work area when the carrier is small', async () => {
    const originalInnerWidth = window.innerWidth;
    const originalInnerHeight = window.innerHeight;
    const desktopWindow = window as typeof window & {
      __nekoDesktopCompactLayout?: {
        windowBounds: { x: number; y: number; width: number; height: number };
        workArea: { x: number; y: number; width: number; height: number };
      } | null;
    };
    const originalDesktopLayout = desktopWindow.__nekoDesktopCompactLayout;
    const hadElectronChatWindowClass = document.body.classList.contains('electron-chat-window');
    const hadElectronRuntimeClass = document.body.classList.contains('neko-electron-runtime');

    Object.defineProperty(window, 'innerWidth', { configurable: true, value: 393 });
    Object.defineProperty(window, 'innerHeight', { configurable: true, value: 74 });
    document.body.classList.add('electron-chat-window');
    document.body.classList.add('neko-electron-runtime');
    desktopWindow.__nekoDesktopCompactLayout = {
      windowBounds: { x: 976, y: 485, width: 393, height: 74 },
      workArea: { x: 0, y: 0, width: 1706, height: 1066 },
    };

    try {
      render(<App chatSurfaceMode="compact" compactChatState="input" />);

      await openCompactInputTools();
      const editButton = enterArrange();
      Object.defineProperty(editButton, 'getBoundingClientRect', {
        configurable: true,
        value: () => ({
          left: 310,
          top: 20,
          right: 356,
          bottom: 66,
          width: 46,
          height: 46,
          x: 310,
          y: 20,
          toJSON: () => ({}),
        }),
      });

      fireEvent.click(editButton);

      const dialog = screen.getByRole('dialog', { name: 'Manage tools' });
      expect(dialog).toHaveClass('is-positioned');
      expect(dialog).toHaveClass('is-desktop-compact-layout');
      expect(dialog).toHaveAttribute('data-compact-geometry-item', 'avatarToolManager');
      expect(dialog).toHaveStyle({
        '--avatar-tool-manager-left': '-104px',
        '--avatar-tool-manager-top': '-473px',
        '--avatar-tool-manager-width': '460px',
        '--avatar-tool-manager-height': '680px',
      });

      desktopWindow.__nekoDesktopCompactLayout = {
        windowBounds: { x: 0, y: 0, width: 1706, height: 1066 },
        workArea: { x: 0, y: 0, width: 1706, height: 1066 },
      };
      act(() => {
        window.dispatchEvent(new CustomEvent('neko:desktop-compact-layout-change', {
          detail: desktopWindow.__nekoDesktopCompactLayout,
        }));
      });

      await waitFor(() => {
        expect(dialog).toHaveStyle({
          '--avatar-tool-manager-left': '12px',
          '--avatar-tool-manager-top': '12px',
        });
      });
    } finally {
      if (hadElectronChatWindowClass) {
        document.body.classList.add('electron-chat-window');
      } else {
        document.body.classList.remove('electron-chat-window');
      }
      if (hadElectronRuntimeClass) {
        document.body.classList.add('neko-electron-runtime');
      } else {
        document.body.classList.remove('neko-electron-runtime');
      }
      desktopWindow.__nekoDesktopCompactLayout = originalDesktopLayout;
      Object.defineProperty(window, 'innerWidth', { configurable: true, value: originalInnerWidth });
      Object.defineProperty(window, 'innerHeight', { configurable: true, value: originalInnerHeight });
    }
  });

  it('adds the React chat asset version to avatar tool images when provided by the host template', async () => {
    window.__NEKO_REACT_CHAT_ASSET_VERSION__ = 'asset 1';
    const { container } = render(<App chatSurfaceMode="full" />);

    fireEvent.click(screen.getByRole('button', { name: 'Emoji' }));
    const quickImage = container.querySelector('#composer-tool-popover [data-avatar-tool-id="lollipop"] img') as HTMLImageElement;
    expect(quickImage).toHaveAttribute('src', '/static/assets/avatar-tools/lollipop/primary-icon.png?v=asset%201');
    fireEvent.click(screen.getByRole('button', { name: 'Edit quick tools' }));
    const dialog = await screen.findByRole('dialog', { name: 'Manage tools' });
    const managerImage = dialog.querySelector('.avatar-tool-manager-tool-image') as HTMLImageElement;
    expect(managerImage).toHaveAttribute(
      'src',
      '/static/assets/avatar-tools/lollipop/primary-icon.png?v=asset%201',
    );
  });

  it('temporarily restores body pointer events while the avatar tool manager is open', async () => {
    document.body.style.pointerEvents = 'none';
    render(<App chatSurfaceMode="compact" compactChatState="input" />);

    await openCompactInputTools();
    const editButton = enterArrange();
    fireEvent.click(editButton);

    expect(await screen.findByRole('dialog', { name: 'Manage tools' })).toBeInTheDocument();
    expect(document.body.style.pointerEvents).toBe('');

    fireEvent.click(screen.getByRole('button', { name: 'Close' }));
    await waitFor(() => {
      expect(screen.queryByRole('dialog', { name: 'Manage tools' })).toBeNull();
      expect(document.body.style.pointerEvents).toBe('none');
    });
  });

  it('keeps avatar tool manager focus trapped and restores focus to the edit button on close', async () => {
    render(<App chatSurfaceMode="compact" compactChatState="input" />);

    await openCompactInputTools();
    const editButton = enterArrange();
    act(() => editButton.focus());
    expect(editButton).toHaveFocus();
    fireEvent.click(editButton);

    const dialog = await screen.findByRole('dialog', { name: 'Manage tools' });
    const closeButton = screen.getByRole('button', { name: 'Close' });
    // 这里的道具列表读不到（fetch 没有桩），「新做一个」点不了，能走到的只有关闭：焦点留在弹窗里，不跑到条上去
    expect(dialog.querySelector('[data-avatar-tool-create]')).toBeDisabled();

    await waitFor(() => {
      expect(closeButton).toHaveFocus();
    });

    fireEvent.keyDown(dialog, { key: 'Tab', shiftKey: true });
    expect(closeButton).toHaveFocus();

    fireEvent.keyDown(dialog, { key: 'Tab' });
    expect(closeButton).toHaveFocus();

    fireEvent.click(closeButton);

    await waitFor(() => {
      expect(screen.queryByRole('dialog', { name: 'Manage tools' })).toBeNull();
      expect(editButton).toHaveFocus();
    });
  });

  it('clears avatar tool manager state when compact surface closes', async () => {
    const { rerender } = render(<App chatSurfaceMode="compact" compactChatState="input" />);

    await openCompactInputTools();
    const editButton = enterArrange();
    fireEvent.click(editButton);
    expect(await screen.findByRole('dialog', { name: 'Manage tools' })).toBeInTheDocument();

    rerender(<App chatSurfaceMode="minimized" compactChatState="input" />);
    await waitFor(() => {
      expect(screen.queryByRole('dialog', { name: 'Manage tools' })).toBeNull();
    });

    rerender(<App chatSurfaceMode="compact" compactChatState="input" />);
    expect(screen.queryByRole('dialog', { name: 'Manage tools' })).toBeNull();
  });

  it('keeps the hanging buttons out after the pointer leaves the toggle and through presses elsewhere on the bar', async () => {
    const { container } = render(<App chatSurfaceMode="compact" compactChatState="input" />);

    const actionButton = container.querySelector('.compact-input-tool-toggle') as HTMLButtonElement;
    expect(actionButton).not.toBeNull();
    await openCompactInputTools();

    const drawer = container.querySelector('.compact-input-tool-drawer');
    expect(drawer).toHaveAttribute('data-compact-input-tool-drawer-open', 'true');
    expect(shownToolIds()).toContain('lollipop');

    fireEvent.pointerLeave(actionButton, { clientX: 96, clientY: 96, pointerType: 'mouse' });
    expect(drawer).toHaveAttribute('data-compact-input-tool-drawer-open', 'true');

    // 这一串是聊天条的一部分：在条里别处按下不收
    fireEvent.pointerDown(screen.getByPlaceholderText('Type a message...'), {
      pointerId: 13,
      button: 0,
      buttons: 1,
      pointerType: 'mouse',
    });
    expect(drawer).toHaveAttribute('data-compact-input-tool-drawer-open', 'true');
  });

  it('hangs up what the daily guide points at, even while the tutorial locks the input, and never saves it', async () => {
    // 用户把引导要指的几个都拿掉了
    seedToolbar(['translate', 'export', 'rps']);
    const daily = (props: Partial<Parameters<typeof App>[0]>) => (
      <App chatSurfaceMode="compact" compactChatState="input" composerDisabled {...props} />
    );
    const { container, rerender } = render(daily({}));
    const drawer = container.querySelector('.compact-input-tool-drawer') as HTMLElement;
    expect(drawer).toHaveAttribute('data-compact-input-tool-drawer-open', 'false');

    rerender(daily({
      compactToolFanOpenRequest: { id: 'fan-open-1', open: true, reason: 'avatar-floating-guide-open-tool-fan' },
    }));
    expect(drawer).toHaveAttribute('data-compact-input-tool-drawer-open', 'true');
    expect(shownToolIds()).toEqual(['translate', 'export', 'rps', 'galgame', 'lollipop', 'fist', 'hammer']);
    // 引导按这几个名字找
    for (const id of ['lollipop', 'fist', 'hammer']) {
      expect(drawer.querySelector(`.compact-input-tool-item-avatar[data-avatar-tool-id="${id}"]`)).not.toBeNull();
    }
    expect(drawer.querySelector('.compact-input-tool-item-galgame')).not.toBeNull();

    // 「打开道具」「收起道具」：这一串一直开着，引导从道具接着讲到灵感
    rerender(daily({
      avatarToolMenuOpenRequest: { id: 'props-open-1', open: true, reason: 'avatar-floating-guide-open-avatar-tool-menu' },
    }));
    rerender(daily({
      avatarToolMenuOpenRequest: { id: 'props-close-1', open: false, reason: 'avatar-floating-guide-close-avatar-tool-menu' },
    }));
    expect(drawer).toHaveAttribute('data-compact-input-tool-drawer-open', 'true');
    expect(shownToolIds()).toContain('galgame');
    // 引导期间不给整理
    expect(screen.getByRole('button', { name: 'Arrange' })).toBeDisabled();

    // 引导收起来：用户存的那一串没动过，再打开就是他自己的
    rerender(daily({
      composerDisabled: false,
      compactToolFanOpenRequest: { id: 'fan-close-1', open: false, reason: 'avatar-floating-guide-close-tool-fan' },
    }));
    expect(drawer).toHaveAttribute('data-compact-input-tool-drawer-open', 'false');
    expect(readToolbar()).toEqual(['translate', 'export', 'rps']);
    // 不用等收起的动画播完
    expect(container.querySelector('.compact-tool-hang')).toHaveAttribute('data-hang-phase', 'closing');
    expect(shownToolIds()).toContain('galgame');
    fireEvent.click(screen.getByRole('button', { name: '更多工具' }));
    expect(shownToolIds()).toEqual(['translate', 'export', 'rps']);
    expect(screen.getByRole('button', { name: 'Arrange' })).toBeEnabled();
  });

  it('stops arranging when a guide opens the props, so nothing the guide put up can be saved', () => {
    seedToolbar(['translate', 'export', 'rps']);
    const { container, rerender } = render(<App chatSurfaceMode="compact" compactChatState="input" />);
    fireEvent.click(screen.getByRole('button', { name: '更多工具' }));
    enterArrange();
    const shell = container.querySelector('.compact-chat-surface-shell')!;
    expect(shell).toHaveAttribute('data-compact-tool-editing', 'true');
    rerender(
      <App
        chatSurfaceMode="compact"
        compactChatState="input"
        avatarToolMenuOpenRequest={{ id: 'props-open-2', open: true, reason: 'avatar-floating-guide-open-avatar-tool-menu' }}
      />,
    );
    expect(shownToolIds()).toContain('hammer');
    expect(shell).not.toHaveAttribute('data-compact-tool-editing');
    fireEvent.keyDown(getCompactToolDrawer()!.querySelector('[data-compact-tool-id="translate"]')!, { key: 'Delete' });
    expect(readToolbar()).toEqual(['translate', 'export', 'rps']);
  });

  it('takes the hidden text box out of the tab order while arranging', () => {
    const { container } = render(<App chatSurfaceMode="compact" compactChatState="input" />);
    const input = container.querySelector('.composer-input')!;
    fireEvent.click(screen.getByRole('button', { name: '更多工具' }));
    expect(input).not.toHaveAttribute('inert');
    enterArrange();
    expect(input).toHaveAttribute('inert');
    expect(container.querySelector('.compact-chat-speech')).toHaveAttribute('inert');
    // 「完成」和附件那一层照常能用
    const done = screen.getByRole('button', { name: 'Done' });
    expect(done.closest('[inert]')).toBeNull();
    expect(container.querySelector('.compact-chat-surface-clip')).not.toHaveAttribute('inert');
    fireEvent.click(done);
    expect(input).not.toHaveAttribute('inert');
    expect(container.querySelector('.compact-chat-speech')).not.toHaveAttribute('inert');
  });

  it('keeps a plugin pinned during this session on the toolbar when the character changes', async () => {
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.includes('/api/agent/user_plugin/toolbar_plugins')) {
        return new Response(JSON.stringify({
          success: true,
          nekopower_enabled: true,
          plugins: [{
            id: 'lifekit',
            name: 'LifeKit',
            description: 'Daily utilities',
            short_description: 'Utilities',
            status: 'running',
            has_panel: true,
            in_development: false,
            toolbar: null,
            quick_actions: [],
          }],
        }), { status: 200, headers: { 'Content-Type': 'application/json' } });
      }
      return new Response('{}', { status: 404 });
    });
    vi.stubGlobal('fetch', fetchMock);
    const app = (assistantName: string) => (
      <App chatSurfaceMode="compact" compactChatState="input" assistantName={assistantName} />
    );

    const { rerender } = render(app('Alpha'));
    await openCompactInputTools();
    enterArrange();
    await waitFor(() => expect(document.body.querySelector('[data-tray-id="plugin:lifekit"]')).not.toBeNull());
    fireEvent.click(document.body.querySelector('[data-tray-id="plugin:lifekit"]') as HTMLButtonElement);
    expect(readToolbar()).toContain('plugin:lifekit');

    fireEvent.click(screen.getByRole('button', { name: 'Done' }));
    fireEvent.click(screen.getByRole('button', { name: 'Hide tools' }));
    expect(getCompactToolDrawer()).toHaveAttribute('data-compact-input-tool-drawer-open', 'false');

    rerender(app('Beta'));
    await waitFor(() => {
      expect(fetchMock.mock.calls.some(([input]) => (
        String(input).includes('/toolbar_plugins') && String(input).includes('lanlan_name=Beta')
      ))).toBe(true);
      expect(shownToolIds()).toContain('plugin:lifekit');
    });
  });

  it('hangs up the one the click guide is teaching and gives the own buttons back when it ends', async () => {
    seedToolbar(['rps']);
    const guide = (reason: string, open = true) => (
      <App
        chatSurfaceMode="compact"
        compactChatState="input"
        compactToolFanOpenRequest={{ id: `fan-${reason}-${open}`, open, reason }}
      />
    );
    const { container, rerender } = render(<App chatSurfaceMode="compact" compactChatState="input" />);
    for (const tool of ['screenshot', 'avatar', 'translate', 'jukebox', 'import', 'export', 'galgame']) {
      rerender(guide(`click-guide:${tool}`));
      expect(container.querySelector(`.compact-input-tool-drawer .compact-input-tool-item-${tool}`)).not.toBeNull();
    }
    // 引导结束、它来之前这一串本来就开着：留着开，换回用户自己的
    rerender(guide('click-guide-end'));
    expect(container.querySelector('.compact-input-tool-drawer')).toHaveAttribute('data-compact-input-tool-drawer-open', 'true');
    expect(shownToolIds()).toEqual(['rps']);
    expect(readToolbar()).toEqual(['rps']);

    // 引导讲到一半就收起来（跳过、关掉）：自己再点开，看到的是自己的那一串
    rerender(guide('click-guide:translate'));
    expect(shownToolIds()).toContain('translate');
    rerender(guide('click-guide', false));
    await waitFor(() => expect(shownToolIds()).toEqual([]));
    fireEvent.click(screen.getByRole('button', { name: '更多工具' }));
    expect(shownToolIds()).toEqual(['rps']);
  });

  it('does not open the compact tool drawer on hover (click only)', () => {
    const originalMatchMedia = window.matchMedia;
    mockHoverCapableMatchMedia();

    try {
      render(<App chatSurfaceMode="compact" compactChatState="input" />);

      const actionButton = screen.getByRole('button', { name: '更多工具' });
      const drawer = document.body.querySelector('.compact-input-tool-drawer') as HTMLDivElement;
      expect(drawer).toHaveAttribute('data-compact-input-tool-drawer-open', 'false');

      fireEvent.pointerEnter(actionButton, { pointerType: 'mouse' });
      fireEvent.pointerMove(actionButton, { pointerType: 'mouse', clientX: 10, clientY: 10 });
      fireEvent.mouseOver(actionButton);
      expect(drawer).toHaveAttribute('data-compact-input-tool-drawer-open', 'false');

      fireEvent.click(actionButton);
      expect(drawer).toHaveAttribute('data-compact-input-tool-drawer-open', 'true');
    } finally {
      window.matchMedia = originalMatchMedia;
    }
  });

  it('opens compact input tools on a primary pointer tap', () => {
    render(<App chatSurfaceMode="compact" compactChatState="input" />);

    const actionButton = screen.getByRole('button', { name: '更多工具' });
    const drawer = document.body.querySelector('.compact-input-tool-drawer') as HTMLDivElement;
    fireEvent.pointerDown(actionButton, { pointerId: 9, button: 0, buttons: 1, pointerType: 'mouse' });
    expect(drawer).toHaveAttribute('data-compact-input-tool-drawer-open', 'false');

    fireEvent.pointerUp(actionButton, { pointerId: 9, button: 0, pointerType: 'mouse' });
    fireEvent.click(actionButton);
    expect(drawer).toHaveAttribute('data-compact-input-tool-drawer-open', 'true');
  });

  it('lets the gaps between the hanging buttons be clicked through', () => {
    // 首页宿主给上报区域里的所有元素写了 pointer-events: auto：外面那一层和里面的包装都要压回 none，只放开圆钮
    const css = compactChatStyles.replace(/\/\*[\s\S]*?\*\//g, '');
    const offRule = css.match(/\n\.compact-tool-hang \.compact-tool-hangers,[^{]*\{([^}]*)\}/);
    expect(offRule?.[0]).toContain('.compact-tool-hang .compact-tool-hangers *,');
    expect(offRule?.[1]).toMatch(/pointer-events: none !important;/);
    const onRule = css.match(/\n\.compact-tool-hang:is\(\[data-hang-phase="opening"\], \[data-hang-phase="open"\]\) \.compact-tool-hangers \.compact-tool-orb,[^{]*\{([^}]*)\}/);
    expect(onRule?.[1]).toMatch(/pointer-events: auto !important;/);
    // 正在收起的那一段不在放开的名单里：手快再点不会点到正在退场的按钮
    expect(onRule?.[0]).not.toContain('closing');
  });

  it('does not open compact input tools from focus alone', () => {
    render(<App chatSurfaceMode="compact" compactChatState="input" />);

    const actionButton = screen.getByRole('button', { name: '更多工具' });
    const drawer = getCompactToolDrawer() as HTMLDivElement;
    expect(drawer).toHaveAttribute('data-compact-input-tool-drawer-open', 'false');

    fireEvent.focus(actionButton);

    expect(drawer).toHaveAttribute('data-compact-input-tool-drawer-open', 'false');
  });

  it('closes the drawer after a one-shot tool and keeps it open after a toggle tool', async () => {
    const onComposerImportImage = vi.fn();
    const onTranslateToggle = vi.fn();
    seedToolbar(['translate', 'import']);
    render(
      <App
        chatSurfaceMode="compact"
        compactChatState="input"
        onComposerImportImage={onComposerImportImage}
        onTranslateToggle={onTranslateToggle}
      />,
    );

    await openCompactInputTools();
    const drawer = getCompactToolDrawer() as HTMLDivElement;
    fireEvent.click(document.body.querySelector('.compact-input-tool-item-translate') as HTMLButtonElement);
    expect(onTranslateToggle).toHaveBeenCalledTimes(1);
    // 开关型的点了不收
    expect(drawer).toHaveAttribute('data-compact-input-tool-drawer-open', 'true');

    fireEvent.click(document.body.querySelector('.compact-input-tool-item-import') as HTMLButtonElement);
    expect(onComposerImportImage).toHaveBeenCalledTimes(1);
    // 一次性的工具点完收回
    expect(drawer).toHaveAttribute('data-compact-input-tool-drawer-open', 'false');
  });

  it('keeps every compact drawer tool keyboard and pointer actionable', async () => {
    const onExportConversationClick = vi.fn();
    const onGalgameModeToggle = vi.fn();
    const message = parseChatMessage({
      id: 'assistant-edge-tool-history',
      role: 'assistant',
      author: 'Neko',
      time: '10:00',
      createdAt: 1,
      blocks: [{ type: 'text', text: 'Edge tools should be reachable.' }],
      status: 'sent',
    });
    seedToolbar(['screenshot', 'import', 'jukebox', 'galgame', 'translate', 'export', 'lollipop']);
    const { container } = render(
      <App
        chatSurfaceMode="compact"
        compactChatState="input"
        messages={[message]}
        onExportConversationClick={onExportConversationClick}
        onGalgameModeToggle={onGalgameModeToggle}
      />,
    );

    await openCompactInputTools();
    const drawer = getCompactToolDrawer() as HTMLDivElement;
    // 摆着的一直全部露着，先后就是用户摆的先后，Tab 顺着走
    const cells = Array.from(drawer.querySelectorAll<HTMLButtonElement>('.compact-input-tool-cell'));
    expect(cells.map(cell => cell.getAttribute('data-compact-tool-id'))).toEqual([
      'screenshot', 'import', 'jukebox', 'galgame', 'translate', 'export', 'lollipop',
    ]);
    cells.forEach((cell) => {
      expect(cell).toHaveAttribute('tabindex', '0');
      expect(cell).not.toBeDisabled();
      expect(cell).not.toHaveAttribute('data-compact-tool-wheel-slot');
      expect(cell).toHaveAttribute('data-compact-hit-region', 'true');
    });
    const exportButton = drawer.querySelector('.compact-input-tool-item-export') as HTMLButtonElement;
    const galgameButton = drawer.querySelector('.compact-input-tool-item-galgame') as HTMLButtonElement;

    fireEvent.click(galgameButton);
    expect(onGalgameModeToggle).toHaveBeenCalledTimes(1);

    expect(container.querySelector('.compact-export-history-controls')).toBeNull();
    fireEvent.click(exportButton);
    expect(exportButton).toHaveAttribute('aria-pressed', 'true');
    expect(container.querySelector('.compact-export-history-controls')).not.toBeNull();
    expect(onExportConversationClick).not.toHaveBeenCalled();
  });

  it('uses the bundled Yozai font for conversation content while controls keep the UI font', () => {
    expect(compactChatStyles).toMatch(
      /@font-face\s*\{[\s\S]*?font-family:\s*"Neko Chat Hand";[\s\S]*?url\("\/static\/react\/neko-chat\/assets\/Yozai-Medium\.ttf"\)/,
    );
    expect(compactChatStyles).toContain('--neko-ui-font: "Segoe UI", "PingFang SC", "Microsoft YaHei", sans-serif;');
    expect(compactChatStyles).toContain('--neko-chat-content-font: "Neko Chat Hand", "Segoe UI", "PingFang SC", "Microsoft YaHei", sans-serif;');
    expect(compactChatStyles).toMatch(
      /\.message-block-text,\s*\.message-block-markdown,\s*\.composer-input\s*\{[\s\S]*?font-family:\s*var\(--nts-font-family, var\(--neko-chat-content-font\)\);/,
    );
    // 聊天条中间那一行（她的话）也用聊天内容字体（跟用户设置走），不改成界面字体
    expect(compactChatStyles).toMatch(
      /\.compact-chat-speech\s*\{[^}]*?font-family:\s*var\(--nts-font-family, var\(--neko-chat-content-font\)\);/,
    );
    expect(compactChatStyles).toMatch(
      /\.composer-choice-layer,\s*\.composer-visit-layer,\s*\.avatar-tool-manager-dialog\s*\{[\s\S]*?font-family:\s*var\(--neko-ui-font\);/,
    );
    expect(compactChatStyles).not.toContain('Neko ChillReunion Round');
  });

  it('can switch conversation content to the default UI font', () => {
    expect(compactChatStyles).toMatch(
      /:root\[data-neko-chat-font-preset="system"\]\s*\{[\s\S]*?--neko-chat-content-font:\s*var\(--neko-ui-font\);/,
    );
  });

  it('keeps the clipped glass layer from being scrolled when the input grows near the window bottom', () => {
    // hidden 的盒子还能被浏览器滚动：条贴着窗口下沿时打字框长高，浏览器为了露出光标会把这一层往上滚，字错开一行
    const clipRule = compactChatStyles.match(/\n\.compact-chat-surface-clip\s*\{[\s\S]*?\n\}/)?.[0] ?? '';
    expect(clipRule).not.toBe('');
    expect(clipRule).toMatch(/overflow: clip;\s*\}$/);
  });

  it('moves the round button and the small plus out of the way while a voice message is recording', () => {
    // 录音条铺满这一行：圆钮、小加号让开，不盖住录音条右端的停止、发送（也不接点击）
    expect(compactChatStyles).toMatch(
      /\.compact-chat-surface-frame\[data-audio-message-active="true"\] :is\(\.compact-input-tool-toggle, \.compact-input-tool-plus\) \{\s*visibility: hidden;/,
    );
    expect(compactChatStyles).toMatch(
      /\.compact-chat-surface-frame\[data-audio-message-active="true"\] :is\(\.compact-input-tool-toggle, \.compact-input-tool-plus\) \*\s*\{\s*pointer-events: none !important;/,
    );
  });

  it('keeps the hanging buttons and attachments still relative to the anchor line while the glass grows', () => {
    // 它们的 bottom 跟着正在过渡的 --compact-down 每帧算；bottom 自己再加过渡就会追着目标跑，晚三百多毫秒才到位
    const hangRule = compactChatStyles.match(/\n\.compact-tool-hang\s*\{[\s\S]*?\n\}/)?.[0] ?? '';
    expect(hangRule).toContain('bottom: calc(var(--compact-down) - var(--compact-shell-down));');
    expect(hangRule).not.toMatch(/transition/);
    const attachmentRule = compactChatStyles.match(
      /\n\.compact-chat-surface-frame \.composer-attachment-viewport\.composer-attachment-viewport-compact\s*\{[\s\S]*?\n\}/,
    )?.[0] ?? '';
    for (const rule of [attachmentRule]) {
      expect(rule).toContain('bottom: calc(var(--compact-down) + ');
      expect(rule).not.toMatch(/transition:[^;]*\bbottom\b/);
    }
  });

  it('draws the compact surface as a 晴空 glass with theme-package hooks in front', () => {
    const frameRule = compactChatStyles.match(/\n\.compact-chat-surface-frame\s*\{[\s\S]*?\n\}/)?.[0] ?? '';
    expect(frameRule).not.toBe('');
    // 主题包的阴影、描边、模糊排在前面，没有主题包时是样式库的变量；桌面端模糊不到桌面，默认不 blur
    expect(frameRule).toContain('box-shadow: var(--nts-shadow, var(--nk-shadow-1), var(--nk-shadow-2));');
    expect(frameRule).toContain('border: var(--nk-stroke, 1px) solid var(--chat-theme-composer-edge, var(--nk-line-strong));');
    expect(frameRule).toContain('backdrop-filter: var(--nts-glass-filter, var(--nts-chat-blur, none));');
    expect(frameRule).toContain('border-radius: var(--compact-radius);');
    expect(frameRule).not.toContain('clip-path:');
    // 玻璃的底：样式库的晴空（上蓝下粉），两头的颜色都乘界面不透明度
    expect(compactChatStyles).toMatch(
      /--compact-glass: linear-gradient\(180deg,\s*color-mix\(in srgb, var\(--nk-sky-a\) calc\(100% \* var\(--neko-chat-opacity-factor, 1\)\), transparent\) 20%,\s*color-mix\(in srgb, var\(--nk-sky-b\) calc\(100% \* var\(--neko-chat-opacity-factor, 1\)\), transparent\) 90%\);/,
    );
    expect(compactChatStyles).toMatch(
      /\.compact-chat-surface-frame::before\s*\{[^}]*?var\(--chat-theme-compact-input-fill, var\(--chat-theme-compact-background, var\(--compact-glass\)\)\);/,
    );
    // 折光图：正片叠底，透明度也乘界面不透明度；晴窗呼吸、星辉没有（变量决定，不按主题写选择器）
    expect(compactChatStyles).toMatch(
      /\.compact-chat-surface-refract\s*\{[^}]*?mix-blend-mode: multiply;[^}]*?opacity: calc\(var\(--nk-refract-opacity, 0\) \* var\(--neko-chat-opacity-factor, 1\)\);[^}]*?animation-name: var\(--nk-glass-breathe, none\);/,
    );
    // 原来条上那三团漂着的彩色光斑不要了
    expect(compactChatStyles).not.toMatch(/@keyframes compact-chat-refraction-/);
    expect(compactChatStyles).not.toContain('.compact-chat-refraction');
  });

  it('folds the glass by clipping its layers, never the frame that holds the ball and the round button', () => {
    // 收放时玻璃的形状只裁它的几层底（::before、::after、斜光）；外框自己不裁，不然球和圆钮会被一起裁掉
    expect(compactChatStyles).toMatch(
      /\.compact-chat-surface-shell\[data-compact-yarn-rolling\] > \.compact-chat-surface-frame::before,\s*\.compact-chat-surface-shell\[data-compact-yarn-rolling\] > \.compact-chat-surface-frame::after,\s*\.compact-chat-surface-shell\[data-compact-yarn-rolling\] \.compact-chat-fold-sheen\s*\{\s*clip-path: var\(--compact-fold-clip, none\);/,
    );
    const frameRule = compactChatStyles.match(/\.compact-chat-surface-shell\[data-compact-yarn-rolling\] > \.compact-chat-surface-frame\s*\{[^}]*\}/)?.[0] ?? '';
    expect(frameRule).toContain('border-color: transparent;');
    expect(frameRule).not.toContain('clip-path');
    // 原来那套左右擦除和按下挤压的序列帧都不用了
    expect(compactChatStyles).not.toContain('neko-compact-collapse-wipe');
    expect(compactChatStyles).not.toContain('compact-press');
  });

  it('keeps the compact surface free of per-theme selectors (two themes only swap variables)', () => {
    // :not(.compact-input-tool-item) 这种「排除聊天条」的写法不算
    const darkSelectors = (compactChatStyles.match(/\[data-theme="dark"\][^{]*\{/g) ?? [])
      .map(selector => selector.replace(/:not\([^)]*\)/g, ''));
    const compactDarkSelectors = darkSelectors.filter(selector => /compact-chat-surface|compact-chat-speech|compact-input-tool|compact-chat-capsule|compact-chat-minimize-ball|compact-history-visibility-handle|compact-chat-resize-handle|compact-chat-choice-anchor/.test(selector));
    expect(compactDarkSelectors).toEqual([]);
    expect(compactChatStyles).not.toContain('--compact-chat-capsule-surface-bg');
    expect(compactChatStyles).not.toContain('--compact-chat-surface-edge-top');
  });

  it('adds a restrained edge hierarchy to the export preview stage', () => {
    expect(compactChatStyles).toMatch(
      /\.compact-export-preview-stage\s*\{[\s\S]*?inset 0 0 0 1px rgba\(159, 202, 238, 0\.36\),[\s\S]*?inset 0 1px 0 rgba\(255, 255, 255, 0\.7\),[\s\S]*?0 5px 12px rgba\(22, 48, 84, 0\.06\);/,
    );
    expect(compactChatStyles).toMatch(
      /\[data-theme="dark"\] \.compact-export-preview-stage\s*\{[\s\S]*?inset 0 0 0 1px rgba\(116, 187, 255, 0\.24\),[\s\S]*?0 5px 12px rgba\(0, 0, 0, 0\.14\);/,
    );
    expect(compactChatStyles).toMatch(
      /\.compact-export-preview-stage\.is-fallback\s*\{[\s\S]*?box-shadow: none;/,
    );
  });

  it('keeps history bubble shadows inside the scroll viewport clipping edge', () => {
    expect(compactChatStyles).toContain('--compact-export-history-shadow-gutter-right: 32px;');
    expect(compactChatStyles).toMatch(
      /\.compact-export-history-scroll\s*\{[\s\S]*?overflow-y: auto;[\s\S]*?padding: 4px 0 16px;/,
    );
    expect(compactChatStyles).toMatch(
      /\.compact-export-history-scroll-content\s*\{[\s\S]*?width: 100%;[\s\S]*?padding-right: var\(--compact-export-history-shadow-gutter-right\);[\s\S]*?padding-left: var\(--compact-export-history-shadow-gutter-left\);/,
    );
  });

  it('keeps link and music cards inside narrow message bubbles', () => {
    expect(compactChatStyles).toMatch(
      /\.message-stack\s*\{[\s\S]*?max-width: min\(86%, 320px\);[\s\S]*?min-width: 0;/,
    );
    expect(compactChatStyles).toMatch(
      /\.message-bubble\s*\{[\s\S]*?min-width: 0;[\s\S]*?max-width: 100%;/,
    );
    expect(compactChatStyles).toMatch(
      /\.message-block\s*\{[\s\S]*?min-width: 0;[\s\S]*?max-width: 100%;/,
    );
    expect(compactChatStyles).toMatch(
      /\.message-block-link\s*\{[\s\S]*?grid-template-columns: minmax\(0, 1fr\);[\s\S]*?width: 100%;[\s\S]*?min-width: min\(220px, 100%\);[\s\S]*?max-width: 100%;/,
    );
    expect(compactChatStyles).toMatch(
      /\.message-link-thumb\s*\{[\s\S]*?min-width: 0;[\s\S]*?max-width: 100%;/,
    );
    expect(compactChatStyles).toMatch(
      /\.message-link-copy\s*\{[\s\S]*?min-width: 0;[\s\S]*?max-width: 100%;/,
    );
  });

  it('wraps long unbroken text inside compact bubbles', () => {
    // 紧凑气泡与全聊天面 .message-bubble 不同类，overflow-wrap 不会从它继承；
    // 缺了 anywhere，无空格长串（URL / 连续字母数字）会画出气泡背景外。
    // 正则用 [^}]* 限定在各自规则块内（跨块匹配会在声明被挪走时假通过），
    // 各声明用前瞻断言，不绑定书写顺序。
    expect(compactChatStyles).toMatch(
      /\.compact-export-history-bubble\s*\{(?=[^}]*min-width: 0;)(?=[^}]*word-break: normal;)(?=[^}]*overflow-wrap: anywhere;)[^}]*\}/,
    );
    expect(compactChatStyles).toMatch(
      /\.compact-export-preview-bubble\s*\{(?=[^}]*min-width: 0;)(?=[^}]*word-break: normal;)(?=[^}]*overflow-wrap: anywhere;)[^}]*\}/,
    );
    // anywhere 继承进自动布局表格会把列宽压到约 1 个字符；表格须复位，保留整词 + 横向滚动。
    expect(compactChatStyles).toMatch(
      /\.compact-export-history-bubble \.message-block-markdown table,\s*\.compact-export-preview-bubble \.message-block-markdown table\s*\{[^}]*overflow-wrap: normal;[^}]*\}/,
    );
    // 气泡头部的时间不被继承来的 anywhere 拆成两行；状态标签不锁，最窄面宽下仍可换行。
    expect(compactChatStyles).toMatch(
      /\.compact-export-history-time\s*\{(?=[^}]*flex-shrink: 0;)(?=[^}]*white-space: nowrap;)[^}]*\}/,
    );
    expect(compactChatStyles).not.toMatch(
      /\.compact-export-history-status\s*\{[^}]*white-space: nowrap;/,
    );
    expect(compactChatStyles).toMatch(/\.compact-export-history-meta\s*\{[^}]*flex-wrap: wrap;[^}]*\}/);
    // 导出失败时的降级预览头部与历史头部对称。
    expect(compactChatStyles).toMatch(
      /\.compact-export-preview-time\s*\{(?=[^}]*flex-shrink: 0;)(?=[^}]*white-space: nowrap;)[^}]*\}/,
    );
    expect(compactChatStyles).toMatch(/\.compact-export-preview-meta\s*\{[^}]*flex-wrap: wrap;[^}]*\}/);
  });

  it('gives compact history link cards a bounded readable width', () => {
    expect(compactChatStyles).toContain('--compact-export-history-edge-gutter: 12px;');
    expect(compactChatStyles).toContain('--compact-export-history-viewport-gutter: 24px;');
    expect(compactChatStyles).toContain('--compact-export-history-shadow-gutter-right: 32px;');
    expect(compactChatStyles).toContain('--compact-export-history-shadow-gutter-left: 12px;');
    expect(compactChatStyles).toContain('--compact-export-link-card-min-inline-size: 170px;');
    expect(compactChatStyles).toContain('--compact-export-link-bubble-chrome-inline-size: 23px;');
    expect(compactChatStyles).toContain('--compact-export-link-row-reserve-inline-size: 48px;');
    expect(compactChatStyles).toMatch(
      /--compact-export-link-history-min-inline-size:\s*calc\([\s\S]*?var\(--compact-export-link-card-min-inline-size\)[\s\S]*?var\(--compact-export-link-bubble-chrome-inline-size\)[\s\S]*?var\(--compact-export-link-row-reserve-inline-size\)[\s\S]*?var\(--compact-export-history-shadow-gutter-left\) \+ var\(--compact-export-history-shadow-gutter-right\)[\s\S]*?\);/,
    );
    expect(compactChatStyles).toMatch(
      /\.compact-export-history-anchor:has\(\.compact-export-history-content > \.message-block-link\)\s*\{[\s\S]*?max\(var\(--compact-export-history-inline-size\), var\(--compact-export-link-history-min-inline-size\)\)[\s\S]*?var\(--compact-export-history-max-inline-size\)/,
    );
    expect(compactChatStyles).toMatch(
      /\.compact-export-history-bubble:has\(> \.compact-export-history-content > \.message-block-link\)\s*\{[\s\S]*?width: calc\(100% - var\(--compact-export-link-row-reserve-inline-size\)\);[\s\S]*?min-width: min\(/,
    );
    expect(compactChatStyles).toMatch(
      /\.compact-export-history-content > \.message-block-link\s*\{[\s\S]*?width: 100%;[\s\S]*?max-width: 100%;[\s\S]*?min-width: 0;/,
    );
    expect(compactChatStyles).toMatch(
      /\.compact-export-history-content > \.message-block-link \.message-link-copy\s*\{[\s\S]*?min-width: 0;[\s\S]*?overflow-wrap: anywhere;/,
    );
  });

  it('keeps compact composer text on the sky-glass ink with theme-package text first', () => {
    const inputRule = compactChatStyles.match(/\.compact-chat-surface-shell > \.compact-chat-surface-frame \.composer-input\s*\{[^}]*\}/)?.[0] ?? '';
    expect(inputRule).toContain('color: var(--nts-input-text, var(--chat-theme-workshop-compact-input-text, var(--nk-ink)));');
    expect(inputRule).toContain('caret-color: var(--nts-input-text, var(--nk-ink));');
    expect(inputRule).toContain('line-height: var(--compact-line);');
    // 「回车发送，Shift+回车换行」不占这一行（挪到圆钮的悬停提示里），她的话留在底下当底
    expect(compactChatStyles).toMatch(
      /\.compact-chat-surface-shell > \.compact-chat-surface-frame \.composer-input::placeholder\s*\{\s*color: transparent !important;/,
    );
    // 聊天条的字跟着晴空玻璃那一组墨色（夜里同一个变量变成星辉的颜色）
    expect(compactChatStyles).toMatch(
      /\n\.compact-chat-surface-shell\s*\{[^}]*?--nk-ink: var\(--nk-ink-sky\);/,
    );
  });

  it('uses light tooltip bubbles by default and dark bubbles only in dark mode', () => {
    expect(compactChatStyles).toMatch(
      /\.neko-chat-tooltip\s*\{[\s\S]*?linear-gradient\(145deg, rgba\(255, 255, 255, 0\.97\), rgba\(232, 246, 255, 0\.96\)\)[\s\S]*?color: rgba\(43, 72, 96, 0\.96\);/,
    );
    expect(compactChatStyles).toMatch(
      /\[data-theme="dark"\] \.neko-chat-tooltip\s*\{[\s\S]*?rgba\(13, 24, 37, 0\.96\)[\s\S]*?color: rgba\(244, 250, 255, 0\.98\);/,
    );
    expect(compactChatStyles).toMatch(
      /\[data-theme="dark"\] \.neko-chat-tooltip::after\s*\{[\s\S]*?background: rgba\(20, 34, 49, 0\.98\);/,
    );
    // 轮盘自己那套提示气泡没了
    expect(compactChatStyles).not.toContain('.compact-input-tool-tooltip');
  });

  it('opens the compact tool drawer from a legacy guide rotate request', () => {
    const { rerender } = render(<App chatSurfaceMode="compact" compactChatState="input" />);
    const drawer = document.body.querySelector('.compact-input-tool-drawer') as HTMLDivElement;
    expect(drawer).toHaveAttribute('data-compact-input-tool-drawer-open', 'false');

    // 「转几格」是轮盘时代让人看到某个工具的请求：现在圆钮都摆着，当成「打开」
    rerender(
      <App
        chatSurfaceMode="compact"
        compactChatState="input"
        compactToolWheelRotateRequest={{
          id: 'compact-tool-wheel-rotate-guide',
          direction: 1,
          stepCount: 1,
          reason: 'avatar-floating-guide-galgame-drag',
          forceFast: true,
        }}
      />,
    );

    expect(drawer).toHaveAttribute('data-compact-input-tool-drawer-open', 'true');
    expect(drawer.querySelector('.compact-input-tool-item-galgame')).not.toHaveAttribute('data-compact-tool-wheel-slot');
  });

  it('ignores a legacy wheel index request (restoring an old wheel position does not open the drawer)', () => {
    const { rerender } = render(<App chatSurfaceMode="compact" compactChatState="input" />);
    const drawer = document.body.querySelector('.compact-input-tool-drawer') as HTMLDivElement;

    rerender(
      <App
        chatSurfaceMode="compact"
        compactChatState="input"
        compactToolWheelIndexRequest={{
          id: 'compact-tool-wheel-index-guide-end',
          index: 6,
          reason: 'click-guide-end',
        }}
      />,
    );
    expect(drawer).toHaveAttribute('data-compact-input-tool-drawer-open', 'false');
  });

  it('only opens the drawer from host requests that are not desktop hover', () => {
    const request = (id: string, reason: string, open = true) => ({ id, reason, open });
    const { rerender } = render(<App chatSurfaceMode="compact" compactChatState="input" />);
    const drawer = document.body.querySelector('.compact-input-tool-drawer') as HTMLDivElement;
    const renderRequest = (compactToolFanOpenRequest: { id: string; reason: string; open: boolean }) => rerender(
      <App chatSurfaceMode="compact" compactChatState="input" compactToolFanOpenRequest={compactToolFanOpenRequest} />,
    );

    // 桌面壳（Niri）在鼠标移到圆钮上时发的「打开」：只能点开，这些不理
    for (const [index, reason] of [
      'desktop-compact-tool-toggle-pointerover',
      'desktop-compact-tool-toggle-pointermove',
      'desktop-compact-tool-toggle-mousemove',
      'desktop-compact-tool-toggle-hover-pointerover:after-settle',
      // 壳的悬停那条路没带原因时默认就叫这个；别的后缀也一样不理（只认 -click）
      'desktop-compact-tool-toggle',
      'desktop-compact-tool-toggle-enter',
      'desktop-compact-tool-toggle-focus',
    ].entries()) {
      renderRequest(request(`hover-${index}`, reason));
      expect(drawer).toHaveAttribute('data-compact-input-tool-drawer-open', 'false');
    }

    // 壳把圆钮的点击转成请求：当成点了一下（收着就开）；紧跟着补发的同一次点击（:input-ready）不再算一次
    renderRequest(request('click-1', 'desktop-compact-tool-toggle-click'));
    expect(drawer).toHaveAttribute('data-compact-input-tool-drawer-open', 'true');
    renderRequest(request('click-1-retry', 'desktop-compact-tool-toggle-click:input-ready'));
    expect(drawer).toHaveAttribute('data-compact-input-tool-drawer-open', 'true');

    // 引导、宿主的「关」照办；别的来源的「开」就是打开
    renderRequest(request('guide-close', 'click-guide-tools', false));
    expect(drawer).toHaveAttribute('data-compact-input-tool-drawer-open', 'false');
    renderRequest(request('guide-open', 'avatar-floating-guide-open-tool-fan'));
    expect(drawer).toHaveAttribute('data-compact-input-tool-drawer-open', 'true');
  });

  it('toggles the drawer once per desktop click request and ignores an immediate duplicate', () => {
    vi.useFakeTimers();
    try {
      const { rerender } = render(<App chatSurfaceMode="compact" compactChatState="input" />);
      const drawer = document.body.querySelector('.compact-input-tool-drawer') as HTMLDivElement;
      const click = (id: string) => rerender(
        <App
          chatSurfaceMode="compact"
          compactChatState="input"
          compactToolFanOpenRequest={{ id, reason: 'desktop-compact-tool-toggle-click', open: true }}
        />,
      );
      click('click-open');
      expect(drawer).toHaveAttribute('data-compact-input-tool-drawer-open', 'true');
      // 同一次点击页面自己也收到了（或者壳又报了一次）：250ms 内只算一次
      click('click-open-duplicate');
      expect(drawer).toHaveAttribute('data-compact-input-tool-drawer-open', 'true');
      act(() => {
        vi.advanceTimersByTime(400);
      });
      // 开着时壳的点击请求：收起来（壳认不出已经开着，每次点击都报「打开」）
      click('click-close');
      expect(drawer).toHaveAttribute('data-compact-input-tool-drawer-open', 'false');
    } finally {
      vi.useRealTimers();
    }
  });

  it.each([
    [1080, 'up'],
    [1400, 'down'],
  ])('grows the drawer toward the room on the desktop work area (work area height %i → %s)', (workAreaHeight, direction) => {
    const desktop = installDesktopCompactLayout(
      { windowBounds: { x: 0, y: 900, width: 430, height: 200 }, workArea: { x: 0, y: 0, width: 1920, height: workAreaHeight } },
      { width: 430, height: 200 },
    );
    try {
      const { container } = render(<App chatSurfaceMode="compact" compactChatState="input" />);
      const shell = container.querySelector('.compact-chat-surface-shell') as HTMLElement;
      vi.spyOn(shell, 'getBoundingClientRect').mockReturnValue({
        left: 0, top: 100, right: 430, bottom: 154, width: 430, height: 54, x: 0, y: 100, toJSON: () => ({}),
      } as DOMRect);
      fireEvent.click(screen.getByRole('button', { name: '更多工具' }));
      const drawer = getCompactToolDrawer() as HTMLElement;
      // 窗口底边在屏幕 1054：工作区到 1080 时下方只剩 18px，放不下一排圆钮，往上挂
      expect(drawer).toHaveAttribute('data-compact-input-tool-drawer-direction', direction);
      expect(container.querySelector('.compact-chat-surface-shell')).toHaveAttribute('data-compact-grow-direction', direction);
      // 圆钮挂在条外面：往哪边挂，玻璃都不跟着长
      const shellStyle = (container.querySelector('.compact-chat-surface-shell') as HTMLElement).style;
      expect(shellStyle.getPropertyValue('--compact-down')).toBe('0px');
      expect(shellStyle.getPropertyValue('--compact-frame-h')).toBe('54px');
    } finally {
      desktop.restore();
    }
  });

  it('toggles compact history from a guide request', async () => {
    const { rerender } = render(
      <App
        chatSurfaceMode="compact"
        compactHistoryOpenRequest={{
          id: 'compact-history-open-guide',
          open: true,
          reason: 'avatar-floating-guide-history',
        }}
      />,
    );

    await waitFor(() => {
      expect(document.body.querySelector('.compact-export-history-anchor')).not.toBeNull();
    });
    expect(window.localStorage.getItem(COMPACT_EXPORT_HISTORY_OPEN_STORAGE_KEY)).toBe('true');

    rerender(
      <App
        chatSurfaceMode="compact"
        compactHistoryOpenRequest={{
          id: 'compact-history-close-guide',
          open: false,
          reason: 'avatar-floating-guide-history',
        }}
      />,
    );

    await waitFor(() => {
      expect(document.body.querySelector('.compact-export-history-anchor')).toHaveAttribute(
        'data-compact-export-history-visibility',
        'closing',
      );
    });
    expect(window.localStorage.getItem(COMPACT_EXPORT_HISTORY_OPEN_STORAGE_KEY)).toBe('true');
  });

  it('opens compact history for a guide request without saving it when the saved preference is closed', async () => {
    // 存着的是「关」：引导临时打开历史，不能顺手把「开」存下来；引导关掉以后也还是「关」
    window.localStorage.setItem(COMPACT_EXPORT_HISTORY_OPEN_STORAGE_KEY, 'false');
    const { rerender } = render(<App chatSurfaceMode="compact" />);
    expect(document.body.querySelector('.compact-export-history-anchor')).toBeNull();

    rerender(
      <App
        chatSurfaceMode="compact"
        compactHistoryOpenRequest={{ id: 'compact-history-open-guide', open: true, reason: 'avatar-floating-guide-history' }}
      />,
    );
    await waitFor(() => {
      expect(document.body.querySelector('.compact-export-history-anchor')).not.toBeNull();
    });
    expect(window.localStorage.getItem(COMPACT_EXPORT_HISTORY_OPEN_STORAGE_KEY)).toBe('false');
  });

  it('exposes a yarn-ball minimize entry in compact input and capsule states', () => {
    foldInstantly();
    const onCompactMinimizeRequest = vi.fn();
    const { container, rerender } = render(
      <App chatSurfaceMode="compact" compactChatState="input" onCompactMinimizeRequest={onCompactMinimizeRequest} />,
    );
    const ball = container.querySelector('.compact-chat-minimize-ball');
    expect(ball).not.toBeNull();
    expect(ball).toHaveAttribute('data-neko-tooltip-variant', 'compact-tool');
    expect(ball).toHaveAttribute('data-neko-tooltip-placement', 'top');
    // 毛绒球走 origin-drag 手势（单击折叠 / 长按拖 surface，与右侧轮盘原点对偶），
    // 标记 no-drag 避免宿主被动 hit-test 重复起拖。
    expect(ball).toHaveAttribute('data-compact-no-drag', 'true');
    // 纯单击（无拖动）折叠为 minimized。
    fireEvent.click(ball!);
    expect(onCompactMinimizeRequest).toHaveBeenCalledTimes(1);
    // 胶囊态同样有毛绒球折叠入口（两态都覆盖）。
    rerender(<App chatSurfaceMode="compact" compactChatState="default" onCompactMinimizeRequest={onCompactMinimizeRequest} />);
    expect(container.querySelector('.compact-chat-minimize-ball')).not.toBeNull();
  });

  it('clears the active avatar tool before compact minimize', async () => {
    const onCompactMinimizeRequest = vi.fn();
    const { container } = render(
      <App chatSurfaceMode="compact" compactChatState="input" onCompactMinimizeRequest={onCompactMinimizeRequest} />,
    );

    await openCompactInputTools();
    fireEvent.click(screen.getByRole('button', { name: '猫爪' }));

    await waitFor(() => {
      expect(queryAvatarToolVisualOverlay()).not.toBeNull();
    });

    foldInstantly();
    fireEvent.click(container.querySelector('.compact-chat-minimize-ball') as HTMLButtonElement);

    expect(onCompactMinimizeRequest).toHaveBeenCalledTimes(1);
    expect(queryAvatarToolVisualOverlay()).toBeNull();
  });

  it('preserves the active avatar tool when compact minimize is unsupported', async () => {
    const { container } = render(<App chatSurfaceMode="compact" compactChatState="input" />);

    await openCompactInputTools();
    fireEvent.click(screen.getByRole('button', { name: '猫爪' }));
    await waitFor(() => expect(queryAvatarToolVisualOverlay()).not.toBeNull());

    fireEvent.click(container.querySelector('.compact-chat-minimize-ball') as HTMLButtonElement);

    expect(queryAvatarToolVisualOverlay()).not.toBeNull();
  });

  it('keeps compact editable pointer drags reserved for text selection', () => {
    render(<App chatSurfaceMode="compact" compactChatState="input" />);
    const textarea = document.body.querySelector('.composer-input') as HTMLTextAreaElement;
    const input = document.createElement('input');
    const editable = document.createElement('div');
    editable.setAttribute('contenteditable', 'true');
    const inputFrame = document.body.querySelector('.compact-chat-surface-frame') as HTMLDivElement;
    inputFrame.append(input, editable);
    fireEvent.change(textarea, { target: { value: '第一行\n第二行\n第三行' } });
    const dragEvents: Event[] = [];
    const recordDragEvent = (event: Event) => dragEvents.push(event);
    const eventNames = [
      'neko:compact-surface-drag-prime',
      'neko:compact-surface-drag-grab',
      'neko:compact-surface-drag-move',
      'neko:compact-surface-drag-end',
      'neko:compact-surface-drag-prime-end',
    ];
    eventNames.forEach((eventName) => window.addEventListener(eventName, recordDragEvent));
    try {
      [textarea, input, editable].forEach((target, index) => {
        const pointerId = 50 + index;
        fireEvent.pointerDown(target, {
          pointerId, clientX: 120, clientY: 40, screenX: 420, screenY: 340,
          button: 0, buttons: 1, pointerType: 'mouse',
        });
        fireEvent.pointerMove(document, {
          pointerId, clientX: 190, clientY: 62, screenX: 490, screenY: 362,
          buttons: 1, pointerType: 'mouse',
        });
        fireEvent.pointerUp(document, {
          pointerId, clientX: 190, clientY: 62, screenX: 490, screenY: 362,
          buttons: 0, pointerType: 'mouse',
        });
      });

      expect(dragEvents).toHaveLength(0);
    } finally {
      eventNames.forEach((eventName) => window.removeEventListener(eventName, recordDragEvent));
    }
  });

  it('dispatches compact surface drag prime and renderer drag events from the input frame', () => {
    render(<App chatSurfaceMode="compact" compactChatState="input" />);
    const inputFrame = document.body.querySelector('.compact-chat-surface-frame') as HTMLDivElement;
    const primes: Array<Record<string, number>> = [];
    const primeEnds: Array<Record<string, number>> = [];
    const grabs: Array<Record<string, number>> = [];
    const moves: Array<Record<string, number>> = [];
    const ends: Array<Record<string, number | string>> = [];
    const onPrime = (event: Event) => primes.push((event as CustomEvent).detail);
    const onPrimeEnd = (event: Event) => primeEnds.push((event as CustomEvent).detail);
    const onGrab = (event: Event) => grabs.push((event as CustomEvent).detail);
    const onMove = (event: Event) => moves.push((event as CustomEvent).detail);
    const onEnd = (event: Event) => ends.push((event as CustomEvent).detail);
    window.addEventListener('neko:compact-surface-drag-prime', onPrime);
    window.addEventListener('neko:compact-surface-drag-prime-end', onPrimeEnd);
    window.addEventListener('neko:compact-surface-drag-grab', onGrab);
    window.addEventListener('neko:compact-surface-drag-move', onMove);
    window.addEventListener('neko:compact-surface-drag-end', onEnd);
    try {
      fireEvent.pointerDown(inputFrame, {
        pointerId: 51, clientX: 160, clientY: 46, screenX: 460, screenY: 340,
        button: 0, buttons: 1, pointerType: 'mouse',
      });
      expect(primes).toHaveLength(1);
      expect(primes[0]).toMatchObject({
        pointerId: 51,
        clientX: 160,
        clientY: 46,
        screenX: 460,
        screenY: 340,
      });
      fireEvent.pointerMove(document, {
        pointerId: 51, clientX: 182, clientY: 48, screenX: 482, screenY: 342,
        buttons: 1, pointerType: 'mouse',
      });
      expect(grabs).toHaveLength(1);
      expect(grabs[0]).toMatchObject({
        pointerId: 51,
        clientX: 160,
        clientY: 46,
        screenX: 460,
        screenY: 340,
        currentClientX: 182,
        currentClientY: 48,
      });
      expect(moves).toHaveLength(0);
      fireEvent.pointerMove(document, {
        pointerId: 51, clientX: 202, clientY: 60, screenX: 502, screenY: 354,
        buttons: 1, pointerType: 'mouse',
      });
      expect(moves).toHaveLength(1);
      expect(moves[0]).toMatchObject({
        pointerId: 51,
        clientX: 202,
        clientY: 60,
        screenX: 502,
        screenY: 354,
      });
      fireEvent.pointerUp(document, {
        pointerId: 51, clientX: 202, clientY: 60, screenX: 502, screenY: 354,
        buttons: 0, pointerType: 'mouse',
      });
      expect(primeEnds).toHaveLength(1);
      expect(primeEnds[0]).toMatchObject({ pointerId: 51 });
      expect(ends).toHaveLength(1);
      expect(ends[0]).toMatchObject({
        pointerId: 51,
        clientX: 202,
        clientY: 60,
        screenX: 502,
        screenY: 354,
        reason: 'pointerup',
      });
    } finally {
      window.removeEventListener('neko:compact-surface-drag-prime', onPrime);
      window.removeEventListener('neko:compact-surface-drag-prime-end', onPrimeEnd);
      window.removeEventListener('neko:compact-surface-drag-grab', onGrab);
      window.removeEventListener('neko:compact-surface-drag-move', onMove);
      window.removeEventListener('neko:compact-surface-drag-end', onEnd);
    }
  });

  it('dispatches compact surface drag cleanup from document pointercancel', () => {
    render(<App chatSurfaceMode="compact" compactChatState="input" />);
    const inputFrame = document.body.querySelector('.compact-chat-surface-frame') as HTMLDivElement;
    const primeEnds: Array<Record<string, number>> = [];
    const ends: Array<Record<string, number | string>> = [];
    const onPrimeEnd = (event: Event) => primeEnds.push((event as CustomEvent).detail);
    const onEnd = (event: Event) => ends.push((event as CustomEvent).detail);
    window.addEventListener('neko:compact-surface-drag-prime-end', onPrimeEnd);
    window.addEventListener('neko:compact-surface-drag-end', onEnd);
    try {
      fireEvent.pointerDown(inputFrame, {
        pointerId: 61, clientX: 120, clientY: 40, screenX: 320, screenY: 240,
        button: 0, buttons: 1, pointerType: 'mouse',
      });
      fireEvent.pointerMove(document, {
        pointerId: 61, clientX: 150, clientY: 46, screenX: 350, screenY: 246,
        buttons: 1, pointerType: 'mouse',
      });
      fireEvent.pointerCancel(document, {
        pointerId: 61, clientX: 150, clientY: 46, screenX: 350, screenY: 246,
        buttons: 0, pointerType: 'mouse',
      });
      expect(primeEnds).toEqual([{ pointerId: 61 }]);
      expect(ends).toHaveLength(1);
      expect(ends[0]).toMatchObject({
        pointerId: 61,
        clientX: 150,
        clientY: 46,
        screenX: 350,
        screenY: 246,
        reason: 'pointercancel',
      });
    } finally {
      window.removeEventListener('neko:compact-surface-drag-prime-end', onPrimeEnd);
      window.removeEventListener('neko:compact-surface-drag-end', onEnd);
    }
  });

  it('does not drag the chat when swiping through attachment thumbnails inside the glass', () => {
    const { container } = render(
      <App
        chatSurfaceMode="compact"
        compactChatState="input"
        composerAttachments={[
          { id: 'pending-a', url: 'data:image/png;base64,AA==' },
          { id: 'pending-b', url: 'data:image/png;base64,AA==' },
        ]}
      />,
    );
    const strip = container.querySelector('.composer-attachment-viewport') as HTMLElement;
    expect(strip).not.toBeNull();
    const card = (strip.querySelector('.composer-attachment-card') ?? strip) as HTMLElement;
    const grabs: unknown[] = [];
    const onGrab = (event: Event) => grabs.push((event as CustomEvent).detail);
    window.addEventListener('neko:compact-surface-drag-grab', onGrab);
    try {
      fireEvent.pointerDown(card, {
        pointerId: 7, clientX: 100, clientY: 200, screenX: 300, screenY: 400,
        button: 0, buttons: 1, pointerType: 'touch',
      });
      fireEvent.pointerMove(card, {
        pointerId: 7, clientX: 60, clientY: 202, screenX: 260, screenY: 402,
        buttons: 1, pointerType: 'touch',
      });
      fireEvent.pointerMove(document, {
        pointerId: 7, clientX: 30, clientY: 202, screenX: 230, screenY: 402,
        buttons: 1, pointerType: 'touch',
      });
      expect(grabs).toHaveLength(0);
    } finally {
      window.removeEventListener('neko:compact-surface-drag-grab', onGrab);
    }
  });

  it('starts a new yarn-ball drag when the previous release was lost outside the window', () => {
    render(<App chatSurfaceMode="compact" compactChatState="input" />);
    const minimize = document.body.querySelector('.compact-chat-minimize-ball') as HTMLButtonElement;
    const grabs: Array<Record<string, number>> = [];
    const ends: Array<Record<string, number | string>> = [];
    const onGrab = (event: Event) => grabs.push((event as CustomEvent).detail);
    const onEnd = (event: Event) => ends.push((event as CustomEvent).detail);
    window.addEventListener('neko:compact-surface-drag-grab', onGrab);
    window.addEventListener('neko:compact-surface-drag-end', onEnd);
    try {
      fireEvent.pointerDown(minimize, {
        pointerId: 1, clientX: 40, clientY: 36, screenX: 240, screenY: 360,
        button: 0, buttons: 1, pointerType: 'mouse',
      });
      fireEvent.pointerMove(document, {
        pointerId: 1, clientX: 64, clientY: 48, screenX: 264, screenY: 372,
        buttons: 1, pointerType: 'mouse',
      });
      expect(grabs).toHaveLength(1);
      // 在任务栏松手不会把 pointerup 送回窗口，鼠标 pointerId 保持为 1。
      fireEvent.pointerDown(minimize, {
        pointerId: 1, clientX: 48, clientY: 36, screenX: 248, screenY: 360,
        button: 0, buttons: 1, pointerType: 'mouse',
      });
      fireEvent.pointerMove(document, {
        pointerId: 1, clientX: 80, clientY: 52, screenX: 280, screenY: 376,
        buttons: 1, pointerType: 'mouse',
      });
      expect(ends.map((detail) => detail.reason)).toEqual(['lost-pointerup']);
      expect(grabs).toHaveLength(2);
      expect(grabs[1]).toMatchObject({
        pointerId: 1,
        clientX: 48,
        clientY: 36,
        screenX: 248,
        screenY: 360,
      });
    } finally {
      window.removeEventListener('neko:compact-surface-drag-grab', onGrab);
      window.removeEventListener('neko:compact-surface-drag-end', onEnd);
    }
  });

  it('finishes a replaced compact surface drag before priming the next pointer', () => {
    render(<App chatSurfaceMode="compact" compactChatState="input" />);
    const inputFrame = document.body.querySelector('.compact-chat-surface-frame') as HTMLDivElement;
    const minimize = document.body.querySelector('.compact-chat-minimize-ball') as HTMLButtonElement;
    const primes: Array<Record<string, number>> = [];
    const primeEnds: Array<Record<string, number>> = [];
    const ends: Array<Record<string, number | string>> = [];
    const sequence: string[] = [];
    const onPrime = (event: Event) => {
      const detail = (event as CustomEvent).detail;
      primes.push(detail);
      sequence.push(`prime:${detail.pointerId}`);
    };
    const onPrimeEnd = (event: Event) => {
      const detail = (event as CustomEvent).detail;
      primeEnds.push(detail);
      sequence.push(`prime-end:${detail.pointerId}`);
    };
    const onEnd = (event: Event) => {
      const detail = (event as CustomEvent).detail;
      ends.push(detail);
      sequence.push(`end:${detail.pointerId}:${detail.reason}`);
    };
    window.addEventListener('neko:compact-surface-drag-prime', onPrime);
    window.addEventListener('neko:compact-surface-drag-prime-end', onPrimeEnd);
    window.addEventListener('neko:compact-surface-drag-end', onEnd);
    try {
      fireEvent.pointerDown(inputFrame, {
        pointerId: 71, clientX: 150, clientY: 50, screenX: 450, screenY: 340,
        button: 0, buttons: 1, pointerType: 'mouse',
      });
      fireEvent.pointerMove(document, {
        pointerId: 71, clientX: 175, clientY: 58, screenX: 475, screenY: 348,
        buttons: 1, pointerType: 'mouse',
      });
      fireEvent.pointerDown(minimize, {
        pointerId: 72, clientX: 95, clientY: 50, screenX: 395, screenY: 340,
        button: 0, buttons: 1, pointerType: 'mouse',
      });
      expect(primes).toHaveLength(2);
      expect(primes[0]).toMatchObject({ pointerId: 71 });
      expect(primes[1]).toMatchObject({ pointerId: 72 });
      expect(sequence).toEqual([
        'prime:71',
        'end:71:replaced',
        'prime-end:71',
        'prime:72',
      ]);
      expect(primeEnds).toContainEqual({ pointerId: 71 });
      expect(ends).toHaveLength(1);
      expect(ends[0]).toMatchObject({
        pointerId: 71,
        clientX: 175,
        clientY: 58,
        screenX: 475,
        screenY: 348,
        reason: 'replaced',
      });
      fireEvent.pointerUp(document, {
        pointerId: 72, clientX: 95, clientY: 50, screenX: 395, screenY: 340,
        buttons: 0, pointerType: 'mouse',
      });
    } finally {
      window.removeEventListener('neko:compact-surface-drag-prime', onPrime);
      window.removeEventListener('neko:compact-surface-drag-prime-end', onPrimeEnd);
      window.removeEventListener('neko:compact-surface-drag-end', onEnd);
    }
  });

  it('dispatches a compact surface drag-grab from the tool toggle when pressed and moved past threshold', () => {
    render(
      <App
        chatSurfaceMode="compact"
        compactChatState="input"
      />,
    );
    const toggle = document.body.querySelector('.compact-input-tool-toggle') as HTMLButtonElement;
    expect(toggle).not.toBeNull();
    const grabs: Array<Record<string, number>> = [];
    const onGrab = (event: Event) => grabs.push((event as CustomEvent).detail);
    window.addEventListener('neko:compact-surface-drag-grab', onGrab);
    try {
      fireEvent.pointerDown(toggle, {
        pointerId: 7, clientX: 100, clientY: 100, screenX: 300, screenY: 320,
        button: 0, buttons: 1, pointerType: 'mouse',
      });
      fireEvent.pointerMove(document, {
        pointerId: 7, clientX: 122, clientY: 108, buttons: 1, pointerType: 'mouse',
      });
      // 拖动超阈值 → 派发一次抓取事件，锚点用按下点（不跳变）。
      expect(grabs).toHaveLength(1);
      expect(grabs[0]).toMatchObject({ clientX: 100, clientY: 100, screenX: 300, screenY: 320 });
      fireEvent.pointerUp(document, {
        pointerId: 7, clientX: 122, clientY: 108, buttons: 0, pointerType: 'mouse',
      });
      // 拖完补发的 click 被吞掉，不应展开轮盘。
      fireEvent.click(toggle);
      const drawer = document.body.querySelector('.compact-input-tool-drawer');
      expect(drawer).toHaveAttribute('data-compact-input-tool-drawer-open', 'false');
    } finally {
      window.removeEventListener('neko:compact-surface-drag-grab', onGrab);
    }
  });

  it('suppresses the submit default action after dragging the compact submit toggle', () => {
    const onComposerSubmit = vi.fn();
    render(
      <App
        chatSurfaceMode="compact"
        compactChatState="input"
        onComposerSubmit={onComposerSubmit}
      />,
    );
    const input = document.body.querySelector('.composer-input') as HTMLTextAreaElement;
    const toggle = document.body.querySelector('.compact-input-tool-toggle') as HTMLButtonElement;
    fireEvent.change(input, { target: { value: 'hello' } });
    expect(toggle).toHaveAttribute('type', 'submit');

    fireEvent.pointerDown(toggle, {
      pointerId: 81, clientX: 120, clientY: 48, screenX: 420, screenY: 338,
      button: 0, buttons: 1, pointerType: 'mouse',
    });
    fireEvent.pointerMove(document, {
      pointerId: 81, clientX: 150, clientY: 56, screenX: 450, screenY: 346,
      buttons: 1, pointerType: 'mouse',
    });
    fireEvent.pointerUp(document, {
      pointerId: 81, clientX: 150, clientY: 56, screenX: 450, screenY: 346,
      buttons: 0, pointerType: 'mouse',
    });
    fireEvent.click(toggle);

    expect(onComposerSubmit).not.toHaveBeenCalled();
  });

  it('keeps origin drag click suppression armed across a slow drag (no timeout clear)', () => {
    vi.useFakeTimers();
    try {
      render(
        <App chatSurfaceMode="compact" compactChatState="input" />,
      );
      const toggle = document.body.querySelector('.compact-input-tool-toggle') as HTMLButtonElement;
      fireEvent.pointerDown(toggle, {
        pointerId: 31, clientX: 100, clientY: 100, screenX: 300, screenY: 300,
        button: 0, buttons: 1, pointerType: 'mouse',
      });
      fireEvent.pointerMove(toggle, {
        pointerId: 31, clientX: 130, clientY: 110, buttons: 1, pointerType: 'mouse',
      });
      // 慢速拖拽：跨过任何旧的固定时长窗口（曾经的 120ms 定时器会在此误清抑制标志）。
      vi.advanceTimersByTime(1000);
      fireEvent.pointerUp(toggle, {
        pointerId: 31, clientX: 130, clientY: 110, buttons: 0, pointerType: 'mouse',
      });
      // 释放后补发的 click 仍应被吞掉，轮盘不被误展开。
      fireEvent.click(toggle);
      const drawer = document.body.querySelector('.compact-input-tool-drawer');
      expect(drawer).toHaveAttribute('data-compact-input-tool-drawer-open', 'false');
    } finally {
      vi.useRealTimers();
    }
  });

  it('treats a stationary tap on the tool toggle as open (no drag-grab)', () => {
    render(
      <App
        chatSurfaceMode="compact"
        compactChatState="input"
      />,
    );
    const toggle = document.body.querySelector('.compact-input-tool-toggle') as HTMLButtonElement;
    const grabs: Event[] = [];
    const onGrab = (event: Event) => grabs.push(event);
    window.addEventListener('neko:compact-surface-drag-grab', onGrab);
    try {
      fireEvent.pointerDown(toggle, {
        pointerId: 8, clientX: 100, clientY: 100, screenX: 300, screenY: 320,
        button: 0, buttons: 1, pointerType: 'mouse',
      });
      fireEvent.pointerUp(toggle, {
        pointerId: 8, clientX: 101, clientY: 100, buttons: 0, pointerType: 'mouse',
      });
      expect(grabs).toHaveLength(0);
      fireEvent.click(toggle);
      const drawer = document.body.querySelector('.compact-input-tool-drawer');
      expect(drawer).toHaveAttribute('data-compact-input-tool-drawer-open', 'true');
    } finally {
      window.removeEventListener('neko:compact-surface-drag-grab', onGrab);
    }
  });

  it('drags the whole bar from the toggle while the drawer is open without closing the drawer', () => {
    render(
      <App
        chatSurfaceMode="compact"
        compactChatState="input"
      />,
    );
    const toggle = document.body.querySelector('.compact-input-tool-toggle') as HTMLButtonElement;
    fireEvent.click(toggle);
    const drawer = document.body.querySelector('.compact-input-tool-drawer') as HTMLDivElement;
    expect(drawer).toHaveAttribute('data-compact-input-tool-drawer-open', 'true');
    const grabs: Array<Record<string, number>> = [];
    const onGrab = (event: Event) => grabs.push((event as CustomEvent).detail);
    window.addEventListener('neko:compact-surface-drag-grab', onGrab);
    try {
      fireEvent.pointerDown(toggle, {
        pointerId: 9, clientX: 10, clientY: 10, screenX: 210, screenY: 210,
        button: 0, buttons: 1, pointerType: 'mouse',
      });
      fireEvent.pointerMove(toggle, {
        pointerId: 9, clientX: 32, clientY: 16, buttons: 1, pointerType: 'mouse',
      });
      expect(grabs).toHaveLength(1);
      expect(grabs[0]).toMatchObject({ clientX: 10, clientY: 10, screenX: 210, screenY: 210 });
      // 拖动是移动整条：圆钮是条的一部分，跟着走，不收
      expect(drawer).toHaveAttribute('data-compact-input-tool-drawer-open', 'true');
      fireEvent.pointerUp(toggle, { pointerId: 9, clientX: 32, clientY: 16, pointerType: 'mouse' });
      // 拖完松手补发的 click 不算点了圆钮
      fireEvent.click(toggle);
      expect(drawer).toHaveAttribute('data-compact-input-tool-drawer-open', 'true');
    } finally {
      window.removeEventListener('neko:compact-surface-drag-grab', onGrab);
    }
  });

  it('keeps compact toggle tools open and shows their active state after toggling', async () => {
    function Harness() {
      const [galgameEnabled, setGalgameEnabled] = useState(false);
      return (
        <App
          chatSurfaceMode="compact"
          compactChatState="input"
          galgameModeEnabled={galgameEnabled}
          onGalgameModeToggle={() => setGalgameEnabled(enabled => !enabled)}
        />
      );
    }

    render(<Harness />);
    await openCompactInputTools();
    const drawer = getCompactToolDrawer() as HTMLDivElement;
    await act(async () => {
      fireEvent.click(drawer.querySelector('.compact-input-tool-item-galgame') as HTMLButtonElement);
    });
    const activeGalgameButton = drawer.querySelector('.compact-input-tool-item-galgame') as HTMLButtonElement;

    expect(drawer).toHaveAttribute('data-compact-input-tool-drawer-open', 'true');
    expect(activeGalgameButton).toHaveClass('is-active');
    expect(activeGalgameButton).toHaveAttribute('data-compact-tool-active', 'true');
    expect(activeGalgameButton).toHaveAttribute('aria-pressed', 'true');

    // 收起来以后，开关还开着：加号角上一个小圆点
    fireEvent.click(screen.getByRole('button', { name: 'Hide tools' }));
    expect(drawer).toHaveAttribute('data-compact-input-tool-drawer-open', 'false');
    expect(document.body.querySelector('.compact-input-tool-plus')).toHaveAttribute('data-held', 'true');
  });

  it('closes compact input tools on the second button click without leaving input state', () => {
    const onCompactChatStateChange = vi.fn();
    render(
      <App
        chatSurfaceMode="compact"
        compactChatState="input"
        onCompactChatStateChange={onCompactChatStateChange}
      />,
    );

    const actionButton = screen.getByRole('button', { name: '更多工具' });
    fireEvent.click(actionButton);
    fireEvent.click(actionButton);

    expect(document.body.querySelector('.compact-input-tool-drawer')).toHaveAttribute('data-compact-input-tool-drawer-open', 'false');
    fireEvent.click(actionButton);
    expect(document.body.querySelector('.compact-input-tool-drawer')).toHaveAttribute('data-compact-input-tool-drawer-open', 'true');
    expect(document.body.querySelector('[data-compact-geometry-part="inputBody"]')).not.toBeNull();
    expect(onCompactChatStateChange).not.toHaveBeenCalledWith('default');
  });

  it('reopens compact input tools after closing them from a tool toggle tap', () => {
    render(<App chatSurfaceMode="compact" compactChatState="input" />);

    const actionButton = document.body.querySelector('.compact-input-tool-toggle') as HTMLButtonElement;
    const drawer = document.body.querySelector('.compact-input-tool-drawer') as HTMLDivElement;
    expect(actionButton).not.toBeNull();

    const tapToggle = (pointerId: number) => {
      fireEvent.pointerDown(actionButton, { pointerId, button: 0, buttons: 1, pointerType: 'mouse' });
      fireEvent.pointerUp(actionButton, { pointerId, button: 0, pointerType: 'mouse' });
      fireEvent.click(actionButton);
    };

    tapToggle(21);
    expect(drawer).toHaveAttribute('data-compact-input-tool-drawer-open', 'true');

    tapToggle(22);
    expect(drawer).toHaveAttribute('data-compact-input-tool-drawer-open', 'false');

    tapToggle(23);
    expect(drawer).toHaveAttribute('data-compact-input-tool-drawer-open', 'true');
  });

  it('toggles compact input tools only by click and keeps them open through hover, leave and outside presses', () => {
    const originalMatchMedia = window.matchMedia;
    mockHoverCapableMatchMedia();

    try {
      render(<App chatSurfaceMode="compact" compactChatState="input" />);

      const actionButton = screen.getByRole('button', { name: '更多工具' });
      const drawer = document.body.querySelector('.compact-input-tool-drawer') as HTMLDivElement;
      fireEvent.pointerEnter(actionButton, { pointerType: 'mouse' });
      expect(drawer).toHaveAttribute('data-compact-input-tool-drawer-open', 'false');

      fireEvent.click(actionButton);
      expect(drawer).toHaveAttribute('data-compact-input-tool-drawer-open', 'true');
      fireEvent.pointerLeave(actionButton, { clientX: 96, clientY: 96, pointerType: 'mouse' });
      expect(drawer).toHaveAttribute('data-compact-input-tool-drawer-open', 'true');

      // 圆钮是聊天条的一部分：点外面不收
      fireEvent.pointerDown(document.body, { pointerId: 13, button: 0, buttons: 1, pointerType: 'mouse' });
      expect(drawer).toHaveAttribute('data-compact-input-tool-drawer-open', 'true');

      // 圆钮这时是叉：再点一下收起
      fireEvent.click(screen.getByRole('button', { name: 'Hide tools' }));
      expect(drawer).toHaveAttribute('data-compact-input-tool-drawer-open', 'false');

      // Esc 也收
      fireEvent.click(screen.getByRole('button', { name: '更多工具' }));
      expect(drawer).toHaveAttribute('data-compact-input-tool-drawer-open', 'true');
      fireEvent.keyDown(document, { key: 'Escape' });
      expect(drawer).toHaveAttribute('data-compact-input-tool-drawer-open', 'false');
    } finally {
      window.matchMedia = originalMatchMedia;
    }
  });

  it('returns empty compact input to subtitle state when desktop pointer leaves native hit regions but keeps the drawer', () => {
    const onCompactChatStateChange = vi.fn();
    const { container } = render(<ControlledCompactApp onCompactChatStateChange={onCompactChatStateChange} />);

    fireEvent.click(screen.getByRole('button', { name: '更多工具' }));
    fireEvent(window, new CustomEvent('neko:desktop-compact-pointer-outside'));

    // 空着的输入态照旧收回（界面真的回到字幕态）；圆钮是聊天条的一部分，点外面不收
    expect(onCompactChatStateChange).toHaveBeenCalledWith('default');
    expect(container.querySelector('.app-shell')).toHaveAttribute('data-compact-chat-state', 'default');
    expect(document.body.querySelector('.compact-input-tool-drawer')).toHaveAttribute('data-compact-input-tool-drawer-open', 'true');
  });

  it('keeps compact input open with draft text when desktop compact pointer leaves native hit regions', () => {
    const onCompactChatStateChange = vi.fn();
    render(
      <App
        chatSurfaceMode="compact"
        compactChatState="input"
        onCompactChatStateChange={onCompactChatStateChange}
      />,
    );

    const input = screen.getByPlaceholderText('Type a message...');
    fireEvent.change(input, { target: { value: 'draft' } });
    fireEvent(window, new CustomEvent('neko:desktop-compact-pointer-outside'));

    expect(document.body.querySelector('.compact-input-tool-drawer')).toHaveAttribute('data-compact-input-tool-drawer-open', 'false');
    expect(onCompactChatStateChange).not.toHaveBeenCalledWith('default');
  });

  it('switches the compact action button to the paw when text is entered and moves the plus out', () => {
    const onComposerSubmit = vi.fn();
    render(
      <App
        chatSurfaceMode="compact"
        compactChatState="input"
        onComposerSubmit={onComposerSubmit}
      />,
    );

    const toolToggle = screen.getByRole('button', { name: '更多工具' });
    fireEvent.click(toolToggle);
    const input = screen.getByPlaceholderText('Type a message...');
    fireEvent.change(input, { target: { value: 'Test compact send' } });

    // 打了字圆钮照样开着（先打字再加图也行）
    expect(document.body.querySelector('.compact-input-tool-drawer')).toHaveAttribute('data-compact-input-tool-drawer-open', 'true');
    const sendButton = screen.getByRole('button', { name: 'Send' });
    expect(sendButton).toBe(toolToggle);
    expect(sendButton).toHaveAttribute('type', 'submit');
    expect(sendButton).toHaveAttribute('data-face', 'send');
    expect(sendButton.querySelector('.compact-orb-paw')).not.toBeNull();
    // 「回车发送，Shift+回车换行」挪到了圆钮的悬停提示里
    expect(sendButton).toHaveAttribute('data-neko-tooltip', 'Type a message...');
    // 加号没有消失：缩小挪到圆钮左边成为一颗小钮，圆钮放出来时它是叉
    const plus = document.body.querySelector('.compact-input-tool-plus') as HTMLButtonElement;
    expect(plus).toHaveAttribute('data-out', 'true');
    expect(plus).toHaveAttribute('data-open', 'true');
    expect(plus).toHaveAttribute('tabindex', '0');
    expect(plus).toHaveAttribute('aria-label', 'Hide tools');
    fireEvent.click(plus);
    expect(document.body.querySelector('.compact-input-tool-drawer')).toHaveAttribute('data-compact-input-tool-drawer-open', 'false');
    expect(plus).toHaveAttribute('aria-label', '更多工具');
    fireEvent.click(plus);
    expect(document.body.querySelector('.compact-input-tool-drawer')).toHaveAttribute('data-compact-input-tool-drawer-open', 'true');

    fireEvent.click(sendButton);
    expect(onComposerSubmit).toHaveBeenCalledWith({ text: 'Test compact send', submitMethod: 'button' });
  });

  it('keeps controlled compact input focused after submitting text for continuous typing', async () => {
    const onComposerSubmit = vi.fn();

    function CompactContinuousInputHarness() {
      const [compactChatState, setCompactChatState] = useState<CompactChatState>('input');
      return (
        <App
          chatSurfaceMode="compact"
          compactChatState={compactChatState}
          onCompactChatStateChange={setCompactChatState}
          onComposerSubmit={onComposerSubmit}
        />
      );
    }

    const { container } = render(<CompactContinuousInputHarness />);

    const input = screen.getByPlaceholderText('Type a message...');
    fireEvent.change(input, { target: { value: 'First compact message' } });
    const sendButton = screen.getByRole('button', { name: 'Send' });
    sendButton.focus();
    expect(document.activeElement).toBe(sendButton);
    fireEvent.click(sendButton);

    expect(onComposerSubmit).toHaveBeenCalledWith({ text: 'First compact message', submitMethod: 'button' });
    expect(container.querySelector('.app-shell')).toHaveAttribute('data-compact-chat-state', 'input');
    expect(screen.getByPlaceholderText('Type a message...')).toHaveValue('');
    await waitFor(() => {
      expect(document.activeElement).toBe(screen.getByPlaceholderText('Type a message...'));
    });
    const refocusedInput = screen.getByPlaceholderText('Type a message...') as HTMLTextAreaElement;
    expect(refocusedInput.selectionStart).toBe(refocusedInput.value.length);
    expect(refocusedInput.selectionEnd).toBe(refocusedInput.value.length);
  });

  it('returns empty compact input to subtitle state when it loses focus', async () => {
    const onCompactChatStateChange = vi.fn();
    const outsideButton = document.createElement('button');
    document.body.appendChild(outsideButton);

    try {
    render(
      <App
        chatSurfaceMode="compact"
        compactChatState="input"
        onCompactChatStateChange={onCompactChatStateChange}
      />,
    );

    const input = screen.getByPlaceholderText('Type a message...');
    input.focus();
    outsideButton.focus();
    fireEvent.blur(input, { relatedTarget: outsideButton });

    await act(async () => {
      await new Promise((resolve) => window.setTimeout(resolve, 0));
    });

    expect(onCompactChatStateChange).toHaveBeenCalledWith('default');
    } finally {
      outsideButton.remove();
    }
  });

  it('returns empty compact input to subtitle state on window blur even when focus remains in the compact shell', async () => {
    const onCompactChatStateChange = vi.fn();
    render(
      <App
        chatSurfaceMode="compact"
        compactChatState="input"
        onCompactChatStateChange={onCompactChatStateChange}
      />,
    );

    const input = screen.getByPlaceholderText('Type a message...');
    input.focus();
    const hasFocus = vi.spyOn(document, 'hasFocus').mockReturnValue(false);
    try {
      fireEvent(window, new Event('blur'));

      await act(async () => {
        await new Promise((resolve) => window.setTimeout(resolve, 0));
      });

      expect(onCompactChatStateChange).toHaveBeenCalledWith('default');
    } finally {
      hasFocus.mockRestore();
    }
  });

  it.each([false, true])('preserves native guide input and tools across desktop outside events (drawer open: %s)', async (drawerOpen) => {
    vi.useFakeTimers();
    const onCompactChatStateChange = vi.fn();
    const layer = document.createElement('div');
    layer.className = 'click-guide-layer click-guide-native';
    layer.style.visibility = 'hidden';
    document.body.appendChild(layer);
    try {
      const { container } = render(<ControlledCompactApp onCompactChatStateChange={onCompactChatStateChange} />);
      const input = screen.getByPlaceholderText('Type a message...');
      input.focus();
      if (drawerOpen) fireEvent.click(screen.getByRole('button', { name: '更多工具' }));
      onCompactChatStateChange.mockClear();
      fireEvent.blur(input);
      fireEvent(window, new Event('blur'));
      fireEvent(window, new CustomEvent('neko:desktop-compact-pointer-outside'));
      await act(async () => { await vi.advanceTimersByTimeAsync(800); });
      expect(onCompactChatStateChange).not.toHaveBeenCalledWith('default');
      expect(document.body.querySelector('.compact-input-tool-drawer')).toHaveAttribute('data-compact-input-tool-drawer-open', String(drawerOpen));
      layer.remove();
      fireEvent(window, new Event('blur'));
      fireEvent(window, new CustomEvent('neko:desktop-compact-pointer-outside'));
      await act(async () => { await vi.advanceTimersByTimeAsync(800); });
      expect(onCompactChatStateChange).toHaveBeenCalledWith('default');
      expect(container.querySelector('.app-shell')).toHaveAttribute('data-compact-chat-state', 'default');
      // 圆钮是聊天条的一部分：点外面不收（输入态照旧收回）
      expect(document.body.querySelector('.compact-input-tool-drawer')).toHaveAttribute('data-compact-input-tool-drawer-open', String(drawerOpen));
    } finally {
      layer.remove();
      vi.useRealTimers();
    }
  });

  it.each(['click-guide-card', 'click-guide-mask', 'click-guide-choice'])('keeps empty compact input open during a press and focus transfer to %s', async (className) => {
    const onCompactChatStateChange = vi.fn();
    const layer = document.createElement('div');
    layer.className = className === 'click-guide-choice' ? className : 'click-guide-layer';
    const control = document.createElement('button');
    control.className = className;
    layer.appendChild(control);
    document.body.appendChild(layer);
    try {
      render(<App chatSurfaceMode="compact" compactChatState="input"
        onCompactChatStateChange={onCompactChatStateChange} />);
      screen.getByPlaceholderText('Type a message...').focus();
      onCompactChatStateChange.mockClear();
      fireEvent.pointerDown(control);
      await act(async () => {
        await new Promise((resolve) => window.setTimeout(resolve, 0));
      });
      expect(onCompactChatStateChange).not.toHaveBeenCalledWith('default');
      await act(async () => {
        control.focus();
        await new Promise((resolve) => window.setTimeout(resolve, 0));
      });
      expect(document.activeElement).toBe(control);
      expect(onCompactChatStateChange).not.toHaveBeenCalledWith('default');
      layer.remove();
      fireEvent.pointerDown(document.body);
      await act(async () => {
        await new Promise((resolve) => window.setTimeout(resolve, 0));
      });
      expect(onCompactChatStateChange).toHaveBeenCalledWith('default');
    } finally {
      layer.remove();
    }
  });

  it('returns empty compact input to subtitle state when a document-level outside pointer starts', async () => {
    const onCompactChatStateChange = vi.fn();
    const outsideButton = document.createElement('button');
    document.body.appendChild(outsideButton);

    try {
      render(
        <App
          chatSurfaceMode="compact"
          compactChatState="input"
          onCompactChatStateChange={onCompactChatStateChange}
        />,
      );

      const input = screen.getByPlaceholderText('Type a message...');
      input.focus();
      fireEvent.pointerDown(outsideButton);

      await act(async () => {
        await new Promise((resolve) => window.setTimeout(resolve, 0));
      });

      expect(onCompactChatStateChange).toHaveBeenCalledWith('default');
    } finally {
      outsideButton.remove();
    }
  });

  it('keeps compact input open when blurred with unsent text', async () => {
    const onCompactChatStateChange = vi.fn();
    render(
      <App
        chatSurfaceMode="compact"
        compactChatState="input"
        onCompactChatStateChange={onCompactChatStateChange}
      />,
    );

    const input = screen.getByPlaceholderText('Type a message...');
    fireEvent.change(input, { target: { value: 'draft' } });
    input.focus();
    fireEvent.blur(input);

    await act(async () => {
      await new Promise((resolve) => window.setTimeout(resolve, 0));
    });

    expect(onCompactChatStateChange).not.toHaveBeenCalledWith('default');
  });

  it('renders grouped assistant messages with a single visible avatar', () => {
    const firstMessage = parseChatMessage({
      id: 'assistant-1',
      role: 'assistant',
      author: 'Neko',
      time: '10:00',
      createdAt: 1,
      blocks: [{ type: 'text', text: 'First message' }],
    });
    const secondMessage = parseChatMessage({
      id: 'assistant-2',
      role: 'assistant',
      author: 'Neko',
      time: '10:01',
      createdAt: 2,
      blocks: [{ type: 'text', text: 'Second message' }],
    });

    const { container } = render(
      <MessageList
        messages={[firstMessage, secondMessage]}
        ariaLabel="Chat messages"
        failedStatusLabel="Failed"
      />,
    );

    expect(screen.getByText('First message')).toBeInTheDocument();
    expect(screen.getByText('Second message')).toBeInTheDocument();
    expect(container.querySelectorAll('.avatar-assistant').length).toBe(1);
    expect(container.querySelectorAll('.avatar-placeholder').length).toBe(1);
  });

  it('renders message status chips for streaming and failed messages', () => {
    const streamingMessage = parseChatMessage({
      id: 'streaming-1',
      role: 'assistant',
      author: 'Neko',
      time: '10:00',
      blocks: [{ type: 'text', text: 'Streaming message' }],
      status: 'streaming',
    });
    const failedMessage = parseChatMessage({
      id: 'failed-1',
      role: 'user',
      author: 'You',
      time: '10:01',
      blocks: [{ type: 'text', text: 'Failed message' }],
      status: 'failed',
    });

    render(
      <MessageList
        messages={[streamingMessage, failedMessage]}
        ariaLabel="Chat messages"
        failedStatusLabel="Failed"
      />,
    );

    expect(screen.getByText('Failed')).toBeInTheDocument();
  });

  it('submits composer text through the new submit callback', () => {
    const onComposerSubmit = vi.fn();
    renderInputApp({ onComposerSubmit });

    const input = screen.getByPlaceholderText('Type a message...');
    fireEvent.change(input, { target: { value: 'Test send' } });
    const enterDispatchResult = fireEvent.keyDown(input, { key: 'Enter', code: 'Enter' });
    expect(enterDispatchResult).toBe(false);
    expect(input).toHaveValue('Test send');
    expect(onComposerSubmit).not.toHaveBeenCalled();
    fireEvent.keyUp(input, { key: 'Enter', code: 'Enter' });

    expect(onComposerSubmit).toHaveBeenCalledWith({ text: 'Test send', submitMethod: 'enter' });
  });

  it('finishes a plain Enter submission when the compact input blurs before keyup', () => {
    const onComposerSubmit = vi.fn();
    renderInputApp({ onComposerSubmit });

    const input = screen.getByPlaceholderText('Type a message...');
    fireEvent.change(input, { target: { value: 'Send on blur' } });
    fireEvent.keyDown(input, { key: 'Enter', code: 'Enter' });
    fireEvent.blur(input);
    fireEvent.keyUp(input, { key: 'Enter', code: 'Enter' });

    expect(onComposerSubmit).toHaveBeenCalledTimes(1);
    expect(onComposerSubmit).toHaveBeenCalledWith({ text: 'Send on blur', submitMethod: 'enter' });
    expect(input).toHaveValue('');
  });

  it('does not turn Shift+Enter or IME confirmation into a submission on blur', () => {
    const onComposerSubmit = vi.fn();
    renderInputApp({ onComposerSubmit });

    const input = screen.getByPlaceholderText('Type a message...');
    fireEvent.change(input, { target: { value: 'Keep draft' } });
    fireEvent.keyDown(input, { key: 'Enter', code: 'Enter', shiftKey: true });
    fireEvent.blur(input);

    fireEvent.focus(input);
    fireEvent.compositionStart(input);
    fireEvent.keyDown(input, {
      key: 'Enter',
      code: 'Enter',
      isComposing: true,
    });
    fireEvent.blur(input);

    expect(onComposerSubmit).not.toHaveBeenCalled();
    expect(input).toHaveValue('Keep draft');
  });

  it('submits plain Enter when WebKit inserts a line break before keyup', () => {
    const onComposerSubmit = vi.fn();
    renderInputApp({ onComposerSubmit });

    const input = screen.getByPlaceholderText('Type a message...');
    fireEvent.change(input, { target: { value: 'Send without newline' } });
    fireEvent.keyDown(input, { key: 'Enter', code: 'Enter' });
    fireEvent.input(input, {
      target: { value: 'Send without\nnewline' },
      inputType: 'insertLineBreak',
    });
    fireEvent.keyUp(input, { key: 'Enter', code: 'Enter' });

    expect(onComposerSubmit).toHaveBeenCalledWith({ text: 'Send without newline', submitMethod: 'enter' });
    expect(input).toHaveValue('');
  });

  it('uses the value diff fallback when WebKit omits inputType for a line break', () => {
    const onComposerSubmit = vi.fn();
    renderInputApp({ onComposerSubmit });

    const input = screen.getByPlaceholderText('Type a message...');
    fireEvent.change(input, { target: { value: 'Fallback send' } });
    fireEvent.keyDown(input, { key: 'Enter', code: 'Enter' });
    fireEvent.input(input, {
      target: { value: 'Fallback\n send' },
    });
    fireEvent.keyUp(input, { key: 'Enter', code: 'Enter' });

    expect(onComposerSubmit).toHaveBeenCalledWith({ text: 'Fallback send', submitMethod: 'enter' });
  });

  it('treats an inputType-less text replacement as an IME candidate commit', () => {
    const onComposerSubmit = vi.fn();
    renderInputApp({ onComposerSubmit });

    const input = screen.getByPlaceholderText('Type a message...');
    fireEvent.change(input, { target: { value: '候选' } });
    fireEvent.keyDown(input, { key: 'Enter', code: 'Enter' });
    fireEvent.input(input, {
      target: { value: 'candidate' },
    });
    fireEvent.keyUp(input, { key: 'Enter', code: 'Enter' });

    expect(onComposerSubmit).not.toHaveBeenCalled();
    expect(input).toHaveValue('candidate');

    pressEnter(input);
    expect(onComposerSubmit).toHaveBeenCalledWith({ text: 'candidate', submitMethod: 'enter' });
  });

  it('keeps a Shift+Enter line break without submitting', () => {
    const onComposerSubmit = vi.fn();
    renderInputApp({ onComposerSubmit });

    const input = screen.getByPlaceholderText('Type a message...');
    fireEvent.change(input, { target: { value: 'First line' } });
    const shiftEnterDispatchResult = fireEvent.keyDown(input, {
      key: 'Enter',
      code: 'Enter',
      shiftKey: true,
    });
    expect(shiftEnterDispatchResult).toBe(true);
    fireEvent.input(input, {
      target: { value: 'First line\n' },
      inputType: 'insertLineBreak',
    });
    fireEvent.keyUp(input, { key: 'Enter', code: 'Enter', shiftKey: true });

    expect(onComposerSubmit).not.toHaveBeenCalled();
    expect(input).toHaveValue('First line\n');
  });

  it('uses the first Enter to confirm active IME text and the second Enter to submit', () => {
    const onComposerSubmit = vi.fn();
    renderInputApp({ onComposerSubmit });

    const input = screen.getByPlaceholderText('Type a message...');
    fireEvent.compositionStart(input);
    fireEvent.change(input, { target: { value: '你好' } });
    fireEvent.keyDown(input, {
      key: 'Enter',
      code: 'Enter',
      isComposing: true,
    });
    fireEvent.compositionEnd(input);
    fireEvent.submit(input.closest('form')!);
    fireEvent.keyUp(input, { key: 'Enter', code: 'Enter' });

    expect(onComposerSubmit).not.toHaveBeenCalled();
    expect(input).toHaveValue('你好');

    pressEnter(input);
    expect(onComposerSubmit).toHaveBeenCalledWith({ text: '你好', submitMethod: 'enter' });
  });

  it('treats macOS WebKit keyCode 229 as IME confirmation until keyup', () => {
    const onComposerSubmit = vi.fn();
    renderInputApp({ onComposerSubmit });

    const input = screen.getByPlaceholderText('Type a message...');
    fireEvent.compositionStart(input);
    fireEvent.change(input, { target: { value: '你好' } });
    fireEvent.keyDown(input, {
      key: 'Enter',
      code: 'Enter',
      keyCode: 229,
      isComposing: true,
    });
    fireEvent.compositionEnd(input);
    fireEvent.input(input, {
      target: { value: '你好' },
      inputType: 'insertText',
    });
    fireEvent.submit(input.closest('form')!);
    fireEvent.keyUp(input, { key: 'Enter', code: 'Enter' });

    expect(onComposerSubmit).not.toHaveBeenCalled();
    expect(input).toHaveValue('你好');

    pressEnter(input);
    expect(onComposerSubmit).toHaveBeenCalledWith({ text: '你好', submitMethod: 'enter' });
  });

  it('submits on the first Enter after an IME commit completed without Enter', () => {
    const onComposerSubmit = vi.fn();
    renderInputApp({ onComposerSubmit });

    const input = screen.getByPlaceholderText('Type a message...');
    fireEvent.compositionStart(input);
    fireEvent.change(input, { target: { value: '你好' } });
    fireEvent.compositionEnd(input);

    pressEnter(input);
    expect(onComposerSubmit).toHaveBeenCalledWith({ text: '你好', submitMethod: 'enter' });
  });

  it('does not submit an ASCII candidate committed without composition metadata', () => {
    const onComposerSubmit = vi.fn();
    renderInputApp({ onComposerSubmit });

    const input = screen.getByPlaceholderText('Type a message...');
    fireEvent.change(input, { target: { value: 'ok' } });
    fireEvent.keyDown(input, { key: 'Enter', code: 'Enter' });
    fireEvent.input(input, {
      target: { value: 'ok' },
      inputType: 'insertText',
    });
    fireEvent.submit(input.closest('form')!);
    fireEvent.keyUp(input, { key: 'Enter', code: 'Enter' });

    expect(onComposerSubmit).not.toHaveBeenCalled();
    expect(input).toHaveValue('ok');

    pressEnter(input);
    expect(onComposerSubmit).toHaveBeenCalledWith({ text: 'ok', submitMethod: 'enter' });
  });

  it('allows an explicit pointer send while an IME composition is active', () => {
    const onComposerSubmit = vi.fn();
    renderInputApp({ onComposerSubmit });

    const input = screen.getByPlaceholderText('Type a message...');
    fireEvent.compositionStart(input);
    fireEvent.change(input, { target: { value: '你好' } });
    fireEvent.click(screen.getByRole('button', { name: 'Send' }), { detail: 1 });

    expect(onComposerSubmit).toHaveBeenCalledWith({ text: '你好', submitMethod: 'button' });
  });

  it('disables composer submission while the home tutorial owns interaction', () => {
    const onComposerSubmit = vi.fn();
    renderInputApp({ composerDisabled: true, onComposerSubmit });

    const input = screen.getByPlaceholderText('Type a message...');
    expect(input).toBeDisabled();
    fireEvent.change(input, { target: { value: 'Blocked send' } });
    fireEvent.keyDown(input, { key: 'Enter', code: 'Enter' });

    expect(onComposerSubmit).not.toHaveBeenCalled();
    expect(input).toHaveValue('');
    expect(screen.getByRole('button', { name: '更多工具' })).toBeDisabled();
  });

  it('locks only compact text entry while tutorial input lock is active', async () => {
    const onComposerSubmit = vi.fn();
    const onComposerImportImage = vi.fn();
    renderInputApp({
      compactInputLocked: true,
      onComposerSubmit,
      onComposerImportImage,
    });

    const input = screen.getByPlaceholderText('Type a message...');
    expect(input).not.toBeDisabled();
    expect(input).toHaveAttribute('readonly');

    fireEvent.change(input, { target: { value: 'Blocked send' } });
    fireEvent.keyDown(input, { key: 'Enter', code: 'Enter' });
    expect(onComposerSubmit).not.toHaveBeenCalled();

    await openCompactInputTools();
    const importButton = document.body.querySelector('.compact-input-tool-item-import') as HTMLButtonElement;
    fireEvent.click(importButton);
    expect(onComposerImportImage).toHaveBeenCalledTimes(1);
  });

  it('does not render a local optimistic user bubble before the host echoes messages', () => {
    const onComposerSubmit = vi.fn();
    renderInputApp({ onComposerSubmit });

    const input = screen.getByPlaceholderText('Type a message...');
    fireEvent.change(input, { target: { value: 'No local optimistic bubble' } });
    pressEnter(input);

    expect(onComposerSubmit).toHaveBeenCalledWith({ text: 'No local optimistic bubble', submitMethod: 'enter' });
    expect(screen.queryByText('No local optimistic bubble')).not.toBeInTheDocument();
    expect(screen.queryByText('You')).not.toBeInTheDocument();
  });

  it('renders composer tool buttons and calls the React callbacks', async () => {
    const onComposerImportImage = vi.fn();
    const onComposerScreenshot = vi.fn();

    renderInputApp({
      onComposerImportImage,
      onComposerScreenshot,
    });

    await openCompactInputTools();

    const importButton = document.body.querySelector('.compact-input-tool-item-import') as HTMLButtonElement;
    fireEvent.click(importButton);
    expect(onComposerImportImage).toHaveBeenCalledTimes(1);

    await openCompactInputTools();
    const screenshotButton = document.body.querySelector('.compact-input-tool-item-screenshot') as HTMLButtonElement;
    fireEvent.click(screenshotButton);
    expect(onComposerScreenshot).toHaveBeenCalledTimes(1);
  });

  it('renders pending composer attachments and removes them through callback', () => {
    const onComposerRemoveAttachment = vi.fn();

    const { container } = render(
      <App
        composerAttachments={[
          { id: 'img-1', url: 'data:image/png;base64,aaa', alt: 'Screenshot 1' },
        ]}
        onComposerRemoveAttachment={onComposerRemoveAttachment}
      />,
    );

    const viewport = container.querySelector('.composer-attachment-viewport');
    expect(viewport).toHaveClass('composer-attachment-viewport-compact');
    expect(viewport).toHaveAttribute('data-compact-geometry-item', 'attachments');
    expect(container.querySelector('.compact-chat-surface-shell .composer-attachment-viewport')).toBe(viewport);
    expect(container.querySelector('.composer-panel > .composer-attachments')).toBeNull();
    expect(screen.getByAltText('Screenshot 1')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Remove image: Screenshot 1' }));

    expect(onComposerRemoveAttachment).toHaveBeenCalledWith('img-1');
  });

  it('renders a single shared remove icon for full chat attachments', () => {
    const { container } = render(
      <App
        chatSurfaceMode="full"
        composerAttachments={[
          { id: 'img-1', url: 'data:image/png;base64,aaa', alt: 'Screenshot 1' },
        ]}
      />,
    );

    const removeButton = screen.getByRole('button', { name: 'Remove image: Screenshot 1' });
    expect(removeButton.textContent).toBe('');
    // 叉是登记表的 x 图标，只有这一个
    expect(removeButton.childElementCount).toBe(1);
    expect(removeButton.querySelector(':scope > svg.nk-icon[data-nk-icon="x"]')).not.toBeNull();
    expect(container.querySelector('.composer-panel > .composer-attachments')).not.toBeNull();
  });

  it('keeps pending composer attachments locked while the composer is disabled', () => {
    const onComposerRemoveAttachment = vi.fn();

    render(
      <App
        composerDisabled
        composerAttachments={[
          { id: 'img-1', url: 'data:image/png;base64,aaa', alt: 'Screenshot 1' },
        ]}
        onComposerRemoveAttachment={onComposerRemoveAttachment}
      />,
    );

    const removeButton = screen.getByRole('button', { name: 'Remove image: Screenshot 1' });
    expect(removeButton).toBeDisabled();
    fireEvent.click(removeButton);

    expect(onComposerRemoveAttachment).not.toHaveBeenCalled();
  });

  it('uses viewport positioning for cat-paw reward drops', async () => {
    const onAvatarInteraction = vi.fn();
    const randomSpy = vi.spyOn(Math, 'random').mockReturnValue(0.1);
    const live2dContainer = document.createElement('div');
    live2dContainer.id = 'live2d-container';
    Object.defineProperty(live2dContainer, 'getClientRects', {
      configurable: true,
      value: () => [{ width: 100, height: 100 }],
    });
    document.body.appendChild(live2dContainer);

    Object.assign(window, {
      live2dManager: {
        currentModel: {},
        getModelScreenBounds: () => ({
          left: 100,
          right: 220,
          top: 100,
          bottom: 220,
          width: 120,
          height: 120,
        }),
      },
    });

    try {
      const { container } = renderInputApp({ onAvatarInteraction });

      await openCompactInputTools();
        fireEvent.click(screen.getByRole('button', { name: '猫爪' }));

      tapAvatarTool(190, 190);

      expect(onAvatarInteraction).toHaveBeenCalledWith(expect.objectContaining({
        toolId: 'fist',
        rewardDrop: true,
      }));

      const firstDrop = container.querySelector<HTMLElement>('.avatar-tool-random-scatter-particle');
      expect(firstDrop).not.toBeNull();
      expect(window.getComputedStyle(firstDrop!).position).toBe('fixed');
      expect(firstDrop).toHaveStyle({
        left: '171px',
        top: '159px',
      });
    } finally {
      randomSpy.mockRestore();
      delete (window as Window & { live2dManager?: unknown }).live2dManager;
      live2dContainer.remove();
    }
  });

  it('escalates lollipop interactions from normal to burst on repeated in-range taps', async () => {
    const onAvatarInteraction = vi.fn();
    const live2dContainer = document.createElement('div');
    live2dContainer.id = 'live2d-container';
    Object.defineProperty(live2dContainer, 'getClientRects', {
      configurable: true,
      value: () => [{ width: 100, height: 100 }],
    });
    document.body.appendChild(live2dContainer);

    Object.assign(window, {
      live2dManager: {
        currentModel: {},
        getModelScreenBounds: () => ({
          left: 100,
          right: 200,
          top: 100,
          bottom: 200,
          width: 100,
          height: 100,
        }),
      },
    });

    try {
      renderInputApp({ onAvatarInteraction });

      await openCompactInputTools();
        fireEvent.click(screen.getByRole('button', { name: '棒棒糖' }));

      for (let index = 0; index < 6; index += 1) {
        tapAvatarTool(150, 150);
      }

      expect(onAvatarInteraction).toHaveBeenCalledTimes(6);
      expect(onAvatarInteraction.mock.calls[0]?.[0]).toEqual(expect.objectContaining({
        toolId: 'lollipop',
        actionId: 'offer',
        intensity: 'normal',
      }));
      expect(onAvatarInteraction.mock.calls[1]?.[0]).toEqual(expect.objectContaining({
        toolId: 'lollipop',
        actionId: 'tease',
        intensity: 'normal',
      }));
      expect(onAvatarInteraction.mock.calls[2]?.[0]).toEqual(expect.objectContaining({
        toolId: 'lollipop',
        actionId: 'tap_soft',
        intensity: 'rapid',
      }));
      expect(onAvatarInteraction.mock.calls[5]?.[0]).toEqual(expect.objectContaining({
        toolId: 'lollipop',
        actionId: 'tap_soft',
        intensity: 'burst',
      }));
    } finally {
      delete (window as Window & { live2dManager?: unknown }).live2dManager;
      live2dContainer.remove();
    }
  });

  it('expands the lollipop in avatar range and keeps the icon stable across brief bounds gaps', async () => {
    vi.useFakeTimers();
    const onAvatarToolStateChange = vi.fn();
    const live2dContainer = document.createElement('div');
    live2dContainer.id = 'live2d-container';
    Object.defineProperty(live2dContainer, 'getClientRects', {
      configurable: true,
      value: () => [{ width: 100, height: 100 }],
    });
    document.body.appendChild(live2dContainer);

    let boundsAvailable = true;
    Object.assign(window, {
      live2dManager: {
        currentModel: {},
        getModelScreenBounds: () => (boundsAvailable
          ? {
            left: 100,
            right: 200,
            top: 100,
            bottom: 200,
            width: 100,
            height: 100,
          }
          : null),
      },
    });

    try {
      renderInputApp({ onAvatarToolStateChange });

      fireEvent.click(screen.getByRole('button', { name: '更多工具' }));
      await act(async () => {
        await vi.advanceTimersByTimeAsync(240);
      });
        fireEvent.click(screen.getByRole('button', { name: '棒棒糖' }));
      fireEvent.pointerMove(window, { clientX: 150, clientY: 150 });

      await act(async () => {
        await vi.advanceTimersByTimeAsync(90);
      });

      const avatarImage = () => document.body.querySelector('.avatar-tool-visual-overlay-image-lollipop');
      expect(avatarImage()).toHaveAttribute('src', '/static/assets/avatar-tools/lollipop/primary-icon.png');
      expect(onAvatarToolStateChange).toHaveBeenCalledWith(expect.objectContaining({
        active: true,
        toolId: 'lollipop',
        imageKind: 'icon',
        withinAvatarRange: true,
      }));

      boundsAvailable = false;
      fireEvent.pointerMove(window, { clientX: 150, clientY: 150 });

      await act(async () => {
        await vi.advanceTimersByTimeAsync(90);
      });

      expect(avatarImage()).toHaveAttribute('src', '/static/assets/avatar-tools/lollipop/primary-icon.png');

      await act(async () => {
        await vi.advanceTimersByTimeAsync(200);
      });
      fireEvent.pointerMove(window, { clientX: 150, clientY: 150 });

      await act(async () => {
        await vi.advanceTimersByTimeAsync(90);
      });

      expect(avatarImage()).toHaveAttribute('src', '/static/assets/avatar-tools/lollipop/primary-icon.png');
    } finally {
      vi.useRealTimers();
      delete (window as Window & { live2dManager?: unknown }).live2dManager;
      live2dContainer.remove();
    }
  });

  it('keeps the progressed lollipop variant when the pointer leaves the avatar range', async () => {
    const onAvatarToolStateChange = vi.fn();
    const live2dContainer = document.createElement('div');
    live2dContainer.id = 'live2d-container';
    Object.defineProperty(live2dContainer, 'getClientRects', {
      configurable: true,
      value: () => [{ width: 100, height: 100 }],
    });
    document.body.appendChild(live2dContainer);
    const restoreLive2dManager = installLive2dBoundsMock();

    try {
      renderInputApp({ onAvatarToolStateChange });
      await openCompactInputTools();
        fireEvent.click(screen.getByRole('button', { name: '棒棒糖' }));
      fireEvent.pointerMove(window, { clientX: 150, clientY: 150 });

      await waitFor(() => {
        expect(onAvatarToolStateChange).toHaveBeenLastCalledWith(expect.objectContaining({
          toolId: 'lollipop',
          variant: 'primary',
          withinAvatarRange: true,
        }));
      });

      tapAvatarTool(150, 150);
      await waitFor(() => {
        expect(onAvatarToolStateChange).toHaveBeenLastCalledWith(expect.objectContaining({
          toolId: 'lollipop',
          variant: 'secondary',
          avatarRangeVariant: 'secondary',
        }));
      });

      fireEvent.blur(window);
      expect(onAvatarToolStateChange).toHaveBeenLastCalledWith(expect.objectContaining({
        toolId: 'lollipop',
        variant: 'secondary',
        avatarRangeVariant: 'secondary',
        withinAvatarRange: false,
        insideHostWindow: false,
      }));
    } finally {
      restoreLive2dManager();
      live2dContainer.remove();
    }
  });

  it('does not emit avatar interactions when compact UI overlaps the avatar hit range', async () => {
    const onAvatarInteraction = vi.fn();
    const live2dContainer = document.createElement('div');
    live2dContainer.id = 'live2d-container';
    Object.defineProperty(live2dContainer, 'getClientRects', {
      configurable: true,
      value: () => [{ width: 100, height: 100 }],
    });
    document.body.appendChild(live2dContainer);

    const compactButton = document.createElement('button');
    compactButton.className = 'live2d-floating-btn';
    document.body.appendChild(compactButton);

    const originalElementsFromPoint = document.elementsFromPoint;
    Object.defineProperty(document, 'elementsFromPoint', {
      configurable: true,
      value: () => [compactButton],
    });

    Object.assign(window, {
      live2dManager: {
        currentModel: {},
        getModelScreenBounds: () => ({
          left: 100,
          right: 200,
          top: 100,
          bottom: 200,
          width: 100,
          height: 100,
        }),
      },
    });

    try {
      renderInputApp({ onAvatarInteraction });

      await openCompactInputTools();
        fireEvent.click(screen.getByRole('button', { name: '棒棒糖' }));
      tapAvatarTool(150, 150);

      expect(onAvatarInteraction).not.toHaveBeenCalled();
    } finally {
      Object.defineProperty(document, 'elementsFromPoint', {
        configurable: true,
        value: originalElementsFromPoint || (() => []),
      });
      delete (window as Window & { live2dManager?: unknown }).live2dManager;
      compactButton.remove();
      live2dContainer.remove();
    }
  });

  it('picks up a prop with one click, puts it down with the next, and holds only one at a time', async () => {
    renderInputApp();

    await openCompactInputTools();
    const lollipopButton = document.body.querySelector<HTMLButtonElement>('[data-avatar-tool-id="lollipop"]')!;
    const fistButton = document.body.querySelector<HTMLButtonElement>('[data-avatar-tool-id="fist"]')!;
    expect(lollipopButton).not.toBeNull();
    expect(lollipopButton).toHaveAttribute('aria-pressed', 'false');

    fireEvent.click(lollipopButton);
    expect(queryAvatarToolVisualOverlay()).not.toBeNull();
    expect(lollipopButton).toHaveAttribute('aria-pressed', 'true');
    // 拿着道具时这一串不收（道具的效果在她身上，换一样、放下都还要用它）
    expect(getCompactToolDrawer()).toHaveAttribute('data-compact-input-tool-drawer-open', 'true');
    expect(document.body.querySelector('.compact-tool-hint')).toHaveTextContent('棒棒糖');

    // 点另一样就是换
    fireEvent.click(fistButton);
    expect(lollipopButton).toHaveAttribute('aria-pressed', 'false');
    expect(fistButton).toHaveAttribute('aria-pressed', 'true');

    fireEvent.click(fistButton);
    expect(queryAvatarToolVisualOverlay()).toBeNull();
    expect(fistButton).toHaveAttribute('aria-pressed', 'false');
  });

  it('puts the prop down on Esc first, then folds the buttons', async () => {
    renderInputApp();
    await openCompactInputTools();
    fireEvent.click(document.body.querySelector('[data-avatar-tool-id="lollipop"]') as HTMLButtonElement);
    expect(queryAvatarToolVisualOverlay()).not.toBeNull();

    fireEvent.keyDown(document, { key: 'Escape' });
    expect(queryAvatarToolVisualOverlay()).toBeNull();
    expect(getCompactToolDrawer()).toHaveAttribute('data-compact-input-tool-drawer-open', 'true');

    fireEvent.keyDown(document, { key: 'Escape' });
    expect(getCompactToolDrawer()).toHaveAttribute('data-compact-input-tool-drawer-open', 'false');
  });

  it('reports every button, the arrange button and the tray as hit regions so the desktop shell lets them be clicked', async () => {
    renderInputApp();
    const drawer = getCompactToolDrawer()!;
    // 收着的时候什么都不报
    expect(drawer).not.toHaveAttribute('data-compact-geometry-owner');
    await openCompactInputTools();
    const regions = () => Array.from(document.body.querySelectorAll('.compact-tool-hang [data-compact-hit-region="true"]'))
      .map(element => element.getAttribute('data-compact-hit-region-id'));
    expect(regions()).toEqual([
      'input:tool:screenshot', 'input:tool:import', 'input:tool:jukebox', 'input:tool:galgame',
      'input:tool:lollipop', 'input:tool:fist', 'input:tool-arrange',
    ]);

    enterArrange();
    expect(regions()).toContain('input:tool-tray');
    // 候选面板整块是一个区域，里面的格子不另报（自制道具最多 64 个，壳那边总数有上限）
    const tray = document.body.querySelector('.compact-tool-tray')!;
    expect(tray.querySelectorAll('[data-compact-hit-region]')).toHaveLength(0);
    // 外面那一层只撑桌面窗口的大小
    const float = tray.closest('.compact-tool-float')!;
    expect(float).toHaveAttribute('data-compact-geometry-owner', 'surface');
    expect(float).toHaveAttribute('data-compact-geometry-hit-scope', 'children');
    expect(float).not.toHaveAttribute('data-compact-geometry-item');
  });

  it('keeps the prop in hand while the buttons are folded, shows a dot on the plus, and lights it again when reopened', async () => {
    const { container } = renderInputApp();

    await openCompactInputTools();
    fireEvent.click(document.body.querySelector('[data-avatar-tool-id="lollipop"]') as HTMLButtonElement);
    expect(queryAvatarToolVisualOverlay()).not.toBeNull();

    fireEvent.click(container.querySelector('.compact-input-tool-toggle') as HTMLElement);
    expect(getCompactToolDrawer()).toHaveAttribute('data-compact-input-tool-drawer-open', 'false');
    expect(queryAvatarToolVisualOverlay()).not.toBeNull();
    expect(container.querySelector('.compact-input-tool-plus')).toHaveAttribute('data-held', 'true');

    await openCompactInputTools();
    const lollipop = document.body.querySelector('[data-avatar-tool-id="lollipop"]') as HTMLButtonElement;
    expect(lollipop).toHaveAttribute('aria-pressed', 'true');
    expect(container.querySelector('.compact-input-tool-plus')).not.toHaveAttribute('data-held');
    // 重新打开时是亮着的，但不重播「刚刚拿起来」那一下
    expect(lollipop).not.toHaveClass('is-just-lit');
  });

  it('clears an active avatar tool when the tutorial interaction shield takes control', async () => {
    renderInputApp();

    await openCompactInputTools();
    const fistButton = document.body.querySelector<HTMLButtonElement>('[data-avatar-tool-id="fist"]');
    expect(fistButton).not.toBeNull();
    fireEvent.click(fistButton!);
    expect(queryAvatarToolVisualOverlay()).not.toBeNull();

    document.body.classList.add('yui-guide-standalone-input-shield-active');

    await waitFor(() => {
      expect(queryAvatarToolVisualOverlay()).toBeNull();
    });
  });

  it('emits avatar tool state changes for desktop hosts', async () => {
    seedToolbar(['screenshot', 'hammer']);
    const onAvatarToolStateChange = vi.fn();
    const { rerender } = renderInputApp({ onAvatarToolStateChange });

    expect(onAvatarToolStateChange).toHaveBeenCalledWith(expect.objectContaining({
      active: false,
      toolId: null,
      tool: null,
    }));
    expect(onAvatarToolStateChange).toHaveBeenCalledTimes(1);

    rerender(<App compactChatState="input" onAvatarToolStateChange={onAvatarToolStateChange} />);
    expect(onAvatarToolStateChange).toHaveBeenCalledTimes(1);

    onAvatarToolStateChange.mockClear();
    await openCompactInputTools();
    fireEvent.click(screen.getByRole('button', { name: '锤子' }), {
      clientX: 240,
      clientY: 320,
      screenX: 640,
      screenY: 420,
    });

    expect(onAvatarToolStateChange).toHaveBeenCalledWith(expect.objectContaining({
      active: true,
      toolId: 'hammer',
      variant: 'primary',
      imageKind: 'pointer',
      cursorClientX: 240,
      cursorClientY: 320,
      cursorScreenX: 640,
      cursorScreenY: 420,
      tool: expect.objectContaining({
        id: 'hammer',
        pointerImagePath: '/static/assets/avatar-tools/hammer/primary-pointer.png',
        pointerHotspotX: 50,
        pointerHotspotY: 54,
        pointerNaturalWidth: 100,
        pointerNaturalHeight: 96,
        pointerDisplayWidth: 100,
        pointerDisplayHeight: 96,
      }),
    }));
  });

  it('moves the desktop tool visual synchronously with pointer movement', async () => {
    renderInputApp();

    await openCompactInputTools();
    fireEvent.click(screen.getByRole('button', { name: '猫爪' }), {
      clientX: 240,
      clientY: 320,
    });

    const overlay = queryAvatarToolVisualOverlay();
    expect(overlay).not.toBeNull();

    fireEvent.pointerMove(window, { clientX: 420, clientY: 360 });

    expect((overlay as HTMLDivElement).style.transform).toBe('translate3d(398.16px, 334.24px, 0)');
  });

  it('expands the desktop avatar tool overlay when the pointer enters the avatar range', async () => {
    const onAvatarToolStateChange = vi.fn();
    const live2dContainer = document.createElement('div');
    live2dContainer.id = 'live2d-container';
    Object.defineProperty(live2dContainer, 'getClientRects', {
      configurable: true,
      value: () => [{ width: 100, height: 100 }],
    });
    document.body.appendChild(live2dContainer);
    const restoreLive2dManager = installLive2dBoundsMock();

    try {
      renderInputApp({ onAvatarToolStateChange });

      await openCompactInputTools();
        fireEvent.click(screen.getByRole('button', { name: '猫爪' }), {
        clientX: 20,
        clientY: 20,
      });

      const overlay = queryAvatarToolVisualOverlay();
      expect(overlay).not.toBeNull();
      expect(overlay).toHaveClass('is-compact');
      expect(overlay?.querySelector('img')).toHaveAttribute(
        'src',
        '/static/assets/avatar-tools/fist/primary-pointer.png',
      );

      fireEvent.pointerMove(window, { clientX: 150, clientY: 150 });

      await waitFor(() => {
        expect(overlay).not.toHaveClass('is-compact');
        expect(overlay?.querySelector('img')).toHaveAttribute(
          'src',
          '/static/assets/avatar-tools/fist/primary-icon.png',
        );
        expect(onAvatarToolStateChange).toHaveBeenCalledWith(expect.objectContaining({
          active: true,
          toolId: 'fist',
          imageKind: 'icon',
          withinAvatarRange: true,
        }));
      });
    } finally {
      restoreLive2dManager();
      live2dContainer.remove();
    }
  });

  it('expands the desktop hammer overlay on avatar range hover before clicking', async () => {
    seedToolbar(['screenshot', 'hammer']);
    window.localStorage.setItem(COMPACT_EXPORT_HISTORY_OPEN_STORAGE_KEY, 'false');
    const onAvatarToolStateChange = vi.fn();
    const live2dContainer = document.createElement('div');
    live2dContainer.id = 'live2d-container';
    Object.defineProperty(live2dContainer, 'getClientRects', {
      configurable: true,
      value: () => [{ width: 100, height: 100 }],
    });
    document.body.appendChild(live2dContainer);
    const restoreLive2dManager = installLive2dBoundsMock();

    try {
      renderInputApp({ onAvatarToolStateChange });

      await openCompactInputTools();
        fireEvent.click(screen.getByRole('button', { name: '锤子' }), {
        clientX: 20,
        clientY: 20,
      });

      expect(queryAvatarToolImpactPointerImage()).not.toBeNull();

      fireEvent.pointerMove(window, { clientX: 150, clientY: 150 });

      await waitFor(() => {
        expect(queryAvatarToolImpactPointerImage()).toBeNull();
        expect(queryAvatarToolImpactEffect()).not.toHaveClass('is-compact');
        expect(onAvatarToolStateChange).toHaveBeenCalledWith(expect.objectContaining({
          active: true,
          toolId: 'hammer',
          imageKind: 'icon',
          withinAvatarRange: true,
        }));
      });

      onAvatarToolStateChange.mockClear();
      vi.useFakeTimers();
      tapAvatarTool(150, 150);
      fireEvent.pointerMove(window, { clientX: 20, clientY: 20 });

      await act(async () => {
        await vi.advanceTimersByTimeAsync(16);
        await vi.advanceTimersByTimeAsync(220);
      });

      expect(queryAvatarToolImpactPointerImage()).toBeNull();
      const hammerEffectOverlay = queryAvatarToolImpactEffect();
      expect(hammerEffectOverlay).not.toHaveClass('is-compact');
      expect(hammerEffectOverlay?.style.getPropertyValue('--avatar-tool-impact-origin-x')).toBe('80.19px');
      expect(hammerEffectOverlay?.style.getPropertyValue('--avatar-tool-impact-origin-y')).toBe('68px');
      expect(hammerEffectOverlay?.style.getPropertyValue('--avatar-tool-impact-translate-x')).toBe('19.62px');
      expect(hammerEffectOverlay?.style.getPropertyValue('--avatar-tool-impact-translate-y')).toBe('-9.01px');
      expect(hammerEffectOverlay?.style.getPropertyValue('--avatar-tool-impact-rotation')).toBe('34.258deg');
      expect(hammerEffectOverlay?.style.getPropertyValue('--avatar-tool-impact-scale')).toBe('0.999333');
      expect(onAvatarToolStateChange).toHaveBeenCalledWith(expect.objectContaining({
        active: true,
        toolId: 'hammer',
        imageKind: 'icon',
        withinAvatarRange: false,
      }));
    } finally {
      vi.useRealTimers();
      window.localStorage.setItem(COMPACT_EXPORT_HISTORY_OPEN_STORAGE_KEY, 'true');
      restoreLive2dManager();
      live2dContainer.remove();
    }
  });

  it('clears the selected avatar tool when the composer is hidden for voice mode', async () => {
    const { rerender } = renderInputApp();

    await openCompactInputTools();
    fireEvent.click(screen.getByRole('button', { name: '猫爪' }));

    expect(queryAvatarToolVisualOverlay()).not.toBeNull();

    rerender(<App compactChatState="input" composerHidden />);

    expect(queryAvatarToolVisualOverlay()).toBeNull();
  });

  it('clears the selected avatar tool when the host issues a deactivation key', async () => {
    const { rerender } = renderInputApp();

    await openCompactInputTools();
    fireEvent.click(screen.getByRole('button', { name: '猫爪' }));

    expect(queryAvatarToolVisualOverlay()).not.toBeNull();

    rerender(<App compactChatState="input" _avatarToolDeactivationKey="voice-mode-reset-1" />);

    expect(queryAvatarToolVisualOverlay()).toBeNull();
  });

  it('preserves the outside-window state when the host deactivates an avatar tool', async () => {
    const onAvatarToolStateChange = vi.fn();
    const { rerender } = renderInputApp({ onAvatarToolStateChange });

    await openCompactInputTools();
    fireEvent.click(screen.getByRole('button', { name: '猫爪' }));

    onAvatarToolStateChange.mockClear();
    fireEvent.blur(window);
    expect(onAvatarToolStateChange).toHaveBeenLastCalledWith(expect.objectContaining({
      active: true,
      toolId: 'fist',
      insideHostWindow: false,
    }));

    onAvatarToolStateChange.mockClear();
    rerender(<App compactChatState="input" onAvatarToolStateChange={onAvatarToolStateChange} _avatarToolDeactivationKey="voice-mode-reset-2" />);

    expect(onAvatarToolStateChange).toHaveBeenCalledWith(expect.objectContaining({
      active: false,
      toolId: null,
      insideHostWindow: false,
    }));
  });

  it('marks the pointer back inside the host when clearing a tool from the composer', async () => {
    const onAvatarToolStateChange = vi.fn();
    renderInputApp({ onAvatarToolStateChange });

    await openCompactInputTools();
    fireEvent.click(screen.getByRole('button', { name: '猫爪' }));
    expect(queryAvatarToolVisualOverlay()).not.toBeNull();

    fireEvent.blur(window);

    onAvatarToolStateChange.mockClear();
    fireEvent.click(screen.getByRole('button', { name: '猫爪' }));

    expect(onAvatarToolStateChange).toHaveBeenCalledWith(expect.objectContaining({
      active: false,
      toolId: null,
      insideHostWindow: true,
    }));
    expect(queryAvatarToolVisualOverlay()).toBeNull();
  });

  it('never changes the page cursor while the avatar-tool overlay follows focus', async () => {
    const root = document.documentElement;
    root.style.setProperty('cursor', 'text', 'important');
    document.body.style.setProperty('cursor', 'crosshair');
    renderInputApp();

    await openCompactInputTools();
    fireEvent.click(screen.getByRole('button', { name: '猫爪' }));

    expect(queryAvatarToolVisualOverlay()).not.toBeNull();
    expect(root.style.getPropertyValue('cursor')).toBe('text');
    expect(document.body.style.getPropertyValue('cursor')).toBe('crosshair');

    fireEvent.blur(window);

    expect(queryAvatarToolVisualOverlay()).toBeNull();
    expect(root.style.getPropertyValue('cursor')).toBe('text');
    expect(document.body.style.getPropertyValue('cursor')).toBe('crosshair');

    fireEvent.pointerMove(window, { clientX: 180, clientY: 260 });

    expect(queryAvatarToolVisualOverlay()).not.toBeNull();
    expect(root.style.getPropertyValue('cursor')).toBe('text');
    expect(document.body.style.getPropertyValue('cursor')).toBe('crosshair');
    root.style.removeProperty('cursor');
    document.body.style.removeProperty('cursor');
  });

  it('leaves the native cursor visible throughout the Electron chat window', async () => {
    (window as Window & { __NEKO_MULTI_WINDOW__?: boolean }).__NEKO_MULTI_WINDOW__ = true;
    document.documentElement.style.setProperty('cursor', 'text');
    document.body.style.setProperty('cursor', 'crosshair');

    try {
      renderInputApp();

      await openCompactInputTools();
        fireEvent.click(screen.getByRole('button', { name: '猫爪' }));

      expect(queryAvatarToolVisualOverlay()).toBeNull();
      expect(document.documentElement.style.getPropertyValue('cursor')).toBe('text');
      expect(document.body.style.getPropertyValue('cursor')).toBe('crosshair');

      fireEvent.pointerOut(window, { relatedTarget: null, clientX: 160, clientY: 220 });
      expect(queryAvatarToolVisualOverlay()).toBeNull();
      expect(document.documentElement.style.getPropertyValue('cursor')).toBe('text');

      fireEvent.pointerOut(window, { relatedTarget: null, clientX: -1, clientY: 220 });

      expect(queryAvatarToolVisualOverlay()).toBeNull();
      expect(document.body.style.getPropertyValue('cursor')).toBe('crosshair');
    } finally {
      document.documentElement.style.removeProperty('cursor');
      document.body.style.removeProperty('cursor');
      delete (window as Window & { __NEKO_MULTI_WINDOW__?: boolean }).__NEKO_MULTI_WINDOW__;
    }
  });

  it('keeps the hammer outside-click feedback active for 220ms after the latest click', async () => {
    seedToolbar(['screenshot', 'hammer']);
    const live2dContainer = document.createElement('div');
    live2dContainer.id = 'live2d-container';
    Object.defineProperty(live2dContainer, 'getClientRects', {
      configurable: true,
      value: () => [{ width: 100, height: 100 }],
    });
    document.body.appendChild(live2dContainer);
    const restoreLive2dManager = installLive2dBoundsMock();

    try {
      renderInputApp();
      await openCompactInputTools();
        fireEvent.click(screen.getByRole('button', { name: '锤子' }));
      vi.useFakeTimers();

      fireEvent.pointerDown(window, { button: 0, clientX: 20, clientY: 20 });
      await act(async () => {
        await vi.advanceTimersByTimeAsync(150);
      });
      fireEvent.pointerDown(window, { button: 0, clientX: 20, clientY: 20 });
      await act(async () => {
        await vi.advanceTimersByTimeAsync(100);
      });

      expect(queryAvatarToolImpactPointerImage()).toHaveAttribute(
        'src',
        '/static/assets/avatar-tools/hammer/secondary-pointer.png',
      );

      await act(async () => {
        await vi.advanceTimersByTimeAsync(120);
      });
      expect(queryAvatarToolImpactPointerImage()).toHaveAttribute(
        'src',
        '/static/assets/avatar-tools/hammer/primary-pointer.png',
      );
    } finally {
      vi.useRealTimers();
      restoreLive2dManager();
      live2dContainer.remove();
    }
  });
});

// 体验页里验过、落地时要守住的几类行为（HANDOFF 第 8 节）。jsdom 没有布局：用到的矩形按类名打桩。
describe('compact composer behaviors kept from the design review', () => {
  type RectInit = { left: number; top: number; width: number; height: number };
  const stubRectsByClass = (rects: Record<string, RectInit>) => {
    const original = HTMLElement.prototype.getBoundingClientRect;
    return vi.spyOn(HTMLElement.prototype, 'getBoundingClientRect').mockImplementation(function (this: HTMLElement) {
      for (const [className, rect] of Object.entries(rects)) {
        if (this.classList.contains(className)) {
          return {
            ...rect,
            x: rect.left,
            y: rect.top,
            right: rect.left + rect.width,
            bottom: rect.top + rect.height,
            toJSON: () => ({}),
          } as DOMRect;
        }
      }
      return original.call(this);
    });
  };
  const getDrawer = () => document.body.querySelector('.compact-input-tool-drawer') as HTMLElement;
  const guideLine = (text: string) => parseChatMessage({
    id: 'yui-guide-compact-behavior-line',
    role: 'assistant',
    author: 'YUI',
    time: '10:00',
    createdAt: 1,
    blocks: [{ type: 'text', text }],
    status: 'streaming',
  });
  const advance = async (ms: number) => {
    await act(async () => {
      await vi.advanceTimersByTimeAsync(ms);
    });
  };

  afterEach(() => {
    vi.restoreAllMocks();
    window.localStorage.removeItem(COMPACT_TOOLBAR_STORAGE_KEY);
    // 有的用例换了全局的 ResizeObserver，restoreAllMocks 管不到
    vi.unstubAllGlobals();
    vi.useRealTimers();
    Reflect.deleteProperty(document, 'elementFromPoint');
  });

  it.each([
    // 条宽、摆了几个、露着几个、几排
    [430, 6, 6, 1],
    [430, 7, 7, 1],
    [430, 8, 8, 2],
    [430, 12, 12, 2],
    [720, 12, 12, 1],
    [408, 6, 6, 1],
    [300, 12, 10, 2],
    [180, 12, 4, 2],
  ])('hangs at most two rows at %ipx with %i buttons (%i shown, %i row(s)), every one inside the bar', (width, total, shown, rows) => {
    const all = ['screenshot', 'import', 'jukebox', 'galgame', 'translate', 'export', 'lollipop', 'fist', 'hammer', 'rps',
      'local-12345678-1234-4123-8123-123456789abc', 'local-12345678-1234-4123-8123-123456789abd'];
    vi.stubGlobal('fetch', vi.fn(async () => new Response(JSON.stringify({
      ok: true,
      items: all.slice(10).map(id => ({
        id, recordVersion: 2, revision: '2-1', name: id.slice(-3), changeMode: 'press-swap',
        defaultUrl: `/user_avatar_tools/${id}/default.png?v=1`, changeUrls: [`/user_avatar_tools/${id}/change-000.png?v=1`],
      })),
      limits: {
        maxTools: 64, maxNameChars: 20, maxMeaningChars: 100, maxChangeImages: 16, maxImages: 17, maxInteractions: 16, maxLinks: 32,
        maxDelayMs: 600000, maxImageBytes: 8_388_608, maxImagePixels: 16_000_000, maxAudioBytes: 5_242_880,
        maxAudioDurationMs: 10_000, maxTotalBytes: 268_435_456,
      },
    }), { status: 200, headers: { 'Content-Type': 'application/json' } })));
    window.localStorage.setItem(COMPACT_TOOLBAR_STORAGE_KEY, JSON.stringify(all.slice(0, total)));
    stubRectsByClass({ 'compact-chat-surface-shell': { left: 0, top: 100, width, height: 54 } });
    const { container } = render(<App chatSurfaceMode="compact" compactChatState="input" />);
    fireEvent.click(screen.getByRole('button', { name: '更多工具' }));
    return waitFor(() => {
      const hangers = Array.from(getDrawer().querySelectorAll<HTMLElement>('.compact-tool-hanger:not(.compact-tool-hanger-tail)'));
      expect(hangers).toHaveLength(shown);
      expect(new Set(hangers.map(hanger => hanger.dataset.row)).size).toBe(rows);
      [...hangers, getDrawer().querySelector<HTMLElement>('.compact-tool-hanger-tail')!].forEach((hanger) => {
        const x = Number.parseFloat(hanger.style.translate.split(' ')[0]);
        const size = hanger.classList.contains('compact-tool-hanger-tail') ? 28 : 42;
        expect(x).toBeGreaterThanOrEqual(0);
        expect(x + size).toBeLessThanOrEqual(width);
      });
      // 放不下的收在加号里，旁边写还有几个
      expect(container.querySelector('.compact-tool-stowed-count')?.textContent).toBe(total > shown ? `+${total - shown}` : '');
      // 玻璃不跟着长高
      expect(getDrawer()).toHaveAttribute('data-compact-input-tool-drawer-direction', 'down');
      expect((container.querySelector('.compact-chat-surface-shell') as HTMLElement).style.getPropertyValue('--compact-frame-h')).toBe('54px');
    });
  });

  it('keeps the glass one row high with the buttons out, and grows it only for the draft', () => {
    // 按钮挂在玻璃外面：一行时两头还是胶囊圆角（球、圆钮和它同心），草稿折成多行才换卡片圆角（data-compact-tall）
    const originalGetComputedStyle = window.getComputedStyle.bind(window);
    vi.spyOn(window, 'getComputedStyle').mockImplementation((element: Element, pseudo?: string | null) => {
      const style = originalGetComputedStyle(element, pseudo);
      if (!(element instanceof HTMLTextAreaElement)) return style;
      return new Proxy(style, {
        get(target, key) {
          if (key === 'lineHeight') return '22px';
          if (key === 'paddingTop' || key === 'paddingBottom') return '16px';
          const value = Reflect.get(target, key);
          return typeof value === 'function' ? value.bind(target) : value;
        },
      });
    });
    let rows = 1;
    const { container } = render(<App chatSurfaceMode="compact" compactChatState="input" />);
    const input = screen.getByPlaceholderText('Type a message...') as HTMLTextAreaElement;
    Object.defineProperty(input, 'scrollHeight', { configurable: true, get: () => rows * 22 + 32 });
    const shell = container.querySelector('.compact-chat-surface-shell') as HTMLElement;
    expect(shell).not.toHaveAttribute('data-compact-tall');

    fireEvent.click(screen.getByRole('button', { name: '更多工具' }));
    expect(shell).toHaveAttribute('data-compact-tool-layer-open', 'true');
    expect(shell).not.toHaveAttribute('data-compact-tall');

    rows = 3;
    fireEvent.change(input, { target: { value: '折成三行的草稿' } });
    expect(shell.style.getPropertyValue('--compact-text-h')).toBe('98px');
    expect(shell).toHaveAttribute('data-compact-tool-layer-open', 'true');
    expect(shell).toHaveAttribute('data-compact-tall', 'true');
  });

  it('re-measures the input rows when only the text area inside the input narrows (padding transition)', () => {
    // 小加号挪出来时右侧内边距在过渡：输入框本身宽度（clientWidth）不变，能放字的内容框变窄，行数要跟着重量
    const observers: Array<{ callback: ResizeObserverCallback; targets: Element[] }> = [];
    vi.stubGlobal('ResizeObserver', class {
      callback: ResizeObserverCallback;
      targets: Element[] = [];
      constructor(callback: ResizeObserverCallback) {
        this.callback = callback;
        observers.push(this);
      }
      observe(target: Element) { this.targets.push(target); }
      unobserve() {}
      disconnect() {}
    });
    const originalGetComputedStyle = window.getComputedStyle.bind(window);
    vi.spyOn(window, 'getComputedStyle').mockImplementation((element: Element, pseudo?: string | null) => {
      const style = originalGetComputedStyle(element, pseudo);
      if (!(element instanceof HTMLTextAreaElement)) return style;
      return new Proxy(style, {
        get(target, key) {
          if (key === 'lineHeight') return '22px';
          if (key === 'paddingTop' || key === 'paddingBottom') return '16px';
          const value = Reflect.get(target, key);
          return typeof value === 'function' ? value.bind(target) : value;
        },
      });
    });
    let rows = 1;
    const { container } = render(<App chatSurfaceMode="compact" compactChatState="input" />);
    const input = screen.getByPlaceholderText('Type a message...') as HTMLTextAreaElement;
    Object.defineProperty(input, 'scrollHeight', { configurable: true, get: () => rows * 22 + 32 });
    fireEvent.change(input, { target: { value: '一句刚好卡在折行边上的话' } });
    const shell = container.querySelector('.compact-chat-surface-shell') as HTMLElement;
    expect(shell.style.getPropertyValue('--compact-text-h')).toBe('54px');

    const observer = observers.find(entry => entry.targets.includes(input));
    expect(observer).toBeTruthy();
    const notify = (width: number) => act(() => {
      observer!.callback([{ target: input, contentRect: { width } } as unknown as ResizeObserverEntry], observer as unknown as ResizeObserver);
    });
    // 先来一次初始宽度的通知，记下内容框宽度
    notify(400);
    expect(shell.style.getPropertyValue('--compact-text-h')).toBe('54px');

    // 内容框变窄、字折成两行；clientWidth 没变
    rows = 2;
    notify(300);
    expect(shell.style.getPropertyValue('--compact-text-h')).toBe('76px');
  });

  it('scrolls an overflowing draft to its end while typing at the end, and leaves the scroll alone while editing earlier text', () => {
    // 字多到在里面滚时浏览器只把光标那一行「刚好滚出来」：正在打的那一行贴着下沿、各行不在整行的位置上。
    // 光标在最末尾时滚到最底（最后一行落在球和圆钮那一行上）；回头改前面的字时不抢滚动位置
    render(<App chatSurfaceMode="compact" compactChatState="input" />);
    const input = screen.getByPlaceholderText('Type a message...') as HTMLTextAreaElement;
    Object.defineProperty(input, 'scrollHeight', { configurable: true, get: () => 296 });
    Object.defineProperty(input, 'clientHeight', { configurable: true, get: () => 142 });

    fireEvent.change(input, { target: { value: '很长很长的一段话，超过了五行。' } });
    input.scrollTop = 139;   // 浏览器跟着光标滚到的位置：比最底少一截下内边距
    fireEvent.change(input, { target: { value: '很长很长的一段话，超过了五行。再打几个字' } });
    expect(input.selectionStart).toBe(input.value.length);
    expect(input.scrollTop).toBe(154);
    expect(input).toHaveAttribute('data-scroll-top');
    expect(input).not.toHaveAttribute('data-scroll-bottom');

    // 光标挪到前面去改字：滚动位置跟浏览器走
    input.scrollTop = 40;
    input.setSelectionRange(3, 3);
    fireEvent.change(input, { target: { value: '很长很又长的一段话，超过了五行。再打几个字', selectionStart: 4, selectionEnd: 4 } });
    expect(input.scrollTop).toBe(40);
    expect(input).toHaveAttribute('data-scroll-bottom');

    // 字不多、不用滚：不动
    Object.defineProperty(input, 'scrollHeight', { configurable: true, get: () => 54 });
    Object.defineProperty(input, 'clientHeight', { configurable: true, get: () => 54 });
    input.scrollTop = 0;
    fireEvent.change(input, { target: { value: '短' } });
    expect(input.scrollTop).toBe(0);
    expect(input).not.toHaveAttribute('data-scroll-top');
  });

  it('follows an overflowing draft to its end when the text area narrows and the text wraps into more lines', () => {
    // 整段粘贴进去时小加号正挪出来（右内边距在过渡）：能放字的宽度变窄、行数变多，字没变、行数早到了上限，
    // 光标在末尾的话要跟到新的最底，不然最后几行落在下沿以外
    const observers: Array<{ callback: ResizeObserverCallback; targets: Element[] }> = [];
    vi.stubGlobal('ResizeObserver', class {
      callback: ResizeObserverCallback;
      targets: Element[] = [];
      constructor(callback: ResizeObserverCallback) {
        this.callback = callback;
        observers.push(this);
      }
      observe(target: Element) { this.targets.push(target); }
      unobserve() {}
      disconnect() {}
    });
    const originalGetComputedStyle = window.getComputedStyle.bind(window);
    vi.spyOn(window, 'getComputedStyle').mockImplementation((element: Element, pseudo?: string | null) => {
      const style = originalGetComputedStyle(element, pseudo);
      if (!(element instanceof HTMLTextAreaElement)) return style;
      return new Proxy(style, {
        get(target, key) {
          if (key === 'lineHeight') return '22px';
          if (key === 'paddingTop' || key === 'paddingBottom') return '16px';
          const value = Reflect.get(target, key);
          return typeof value === 'function' ? value.bind(target) : value;
        },
      });
    });
    let lines = 10;
    render(<App chatSurfaceMode="compact" compactChatState="input" />);
    const input = screen.getByPlaceholderText('Type a message...') as HTMLTextAreaElement;
    Object.defineProperty(input, 'scrollHeight', { configurable: true, get: () => lines * 22 + 32 });
    Object.defineProperty(input, 'clientHeight', { configurable: true, get: () => 142 });
    fireEvent.change(input, { target: { value: '一整段粘贴进来的话，十行。' } });
    expect(input.scrollTop).toBe(110);

    const observer = observers.find(entry => entry.targets.includes(input));
    expect(observer).toBeTruthy();
    const notify = (width: number) => act(() => {
      observer!.callback([{ target: input, contentRect: { width } } as unknown as ResizeObserverEntry], observer as unknown as ResizeObserver);
    });
    notify(330);
    lines = 12;
    notify(300);
    expect(input.scrollTop).toBe(154);

    // 光标不在末尾时不跟
    input.setSelectionRange(2, 2);
    lines = 13;
    notify(290);
    expect(input.scrollTop).toBe(154);

    // 光标在末尾，但人用滚轮把草稿翻上去看了：宽度再变（或字体加载完）也不拽回最底
    input.setSelectionRange(input.value.length, input.value.length);
    input.scrollTop = 40;
    fireEvent.scroll(input);
    expect(input).toHaveAttribute('data-scroll-bottom');
    lines = 14;
    notify(280);
    expect(input.scrollTop).toBe(40);
  });

  it('measures which way the attachment row grows when the compact bar mounts with pending images', () => {
    // 从完整模式切过来：紧凑条带着待发的图新挂上。条底边离窗口下沿只剩 40px，一行附件（70）放不下
    const bottom = window.innerHeight - 8 - 40;
    stubRectsByClass({ 'compact-chat-surface-shell': { left: 0, top: bottom - 54, width: 430, height: 54 } });
    const { container } = render(
      <App
        chatSurfaceMode="compact"
        compactChatState="input"
        composerAttachments={[{ id: 'pending-compact-image', url: 'data:image/png;base64,AA==' }]}
      />,
    );
    expect(container.querySelector('.compact-chat-surface-shell')).toHaveAttribute('data-compact-grow-direction', 'up');
  });

  it('opens the drawer upward when an attachment row is already there and both do not fit below', () => {
    // 条底边离窗口下沿只剩 100px：一行附件（70）放得下，附件加上挂着的一排（约 130）放不下
    const bottom = window.innerHeight - 8 - 100;
    stubRectsByClass({ 'compact-chat-surface-shell': { left: 0, top: bottom - 54, width: 430, height: 54 } });
    render(
      <App
        chatSurfaceMode="compact"
        compactChatState="input"
        composerAttachments={[{ id: 'pending-compact-image', url: 'data:image/png;base64,AA==' }]}
      />,
    );
    fireEvent.click(screen.getByRole('button', { name: '更多工具' }));
    expect(getDrawer()).toHaveAttribute('data-compact-input-tool-drawer-open', 'true');
    expect(getDrawer()).toHaveAttribute('data-compact-input-tool-drawer-direction', 'up');
  });

  it('lets the narrow-bar recording rules size against the compact recording strip', () => {
    // 那几条 @container audio-composer 规则（窄了发送只留图标、间距收紧）只认声明了这个名字的容器：紧凑条的录音区自己就是
    const rule = compactChatStyles.match(
      /\n\.compact-chat-surface-frame > \.audio-message-composer\[data-audio-message-active="true"\]\s*\{[\s\S]*?\n\}/,
    )?.[0] ?? '';
    expect(rule).toContain('left: 60px;');
    expect(rule).toContain('container: audio-composer / inline-size;');
    // 录音条自己的间距规则更具体，窄的两档要用同样的选择器跟着收，不然 180 宽时停止键挤出条外
    const containerBlocks = (maxWidth: number) => compactChatStyles
      .split(`@container audio-composer (max-width: ${maxWidth}px) {`)
      .slice(1)
      .map(rest => rest.split('\n}\n')[0]);
    const activeStrip = '.compact-chat-surface-frame > .audio-message-composer[data-audio-message-active="true"] .audio-message-strip {';
    expect(containerBlocks(190).some(block => block.includes(activeStrip) && block.includes('gap: 4px;'))).toBe(true);
    // 窄到发送只留图标：用样式库的肉垫，不用那张实心圆底的图当遮罩
    const narrowSendIcon = containerBlocks(190).find(block => block.includes('.audio-message-send::before')) ?? '';
    expect(narrowSendIcon).toContain('mask: var(--nk-paw-mask) center / contain no-repeat;');
    expect(narrowSendIcon).not.toMatch(/mask:[^;]*send_new_icon\.png/);
    expect(containerBlocks(140).some(block => block.includes(activeStrip) && block.includes('gap: 3px;'))).toBe(true);
  });

  describe('keyboard focus around the tool drawer', () => {
    const firstEnabledTool = () => getDrawer().querySelector<HTMLButtonElement>('button:not(:disabled)');

    it('moves focus into the drawer when opened from the keyboard, and back to the toggle on Esc', () => {
      render(<App chatSurfaceMode="compact" compactChatState="input" />);
      const toggle = screen.getByRole('button', { name: '更多工具' });
      toggle.focus();
      // Enter / 空格按在开关上，接着来的 click 不带点击次数
      fireEvent.keyDown(toggle, { key: 'Enter' });
      fireEvent.click(toggle, { detail: 0 });
      expect(getDrawer()).toHaveAttribute('data-compact-input-tool-drawer-open', 'true');
      expect(firstEnabledTool()).not.toBeNull();
      expect(document.activeElement).toBe(firstEnabledTool());

      fireEvent.keyDown(document, { key: 'Escape' });
      expect(getDrawer()).toHaveAttribute('data-compact-input-tool-drawer-open', 'false');
      expect(document.activeElement).toBe(toggle);
    });

    it('keeps focus in the input when a script clicks the toggle (the tutorials open the drawer this way)', () => {
      render(<App chatSurfaceMode="compact" compactChatState="input" />);
      const input = screen.getByPlaceholderText('Type a message...');
      input.focus();
      // 脚本 .click() 的 detail 也是 0，但前面没有按键
      act(() => {
        (screen.getByRole('button', { name: '更多工具' }) as HTMLButtonElement).click();
      });
      expect(getDrawer()).toHaveAttribute('data-compact-input-tool-drawer-open', 'true');
      expect(document.activeElement).toBe(input);
    });

    it('keeps focus in the input when the drawer is opened with the mouse', () => {
      render(<App chatSurfaceMode="compact" compactChatState="input" />);
      const input = screen.getByPlaceholderText('Type a message...');
      input.focus();
      const toggle = screen.getByRole('button', { name: '更多工具' });
      // 鼠标按下不拿焦点：圆钮把按下的默认动作拦掉，光标留在输入框（真浏览器里按下才会挪焦点）
      expect(fireEvent.mouseDown(toggle)).toBe(false);
      fireEvent.click(toggle, { detail: 1 });
      expect(getDrawer()).toHaveAttribute('data-compact-input-tool-drawer-open', 'true');
      expect(document.activeElement).toBe(input);
    });

    it('arranges from the keyboard: arrows move, Delete takes off, Esc leaves step by step', () => {
      const { container } = render(<App chatSurfaceMode="compact" compactChatState="input" />);
      const ids = () => Array.from(getDrawer().querySelectorAll('[data-compact-tool-id]')).map(node => node.getAttribute('data-compact-tool-id'));
      const focusedId = () => document.activeElement?.getAttribute('data-compact-tool-id');
      const toggle = screen.getByRole('button', { name: '更多工具' });
      toggle.focus();
      fireEvent.keyDown(toggle, { key: 'Enter' });
      fireEvent.click(toggle, { detail: 0 });
      const arrange = screen.getByRole('button', { name: 'Arrange' });
      arrange.focus();
      fireEvent.click(arrange, { detail: 0 });
      expect(screen.getByRole('button', { name: 'Done' })).toBe(document.activeElement);

      (getDrawer().querySelector('[data-compact-tool-id="import"]') as HTMLElement).focus();
      fireEvent.keyDown(document.activeElement!, { key: 'ArrowRight' });
      expect(ids()).toEqual(['screenshot', 'jukebox', 'import', 'galgame', 'lollipop', 'fist']);
      expect(focusedId()).toBe('import');
      fireEvent.keyDown(document.activeElement!, { key: 'ArrowLeft' });
      fireEvent.keyDown(document.activeElement!, { key: 'ArrowLeft' });
      // 已经在最前面了：再往前不动
      fireEvent.keyDown(document.activeElement!, { key: 'ArrowLeft' });
      expect(ids()).toEqual(['import', 'screenshot', 'jukebox', 'galgame', 'lollipop', 'fist']);

      fireEvent.keyDown(document.activeElement!, { key: 'Delete' });
      expect(ids()).toEqual(['screenshot', 'jukebox', 'galgame', 'lollipop', 'fist']);
      // 焦点落到补上来的那颗，接着还能按
      expect(focusedId()).toBe('screenshot');
      // 候选格子是普通按钮，键盘能加回来
      const back = screen.getByRole('button', { name: 'Put up Image' });
      back.focus();
      fireEvent.click(back, { detail: 0 });
      expect(ids()).toEqual(['screenshot', 'jukebox', 'galgame', 'lollipop', 'fist', 'import']);
      // 那一格没了：焦点落到刚挂上去的那颗，接着能用方向键挪
      expect(focusedId()).toBe('import');

      fireEvent.keyDown(document, { key: 'Escape' });
      expect(getDrawer()).toHaveAttribute('data-compact-input-tool-drawer-open', 'true');
      expect(container.querySelector('.compact-tool-edit-hint')).toBeNull();
      fireEvent.keyDown(document, { key: 'Escape' });
      expect(getDrawer()).toHaveAttribute('data-compact-input-tool-drawer-open', 'false');
    });

    it('opens play and watch popovers, launches games or watch-together, closes on Esc first, and blocks during guide', () => {
      window.localStorage.setItem(
        COMPACT_TOOLBAR_STORAGE_KEY,
        JSON.stringify(['screenshot', 'import', 'jukebox', 'galgame', 'play', 'watch']),
      );
      const onMiniGameLaunch = vi.fn();
      const onWatchTogetherLaunch = vi.fn();
      render(
        <App
          chatSurfaceMode="compact"
          compactChatState="input"
          onMiniGameLaunch={onMiniGameLaunch}
          onWatchTogetherLaunch={onWatchTogetherLaunch}
        />,
      );
      fireEvent.click(screen.getByRole('button', { name: '更多工具' }), { detail: 1 });
      const playOrb = getDrawer().querySelector('[data-compact-tool-id="play"]') as HTMLButtonElement;
      const watchOrb = getDrawer().querySelector('[data-compact-tool-id="watch"]') as HTMLButtonElement;

      // 点「一起玩」出小面板，Esc 先关小面板而不收起挂件串
      fireEvent.click(playOrb, { detail: 1 });
      const playDialog = screen.getByRole('dialog', { name: 'Play together' });
      expect(playDialog).toBeInTheDocument();
      // 鼠标打开不强夺焦点到第一个游戏格
      expect(document.activeElement).not.toBe(playDialog.querySelector('[data-play-game-id="soccer"]'));
      fireEvent.keyDown(document, { key: 'Escape' });
      expect(getDrawer()).toHaveAttribute('data-compact-input-tool-drawer-open', 'true');
      expect(playOrb).toHaveAttribute('aria-expanded', 'false');

      // 键盘打开「一起玩」时聚焦第一个游戏格
      fireEvent.click(playOrb, { detail: 0 });
      expect(document.activeElement).toBe(screen.getByRole('dialog', { name: 'Play together' }).querySelector('[data-play-game-id="soccer"]'));

      // 从「一起玩」切换到「一起看」互斥；焦点落在输入框，输入主题词并点开始
      fireEvent.click(watchOrb, { detail: 1 });
      const watchDialog = screen.getByRole('dialog', { name: 'Watch together' });
      const input = watchDialog.querySelector('input') as HTMLInputElement;
      expect(document.activeElement).toBe(input);
      // 绝不在外层 composer form 里再嵌套一层 <form>
      expect(watchDialog.querySelector('form')).toBeNull();
      fireEvent.change(input, { target: { value: '猫咪' } });
      fireEvent.click(watchDialog.querySelector('[data-watch-action="start"]') as HTMLButtonElement);
      expect(onWatchTogetherLaunch).toHaveBeenCalledWith({ mode: 'discover', topic: '猫咪' });
      // 提交后整串挂件自动收起
      expect(getDrawer()).toHaveAttribute('data-compact-input-tool-drawer-open', 'false');

      // 再打开点「一起玩」-> 选足球
      fireEvent.click(screen.getByRole('button', { name: '更多工具' }), { detail: 1 });
      fireEvent.click(getDrawer().querySelector('[data-compact-tool-id="play"]') as HTMLButtonElement);
      fireEvent.click(screen.getByRole('dialog', { name: 'Play together' }).querySelector('[data-play-game-id="soccer"]') as HTMLButtonElement);
      expect(onMiniGameLaunch).toHaveBeenCalledWith('soccer');
      expect(getDrawer()).toHaveAttribute('data-compact-input-tool-drawer-open', 'false');

      // 再打开点「一起看」-> 打开片库
      fireEvent.click(screen.getByRole('button', { name: '更多工具' }), { detail: 1 });
      fireEvent.click(getDrawer().querySelector('[data-compact-tool-id="watch"]') as HTMLButtonElement);
      fireEvent.click(screen.getByRole('dialog', { name: 'Watch together' }).querySelector('[data-watch-action="open"]') as HTMLButtonElement);
      expect(onWatchTogetherLaunch).toHaveBeenLastCalledWith({ mode: 'open' });
      expect(getDrawer()).toHaveAttribute('data-compact-input-tool-drawer-open', 'false');
    });

    it('keeps focus in the input when a hanging button is clicked with the mouse', () => {
      render(<App chatSurfaceMode="compact" compactChatState="input" />);
      const input = screen.getByPlaceholderText('Type a message...');
      input.focus();
      fireEvent.click(screen.getByRole('button', { name: '更多工具' }), { detail: 1 });
      const lollipop = getDrawer().querySelector<HTMLButtonElement>('[data-avatar-tool-id="lollipop"]')!;
      // 鼠标按下不拿焦点：光标留在输入框
      expect(fireEvent.mouseDown(lollipop)).toBe(false);
      fireEvent.click(lollipop, { detail: 1 });
      expect(lollipop).toHaveAttribute('aria-pressed', 'true');
      expect(document.activeElement).toBe(input);
    });

    it('hands focus back to the small plus when that is the toggle showing', () => {
      const { container } = render(<App chatSurfaceMode="compact" compactChatState="input" />);
      fireEvent.change(screen.getByPlaceholderText('Type a message...'), { target: { value: 'hi' } });
      const plus = container.querySelector('.compact-input-tool-plus[data-out="true"]') as HTMLButtonElement;
      expect(plus).not.toBeNull();
      plus.focus();
      fireEvent.keyDown(plus, { key: 'Enter' });
      fireEvent.click(plus, { detail: 0 });
      expect(document.activeElement).toBe(firstEnabledTool());
      fireEvent.keyDown(document, { key: 'Escape' });
      expect(getDrawer()).toHaveAttribute('data-compact-input-tool-drawer-open', 'false');
      expect(document.activeElement).toBe(plus);
    });
  });

  it('moves options placed above out of the way while her line above the bar expands', async () => {
    vi.useFakeTimers();
    vi.spyOn(window, 'requestAnimationFrame').mockImplementation(
      callback => window.setTimeout(() => callback(Date.now()), 16) as unknown as number,
    );
    vi.spyOn(window, 'cancelAnimationFrame').mockImplementation(handle => window.clearTimeout(handle));
    const observers: Array<{ callback: ResizeObserverCallback; targets: Element[] }> = [];
    vi.stubGlobal('ResizeObserver', class {
      callback: ResizeObserverCallback;
      targets: Element[] = [];
      constructor(callback: ResizeObserverCallback) {
        this.callback = callback;
        observers.push(this);
      }
      observe(target: Element) { this.targets.push(target); }
      unobserve() {}
      disconnect() {}
    });
    // 条贴着窗口下沿：选项只能放在上方；她那一行在上沿外面（小字），收着时一行高
    const shellTop = window.innerHeight - 4 - 54;
    const rects: Record<string, RectInit> = {
      'compact-chat-surface-shell': { left: 0, top: shellTop, width: 430, height: 54 },
      'compact-chat-surface-frame': { left: 0, top: shellTop, width: 430, height: 54 },
      'compact-chat-speech-label': { left: 56, top: shellTop - 30, width: 200, height: 26 },
    };
    stubRectsByClass(rects);
    const { container } = render(
      <App
        chatSurfaceMode="compact"
        compactChatState="input"
        galgameModeEnabled
        galgameOptions={[{ label: 'A', text: '那我们去公园走走吧' }, { label: 'B', text: '还是在家看部电影' }]}
      />,
    );
    const speech = container.querySelector('.compact-chat-speech') as HTMLElement;
    speech.setAttribute('data-speech-position', 'ticker');
    const layer = document.body.querySelector('body > .compact-chat-choice-anchor') as HTMLElement;
    const observerOf = (node: Element) => observers.find(entry => entry.targets.includes(node));
    const notify = (node: Element) => act(() => {
      const observer = observerOf(node);
      observer?.callback([{ target: node } as unknown as ResizeObserverEntry], observer as unknown as ResizeObserver);
    });
    notify(speech);
    await advance(50);
    expect(layer.style.getPropertyValue('--compact-choice-surface-top')).toBe(`${shellTop - 30}px`);

    // 她那一行展开成几行、往上长：选项跟着让到它上面
    rects['compact-chat-speech-label'] = { left: 56, top: shellTop - 90, width: 300, height: 86 };
    expect(observerOf(speech)).toBeTruthy();
    notify(speech);
    await advance(50);
    expect(layer.style.getPropertyValue('--compact-choice-surface-top')).toBe(`${shellTop - 90}px`);
  });

  describe('moving the bar or shrinking the window while the drawer is open', () => {
    const openDownThen = async (change: (shellRect: RectInit) => void, eventName: string) => {
      vi.useFakeTimers();
      vi.spyOn(window, 'requestAnimationFrame').mockImplementation(
        callback => window.setTimeout(() => callback(Date.now()), 16) as unknown as number,
      );
      vi.spyOn(window, 'cancelAnimationFrame').mockImplementation(handle => window.clearTimeout(handle));
      // 条底边离窗口下沿 400px：一排（约 105）往下放得下
      const shellRect: RectInit = { left: 0, top: window.innerHeight - 8 - 400 - 54, width: 430, height: 54 };
      stubRectsByClass({ 'compact-chat-surface-shell': shellRect });
      render(<App chatSurfaceMode="compact" compactChatState="input" />);
      fireEvent.click(screen.getByRole('button', { name: '更多工具' }), { detail: 1 });
      expect(getDrawer()).toHaveAttribute('data-compact-input-tool-drawer-direction', 'down');
      change(shellRect);
      fireEvent(window, new Event(eventName));
      await advance(50);
    };

    it('flips the drawer up when the bar is moved down to where it no longer fits', async () => {
      await openDownThen((shellRect) => {
        // 把条挪到底边只剩 40px
        shellRect.top = window.innerHeight - 8 - 40 - 54;
      }, 'neko:compact-surface-layout-change');
      expect(getDrawer()).toHaveAttribute('data-compact-input-tool-drawer-direction', 'up');
    });

    it('flips the drawer up when the window shrinks under it', async () => {
      const originalHeight = window.innerHeight;
      try {
        await openDownThen(() => {
          // 窗口变矮，条底边下面只剩 40px
          Object.defineProperty(window, 'innerHeight', { configurable: true, value: originalHeight - 360 });
        }, 'resize');
        expect(getDrawer()).toHaveAttribute('data-compact-input-tool-drawer-direction', 'up');
      } finally {
        Object.defineProperty(window, 'innerHeight', { configurable: true, value: originalHeight });
      }
    });

    it('keeps the drawer below when the bar moves but it still fits', async () => {
      await openDownThen((shellRect) => {
        shellRect.top = window.innerHeight - 8 - 150 - 54;
      }, 'neko:compact-surface-layout-change');
      expect(getDrawer()).toHaveAttribute('data-compact-input-tool-drawer-direction', 'down');
    });

    it('measures the room below from the anchor line, not from a frame that already wraps the glass', () => {
      // 桌面端外框包着整块玻璃（往下长的附件在里面）：外框底边贴着窗口下沿，但打字框底边（锚线）下面还有 400px
      const anchorTop = window.innerHeight - 8 - 400 - 54;
      stubRectsByClass({
        'compact-chat-surface-shell': { left: 0, top: anchorTop, width: 430, height: 400 + 54 },
        'composer-input': { left: 0, top: anchorTop, width: 430, height: 54 },
      });
      render(<App chatSurfaceMode="compact" compactChatState="input" />);
      fireEvent.click(screen.getByRole('button', { name: '更多工具' }), { detail: 1 });
      expect(getDrawer()).toHaveAttribute('data-compact-input-tool-drawer-direction', 'down');
    });

    it('measures from the anchor line in subtitle state too, where the bar has no text box', async () => {
      vi.useFakeTimers();
      vi.spyOn(window, 'requestAnimationFrame').mockImplementation(
        callback => window.setTimeout(() => callback(Date.now()), 16) as unknown as number,
      );
      vi.spyOn(window, 'cancelAnimationFrame').mockImplementation(handle => window.clearTimeout(handle));
      // 字幕态没有打字框，钉在锚线上的是「点进去打字」的透明按钮；桌面端外框包着往下长的玻璃，底边贴着窗口下沿
      const anchorTop = window.innerHeight - 8 - 400 - 54;
      stubRectsByClass({
        'compact-chat-surface-shell': { left: 0, top: anchorTop, width: 430, height: 400 + 54 },
        'compact-chat-capsule-button': { left: 56, top: anchorTop, width: 316, height: 54 },
      });
      render(<App chatSurfaceMode="compact" compactChatState="default" />);
      fireEvent.click(screen.getByRole('button', { name: '更多工具' }), { detail: 1 });
      expect(getDrawer()).toHaveAttribute('data-compact-input-tool-drawer-open', 'true');
      expect(getDrawer()).toHaveAttribute('data-compact-input-tool-drawer-direction', 'down');
      // 开着时再量一次（条被挪了一下）：也不把往下长的那一截自己算进去
      fireEvent(window, new Event('neko:compact-surface-layout-change'));
      await advance(50);
      expect(getDrawer()).toHaveAttribute('data-compact-input-tool-drawer-direction', 'down');
    });
  });

  it('hangs beside the column of buttons next to her when it has to go up, not on top of them', async () => {
    const column = document.createElement('div');
    column.id = 'live2d-floating-buttons';
    column.innerHTML = '<div id="live2d-btn-social" class="stub-side-button"></div>';
    document.body.appendChild(column);
    try {
      // 条底边离窗口下沿只有 40px：只能往上；她身边那列圆钮正好压在条的左端上面
      const bottom = window.innerHeight - 8 - 40;
      stubRectsByClass({
        'compact-chat-surface-shell': { left: 100, top: bottom - 54, width: 430, height: 54 },
        'stub-side-button': { left: 88, top: bottom - 54 - 80, width: 48, height: 48 },
      });
      render(<App chatSurfaceMode="compact" compactChatState="input" />);
      fireEvent.click(screen.getByRole('button', { name: '更多工具' }));
      expect(getDrawer()).toHaveAttribute('data-compact-input-tool-drawer-direction', 'up');
      const lefts = Array.from(getDrawer().querySelectorAll<HTMLElement>('.compact-tool-hanger:not(.compact-tool-hanger-tail)'))
        .map(node => 100 + Number.parseFloat(node.style.translate.split(' ')[0]));
      expect(lefts).toHaveLength(6);
      expect(Math.min(...lefts)).toBeGreaterThan(88 + 48);
    } finally {
      column.remove();
    }
  });

  it('shows everything the daily guide points at even on the narrowest bar beside her buttons', () => {
    const column = document.createElement('div');
    column.id = 'live2d-floating-buttons';
    column.innerHTML = '<div id="live2d-btn-social" class="stub-side-button"></div>';
    document.body.appendChild(column);
    try {
      const bottom = window.innerHeight - 8 - 40;
      stubRectsByClass({
        'compact-chat-surface-shell': { left: 100, top: bottom - 54, width: 180, height: 54 },
        'stub-side-button': { left: 88, top: bottom - 54 - 80, width: 48, height: 48 },
      });
      window.localStorage.setItem(COMPACT_TOOLBAR_STORAGE_KEY, JSON.stringify(['fist', 'lollipop', 'hammer', 'galgame']));
      const shownIds = () => Array.from(getDrawer().querySelectorAll('[data-compact-tool-id]')).map(node => node.getAttribute('data-compact-tool-id'));
      const { rerender } = render(<App chatSurfaceMode="compact" compactChatState="input" />);
      fireEvent.click(screen.getByRole('button', { name: '更多工具' }));
      expect(getDrawer()).toHaveAttribute('data-compact-input-tool-drawer-direction', 'up');
      // 平时让开她身边那列，只剩得下两颗
      expect(shownIds()).toEqual(['fist', 'lollipop']);
      rerender(
        <App
          chatSurfaceMode="compact"
          compactChatState="input"
          compactToolFanOpenRequest={{ id: 'fan-narrow', open: true, reason: 'avatar-floating-guide-open-tool-fan' }}
        />,
      );
      expect(shownIds().sort()).toEqual(['fist', 'galgame', 'hammer', 'lollipop']);
    } finally {
      column.remove();
    }
  });

  describe('narrowing the bar while the drawer is open', () => {
    const openThenNarrow = (spaceBelow: number) => {
      const observers: Array<{ callback: ResizeObserverCallback; targets: Element[] }> = [];
      vi.stubGlobal('ResizeObserver', class {
        callback: ResizeObserverCallback;
        targets: Element[] = [];
        constructor(callback: ResizeObserverCallback) {
          this.callback = callback;
          observers.push(this);
        }
        observe(target: Element) { this.targets.push(target); }
        unobserve() {}
        disconnect() {}
      });
      const bottom = window.innerHeight - 8 - spaceBelow;
      const shellRect = { left: 0, top: bottom - 54, width: 430, height: 54 };
      stubRectsByClass({ 'compact-chat-surface-shell': shellRect });
      const { container } = render(<App chatSurfaceMode="compact" compactChatState="input" />);
      fireEvent.click(screen.getByRole('button', { name: '更多工具' }));
      expect(getDrawer()).toHaveAttribute('data-compact-input-tool-drawer-direction', 'down');
      const rows = () => new Set(Array.from(getDrawer().querySelectorAll<HTMLElement>('.compact-tool-hanger:not(.compact-tool-hanger-tail)')).map(node => node.dataset.row)).size;
      expect(rows()).toBe(1);
      // 开着把条拖到 180 宽：一排放不下六颗，折成两排
      const shell = container.querySelector('.compact-chat-surface-shell') as HTMLElement;
      shellRect.width = 180;
      act(() => {
        for (const observer of observers.filter(entry => entry.targets.includes(shell))) {
          observer.callback(
            [{ target: shell, contentRect: { width: shellRect.width } } as unknown as ResizeObserverEntry],
            observer as unknown as ResizeObserver,
          );
        }
      });
      expect(rows()).toBe(2);
    };

    it('flips the drawer up once the extra rows no longer fit below', () => {
      // 条底边离窗口下沿 140px：430 宽时一排（约 105）往下放得下，折成两排（约 150）以后放不下
      openThenNarrow(140);
      expect(getDrawer()).toHaveAttribute('data-compact-input-tool-drawer-direction', 'up');
    });

    it('keeps the drawer below while the extra rows still fit there', () => {
      openThenNarrow(400);
      expect(getDrawer()).toHaveAttribute('data-compact-input-tool-drawer-direction', 'down');
    });
  });

  it('keeps her old line away after sending: it lifts out, then the bar shows waiting dots, never the old line', async () => {
    vi.useFakeTimers();
    const onComposerSubmit = vi.fn();
    const { container } = render(
      <App
        chatSurfaceMode="compact"
        compactChatState="input"
        messages={[guideLine('这是她上一句旧话。')]}
        onComposerSubmit={onComposerSubmit}
      />,
    );
    const speech = container.querySelector('.compact-chat-speech') as HTMLElement;
    expect(container.querySelector('.compact-chat-capsule-text')).toHaveTextContent('这是她上一句旧话。');
    expect(speech).toHaveAttribute('data-speech-position', 'inline');
    const oldLineVisibleInBar = () => speech.getAttribute('data-speech-position') === 'inline'
      && speech.getAttribute('data-speech-content') === 'text';

    const input = screen.getByPlaceholderText('Type a message...');
    fireEvent.change(input, { target: { value: 'hi' } });
    await advance(0);
    expect(speech).toHaveAttribute('data-speech-position', 'lifted');

    fireEvent.keyDown(input, { key: 'Enter', code: 'Enter' });
    fireEvent.keyUp(input, { key: 'Enter', code: 'Enter' });
    expect(onComposerSubmit).toHaveBeenCalledTimes(1);

    // 你的字刚飞走、条空出来的这几百毫秒里，她上一句都不许回到条里
    for (let elapsed = 0; elapsed < 1200; elapsed += 40) {
      expect(oldLineVisibleInBar()).toBe(false);
      await advance(40);
    }
    expect(speech).toHaveAttribute('data-speech-position', 'inline');
    expect(speech).toHaveAttribute('data-speech-content', 'dots');
    // 换成三个点的那一刻旧话那层直接藏掉（不带过渡）：整行正从「让开」淡回条里，旧话慢慢淡出就会在条里叠出一下
    const dotsHidesText = compactChatStyles.match(
      /\n\.compact-chat-speech\[data-speech-content="dots"\] :is\(\.compact-chat-capsule-text, \.compact-chat-speech-wrap\)\s*\{[\s\S]*?\n\}/,
    )?.[0] ?? '';
    expect(dotsHidesText).toContain('opacity: 0;');
    expect(dotsHidesText).toContain('transition: none;');
  });

  it('keeps her old line away even when the wait for her reply runs out', async () => {
    vi.useFakeTimers();
    // 露字靠 requestAnimationFrame 一帧一帧走，接到假时钟上
    vi.spyOn(window, 'requestAnimationFrame').mockImplementation(
      callback => window.setTimeout(() => callback(Date.now()), 16) as unknown as number,
    );
    vi.spyOn(window, 'cancelAnimationFrame').mockImplementation(handle => window.clearTimeout(handle));
    const said = (id: string, turnId: string, text: string, status: 'streaming' | 'sent') => parseChatMessage({
      id,
      role: 'assistant',
      author: 'Neko',
      time: '10:00',
      createdAt: 1,
      turnId,
      blocks: [{ type: 'text', text }],
      status,
    });
    const onComposerSubmit = vi.fn();
    // 她先说完一句（边说边露字，说完收尾）：条上留着这句
    const { container, rerender } = render(
      <App
        chatSurfaceMode="compact"
        compactChatState="input"
        messages={[said('assistant-old-line', 'turn-old', '这是她上一句旧话。', 'streaming')]}
        onComposerSubmit={onComposerSubmit}
      />,
    );
    await advance(4000);
    const oldLine = said('assistant-old-line', 'turn-old', '这是她上一句旧话。', 'sent');
    rerender(<App chatSurfaceMode="compact" compactChatState="input" messages={[oldLine]} onComposerSubmit={onComposerSubmit} />);
    await advance(5000);
    const speech = container.querySelector('.compact-chat-speech') as HTMLElement;
    const shownText = () => container.querySelector('.compact-chat-speech-wrap')?.textContent ?? '';
    expect(shownText()).toContain('这是她上一句旧话。');
    const input = screen.getByPlaceholderText('Type a message...');
    fireEvent.change(input, { target: { value: 'hi' } });
    await advance(0);
    fireEvent.keyDown(input, { key: 'Enter', code: 'Enter' });
    fireEvent.keyUp(input, { key: 'Enter', code: 'Enter' });
    expect(onComposerSubmit).toHaveBeenCalledTimes(1);
    await advance(1200);
    expect(speech).toHaveAttribute('data-speech-content', 'dots');

    // 一分钟都没等到：三个点收掉，但旧话不回来，条上是平时没话时的提示
    await advance(60000);
    expect(speech).not.toHaveAttribute('data-speech-content', 'dots');
    expect(shownText()).not.toContain('这是她上一句旧话。');
    expect(speech).toHaveAttribute('data-speech-tone', 'empty');
    await advance(4000);
    expect(shownText()).not.toContain('这是她上一句旧话。');

    // 她终于开口了：新的一轮照常出来
    rerender(
      <App
        chatSurfaceMode="compact"
        compactChatState="input"
        messages={[oldLine, said('assistant-new-line', 'turn-new', '刚才走神了，你说什么？', 'streaming')]}
        onComposerSubmit={onComposerSubmit}
      />,
    );
    await advance(2000);
    // 新回复逐字露出来（露字快慢不在这里管）：条上是新的一轮，不再是提示
    expect(shownText()).toMatch(/^刚/);
    expect(shownText()).not.toContain('这是她上一句旧话。');
    expect(speech).not.toHaveAttribute('data-speech-tone', 'empty');
    // 等的那一轮已经了结：她这句算「正在说」（逐字露出时看句尾）
    expect(speech).toHaveAttribute('data-speech-view', 'tail');
  });

  describe('sending while her previous turn is still on the bar', () => {
    const fire = (name: string, detail: Record<string, unknown>) => act(() => {
      window.dispatchEvent(new CustomEvent(name, { detail }));
    });
    const startSpeaking = (turnId: string) => {
      fire('neko-assistant-turn-start', { turnId, source: 'test' });
      fire('neko-compact-caption-update', { turnId, segmentId: `${turnId}:segment:1`, text: '我还在说上一轮的话呢。' });
    };
    const sendHi = async () => {
      const input = screen.getByPlaceholderText('Type a message...');
      fireEvent.change(input, { target: { value: 'hi' } });
      await advance(0);
      fireEvent.keyDown(input, { key: 'Enter', code: 'Enter' });
      fireEvent.keyUp(input, { key: 'Enter', code: 'Enter' });
      await advance(1200);
    };

    it('keeps waiting when the turn that ends is the one from before the send', async () => {
      vi.useFakeTimers();
      const { container } = render(<App chatSurfaceMode="compact" compactChatState="input" onComposerSubmit={vi.fn()} />);
      const speech = container.querySelector('.compact-chat-speech') as HTMLElement;
      startSpeaking('turn-before-send');
      await advance(200);
      // 她还没说完你就发了：等的是下一轮
      await sendHi();
      expect(speech).toHaveAttribute('data-speech-content', 'dots');
      fire('neko-assistant-turn-ending', { turnId: 'turn-before-send', source: 'turn_end_flush' });
      fire('neko-assistant-turn-end', { turnId: 'turn-before-send', source: 'turn_end' });
      await advance(200);
      expect(speech).toHaveAttribute('data-speech-content', 'dots');
    });

    it('treats her caption and her rich message of the same turn as one turn', async () => {
      vi.useFakeTimers();
      // 同一轮：字幕预览先上条，这一轮收尾以后带图的消息接手（预览的 turnStartId 前缀会变）
      const richSameTurn = parseChatMessage({
        id: 'assistant-rich-same-turn',
        role: 'assistant',
        author: 'Neko',
        time: '10:00',
        createdAt: 1,
        turnId: 'turn-before-send',
        blocks: [{ type: 'image', url: 'https://example.com/neko.png', alt: 'Neko' }],
        status: 'sent',
      });
      const { container } = render(
        <App chatSurfaceMode="compact" compactChatState="input" messages={[richSameTurn]} onComposerSubmit={vi.fn()} />,
      );
      const speech = container.querySelector('.compact-chat-speech') as HTMLElement;
      startSpeaking('turn-before-send');
      fire('neko-assistant-turn-ending', { turnId: 'turn-before-send', source: 'turn_end_flush' });
      await advance(200);
      await sendHi();
      expect(speech).toHaveAttribute('data-speech-content', 'dots');
      fire('neko-assistant-turn-end', { turnId: 'turn-before-send', source: 'turn_end' });
      await advance(200);
      // 换成同一轮的富消息预览，不算「她开口了」
      expect(speech).toHaveAttribute('data-speech-content', 'dots');
    });
  });

  it('does not let the hint that replaced her old line claim her old caption for the reply tail', async () => {
    vi.useFakeTimers();
    const fire = (name: string, detail: Record<string, unknown>) => act(() => {
      window.dispatchEvent(new CustomEvent(name, { detail }));
    });
    // 回复尾巴那边按这个事件认「条上现在是哪一轮的字幕」
    const presented: Array<string | undefined> = [];
    const notePresentation = (event: Event) => { presented.push((event as CustomEvent).detail?.turnId); };
    window.addEventListener('neko-reply-tail-presentation', notePresentation);
    const { container } = render(<App chatSurfaceMode="compact" compactChatState="input" onComposerSubmit={vi.fn()} />);
    // 她这一句字幕说完了（整轮还没收尾）：条上留着这句，带着这一轮的编号
    fire('neko-assistant-turn-start', { turnId: 'turn-caption-old', source: 'test' });
    fire('neko-compact-caption-update', { turnId: 'turn-caption-old', segmentId: 'turn-caption-old:segment:1', text: '这是她上一句旧话。' });
    fire('neko-assistant-turn-ending', { turnId: 'turn-caption-old', source: 'turn_end_flush' });
    await advance(2000);
    const captionNode = () => container.querySelector('.compact-chat-capsule-text');
    expect(captionNode()).toHaveAttribute('data-reply-tail-caption-turn-id', 'turn-caption-old');
    expect(presented[presented.length - 1]).toBe('turn-caption-old');
    const input = screen.getByPlaceholderText('Type a message...');
    fireEvent.change(input, { target: { value: 'hi' } });
    await advance(0);
    fireEvent.keyDown(input, { key: 'Enter', code: 'Enter' });
    fireEvent.keyUp(input, { key: 'Enter', code: 'Enter' });
    await advance(61200);
    // 等不到、条上换成了提示：回复尾巴不该再把这一行当成旧一轮的字幕
    expect(container.querySelector('.compact-chat-speech-wrap')?.textContent ?? '').not.toContain('这是她上一句旧话。');
    expect(captionNode()).not.toHaveAttribute('data-reply-tail-caption-turn-id');
    // 也不再向回复尾巴认领旧一轮：迟到的尾巴改走历史里的原消息
    expect(presented[presented.length - 1]).toBeUndefined();
    window.removeEventListener('neko-reply-tail-presentation', notePresentation);
  });

  describe('a send whose result the host reports late', () => {
    // 她先说完一句留在条上，然后从输入框发消息；宿主的发送结果由测试决定什么时候回来
    const renderWithHerOldLine = async (onComposerSubmit: (payload: unknown) => unknown) => {
      vi.useFakeTimers();
      vi.spyOn(window, 'requestAnimationFrame').mockImplementation(
        callback => window.setTimeout(() => callback(Date.now()), 16) as unknown as number,
      );
      vi.spyOn(window, 'cancelAnimationFrame').mockImplementation(handle => window.clearTimeout(handle));
      const oldLine = (status: 'streaming' | 'sent') => parseChatMessage({
        id: 'assistant-old-line',
        role: 'assistant',
        author: 'Neko',
        time: '10:00',
        createdAt: 1,
        turnId: 'turn-old',
        blocks: [{ type: 'text', text: '这是她上一句旧话。' }],
        status,
      });
      const { container, rerender } = render(
        <App chatSurfaceMode="compact" compactChatState="input" messages={[oldLine('streaming')]} onComposerSubmit={onComposerSubmit} />,
      );
      await advance(4000);
      rerender(<App chatSurfaceMode="compact" compactChatState="input" messages={[oldLine('sent')]} onComposerSubmit={onComposerSubmit} />);
      await advance(5000);
      const speech = container.querySelector('.compact-chat-speech') as HTMLElement;
      const shownText = () => container.querySelector('.compact-chat-speech-wrap')?.textContent ?? '';
      expect(shownText()).toContain('这是她上一句旧话。');
      const send = async (text: string) => {
        const input = screen.getByPlaceholderText('Type a message...');
        fireEvent.change(input, { target: { value: text } });
        await advance(0);
        fireEvent.keyDown(input, { key: 'Enter', code: 'Enter' });
        fireEvent.keyUp(input, { key: 'Enter', code: 'Enter' });
      };
      return { speech, shownText, send };
    };

    it('brings her old line back when the host says, after the wait ran out, that the message never went out', async () => {
      let settle: (sent: boolean) => void = () => {};
      const { speech, shownText, send } = await renderWithHerOldLine(
        vi.fn(() => new Promise<boolean>(resolve => { settle = resolve; })),
      );
      await send('hi');
      await advance(1200);
      expect(speech).toHaveAttribute('data-speech-content', 'dots');
      await advance(60000);
      expect(shownText()).not.toContain('这是她上一句旧话。');
      // 一分钟以后宿主才说没发出去：等于什么都没发生，旧话回来
      await act(async () => {
        settle(false);
        await Promise.resolve();
      });
      await advance(50);
      expect(shownText()).toContain('这是她上一句旧话。');
    });

    it('does not let an earlier send that failed late cancel the wait for a newer one', async () => {
      const settles: Array<(sent: boolean) => void> = [];
      const { speech, send } = await renderWithHerOldLine(
        vi.fn(() => new Promise<boolean>(resolve => { settles.push(resolve); })),
      );
      await send('第一句');
      await advance(1200);
      await send('第二句');
      await advance(1200);
      expect(settles).toHaveLength(2);
      expect(speech).toHaveAttribute('data-speech-content', 'dots');
      await act(async () => {
        settles[0](false);
        await Promise.resolve();
      });
      expect(speech).toHaveAttribute('data-speech-content', 'dots');
    });
  });

  describe('waiting dots follow what the host says about the send', () => {
    const sendAndSettle = async (onComposerSubmit: (payload: unknown) => unknown) => {
      vi.useFakeTimers();
      const { container } = render(
        <App chatSurfaceMode="compact" compactChatState="input" onComposerSubmit={onComposerSubmit} />,
      );
      const input = screen.getByPlaceholderText('Type a message...');
      fireEvent.change(input, { target: { value: 'hi' } });
      await advance(0);
      fireEvent.keyDown(input, { key: 'Enter', code: 'Enter' });
      fireEvent.keyUp(input, { key: 'Enter', code: 'Enter' });
      expect(onComposerSubmit).toHaveBeenCalledTimes(1);
      // 字飞走的那一小段过去以后再看
      await advance(1200);
      return container.querySelector('.compact-chat-speech') as HTMLElement;
    };

    it('shows no dots when the host refuses the send on the spot', async () => {
      const speech = await sendAndSettle(vi.fn(() => false));
      expect(speech).not.toHaveAttribute('data-speech-content', 'dots');
    });

    it('drops the dots when the host later reports the send failed', async () => {
      // 只发图片、图片处理失败这类：宿主异步才知道没发出去
      let settle: (sent: boolean) => void = () => {};
      const speech = await sendAndSettle(vi.fn(() => new Promise<boolean>(resolve => { settle = resolve; })));
      expect(speech).toHaveAttribute('data-speech-content', 'dots');
      await act(async () => {
        settle(false);
        await Promise.resolve();
      });
      expect(speech).not.toHaveAttribute('data-speech-content', 'dots');
    });

    it('drops the dots when the host says a picked option did not go out', async () => {
      vi.useFakeTimers();
      let settle: (sent: boolean) => void = () => {};
      const onGalgameOptionSelect = vi.fn(() => new Promise<boolean>(resolve => { settle = resolve; }));
      const { container } = render(
        <App
          chatSurfaceMode="compact"
          compactChatState="default"
          galgameModeEnabled
          galgameOptions={[{ label: 'A', text: '那我们去公园走走吧' }]}
          onGalgameOptionSelect={onGalgameOptionSelect}
        />,
      );
      const option = document.body.querySelector('.compact-chat-choice-anchor .composer-galgame-option') as HTMLButtonElement;
      fireEvent.click(option);
      expect(onGalgameOptionSelect).toHaveBeenCalledTimes(1);
      await advance(1200);
      const speech = container.querySelector('.compact-chat-speech') as HTMLElement;
      expect(speech).toHaveAttribute('data-speech-content', 'dots');
      await act(async () => {
        settle(false);
        await Promise.resolve();
      });
      expect(speech).not.toHaveAttribute('data-speech-content', 'dots');
    });

    it('keeps the dots when the host confirms the send', async () => {
      let settle: (sent: boolean) => void = () => {};
      const speech = await sendAndSettle(vi.fn(() => new Promise<boolean>(resolve => { settle = resolve; })));
      expect(speech).toHaveAttribute('data-speech-content', 'dots');
      await act(async () => {
        settle(true);
        await Promise.resolve();
      });
      expect(speech).toHaveAttribute('data-speech-content', 'dots');
    });
  });

  it('keeps her line on the top edge only while she is still speaking, then lets it fade', async () => {
    vi.useFakeTimers();
    // 露字靠 requestAnimationFrame 一帧一帧走（没有语音时按兜底速度），接到假时钟上
    vi.spyOn(window, 'requestAnimationFrame').mockImplementation(
      callback => window.setTimeout(() => callback(Date.now()), 16) as unknown as number,
    );
    vi.spyOn(window, 'cancelAnimationFrame').mockImplementation(handle => window.clearTimeout(handle));
    const said = (status: 'streaming' | 'sent') => parseChatMessage({
      id: 'assistant-compact-ticker-line',
      role: 'assistant',
      author: 'Neko',
      time: '10:00',
      createdAt: 1,
      turnId: 'turn-ticker-line',
      blocks: [{ type: 'text', text: '今天天气不错，窗边晒着很舒服。' }],
      status,
    });
    const { container, rerender } = render(
      <App chatSurfaceMode="compact" compactChatState="input" messages={[said('streaming')]} />,
    );
    const speech = container.querySelector('.compact-chat-speech') as HTMLElement;
    fireEvent.change(screen.getByPlaceholderText('Type a message...'), { target: { value: 'hi' } });
    await advance(0);
    // 她还在说：缩成上沿那行小字接着更新
    expect(speech).toHaveAttribute('data-speech-position', 'ticker');
    expect(speech).toHaveAttribute('data-speech-view', 'tail');
    // 字露完了、这句还没收尾，也还算在说
    await advance(4000);
    expect(speech).toHaveAttribute('data-speech-position', 'ticker');

    rerender(<App chatSurfaceMode="compact" compactChatState="input" messages={[said('sent')]} />);
    // 说完（字也露完）以后停约 3 秒再淡出：不会一说完就没，也不会一直挂在上沿
    const fullText = '今天天气不错，窗边晒着很舒服。';
    let revealedAt = -1;
    let leftTickerAt = -1;
    for (let elapsed = 0; elapsed <= 10000; elapsed += 100) {
      if (revealedAt < 0 && speech.querySelector('.compact-chat-capsule-text')?.textContent === fullText) revealedAt = elapsed;
      if (leftTickerAt < 0 && speech.getAttribute('data-speech-position') !== 'ticker') leftTickerAt = elapsed;
      await advance(100);
    }
    expect(revealedAt).toBeGreaterThanOrEqual(0);
    expect(leftTickerAt - revealedAt).toBeGreaterThanOrEqual(2500);
    expect(speech).toHaveAttribute('data-speech-position', 'tickerGone');
    // 说完以后条里那一行回到句首（说的时候显示句尾，新出来的字看得见）
    expect(speech).toHaveAttribute('data-speech-view', 'head');
  });

  it('keeps the paw on the orb through the stamp (a second click mid-stamp does nothing), then goes back to the plus', async () => {
    vi.useFakeTimers();
    const onComposerSubmit = vi.fn();
    render(<App chatSurfaceMode="compact" compactChatState="input" onComposerSubmit={onComposerSubmit} />);
    fireEvent.change(screen.getByPlaceholderText('Type a message...'), { target: { value: 'hi' } });
    const orb = screen.getByRole('button', { name: 'Send' });
    expect(orb).toHaveAttribute('data-face', 'send');

    fireEvent.click(orb);
    expect(onComposerSubmit).toHaveBeenCalledTimes(1);
    // 字已经清掉了，圆钮还是肉垫、正在踩：不会一下子变回加号
    expect(orb).toHaveAttribute('data-face', 'send');
    expect(orb).toHaveClass('is-stamping');
    expect(orb).not.toBeDisabled();
    expect(orb).toHaveAttribute('type', 'button');

    fireEvent.click(orb);
    expect(onComposerSubmit).toHaveBeenCalledTimes(1);
    expect(getDrawer()).toHaveAttribute('data-compact-input-tool-drawer-open', 'false');

    await advance(800);
    expect(orb).toHaveAttribute('data-face', 'send');
    await advance(120);
    expect(orb).toHaveAttribute('data-face', 'plus');
    expect(orb).not.toHaveClass('is-stamping');
  });

  it('shields choices that float in under a still mouse, even when they get there a few frames late', async () => {
    vi.useFakeTimers();
    vi.spyOn(window, 'requestAnimationFrame').mockImplementation(
      callback => window.setTimeout(() => callback(Date.now()), 16) as unknown as number,
    );
    vi.spyOn(window, 'cancelAnimationFrame').mockImplementation(handle => window.clearTimeout(handle));
    const rects: Record<string, RectInit> = {
      'compact-chat-surface-shell': { left: 0, top: 100, width: 430, height: 54 },
      'compact-chat-surface-frame': { left: 0, top: 100, width: 430, height: 54 },
      'compact-chat-choice-anchor': { left: 60, top: 160, width: 300, height: 80 },
      // 选项刚摆上去时还贴在条边上，鼠标底下还没有它
      'composer-galgame-option': { left: 60, top: 160, width: 300, height: 0 },
    };
    stubRectsByClass(rects);
    const options = [{ label: 'A', text: '那我们去公园走走吧' }, { label: 'B', text: '还是在家看部电影' }];
    const { rerender } = render(<App chatSurfaceMode="compact" compactChatState="input" />);
    fireEvent.pointerMove(document.body, { clientX: 120, clientY: 190, pointerType: 'mouse' });
    rerender(<App chatSurfaceMode="compact" compactChatState="input" galgameModeEnabled galgameOptions={options} />);
    await advance(100);
    expect(document.body.querySelector('.compact-chat-surface-shell[data-compact-guarded="true"]')).toBeNull();

    // 过了几帧才浮到鼠标底下：这时也要挡上，鼠标没动之前点不到
    rects['composer-galgame-option'] = { left: 60, top: 170, width: 300, height: 36 };
    await advance(50);
    expect(document.body.querySelector('.compact-chat-surface-shell[data-compact-guarded="true"]')).not.toBeNull();
  });

  it('shields a mini-game invite that pops up under the still mouse too', async () => {
    vi.useFakeTimers();
    vi.spyOn(window, 'requestAnimationFrame').mockImplementation(
      callback => window.setTimeout(() => callback(Date.now()), 16) as unknown as number,
    );
    vi.spyOn(window, 'cancelAnimationFrame').mockImplementation(handle => window.clearTimeout(handle));
    stubRectsByClass({
      'compact-chat-surface-shell': { left: 0, top: 100, width: 430, height: 54 },
      'compact-chat-surface-frame': { left: 0, top: 100, width: 430, height: 54 },
      'compact-chat-choice-anchor': { left: 60, top: 160, width: 300, height: 80 },
      // 邀请的接受 / 拒绝不是 .composer-galgame-option，也要算
      'mini-game-invite-action': { left: 60, top: 170, width: 300, height: 36 },
    });
    const { rerender } = render(<App chatSurfaceMode="compact" compactChatState="input" />);
    fireEvent.pointerMove(document.body, { clientX: 120, clientY: 190, pointerType: 'mouse' });
    rerender(
      <App
        chatSurfaceMode="compact"
        compactChatState="input"
        choicePrompt={{ source: 'mini_game_invite', options: [{ choice: 'accept', label: 'Accept' }, { choice: 'decline', label: 'Decline' }] }}
      />,
    );
    await advance(200);
    expect(document.body.querySelector('.compact-chat-surface-shell[data-compact-guarded="true"]')).not.toBeNull();
  });

  it('does not shield the bar when choices appear somewhere the still mouse is not', async () => {
    vi.useFakeTimers();
    vi.spyOn(window, 'requestAnimationFrame').mockImplementation(
      callback => window.setTimeout(() => callback(Date.now()), 16) as unknown as number,
    );
    vi.spyOn(window, 'cancelAnimationFrame').mockImplementation(handle => window.clearTimeout(handle));
    stubRectsByClass({
      'compact-chat-surface-shell': { left: 0, top: 100, width: 430, height: 54 },
      'compact-chat-surface-frame': { left: 0, top: 100, width: 430, height: 54 },
      'compact-chat-choice-anchor': { left: 60, top: 160, width: 300, height: 80 },
      'composer-galgame-option': { left: 60, top: 170, width: 300, height: 36 },
    });
    const options = [{ label: 'A', text: '那我们去公园走走吧' }, { label: 'B', text: '还是在家看部电影' }];
    const { rerender } = render(<App chatSurfaceMode="compact" compactChatState="input" />);
    // 鼠标停在条上的输入框那里，选项在条下方浮出来、没碰到它：照常能点输入框
    fireEvent.pointerMove(document.body, { clientX: 120, clientY: 127, pointerType: 'mouse' });
    rerender(<App chatSurfaceMode="compact" compactChatState="input" galgameModeEnabled galgameOptions={options} />);
    await advance(1200);
    expect(document.body.querySelector('.compact-chat-surface-shell[data-compact-guarded="true"]')).toBeNull();
  });

  it.each([
    ['the composer is disabled (recording)', { composerDisabled: true }],
    ['new options are still loading', { galgameOptionsLoading: true }],
  ])('shields options that turn clickable under a still mouse once %s no longer holds', async (_reason, greyProps) => {
    vi.useFakeTimers();
    vi.spyOn(window, 'requestAnimationFrame').mockImplementation(
      callback => window.setTimeout(() => callback(Date.now()), 16) as unknown as number,
    );
    vi.spyOn(window, 'cancelAnimationFrame').mockImplementation(handle => window.clearTimeout(handle));
    stubRectsByClass({
      'compact-chat-surface-shell': { left: 0, top: 100, width: 430, height: 54 },
      'compact-chat-surface-frame': { left: 0, top: 100, width: 430, height: 54 },
      'compact-chat-choice-anchor': { left: 60, top: 160, width: 300, height: 80 },
      'composer-galgame-option': { left: 60, top: 170, width: 300, height: 36 },
    });
    const options = [{ label: 'A', text: '那我们去公园走走吧' }, { label: 'B', text: '还是在家看部电影' }];
    // 录着音（输入框禁用）、新选项还在加载时，选项是灰的：鼠标停在上面不挡
    const { rerender } = render(
      <App chatSurfaceMode="compact" compactChatState="input" galgameModeEnabled galgameOptions={options} {...greyProps} />,
    );
    fireEvent.pointerMove(document.body, { clientX: 120, clientY: 190, pointerType: 'mouse' });
    await advance(1200);
    expect(document.body.querySelector('.compact-chat-surface-shell[data-compact-guarded="true"]')).toBeNull();

    // 录完、加载完，选项变成能点的：鼠标没动之前点不到
    rerender(<App chatSurfaceMode="compact" compactChatState="input" galgameModeEnabled galgameOptions={options} />);
    await advance(200);
    expect(document.body.querySelector('.compact-chat-surface-shell[data-compact-guarded="true"]')).not.toBeNull();
  });

  it('shields real options that replace the loading placeholders under a still mouse', async () => {
    vi.useFakeTimers();
    vi.spyOn(window, 'requestAnimationFrame').mockImplementation(
      callback => window.setTimeout(() => callback(Date.now()), 16) as unknown as number,
    );
    vi.spyOn(window, 'cancelAnimationFrame').mockImplementation(handle => window.clearTimeout(handle));
    stubRectsByClass({
      'compact-chat-surface-shell': { left: 0, top: 100, width: 430, height: 54 },
      'compact-chat-surface-frame': { left: 0, top: 100, width: 430, height: 54 },
      'compact-chat-choice-anchor': { left: 60, top: 160, width: 300, height: 80 },
      'composer-galgame-option': { left: 60, top: 170, width: 300, height: 36 },
    });
    // 先是灰的加载占位：点不了，停在上面不挡
    const { rerender } = render(
      <App chatSurfaceMode="compact" compactChatState="input" galgameModeEnabled galgameOptionsLoading />,
    );
    fireEvent.pointerMove(document.body, { clientX: 120, clientY: 190, pointerType: 'mouse' });
    await advance(1200);
    expect(document.body.querySelector('.compact-chat-choice-anchor .is-placeholder')).not.toBeNull();
    expect(document.body.querySelector('.compact-chat-surface-shell[data-compact-guarded="true"]')).toBeNull();

    // 过了好一会儿真选项才回来，换到同一个位置：鼠标没动之前点不到
    const options = [{ label: 'A', text: '那我们去公园走走吧' }, { label: 'B', text: '还是在家看部电影' }];
    rerender(<App chatSurfaceMode="compact" compactChatState="input" galgameModeEnabled galgameOptions={options} />);
    await advance(200);
    expect(document.body.querySelector('.compact-chat-surface-shell[data-compact-guarded="true"]')).not.toBeNull();
  });

  it('shields an in-place second click after a one-shot tool closes the drawer, until the mouse really moves', async () => {
    let now = 1000;
    vi.spyOn(performance, 'now').mockImplementation(() => now);
    stubRectsByClass({
      'compact-chat-surface-shell': { left: 0, top: 100, width: 430, height: 54 },
      'compact-chat-surface-frame': { left: 0, top: 100, width: 430, height: 122 },
    });
    const onComposerScreenshot = vi.fn();
    const onCompactChatStateChange = vi.fn();
    const { container } = render(
      <App
        chatSurfaceMode="compact"
        compactChatState="input"
        onComposerScreenshot={onComposerScreenshot}
        onCompactChatStateChange={onCompactChatStateChange}
      />,
    );
    fireEvent.click(screen.getByRole('button', { name: '更多工具' }));
    const screenshot = getDrawer().querySelector('.compact-input-tool-item-screenshot') as HTMLButtonElement;
    fireEvent.pointerMove(screenshot, { clientX: 40, clientY: 180, pointerType: 'mouse' });
    fireEvent.click(screenshot);

    expect(onComposerScreenshot).toHaveBeenCalledTimes(1);
    expect(getDrawer()).toHaveAttribute('data-compact-input-tool-drawer-open', 'false');
    expect(container.querySelector('.compact-chat-surface-shell')).toHaveAttribute('data-compact-guarded', 'true');
    // 不盖整页的挡板（挡板会连手指的那一下也截走）
    expect(document.body.querySelector('.compact-pointer-shield')).toBeNull();

    // 鼠标没动，原地再点：圆钮收走以后鼠标底下多半已经是页面本身了。这一下被吞掉，
    // 也不算点在条外面（输入态不收回）
    onCompactChatStateChange.mockClear();
    expect(fireEvent.pointerDown(document.body, { button: 0, buttons: 1, pointerType: 'mouse' })).toBe(false);
    expect(fireEvent.click(screenshot)).toBe(false);
    expect(onComposerScreenshot).toHaveBeenCalledTimes(1);
    await act(async () => {
      await new Promise((resolve) => window.setTimeout(resolve, 0));
    });
    expect(onCompactChatStateChange).not.toHaveBeenCalledWith('default');

    now += 300;
    fireEvent.pointerMove(document.body, { clientX: 60, clientY: 180, pointerType: 'mouse' });
    expect(container.querySelector('.compact-chat-surface-shell')).not.toHaveAttribute('data-compact-guarded');
  });

  it('lets a finger through after the mouse put the guard up: the first tap lands, the mouse in place still does not', () => {
    stubRectsByClass({
      'compact-chat-surface-shell': { left: 0, top: 100, width: 430, height: 54 },
      'compact-chat-surface-frame': { left: 0, top: 100, width: 430, height: 122 },
    });
    const onComposerScreenshot = vi.fn();
    const { container } = render(
      <App chatSurfaceMode="compact" compactChatState="input" onComposerScreenshot={onComposerScreenshot} />,
    );
    const shell = container.querySelector('.compact-chat-surface-shell') as HTMLElement;
    fireEvent.click(screen.getByRole('button', { name: '更多工具' }));
    const screenshot = getDrawer().querySelector('.compact-input-tool-item-screenshot') as HTMLButtonElement;
    fireEvent.pointerMove(screenshot, { clientX: 40, clientY: 180, pointerType: 'mouse' });
    fireEvent.click(screenshot);
    expect(shell).toHaveAttribute('data-compact-guarded', 'true');

    // 鼠标原地再点：照旧吞掉
    expect(fireEvent.click(screen.getByRole('button', { name: '更多工具' }))).toBe(false);
    expect(getDrawer()).toHaveAttribute('data-compact-input-tool-drawer-open', 'false');

    // 换成手指点圆钮：第一下就放出圆钮（按下、抬起、点击都落到圆钮上）
    const orb = screen.getByRole('button', { name: '更多工具' });
    expect(fireEvent.pointerDown(orb, { button: 0, buttons: 1, pointerType: 'touch' })).toBe(true);
    expect(shell).not.toHaveAttribute('data-compact-guarded');
    expect(fireEvent.pointerUp(orb, { button: 0, pointerType: 'touch' })).toBe(true);
    expect(fireEvent.click(orb)).toBe(true);
    expect(getDrawer()).toHaveAttribute('data-compact-input-tool-drawer-open', 'true');
  });

  describe('her full line on hover', () => {
    const speechRects = {
      'compact-chat-surface-shell': { left: 0, top: 100, width: 430, height: 54 },
      'compact-chat-surface-frame': { left: 0, top: 100, width: 430, height: 54 },
      'compact-chat-speech': { left: 64, top: 116, width: 300, height: 22 },
      'compact-history-visibility-handle': { left: 183, top: 104, width: 64, height: 16 },
    };
    const longLine = [guideLine('她说了很长很长的一段话，一行放不下，停一会儿要能往上长成全文看完。')];
    const renderLongLine = (props: Partial<Parameters<typeof App>[0]> = {}) => {
      // 折行那一层量出来三行高：一行放不下，可以展开
      vi.spyOn(HTMLElement.prototype, 'offsetHeight', 'get').mockImplementation(function (this: HTMLElement) {
        return this.classList.contains('compact-chat-speech-wrap') ? 66 : 0;
      });
      stubRectsByClass(speechRects);
      return render(<App chatSurfaceMode="compact" messages={longLine} {...props} />);
    };
    const moveTo = (x: number, y: number) => {
      // 真的动了（movementX 非 0）才算；只是页面换了内容的那种合成 pointermove 不算
      fireEvent.pointerMove(document.body, { clientX: x, clientY: y, movementX: 1, movementY: 1, pointerType: 'mouse' });
    };

    it('asks the host to recollect the clickable area when her line expands outside the frame', async () => {
      vi.useFakeTimers();
      vi.spyOn(window, 'requestAnimationFrame').mockImplementation(
        callback => window.setTimeout(() => callback(Date.now()), 16) as unknown as number,
      );
      vi.spyOn(window, 'cancelAnimationFrame').mockImplementation(handle => window.clearTimeout(handle));
      let refreshes = 0;
      const countRefresh = () => { refreshes += 1; };
      window.addEventListener('neko:compact-interaction-geometry-refresh', countRefresh);
      try {
        const { container } = renderLongLine();
        const speech = container.querySelector('.compact-chat-speech') as HTMLElement;
        await advance(200);
        const before = refreshes;
        moveTo(150, 140);
        await advance(300);
        expect(speech).toHaveAttribute('data-speech-expanded', 'true');
        // 外框、玻璃都没变高：靠她那一行自己的变化让宿主重新收集（下一帧发出）
        await advance(100);
        expect(refreshes).toBeGreaterThan(before);
      } finally {
        window.removeEventListener('neko:compact-interaction-geometry-refresh', countRefresh);
      }
    });

    it('watches her line itself for size changes along with the frame', () => {
      const observers: Array<{ callback: ResizeObserverCallback; targets: Element[] }> = [];
      vi.stubGlobal('ResizeObserver', class {
        callback: ResizeObserverCallback;
        targets: Element[] = [];
        constructor(callback: ResizeObserverCallback) {
          this.callback = callback;
          observers.push(this);
        }
        observe(target: Element) { this.targets.push(target); }
        unobserve() {}
        disconnect() {}
      });
      let refreshes = 0;
      const countRefresh = () => { refreshes += 1; };
      window.addEventListener('neko:compact-interaction-geometry-refresh', countRefresh);
      try {
        const { container } = render(<App chatSurfaceMode="compact" compactChatState="input" />);
        const speech = container.querySelector('.compact-chat-speech') as HTMLElement;
        const frame = container.querySelector('.compact-chat-surface-frame') as HTMLElement;
        const geometryObserver = observers.find(entry => entry.targets.includes(frame) && entry.targets.includes(speech));
        expect(geometryObserver).toBeTruthy();
        const before = refreshes;
        act(() => {
          geometryObserver!.callback([{ target: speech } as unknown as ResizeObserverEntry], geometryObserver as unknown as ResizeObserver);
        });
        expect(refreshes).toBe(before + 1);
      } finally {
        window.removeEventListener('neko:compact-interaction-geometry-refresh', countRefresh);
      }
    });

    it('does not expand while the mouse rests on the history handle, but does on the line itself', async () => {
      vi.useFakeTimers();
      const { container } = renderLongLine();
      const speech = container.querySelector('.compact-chat-speech') as HTMLElement;
      const handle = container.querySelector('.compact-history-visibility-handle') as HTMLElement;
      expect(handle).not.toBeNull();
      const historyOpenBefore = handle.getAttribute('aria-expanded');

      moveTo(215, 112);
      await advance(600);
      expect(speech).not.toHaveAttribute('data-speech-expanded');
      // 停在把手上也不会开关历史（把手只认按下）
      expect(handle).toHaveAttribute('aria-expanded', historyOpenBefore ?? 'false');

      moveTo(150, 140);
      await advance(300);
      expect(speech).toHaveAttribute('data-speech-expanded', 'true');
    });

    it('after the full line folds back, a click on the unmoved control under the mouse still works; only new things are blocked', async () => {
      vi.useFakeTimers();
      const { container } = renderLongLine();
      const speech = container.querySelector('.compact-chat-speech') as HTMLElement;
      const orb = screen.getByRole('button', { name: '更多工具' });
      Object.defineProperty(document, 'elementFromPoint', { configurable: true, value: () => orb });

      moveTo(150, 140);
      await advance(300);
      expect(speech).toHaveAttribute('data-speech-expanded', 'true');

      // 鼠标自己走到圆钮上停下：全文收回（软挡，不是硬挡）
      fireEvent.pointerMove(orb, { clientX: 403, clientY: 127, movementX: 4, movementY: 0, pointerType: 'mouse' });
      await advance(400);
      expect(speech).not.toHaveAttribute('data-speech-expanded');
      expect(document.body.querySelector('.compact-chat-surface-shell[data-compact-guarded="true"]')).toBeNull();

      // 换上来的别的东西（这里是收成小球的钮）在鼠标动之前不收点击
      const ball = container.querySelector('.compact-chat-minimize-ball') as HTMLElement;
      expect(fireEvent.click(ball)).toBe(false);

      // 原来就在鼠标底下、没动过的圆钮：照常点得开
      fireEvent.click(orb);
      expect(getDrawer()).toHaveAttribute('data-compact-input-tool-drawer-open', 'true');
    });

    it('shows her full line from the start once she has finished, and keeps following the newest line while she is still speaking', async () => {
      vi.useFakeTimers();
      vi.spyOn(window, 'requestAnimationFrame').mockImplementation(
        callback => window.setTimeout(() => callback(Date.now()), 16) as unknown as number,
      );
      vi.spyOn(window, 'cancelAnimationFrame').mockImplementation(handle => window.clearTimeout(handle));
      // 全文比能露出来的高：在里面滚
      vi.spyOn(HTMLElement.prototype, 'scrollHeight', 'get').mockImplementation(function (this: HTMLElement) {
        return this.classList.contains('compact-chat-speech-scroll') ? 200 : 0;
      });
      const view = renderLongLine({ messages: [] });
      const speech = () => view.container.querySelector('.compact-chat-speech') as HTMLElement;
      const scroll = () => view.container.querySelector('.compact-chat-speech-scroll') as HTMLElement;
      const turnId = 'speech-expand-scroll-turn';
      const said = '她说了很长很长的一段话，一行放不下，停一会儿要能往上长成全文看完，后面还有好几句没有说完呢，慢慢来不着急。';

      // 她正在说（字幕事件一个字一个字出来）：展开就跟到最新一行
      act(() => {
        window.dispatchEvent(new CustomEvent('neko-assistant-turn-start', { detail: { turnId, source: 'test' } }));
        window.dispatchEvent(new CustomEvent('neko-compact-caption-update', { detail: { turnId, segmentId: `${turnId}:1`, text: said } }));
      });
      await advance(1200);
      moveTo(150, 140);
      await advance(320);
      expect(speech()).toHaveAttribute('data-speech-expanded', 'true');
      expect(scroll().scrollTop).toBe(200);
      moveTo(27, 300);
      await advance(400);
      expect(speech()).not.toHaveAttribute('data-speech-expanded');

      // 她说完了：刚说完的那几秒里再展开，也是从开头看起，不停在结尾
      await advance(12000);
      act(() => {
        window.dispatchEvent(new CustomEvent('neko-assistant-turn-end', { detail: { turnId, source: 'test' } }));
      });
      await advance(200);
      scroll().scrollTop = 200;
      moveTo(150, 140);
      await advance(320);
      expect(speech()).toHaveAttribute('data-speech-expanded', 'true');
      expect(scroll().scrollTop).toBe(0);
    });

    it('still expands when she finishes speaking while the pointer rests on her line and the hover delay is running', async () => {
      vi.useFakeTimers();
      vi.spyOn(window, 'requestAnimationFrame').mockImplementation(
        callback => window.setTimeout(() => callback(Date.now()), 16) as unknown as number,
      );
      vi.spyOn(window, 'cancelAnimationFrame').mockImplementation(handle => window.clearTimeout(handle));
      vi.spyOn(HTMLElement.prototype, 'scrollHeight', 'get').mockImplementation(function (this: HTMLElement) {
        return this.classList.contains('compact-chat-speech-scroll') ? 200 : 0;
      });
      const view = renderLongLine({ messages: [] });
      const speech = () => view.container.querySelector('.compact-chat-speech') as HTMLElement;
      const scroll = () => view.container.querySelector('.compact-chat-speech-scroll') as HTMLElement;
      const turnId = 'speech-expand-at-turn-end';
      const said = '她说了很长很长的一段话，一行放不下，停一会儿要能往上长成全文看完，后面还有好几句没有说完呢，慢慢来不着急。';
      act(() => {
        window.dispatchEvent(new CustomEvent('neko-assistant-turn-start', { detail: { turnId, source: 'test' } }));
        window.dispatchEvent(new CustomEvent('neko-compact-caption-update', { detail: { turnId, segmentId: `${turnId}:1`, text: said } }));
      });
      // 等整句逐字露完（没露完的话回合结束了也还算「她还在说」）。分两段等：没有语音时要先过一段延时才开始逐字露，
      // 中间得让 React 渲染一次。回合还没结束，所以露完以后仍是「她还在说」
      await advance(1200);
      await advance(12000);

      // 鼠标停到她那一行上，之后一动不动；展开要等的 0.25 秒还没到，她说完了。
      // 「她还在说」变了不能让悬停监听重挂：重挂会把这个计时器清掉，鼠标不动就再也不展开
      moveTo(150, 140);
      await advance(100);
      expect(speech()).not.toHaveAttribute('data-speech-expanded');
      act(() => {
        window.dispatchEvent(new CustomEvent('neko-assistant-turn-end', { detail: { turnId, source: 'test' } }));
      });
      await advance(250);
      expect(speech()).toHaveAttribute('data-speech-expanded', 'true');
      // 展开的那一刻她已经说完了：从开头看起
      expect(scroll().scrollTop).toBe(0);
    });

    // 她的全文展开着时点毛线球。以前外框多高只归 App 管：鼠标从她那一行移到球上已经出了感应区，约 0.3 秒后的
    // 「收回」落在收球动画中间，外框变矮、上沿下移，而收放控制器还照点球那一刻量的画，线和玻璃掉到球下面。
    // 现在点球那一下就把全文收回，外框由收放控制器钉在点球那一刻的样子，收到头（交给宿主之前）才换到条眼下的样子
    const foldFromExpanded = async (props: Partial<Parameters<typeof App>[0]>) => {
      vi.useFakeTimers();
      const view = renderLongLine(props);
      const shell = view.container.querySelector('.compact-chat-surface-shell') as HTMLElement;
      const ball = view.container.querySelector('.compact-chat-minimize-ball') as HTMLElement;
      const speech = () => view.container.querySelector('.compact-chat-speech') as HTMLElement;
      moveTo(150, 140);
      await advance(300);
      expect(speech()).toHaveAttribute('data-speech-expanded', 'true');
      const expandedHeight = shell.style.getPropertyValue('--compact-frame-h');
      expect(parseFloat(expandedHeight)).toBeGreaterThan(54);
      fireEvent.pointerMove(ball, { clientX: 27, clientY: 127, movementX: -4, movementY: 0, pointerType: 'mouse' });
      fireEvent.click(ball);
      return { view, shell, ball, speech, expandedHeight };
    };
    // 浏览器实际排出来的外框高度：钉着时是钉的数（样式表里带 !important 的规则压过行内的数），没钉时是 App 写的数
    const laidOutHeight = (shell: HTMLElement) => shell.style.getPropertyValue(
      shell.hasAttribute('data-compact-yarn-pinned') ? '--compact-fold-frame-h' : '--compact-frame-h',
    );

    it('puts her full line away when the ball is clicked, keeps the frame as tall as it was while it rolls up, and hands over a one-row bar', async () => {
      let heightAtHandover = '';
      const onCompactMinimizeRequest = vi.fn(() => {
        heightAtHandover = laidOutHeight(document.querySelector('.compact-chat-surface-shell') as HTMLElement);
      });
      const { view, shell, speech, expandedHeight } = await foldFromExpanded({ onCompactMinimizeRequest });

      // 点下去那一刻：全文收回（App 算的外框已经是一行），但外框还钉在点球那一刻的高度，由控制器自己从整块收到一行
      expect(speech()).not.toHaveAttribute('data-speech-expanded');
      expect(shell.style.getPropertyValue('--compact-frame-h')).toBe('54px');
      expect(laidOutHeight(shell)).toBe(expandedHeight);

      // 过了以前「移开约 0.3 秒收回」的点，鼠标又扫过她那一行：外框不动，她那一行也不再展开
      await advance(400);
      moveTo(150, 140);
      await advance(300);
      expect(laidOutHeight(shell)).toBe(expandedHeight);
      expect(speech()).not.toHaveAttribute('data-speech-expanded');

      // 收到头请宿主换成小球的那一刻：外框已经是条再放回来时的样子（桌面壳在这一刻量条的位置和大小）
      await advance(1200);
      expect(onCompactMinimizeRequest).toHaveBeenCalledTimes(1);
      expect(heightAtHandover).toBe('54px');

      // 宿主换成小球，再放回来：一行，放完以后不再钉着
      view.rerender(<App chatSurfaceMode="minimized" messages={longLine} onCompactMinimizeRequest={onCompactMinimizeRequest} />);
      view.rerender(<App chatSurfaceMode="compact" messages={longLine} onCompactMinimizeRequest={onCompactMinimizeRequest} />);
      await advance(2000);
      expect(speech()).not.toHaveAttribute('data-speech-expanded');
      const shellAgain = view.container.querySelector('.compact-chat-surface-shell') as HTMLElement;
      expect(shellAgain).not.toHaveAttribute('data-compact-yarn-pinned');
      expect(laidOutHeight(shellAgain)).toBe('54px');
    });

    it('comes back as a one-row bar when the fold is turned around halfway, and her line expands on hover again afterwards', async () => {
      const onCompactMinimizeRequest = vi.fn();
      const { shell, ball, speech, expandedHeight } = await foldFromExpanded({ onCompactMinimizeRequest });
      await advance(500);
      expect(laidOutHeight(shell)).toBe(expandedHeight);
      // 掉头：玻璃这时已经收进一行以内，外框当场换到条眼下的样子（一行），不先长回点球前那么高
      fireEvent.click(ball);
      expect(laidOutHeight(shell)).toBe('54px');
      await advance(1600);
      expect(onCompactMinimizeRequest).not.toHaveBeenCalled();
      expect(shell).not.toHaveAttribute('data-compact-yarn-rolling');
      expect(shell).not.toHaveAttribute('data-compact-yarn-pinned');
      expect(speech()).not.toHaveAttribute('data-speech-expanded');
      expect(laidOutHeight(shell)).toBe('54px');

      // 放回来以后鼠标再停到她那一行上：照常展开
      moveTo(150, 140);
      await advance(300);
      expect(speech()).toHaveAttribute('data-speech-expanded', 'true');
      expect(laidOutHeight(shell)).toBe(expandedHeight);
    });
  });
});
