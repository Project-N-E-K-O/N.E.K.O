import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import HtmlCardBlock from './HtmlCardBlock';
import MessageBlockView from '../MessageBlockView';
import { parseChatMessage, type HtmlCard } from '../../message-schema';

const block: HtmlCard = {
  type: 'html_card', cardId: 'one', pluginId: 'demo', targetLanlan: 'Alice',
  html: '<button data-neko-action="go">Play</button>', css: '', summary: 'Play a song',
  actions: { go: { entry: 'play_track', args: { track_id: '123' } } },
};

async function buttonIn(container: HTMLElement) {
  await act(async () => { await new Promise(resolve => setTimeout(resolve, 0)); });
  const frame = container.querySelector('iframe')!;
  fireEvent.load(frame);
  return frame.contentDocument!.querySelector('button')!;
}

afterEach(() => {
  delete window.nekoLocalMutationSecurity;
  vi.unstubAllGlobals();
});

describe('HTML card buttons', () => {
  it('shares and batches theme synchronization without replacing content or pending actions', async () => {
    const root = document.documentElement;
    const observe = vi.spyOn(MutationObserver.prototype, 'observe');
    const disconnect = vi.spyOn(MutationObserver.prototype, 'disconnect');
    const appearance = vi.fn(() => ({
      color: root.getAttribute('data-nk-palette') === 'blackgold'
        ? 'rgb(243, 238, 228)'
        : root.getAttribute('data-theme') === 'dark' ? 'rgb(230, 230, 230)' : 'rgb(30, 30, 30)',
      fontFamily: 'sans-serif',
    }));
    vi.stubGlobal('getComputedStyle', appearance);
    const fetch = vi.fn((_url: string, _request: RequestInit) => new Promise(() => {}));
    vi.stubGlobal('fetch', fetch);
    const withInput = { ...block, html: '<input value="initial">' + block.html };
    const { container, unmount } = render(<>
      <HtmlCardBlock block={withInput} />
      <HtmlCardBlock block={{ ...block, cardId: 'agent', presentation: 'agent' }} />
    </>);
    try {
      fireEvent.click(await buttonIn(container));
      const frames = Array.from(container.querySelectorAll('iframe'));
      fireEvent.load(frames[1]);
      const docs = frames.map(frame => frame.contentDocument!);
      const button = docs[0].querySelector('button')!;
      const input = docs[0].querySelector('input')!;
      input.value = 'unsent edit';
      const styles = docs.map(doc => doc.querySelector('[data-card-style]'));
      const reads = appearance.mock.calls.length;
      const observations = observe.mock.calls.filter(([node]) => node === root);
      expect(observations).toHaveLength(1);
      expect(observations[0][1]).toEqual({ attributes: true, attributeFilter: ['data-theme', 'data-nk-palette', 'class'] });

      await act(async () => {
        root.setAttribute('data-theme', 'dark');
        root.classList.add('dark', 'theme-transitioning');
        await new Promise(resolve => setTimeout(resolve, 30));
      });
      expect(appearance.mock.calls.length - reads).toBe(2); // One read per card, not per mutation.
      docs.forEach((doc, index) => {
        expect(doc.body.style.color).toBe('rgb(230, 230, 230)');
        expect(doc.querySelector('[data-card-style]')).toBe(styles[index]);
      });
      expect(docs[0].querySelector('button')).toBe(button);
      expect(docs[0].querySelector('input')).toBe(input);
      expect(input.value).toBe('unsent edit');
      expect(button.disabled).toBe(true);
      expect(fetch.mock.calls[0][1].signal!.aborted).toBe(false);
      expect(fetch).toHaveBeenCalledTimes(1);

      const afterTheme = appearance.mock.calls.length;
      await act(async () => {
        root.classList.add('unrelated-layout-class');
        await new Promise(resolve => setTimeout(resolve, 30));
      });
      expect(appearance).toHaveBeenCalledTimes(afterTheme);
      await act(async () => {
        root.classList.remove('theme-transitioning');
        await new Promise(resolve => setTimeout(resolve, 30));
      });
      expect(appearance).toHaveBeenCalledTimes(afterTheme + 2); // Read the final transition color.
      await act(async () => {
        root.setAttribute('data-nk-palette', 'blackgold');
        await new Promise(resolve => setTimeout(resolve, 30));
      });
      docs.forEach(doc => expect(doc.body.style.color).toBe('rgb(243, 238, 228)'));
      await act(async () => {
        root.removeAttribute('data-nk-palette');
        root.removeAttribute('data-theme');
        root.classList.remove('dark');
        await new Promise(resolve => setTimeout(resolve, 30));
      });
      docs.forEach(doc => expect(doc.body.style.color).toBe('rgb(30, 30, 30)'));
      const beforeUnmount = appearance.mock.calls.length;
      unmount();
      expect(disconnect).toHaveBeenCalledTimes(1);
      await act(async () => {
        root.setAttribute('data-theme', 'dark');
        await new Promise(resolve => setTimeout(resolve, 30));
      });
      expect(appearance).toHaveBeenCalledTimes(beforeUnmount);
    } finally {
      unmount();
      root.removeAttribute('data-theme');
      root.removeAttribute('data-nk-palette');
      root.classList.remove('dark', 'theme-transitioning', 'unrelated-layout-class');
      observe.mockRestore();
      disconnect.mockRestore();
    }
  });

  it.each([
    { summary: 'Working' },
    { css: 'button { color: red; }' },
    { html: '<p>Working</p><button data-neko-action="go">Play</button>' },
  ])('keeps the same action pending across a partial update: %j', async (patch) => {
    let finish!: (value: unknown) => void;
    const fetch = vi.fn((_url: string, _request: RequestInit) => new Promise(resolve => { finish = resolve; }));
    vi.stubGlobal('fetch', fetch);
    const { container, rerender } = render(<HtmlCardBlock block={block} />);
    fireEvent.click(await buttonIn(container));
    const signal = fetch.mock.calls[0][1].signal!;

    rerender(<HtmlCardBlock block={{ ...block, ...patch }} />);
    const button = container.querySelector('iframe')!.contentDocument!.querySelector('button')!;
    expect(signal.aborted).toBe(false);
    expect(button.disabled).toBe(true);
    fireEvent.click(button);
    expect(fetch).toHaveBeenCalledTimes(1);

    await act(async () => finish({ ok: true, json: async () => ({ result: { message: 'Finished' } }) }));
    expect(button.disabled).toBe(false);
    expect(screen.getByRole('status')).toHaveTextContent('Finished');
  });

  it('ignores a late result after the action binding changes', async () => {
    let finishOld!: (value: unknown) => void;
    const fetch = vi.fn()
      .mockImplementationOnce(() => new Promise(resolve => { finishOld = resolve; }))
      .mockResolvedValueOnce({ ok: true, json: async () => ({ result: { message: 'New result' } }) });
    vi.stubGlobal('fetch', fetch);
    const { container, rerender } = render(<HtmlCardBlock block={block} />);
    fireEvent.click(await buttonIn(container));
    const signal = fetch.mock.calls[0][1].signal as AbortSignal;
    rerender(<HtmlCardBlock block={{ ...block, actions: { go: { entry: 'play_other' } } }} />);
    expect(signal.aborted).toBe(true);
    fireEvent.click(container.querySelector('iframe')!.contentDocument!.querySelector('button')!);
    await waitFor(() => expect(screen.getByRole('status')).toHaveTextContent('New result'));
    await act(async () => finishOld({ ok: true, json: async () => ({ result: { message: 'Old result' } }) }));
    expect(screen.getByRole('status')).toHaveTextContent('New result');
  });

  it('calls the bound plugin action once while pending, then displays the result', async () => {
    let finish!: (value: unknown) => void;
    const fetch = vi.fn(() => new Promise(resolve => { finish = resolve; }));
    vi.stubGlobal('fetch', fetch);
    const { container, rerender } = render(<HtmlCardBlock block={block} />);
    const button = await buttonIn(container);
    fireEvent.click(button);
    fireEvent.click(button);
    expect(fetch).toHaveBeenCalledTimes(1);
    expect(button.disabled).toBe(true);
    rerender(<HtmlCardBlock block={JSON.parse(JSON.stringify(block))} />);
    expect((fetch.mock.calls[0] as unknown as [string, RequestInit])[1].signal?.aborted).toBe(false);
    const [url, request] = fetch.mock.calls[0] as unknown as [string, RequestInit];
    expect(url).toBe('/api/plugin-cards/demo/action/play_track');
    expect(JSON.parse(String(request.body))).toMatchObject({ card_id: 'one', target_lanlan: 'Alice', presentation: 'chat', args: { track_id: '123' } });
    await act(async () => finish({ ok: true, json: async () => ({ result: { message: 'Playing' } }) }));
    expect(screen.getByRole('status')).toHaveTextContent('Playing');
    expect(button.disabled).toBe(false);
  });

  it('sends mutation headers and refreshes the token once after a csrf rejection', async () => {
    const getMutationHeaders = vi.fn()
      .mockResolvedValueOnce({ 'X-CSRF-Token': 'old-token' })
      .mockResolvedValueOnce({ 'X-CSRF-Token': 'new-token' });
    const refreshToken = vi.fn().mockResolvedValue(undefined);
    window.nekoLocalMutationSecurity = { getMutationHeaders, refreshToken };
    const fetch = vi.fn()
      .mockResolvedValueOnce(new Response(JSON.stringify({ error_code: 'csrf_validation_failed' }), {
        status: 403,
        headers: { 'Content-Type': 'application/json' },
      }))
      .mockResolvedValueOnce(new Response(JSON.stringify({ result: { message: 'Playing' } }), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      }));
    vi.stubGlobal('fetch', fetch);
    const { container } = render(<HtmlCardBlock block={block} />);
    fireEvent.click(await buttonIn(container));

    await waitFor(() => expect(screen.getByRole('status')).toHaveTextContent('Playing'));
    expect(fetch).toHaveBeenCalledTimes(2);
    expect(getMutationHeaders).toHaveBeenCalledTimes(2);
    expect(refreshToken).toHaveBeenCalledTimes(1);
    expect((fetch.mock.calls[0][1] as RequestInit).headers).toMatchObject({ 'X-CSRF-Token': 'old-token' });
    expect((fetch.mock.calls[1][1] as RequestInit).headers).toMatchObject({ 'X-CSRF-Token': 'new-token' });
  });

  it('does not retry a second csrf rejection', async () => {
    const getMutationHeaders = vi.fn().mockResolvedValue({ 'X-CSRF-Token': 'token' });
    const refreshToken = vi.fn().mockResolvedValue(undefined);
    window.nekoLocalMutationSecurity = { getMutationHeaders, refreshToken };
    const fetch = vi.fn().mockResolvedValue(new Response(JSON.stringify({ error_code: 'csrf_validation_failed' }), {
      status: 403,
      headers: { 'Content-Type': 'application/json' },
    }));
    vi.stubGlobal('fetch', fetch);
    const { container } = render(<HtmlCardBlock block={block} />);
    fireEvent.click(await buttonIn(container));

    await waitFor(() => expect(screen.getByRole('status')).toHaveTextContent('Plugin action failed'));
    expect(fetch).toHaveBeenCalledTimes(2);
    expect(refreshToken).toHaveBeenCalledTimes(1);
  });

  it('shows backend errors and cancels a pending request on replacement', async () => {
    const fetch = vi.fn().mockResolvedValueOnce({ ok: false, json: async () => ({ detail: { message: 'Plugin stopped' } }) })
      .mockImplementationOnce(() => new Promise(() => {}));
    vi.stubGlobal('fetch', fetch);
    const { container, rerender } = render(<HtmlCardBlock block={block} />);
    const button = await buttonIn(container);
    fireEvent.click(button);
    await waitFor(() => expect(screen.getByRole('status')).toHaveTextContent('Plugin stopped'));
    fireEvent.click(container.querySelector('iframe')!.contentDocument!.querySelector('button')!);
    const signal = fetch.mock.calls[1][1].signal as AbortSignal;
    rerender(<HtmlCardBlock block={{ ...block, html: '<p>Done</p>', actions: {} }} />);
    expect(signal.aborted).toBe(true);
    expect(screen.queryByRole('status')).toBeNull();
  });

  it('renders only the summary in export mode', () => {
    vi.stubGlobal('fetch', vi.fn());
    const message = parseChatMessage({ id: 'one', role: 'system', author: 'demo', time: '', blocks: [block] });
    const { container } = render(<MessageBlockView message={message} block={block} interactive={false} />);
    expect(container.querySelector('iframe')).toBeNull();
    expect(screen.getByText('Play a song')).toBeInTheDocument();
    expect(fetch).not.toHaveBeenCalled();
  });

  it('displays the localized proxy error through the component', async () => {
    vi.stubGlobal('safeT', (key: string, fallback: string) => key === 'chat.cardServerUnavailable' ? '插件服务不可用。' : fallback);
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue({ ok: false,
      json: async () => ({ detail: { code: 'plugin_card_server_unavailable' } }),
    }));
    const { container } = render(<HtmlCardBlock block={block} />);
    fireEvent.click(await buttonIn(container));
    await waitFor(() => expect(screen.getByRole('status')).toHaveTextContent('插件服务不可用。'));
  });

  it('waits for an entry without its own timeout as long as the entry may run', async () => {
    const fetch = vi.fn((_url: string, request: RequestInit) => new Promise((_resolve, reject) => {
      request.signal!.addEventListener('abort', () => reject(request.signal!.reason));
    }));
    vi.stubGlobal('fetch', fetch);
    const { container } = render(<HtmlCardBlock block={block} />);
    const button = await buttonIn(container);
    vi.useFakeTimers();
    try {
      fireEvent.click(button);
      await act(async () => { await vi.advanceTimersByTimeAsync(310000); });
      expect(fetch.mock.calls[0][1].signal!.aborted).toBe(false);
      expect(button.disabled).toBe(true);

      await act(async () => { await vi.advanceTimersByTimeAsync(5000); });
      expect(fetch.mock.calls[0][1].signal!.aborted).toBe(true);
      expect(screen.getByRole('status')).toHaveTextContent('Request timed out; the action may have completed.');
      expect(button.disabled).toBe(false);
    } finally {
      vi.useRealTimers();
    }
  });

  it('cancels pending requests when the card is unmounted', async () => {
    const fetch = vi.fn((_url: string, _request: RequestInit) => new Promise(() => {}));
    vi.stubGlobal('fetch', fetch);
    const { container, unmount } = render(<HtmlCardBlock block={block} />);
    fireEvent.click(await buttonIn(container));
    const signal = fetch.mock.calls[0][1].signal!;
    unmount();
    expect(signal.aborted).toBe(true);
  });

  it('follows locale changes while mounted and stops listening after unmount', async () => {
    vi.stubGlobal('fetch', vi.fn());
    const root = document.documentElement;
    const previous = root.lang;
    root.lang = 'en';
    const { container, unmount } = render(<HtmlCardBlock block={block} />);
    try {
      await buttonIn(container);
      const doc = container.querySelector('iframe')!.contentDocument!;
      expect(doc.documentElement.lang).toBe('en');
      root.lang = 'ja';
      act(() => { window.dispatchEvent(new Event('localechange')); });
      expect(doc.documentElement.lang).toBe('ja');
      unmount();
      root.lang = 'ko';
      window.dispatchEvent(new Event('localechange'));
      expect(doc.documentElement.lang).toBe('ja');
    } finally {
      unmount();
      root.lang = previous;
    }
  });

  it('syncs color-scheme, font-size, and unitless line-height via stylesheet defaults without blocking card.css overrides', async () => {
    vi.stubGlobal('fetch', vi.fn());
    vi.stubGlobal('getComputedStyle', vi.fn(() => ({
      color: 'rgb(30, 30, 30)',
      fontFamily: 'sans-serif',
      fontSize: '15px',
      lineHeight: '24px',
      colorScheme: 'dark',
    })));
    const styled = { ...block, css: ':root { color-scheme: light; } body { background: rgb(18, 18, 24); color: rgb(245, 245, 250); font-size: 20px; line-height: 2; }' };
    const { container } = render(<HtmlCardBlock block={styled} />);
    await buttonIn(container);
    const doc = container.querySelector('iframe')!.contentDocument!;
    const styleText = doc.head.querySelector('[data-card-style]')?.textContent || '';
    expect(styleText).toContain(':root{color-scheme:var(--neko-card-color-scheme,normal)}');
    expect(styleText).toContain('background:transparent');
    expect(styleText).toContain('font-size:var(--neko-card-font-size,inherit)');
    expect(styleText).toContain('line-height:var(--neko-card-line-height,normal)');
    expect(styleText.indexOf('background:transparent')).toBeLessThan(styleText.indexOf(styled.css));
    expect(doc.documentElement.style.getPropertyValue('--neko-card-color-scheme')).toBe('dark');
    expect(doc.documentElement.style.getPropertyValue('--neko-card-font-size')).toBe('15px');
    // 24px / 15px = 1.6 unitless ratio so larger headings inside plugin cards never overlap when wrapping.
    expect(doc.documentElement.style.getPropertyValue('--neko-card-line-height')).toBe('1.6');
    expect(doc.documentElement.style.colorScheme).toBe('');
    expect(doc.body.style.background).toBe('');
    expect(doc.body.style.fontSize).toBe('');
    expect(doc.body.style.lineHeight).toBe('');
  });
});
