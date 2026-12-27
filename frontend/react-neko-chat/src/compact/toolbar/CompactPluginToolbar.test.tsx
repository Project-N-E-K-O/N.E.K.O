import { useRef, useState } from 'react';
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { CompactPluginMotif } from './CompactPluginMotif';
import { CompactPluginPopoverContent, type CompactPluginPopoverView } from './CompactPluginPopover';
import CompactToolHangers, { type CompactToolbarEntry } from './CompactToolHangers';
import { CompactToolPopover, type CompactToolPopoverSpec } from './CompactToolPopover';
import { getCompactToolbarLayout, getCompactToolbarVisibleLimit } from './compactToolbarGeometry';
import type { CompactToolbarItemId } from './compactToolbarItems';
import type { ToolbarPluginOverride, ToolbarPluginSummary } from './compactToolbarPlugins';
import { useCompactToolbarPlugins } from './useCompactToolbarPlugins';

const LIFEKIT: ToolbarPluginSummary = {
  id: 'lifekit',
  name: 'LifeKit',
  description: 'Daily utilities',
  short_description: 'Utilities',
  status: 'running',
  has_panel: true,
  in_development: false,
  toolbar: null,
  quick_actions: [
    { id: 'weather', name: 'Weather', description: 'Check weather', priority: 10 },
    { id: 'pomodoro', name: 'Pomodoro', description: 'Start focus timer', priority: 5 },
  ],
};

beforeEach(() => {
  vi.stubGlobal('DOMRect', globalThis.DOMRect ?? class {
    x: number; y: number; width: number; height: number;
    constructor(x = 0, y = 0, width = 0, height = 0) { this.x = x; this.y = y; this.width = width; this.height = height; }
    get left() { return this.x; }
    get top() { return this.y; }
    get right() { return this.x + this.width; }
    get bottom() { return this.y + this.height; }
    toJSON() { return {}; }
  });
});

afterEach(() => {
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

describe('CompactPluginMotif', () => {
  it('renders dual-theme SVG layers from the shared 30-motif catalog with unique mask IDs', () => {
    const { container } = render(
      <div>
        <CompactPluginMotif pluginId="lifekit" />
        <CompactPluginMotif pluginId="memo_reminder" />
        <CompactPluginMotif pluginId="web_search" />
        <CompactPluginMotif pluginId="mcp_adapter" />
        <CompactPluginMotif pluginId="lifekit" />
      </div>,
    );
    const motifs = Array.from(container.querySelectorAll<HTMLElement>('.compact-plugin-motif'));
    expect(motifs.map(el => el.dataset.motifId)).toEqual([
      'sunny-umbrella',
      'cat-alarm',
      'star-loupe',
      'orbit-bridge',
      'sunny-umbrella',
    ]);
    // Every motif renders both day (140x120) and night (122x104) SVGs
    for (const motif of motifs) {
      expect(motif.querySelector('svg.compact-plugin-motif__layer--day')?.getAttribute('viewBox')).toBe('0 0 140 120');
      expect(motif.querySelector('svg.compact-plugin-motif__layer--night')?.getAttribute('viewBox')).toBe('0 0 122 104');
    }
    // Duplicate sibling motifs must never collide on SVG <mask id>
    const maskIds = Array.from(container.querySelectorAll('mask')).map(node => node.id);
    expect(new Set(maskIds).size).toBe(maskIds.length);
  });

  it('supports explicit motif override from [plugin.toolbar].motif', () => {
    const { container } = render(<CompactPluginMotif pluginId="custom_plugin" motifId="sakura-blossom" />);
    expect(container.querySelector('.compact-plugin-motif')).toHaveAttribute('data-motif-id', 'sakura-blossom');
  });
});

describe('CompactPluginPopoverContent inside CompactToolPopover (zero-jump updates)', () => {
  it('keeps the exact same popover DOM node when switching between quick and mode views', () => {
    const ran: Array<[string, string]> = [];
    const toggled: Array<[string, boolean]> = [];
    const opened: string[] = [];

    function Host() {
      const rootRef = useRef<HTMLDivElement | null>(null);
      const anchorRef = useRef<HTMLButtonElement | null>(null);
      const [view, setView] = useState<CompactPluginPopoverView>('quick');
      const [override, setOverride] = useState<ToolbarPluginOverride | null>(null);
      const layout = getCompactToolbarLayout({ width: 430, count: 6, direction: 'down', glassEdge: 0 });
      const spec: CompactToolPopoverSpec = {
        id: 'plugin:lifekit',
        title: LIFEKIT.name,
        ariaLabel: LIFEKIT.name,
        className: 'compact-tool-pop--plugin',
        autoFocus: 'none',
        layoutVersion: `${view}:${override?.mode ?? 'auto'}`,
        titleAction: (
          <button
            type="button"
            data-testid="switch-view"
            onClick={() => setView(current => (current === 'quick' ? 'mode' : 'quick'))}
          >
            switch
          </button>
        ),
        content: (
          <CompactPluginPopoverContent
            plugin={LIFEKIT}
            view={view}
            nekopowerEnabled
            override={override}
            toggling={false}
            enablingNekoPower={false}
            busyEntries={new Set()}
            feedback={null}
            onRunQuickAction={(id, entryId) => ran.push([id, entryId])}
            onTogglePlugin={(id, enabled) => toggled.push([id, enabled])}
            onOpenPanel={id => opened.push(id)}
            onEnableNekoPower={() => {}}
            onSelectOverride={(_id, next) => setOverride(next)}
          />
        ),
      };
      return (
        <div ref={rootRef} className="compact-tool-hang">
          <button ref={anchorRef} type="button">orb</button>
          <CompactToolPopover
            open
            spec={spec}
            anchorSlot={layout.slots[0] ?? null}
            layout={layout}
            glassTop={-54}
            rootRef={rootRef}
            anchorElement={anchorRef.current}
            onClose={() => {}}
          />
        </div>
      );
    }

    const { container } = render(<Host />);
    const dialogBefore = screen.getByRole('dialog', { name: 'LifeKit' });
    const bodyBefore = container.querySelector('.compact-tool-pop-body');

    // Click a quick action and toggle switch in place
    fireEvent.click(container.querySelector('[data-plugin-qa-id="weather"]')!);
    expect(ran).toEqual([['lifekit', 'weather']]);
    fireEvent.click(screen.getByRole('checkbox', { name: 'Toggle LifeKit' }));
    expect(toggled).toEqual([['lifekit', false]]);

    // Switch to mode view in place: dialog and body nodes MUST remain identical (no animation replay)
    fireEvent.click(screen.getByTestId('switch-view'));
    expect(screen.getByRole('dialog', { name: 'LifeKit' })).toBe(dialogBefore);
    expect(container.querySelector('.compact-tool-pop-body')).toBe(bodyBefore);
    expect(container.querySelector('[data-plugin-popover-view="mode"]')).toBeInTheDocument();

    // Select single-entry mode and pick sub-entry chip in place
    fireEvent.click(container.querySelector('[data-plugin-mode="entry"]')!);
    const pomodoroChip = container.querySelector('[data-plugin-sub-entry="pomodoro"]')!;
    fireEvent.click(pomodoroChip);
    expect(pomodoroChip).toHaveAttribute('aria-pressed', 'true');
    expect(screen.getByRole('dialog', { name: 'LifeKit' })).toBe(dialogBefore);

    // Open full panel CTA works
    fireEvent.click(container.querySelector('[data-plugin-popover-action="open-panel"]')!);
    expect(opened).toEqual(['lifekit']);
  });

  it('shows actionable CTAs for nekopower_disabled and plugin_not_running', () => {
    const onEnable = vi.fn();
    const onToggle = vi.fn();

    const { rerender, container } = render(
      <CompactPluginPopoverContent
        plugin={LIFEKIT}
        view="quick"
        nekopowerEnabled={false}
        toggling={false}
        enablingNekoPower={false}
        busyEntries={new Set()}
        feedback={{ tone: 'warn', code: 'nekopower_disabled', message: 'NekoPower is turned off', timestamp: 1 }}
        onRunQuickAction={() => {}}
        onTogglePlugin={onToggle}
        onOpenPanel={() => {}}
        onEnableNekoPower={onEnable}
        onSelectOverride={() => {}}
      />,
    );

    const enableBtn = container.querySelector('[data-plugin-popover-action="enable-nekopower"]')!;
    fireEvent.click(enableBtn);
    expect(onEnable).toHaveBeenCalledTimes(1);

    rerender(
      <CompactPluginPopoverContent
        plugin={{ ...LIFEKIT, status: 'stopped' }}
        view="quick"
        nekopowerEnabled
        toggling={false}
        enablingNekoPower={false}
        busyEntries={new Set()}
        feedback={{ tone: 'warn', code: 'plugin_not_running', message: 'This plugin is currently stopped', timestamp: 2 }}
        onRunQuickAction={() => {}}
        onTogglePlugin={onToggle}
        onOpenPanel={() => {}}
        onEnableNekoPower={onEnable}
        onSelectOverride={() => {}}
      />,
    );
    const startBtn = container.querySelector('[data-plugin-popover-action="start-plugin"]')!;
    fireEvent.click(startBtn);
    expect(onToggle).toHaveBeenCalledWith('lifekit', true);
  });
});

describe('CompactToolHangers plugin integration', () => {
  it('supports plugin orb right-click, arrange-mode gear badge, and candidate tray search', () => {
    const onContext = vi.fn();
    const onConfigure = vi.fn();
    const ids: CompactToolbarItemId[] = ['screenshot', 'plugin:lifekit'];
    const candidates: CompactToolbarItemId[] = ['import', 'plugin:web_search', 'plugin:mcp_adapter'];

    const entries = new Map<CompactToolbarItemId, CompactToolbarEntry>([
      ['screenshot', {
        id: 'screenshot', icon: 'screenshot', label: 'Screenshot', ariaLabel: 'Screenshot', isProp: false, onActivate: () => {},
      }],
      ['import', {
        id: 'import', icon: 'image-add', label: 'Image', ariaLabel: 'Image', isProp: false, onActivate: () => {},
      }],
      ['plugin:lifekit', {
        id: 'plugin:lifekit',
        customArt: <CompactPluginMotif pluginId="lifekit" />,
        label: 'LifeKit',
        ariaLabel: 'LifeKit',
        isProp: false,
        isPlugin: true,
        onActivate: () => {},
        onContextMenu: onContext,
        onConfigureMode: onConfigure,
      }],
      ['plugin:web_search', {
        id: 'plugin:web_search',
        customArt: <CompactPluginMotif pluginId="web_search" />,
        label: 'Web Search',
        ariaLabel: 'Web Search',
        isProp: false,
        isPlugin: true,
        searchText: 'web_search search internet',
        onActivate: () => {},
      }],
      ['plugin:mcp_adapter', {
        id: 'plugin:mcp_adapter',
        customArt: <CompactPluginMotif pluginId="mcp_adapter" />,
        label: 'MCP Adapter',
        ariaLabel: 'MCP Adapter',
        isProp: false,
        isPlugin: true,
        searchText: 'mcp_adapter tools',
        onActivate: () => {},
      }],
    ]);

    const layout = getCompactToolbarLayout({
      width: 430,
      count: Math.min(ids.length, getCompactToolbarVisibleLimit(430)),
      direction: 'down',
      glassEdge: 0,
    });

    const { rerender, container } = render(
      <CompactToolHangers
        open
        layout={layout}
        glassTop={-54}
        entries={entries}
        ids={ids}
        candidates={candidates}
        heldId={null}
        editing={false}
        editable
        focusFirstOnOpen={() => false}
        onIdsChange={() => {}}
        onEditingChange={() => {}}
        onManageProps={() => {}}
      />,
    );

    // Right-click plugin orb triggers mode configuration callback
    const lifekitOrb = container.querySelector('[data-compact-tool-id="plugin:lifekit"]')!;
    fireEvent.contextMenu(lifekitOrb);
    expect(onContext).toHaveBeenCalledTimes(1);

    // Arrange mode shows plugin gear badge and candidate tray search + Plugins section
    rerender(
      <CompactToolHangers
        open
        layout={layout}
        glassTop={-54}
        entries={entries}
        ids={ids}
        candidates={candidates}
        heldId={null}
        editing
        editable
        focusFirstOnOpen={() => false}
        onIdsChange={() => {}}
        onEditingChange={() => {}}
        onManageProps={() => {}}
      />,
    );
    const gearBtn = container.querySelector('.compact-tool-orb-gear')!;
    expect(gearBtn).toHaveAttribute('data-compact-hit-region', 'true');
    fireEvent.click(gearBtn, { detail: 1 });
    expect(onConfigure).toHaveBeenLastCalledWith(false);
    fireEvent.click(gearBtn, { detail: 0 });
    expect(onConfigure).toHaveBeenLastCalledWith(true);

    // Search filters candidates cleanly
    const searchInput = screen.getByPlaceholderText('Search tools or plugins');
    const searchCell = container.querySelector('[data-tray-id="plugin:web_search"]');
    expect(searchCell).toBeInTheDocument();
    // A three-line name makes the cell taller than what the hover scroll takes for one row by itself.
    expect(searchCell).toHaveAttribute('data-nk-hover-row');
    expect(container.querySelector('[data-tray-id="plugin:mcp_adapter"]')).toBeInTheDocument();

    fireEvent.change(searchInput, { target: { value: 'mcp' } });
    expect(container.querySelector('[data-tray-id="plugin:mcp_adapter"]')).toBeInTheDocument();
    expect(container.querySelector('[data-tray-id="plugin:web_search"]')).toBeNull();
    expect(container.querySelector('[data-tray-id="import"]')).toBeNull();
  });

  it('prevents Enter in tray search from submitting outer composer form and searches stowed plugins', () => {
    const onSubmit = vi.fn(e => e.preventDefault());
    const ids: CompactToolbarItemId[] = ['screenshot', 'import', 'jukebox', 'galgame', 'plugin:lifekit'];
    const candidates: CompactToolbarItemId[] = ['plugin:web_search'];
    const entries = new Map<CompactToolbarItemId, CompactToolbarEntry>([
      ['screenshot', { id: 'screenshot', icon: 'screenshot', label: 'Screenshot', ariaLabel: 'Screenshot', isProp: false, onActivate: () => {} }],
      ['import', { id: 'import', icon: 'image-add', label: 'Image', ariaLabel: 'Image', isProp: false, onActivate: () => {} }],
      ['jukebox', { id: 'jukebox', icon: 'music', label: 'Music', ariaLabel: 'Music', isProp: false, onActivate: () => {} }],
      ['galgame', { id: 'galgame', icon: 'choices', label: 'Ideas', ariaLabel: 'Ideas', isProp: false, onActivate: () => {} }],
      ['plugin:lifekit', { id: 'plugin:lifekit', customArt: <CompactPluginMotif pluginId="lifekit" />, label: 'LifeKit', ariaLabel: 'LifeKit', isProp: false, isPlugin: true, searchText: 'lifekit', onActivate: () => {} }],
      ['plugin:web_search', { id: 'plugin:web_search', customArt: <CompactPluginMotif pluginId="web_search" />, label: 'Web Search', ariaLabel: 'Web Search', isProp: false, isPlugin: true, searchText: 'web_search', onActivate: () => {} }],
    ]);
    // 180px width shows 4 items; 5th item (plugin:lifekit) is stowed
    const layout = getCompactToolbarLayout({ width: 180, count: 4, direction: 'down', glassEdge: 0 });
    const { container } = render(
      <form onSubmit={onSubmit}>
        <CompactToolHangers
          open
          layout={layout}
          glassTop={-54}
          entries={entries}
          ids={ids}
          candidates={candidates}
          heldId={null}
          editing
          editable
          focusFirstOnOpen={() => false}
          onIdsChange={() => {}}
          onEditingChange={() => {}}
          onManageProps={() => {}}
        />
        <button type="submit">Send</button>
      </form>,
    );
    const searchInput = screen.getByPlaceholderText('Search tools or plugins');
    fireEvent.change(searchInput, { target: { value: 'lifekit' } });
    // Stowed plugin stays searchable and keeps its bring-back button
    expect(screen.getByRole('button', { name: 'Bring back LifeKit' })).toBeInTheDocument();
    expect(container.querySelector('[data-tray-id="plugin:web_search"]')).toBeNull();
    // Enter in search input must be defaultPrevented so outer composer form never submits
    const enterEvent = new KeyboardEvent('keydown', { key: 'Enter', bubbles: true, cancelable: true });
    searchInput.dispatchEvent(enterEvent);
    expect(enterEvent.defaultPrevented).toBe(true);
    expect(onSubmit).not.toHaveBeenCalled();
  });

  it('keeps the search input visible after bringing back the last stowed plugin while a query is active', () => {
    const entries = new Map<CompactToolbarItemId, CompactToolbarEntry>([
      ['screenshot', { id: 'screenshot', icon: 'screenshot', label: 'Screenshot', ariaLabel: 'Screenshot', isProp: false, onActivate: () => {} }],
      ['import', { id: 'import', icon: 'image-add', label: 'Image', ariaLabel: 'Image', isProp: false, onActivate: () => {} }],
      ['jukebox', { id: 'jukebox', icon: 'music', label: 'Music', ariaLabel: 'Music', isProp: false, onActivate: () => {} }],
      ['galgame', { id: 'galgame', icon: 'choices', label: 'Ideas', ariaLabel: 'Ideas', isProp: false, onActivate: () => {} }],
      ['play', { id: 'play', icon: 'play', label: 'Play', ariaLabel: 'Play', isProp: false, onActivate: () => {} }],
      ['watch', { id: 'watch', icon: 'watch', label: 'Watch', ariaLabel: 'Watch', isProp: false, onActivate: () => {} }],
      ['plugin:lifekit', { id: 'plugin:lifekit', customArt: <CompactPluginMotif pluginId="lifekit" />, label: 'LifeKit', ariaLabel: 'LifeKit', isProp: false, isPlugin: true, searchText: 'lifekit', onActivate: () => {} }],
    ]);

    function Harness() {
      const [ids, setIds] = useState<CompactToolbarItemId[]>([
        'screenshot', 'import', 'jukebox', 'galgame', 'plugin:lifekit',
      ]);
      // 180px width shows 4 items; 5th item (plugin:lifekit) starts stowed
      const visibleLimit = getCompactToolbarVisibleLimit(180);
      expect(visibleLimit).toBeLessThan(ids.length);
      const layout = getCompactToolbarLayout({ width: 180, count: visibleLimit, direction: 'down', glassEdge: 0 });
      return (
        <CompactToolHangers
          open
          layout={layout}
          glassTop={-54}
          entries={entries}
          ids={ids}
          candidates={['play', 'watch']}
          heldId={null}
          editing
          editable
          focusFirstOnOpen={() => false}
          onIdsChange={setIds}
          onEditingChange={() => {}}
          onManageProps={() => {}}
        />
      );
    }

    render(<Harness />);
    const searchInput = screen.getByPlaceholderText('Search tools or plugins');
    fireEvent.change(searchInput, { target: { value: 'lifekit' } });
    fireEvent.click(screen.getByRole('button', { name: 'Bring back LifeKit' }));

    // LifeKit is now in the visible slots and no plugin remains in candidates or stowedIds,
    // yet the non-empty query must keep the search box visible so the user can clear it.
    expect(screen.getByPlaceholderText('Search tools or plugins')).toHaveValue('lifekit');
    fireEvent.change(screen.getByPlaceholderText('Search tools or plugins'), { target: { value: '' } });
    expect(screen.queryByPlaceholderText('Search tools or plugins')).toBeNull();
  });
});

describe('useCompactToolbarPlugins localechange refresh', () => {
  it('refetches toolbar plugins with the new locale when window dispatches localechange', async () => {
    let activeLocale = 'en';
    (window as unknown as { getCurrentLocale?: () => string }).getCurrentLocale = () => activeLocale;
    const requestedUrls: string[] = [];
    vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      requestedUrls.push(url);
      const name = activeLocale === 'zh-CN' ? '生活助手' : 'LifeKit';
      return new Response(JSON.stringify({
        success: true,
        nekopower_enabled: true,
        plugins: [{ ...LIFEKIT, name }],
      }), { status: 200 });
    }));

    function Harness() {
      const state = useCompactToolbarPlugins({
        enabled: true,
        drawerOpen: true,
        editing: false,
        hasPinnedPlugins: false,
      });
      return <div data-testid="plugin-name">{state.plugins[0]?.name ?? ''}</div>;
    }

    render(<Harness />);
    await waitFor(() => expect(screen.getByTestId('plugin-name')).toHaveTextContent('LifeKit'));

    activeLocale = 'zh-CN';
    act(() => {
      window.dispatchEvent(new CustomEvent('localechange'));
    });

    await waitFor(() => expect(screen.getByTestId('plugin-name')).toHaveTextContent('生活助手'));
    expect(requestedUrls.some(url => url.includes('locale=en'))).toBe(true);
    expect(requestedUrls.some(url => url.includes('locale=zh-CN'))).toBe(true);
    delete (window as unknown as { getCurrentLocale?: () => string }).getCurrentLocale;
  });

  it('invalidates locale cache while closed, clears stale status feedback on refresh, and surfaces enable failure', async () => {
    let activeLocale = 'en';
    let serverStatus = 'stopped';
    (window as unknown as { getCurrentLocale?: () => string }).getCurrentLocale = () => activeLocale;
    (window as unknown as { nekoLocalMutationSecurity?: unknown }).nekoLocalMutationSecurity = {
      getMutationHeaders: async () => ({ 'X-CSRF-Token': 'tok' }),
    };

    vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.includes('/toolbar_plugins')) {
        const name = activeLocale === 'ja' ? 'ライフキット' : 'LifeKit';
        return new Response(JSON.stringify({
          success: true,
          nekopower_enabled: true,
          plugins: [{ ...LIFEKIT, name, status: serverStatus }],
        }), { status: 200 });
      }
      if (url.includes('/run/weather')) {
        return new Response(JSON.stringify({ success: false, code: 'plugin_not_running', error: 'Stopped' }), { status: 409 });
      }
      if (url === '/api/agent/flags') {
        return new Response(JSON.stringify({ success: false, error: 'tool_server unavailable' }), { status: 502 });
      }
      return new Response('{}', { status: 404 });
    }));

    function Harness({ drawerOpen }: { drawerOpen: boolean }) {
      const state = useCompactToolbarPlugins({
        enabled: true,
        drawerOpen,
        editing: false,
        hasPinnedPlugins: false,
      });
      return (
        <div>
          <div data-testid="name">{state.plugins[0]?.name ?? ''}</div>
          <div data-testid="fb">{state.feedbackByPlugin.lifekit?.message ?? ''}</div>
          <button type="button" onClick={() => { void state.runQuickAction('lifekit', 'weather'); }}>run</button>
          <button type="button" onClick={() => { void state.enableNekoPower('lifekit'); }}>enable</button>
        </div>
      );
    }

    const { rerender } = render(<Harness drawerOpen />);
    await waitFor(() => expect(screen.getByTestId('name')).toHaveTextContent('LifeKit'));

    // Trigger plugin_not_running feedback, then close drawer, change locale + server status while closed, reopen immediately
    fireEvent.click(screen.getByRole('button', { name: 'run' }));
    await waitFor(() => expect(screen.getByTestId('fb')).toHaveTextContent('This plugin is currently stopped'));

    rerender(<Harness drawerOpen={false} />);
    activeLocale = 'ja';
    serverStatus = 'running';
    act(() => {
      window.dispatchEvent(new CustomEvent('localechange'));
    });

    // Reopening within 5s must still refetch new locale and clear stale plugin_not_running feedback
    rerender(<Harness drawerOpen />);
    await waitFor(() => expect(screen.getByTestId('name')).toHaveTextContent('ライフキット'));
    expect(screen.getByTestId('fb')).toHaveTextContent('');

    // Enable failure must populate visible feedback on the plugin
    fireEvent.click(screen.getByRole('button', { name: 'enable' }));
    await waitFor(() => expect(screen.getByTestId('fb')).toHaveTextContent('tool_server unavailable'));

    delete (window as unknown as { getCurrentLocale?: () => string }).getCurrentLocale;
    delete (window as unknown as { nekoLocalMutationSecurity?: unknown }).nekoLocalMutationSecurity;
  });

  it('refreshes plugin statuses when returning focus to the chat window after console changes', async () => {
    let serverStatus = 'running';
    vi.stubGlobal('fetch', vi.fn(async () => new Response(JSON.stringify({
      success: true,
      nekopower_enabled: true,
      plugins: [{ ...LIFEKIT, status: serverStatus }],
    }), { status: 200 })));

    const nowSpy = vi.spyOn(Date, 'now');
    nowSpy.mockReturnValue(10_000);

    function Harness() {
      const state = useCompactToolbarPlugins({
        enabled: true,
        drawerOpen: true,
        editing: false,
        hasPinnedPlugins: false,
      });
      return <div data-testid="status">{state.plugins[0]?.status ?? ''}</div>;
    }

    render(<Harness />);
    await waitFor(() => expect(screen.getByTestId('status')).toHaveTextContent('running'));

    // User stops the plugin in the standalone console and returns to the chat window 2s later
    serverStatus = 'stopped';
    nowSpy.mockReturnValue(12_000);
    act(() => {
      window.dispatchEvent(new Event('focus'));
    });
    await waitFor(() => expect(screen.getByTestId('status')).toHaveTextContent('stopped'));
  });

  it('preserves newer plugin_not_running feedback written while an older running catalog GET is in flight', async () => {
    let resolveSecondCatalog: ((value: Response) => void) | null = null;
    let catalogCalls = 0;
    (window as unknown as { nekoLocalMutationSecurity?: unknown }).nekoLocalMutationSecurity = {
      getMutationHeaders: async () => ({ 'X-CSRF-Token': 'tok' }),
    };

    vi.stubGlobal('fetch', vi.fn((input: RequestInfo | URL) => {
      const url = String(input);
      if (url.includes('/toolbar_plugins')) {
        catalogCalls += 1;
        if (catalogCalls === 1) {
          return Promise.resolve(new Response(JSON.stringify({
            success: true,
            nekopower_enabled: true,
            plugins: [{ ...LIFEKIT, status: 'running' }],
          }), { status: 200 }));
        }
        return new Promise<Response>((resolve) => {
          resolveSecondCatalog = resolve;
        });
      }
      if (url.includes('/run/weather')) {
        return Promise.resolve(new Response(JSON.stringify({
          success: false,
          code: 'plugin_not_running',
          error: 'Stopped',
        }), { status: 409 }));
      }
      return Promise.resolve(new Response('{}', { status: 404 }));
    }));

    function Harness() {
      const state = useCompactToolbarPlugins({
        enabled: true,
        drawerOpen: true,
        editing: false,
        hasPinnedPlugins: false,
      });
      return (
        <div>
          <div data-testid="fb-code">{state.feedbackByPlugin.lifekit?.code ?? ''}</div>
          <button type="button" onClick={() => { void state.refreshPlugins({ force: true }); }}>refresh</button>
          <button type="button" onClick={() => { void state.runQuickAction('lifekit', 'weather'); }}>run</button>
        </div>
      );
    }

    render(<Harness />);
    await waitFor(() => expect(catalogCalls).toBe(1));

    // Start a slow catalog GET that eventually resolves with stale `running`
    fireEvent.click(screen.getByRole('button', { name: 'refresh' }));
    await waitFor(() => expect(resolveSecondCatalog).not.toBeNull());

    // While that GET is still in flight, quick action fails with plugin_not_running
    fireEvent.click(screen.getByRole('button', { name: 'run' }));
    await waitFor(() => expect(screen.getByTestId('fb-code')).toHaveTextContent('plugin_not_running'));

    // Now the older GET resolves with `running`; it must NOT wipe the newer failure feedback
    await act(async () => {
      resolveSecondCatalog?.(new Response(JSON.stringify({
        success: true,
        nekopower_enabled: true,
        plugins: [{ ...LIFEKIT, status: 'running' }],
      }), { status: 200 }));
    });
    expect(screen.getByTestId('fb-code')).toHaveTextContent('plugin_not_running');

    delete (window as unknown as { nekoLocalMutationSecurity?: unknown }).nekoLocalMutationSecurity;
  });

  it('aborts and supersedes an in-flight catalog GET when invalidated while closed', async () => {
    let activeLocale = 'en';
    let firstAborted = false;
    let resolveFirstCatalog: ((value: Response) => void) | null = null;
    const requestedUrls: string[] = [];
    (window as unknown as { getCurrentLocale?: () => string }).getCurrentLocale = () => activeLocale;

    vi.stubGlobal('fetch', vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      requestedUrls.push(url);
      if (requestedUrls.length === 1) {
        init?.signal?.addEventListener('abort', () => {
          firstAborted = true;
        });
        return new Promise<Response>((resolve) => {
          resolveFirstCatalog = resolve;
        });
      }
      return Promise.resolve(new Response(JSON.stringify({
        success: true,
        nekopower_enabled: true,
        plugins: [{ ...LIFEKIT, name: '生活助手' }],
      }), { status: 200 }));
    }));

    function Harness({ drawerOpen }: { drawerOpen: boolean }) {
      const state = useCompactToolbarPlugins({
        enabled: true,
        drawerOpen,
        editing: false,
        hasPinnedPlugins: false,
      });
      return <div data-testid="name">{state.plugins[0]?.name ?? ''}</div>;
    }

    const { rerender } = render(<Harness drawerOpen />);
    await waitFor(() => expect(resolveFirstCatalog).not.toBeNull());

    // Close drawer and switch locale while the initial English GET is still in flight
    rerender(<Harness drawerOpen={false} />);
    activeLocale = 'zh-CN';
    act(() => {
      window.dispatchEvent(new CustomEvent('localechange'));
    });
    expect(firstAborted).toBe(true);
    // Still no fetch while closed
    expect(requestedUrls).toHaveLength(1);

    // Even if the superseded promise resolves anyway, it must not write stale English or refresh cache timestamp
    await act(async () => {
      resolveFirstCatalog?.(new Response(JSON.stringify({
        success: true,
        nekopower_enabled: true,
        plugins: [{ ...LIFEKIT, name: 'LifeKit' }],
      }), { status: 200 }));
    });
    expect(screen.getByTestId('name')).toHaveTextContent('');

    // Reopening immediately must fetch the new zh-CN catalog
    rerender(<Harness drawerOpen />);
    await waitFor(() => expect(screen.getByTestId('name')).toHaveTextContent('生活助手'));
    expect(requestedUrls.some(url => url.includes('locale=zh-CN'))).toBe(true);

    delete (window as unknown as { getCurrentLocale?: () => string }).getCurrentLocale;
  });

  const toolbarDefaults = { enabled: true, drawerOpen: true, editing: false, hasPinnedPlugins: false } as const;

  it('refreshes NekoPower enabled state when lanlanName changes', async () => {
    const requestedUrls: string[] = [];
    vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      requestedUrls.push(url);
      const name = new URL(url, 'http://local.test').searchParams.get('lanlan_name');
      return new Response(JSON.stringify({
        success: true,
        nekopower_enabled: name === 'Alpha',
        plugins: [LIFEKIT],
      }), { status: 200 });
    }));

    function Harness({ lanlanName: characterName }: { lanlanName: string }) {
      const state = useCompactToolbarPlugins({ ...toolbarDefaults, lanlanName: characterName });
      return <div data-testid="state">{state.nekopowerEnabled ? 'on' : 'off'}</div>;
    }

    const { rerender } = render(<Harness lanlanName="Alpha" />);
    await waitFor(() => expect(screen.getByTestId('state')).toHaveTextContent('on'));
    rerender(<Harness lanlanName="Beta" />);
    await waitFor(() => expect(screen.getByTestId('state')).toHaveTextContent('off'));
    expect(requestedUrls).toHaveLength(2);
    expect(requestedUrls[1]).toContain('lanlan_name=Beta');
  });

  it('does not publish an in-flight action result into the next character', async () => {
    let resolveAction: ((response: Response) => void) | null = null;
    vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.includes('/run/weather')) {
        return new Promise<Response>((resolve) => { resolveAction = resolve; });
      }
      return new Response(JSON.stringify({
        success: true,
        nekopower_enabled: true,
        plugins: [LIFEKIT],
      }), { status: 200 });
    }));

    function Harness({ lanlanName: characterName }: { lanlanName: string }) {
      const state = useCompactToolbarPlugins({ ...toolbarDefaults, lanlanName: characterName });
      return (
        <div>
          <div data-testid="plugin">{state.plugins[0]?.id ?? ''}</div>
          <div data-testid="feedback">{state.feedbackByPlugin.lifekit?.message ?? ''}</div>
          <button onClick={() => { void state.runQuickAction(LIFEKIT.id, 'weather'); }}>Run plugin</button>
        </div>
      );
    }

    const { rerender } = render(<Harness lanlanName="Alpha" />);
    await waitFor(() => expect(screen.getByTestId('plugin')).toHaveTextContent('lifekit'));
    act(() => {
      screen.getByRole('button', { name: 'Run plugin' }).click();
    });
    await waitFor(() => expect(resolveAction).not.toBeNull());

    rerender(<Harness lanlanName="Beta" />);
    await act(async () => {
      resolveAction?.(new Response(JSON.stringify({ success: true, summary: 'Alpha finished' }), { status: 200 }));
    });
    expect(screen.getByTestId('feedback')).toHaveTextContent('');
  });
});
