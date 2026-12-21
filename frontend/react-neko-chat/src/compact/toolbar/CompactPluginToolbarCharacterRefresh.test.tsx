import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, expect, it, vi } from 'vitest';
import type { ToolbarPluginSummary } from './compactToolbarPlugins';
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
  quick_actions: [],
};

afterEach(() => {
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
  delete (window as unknown as { nekoLocalMutationSecurity?: unknown }).nekoLocalMutationSecurity;
});

it('refreshes the active character catalog after the previous character toggles a plugin', async () => {
  (window as unknown as { nekoLocalMutationSecurity?: unknown }).nekoLocalMutationSecurity = {
    getMutationHeaders: async () => ({ 'X-CSRF-Token': 'tok' }),
  };
  const pendingToggle: { resolve: ((response: Response) => void) | null } = { resolve: null };
  const catalogUrls: string[] = [];
  vi.stubGlobal('fetch', vi.fn((input: RequestInfo | URL) => {
    const url = String(input);
    if (url.includes('/toolbar_plugins')) {
      catalogUrls.push(url);
      const status = catalogUrls.length >= 3 ? 'stopped' : 'running';
      return Promise.resolve(new Response(JSON.stringify({
        success: true,
        nekopower_enabled: true,
        plugins: [{ ...LIFEKIT, status }],
      }), { status: 200 }));
    }
    if (url.includes('/toggle')) {
      return new Promise<Response>((resolve) => { pendingToggle.resolve = resolve; });
    }
    return Promise.resolve(new Response('{}', { status: 404 }));
  }));

  function Harness({ lanlanName: characterName }: { lanlanName: string }) {
    const state = useCompactToolbarPlugins({
      enabled: true,
      drawerOpen: true,
      editing: false,
      hasPinnedPlugins: false,
      lanlanName: characterName,
    });
    return (
      <div>
        <div data-testid="status">{state.plugins[0]?.status ?? ''}</div>
        <div data-testid="feedback">{state.feedbackByPlugin.lifekit?.message ?? ''}</div>
        <button type="button" onClick={() => { void state.togglePlugin('lifekit', false); }}>stop</button>
      </div>
    );
  }

  const { rerender } = render(<Harness lanlanName="Alpha" />);
  await waitFor(() => expect(screen.getByTestId('status')).toHaveTextContent('running'));

  fireEvent.click(screen.getByRole('button', { name: 'stop' }));
  await waitFor(() => expect(pendingToggle.resolve).not.toBeNull());

  rerender(<Harness lanlanName="Beta" />);
  await waitFor(() => expect(screen.getByTestId('status')).toHaveTextContent('running'));
  expect(catalogUrls).toHaveLength(2);

  pendingToggle.resolve?.(new Response(JSON.stringify({
    success: true,
    plugin_id: 'lifekit',
    enabled: false,
    status: 'stopped',
  }), { status: 200 }));

  await waitFor(() => expect(screen.getByTestId('status')).toHaveTextContent('stopped'));
  expect(catalogUrls).toHaveLength(3);
  expect(catalogUrls[2]).toContain('lanlan_name=Beta');
  expect(screen.getByTestId('feedback')).toHaveTextContent('');
});
