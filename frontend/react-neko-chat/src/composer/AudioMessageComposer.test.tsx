import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { useEffect } from 'react';
import { vi, describe, it, expect, beforeEach, afterEach } from 'vitest';
import App, { StoreChatWindowRoot } from '../App';
import { createChatStore } from '../chat-store';
import AudioMessageComposerView, { useAudioMessageComposer } from './AudioMessageComposer';
import { AUDIO_MAX_SAMPLES, recordAudio, type AudioMessagePayload } from './audioRecording';

vi.mock('./audioRecording', async importOriginal => ({
  ...await importOriginal<typeof import('./audioRecording')>(),
  recordAudio: vi.fn(),
}));

function AudioMessageComposer({ onBusyChange, ...props }: Parameters<typeof useAudioMessageComposer>[0] & {
  onBusyChange: (busy: boolean) => void;
}) {
  const composer = useAudioMessageComposer(props);
  useEffect(() => onBusyChange(composer.active), [composer.active, onBusyChange]);
  return <AudioMessageComposerView composer={composer} />;
}

describe('recording draft submission', () => {
  const showStatusToast = vi.fn();

  beforeEach(() => {
    showStatusToast.mockClear();
    vi.stubGlobal('showStatusToast', showStatusToast);
    vi.stubGlobal('URL', { ...URL, createObjectURL: vi.fn(() => 'blob:recording'), revokeObjectURL: vi.fn() });
    vi.mocked(recordAudio).mockResolvedValue({ stop: vi.fn(async () => new Int16Array(16000)), cancel: vi.fn() });
  });

  afterEach(() => vi.unstubAllGlobals());

  it('reports an insecure connection without locking the composer or starting the microphone', () => {
    vi.stubGlobal('isSecureContext', false);
    vi.stubGlobal('crypto', {});
    const busy = vi.fn();
    render(<AudioMessageComposer target="YUI" disabled={false} send={vi.fn()} onBusyChange={busy} />);
    fireEvent.click(screen.getByRole('button', { name: 'Record a voice message' }));
    expect(screen.getByRole('alert')).toHaveTextContent('Use HTTPS');
    expect(showStatusToast).toHaveBeenCalledWith(expect.stringContaining('Use HTTPS'), expect.any(Number));
    expect(screen.queryByText('Preparing…')).toBeNull();
    expect(busy).not.toHaveBeenCalledWith(true);
    expect(recordAudio).not.toHaveBeenCalled();
  });

  it('sends once immediately when the user stops recording', async () => {
    let finish!: () => void;
    const send = vi.fn((_payload: AudioMessagePayload) => new Promise<void>(resolve => { finish = resolve; }));
    render(<AudioMessageComposer target="YUI" disabled={false} send={send} onBusyChange={() => {}} />);
    fireEvent.click(screen.getByRole('button', { name: 'Record a voice message' }));
    const stop = await screen.findByRole('button', { name: 'Stop and send' });
    expect(send).not.toHaveBeenCalled();
    fireEvent.click(stop);
    fireEvent.click(stop);
    await waitFor(() => expect(send).toHaveBeenCalledTimes(1));
    expect(screen.queryByRole('button', { name: 'Send recording' })).toBeNull();
    expect(send).toHaveBeenCalledTimes(1);
    expect(send.mock.calls[0][0]).toMatchObject({ target: 'YUI', sampleRateHz: 16000 });
    await act(async () => { finish(); });
    expect(screen.getByRole('button', { name: 'Record a voice message' })).toBeVisible();
    expect(URL.revokeObjectURL).toHaveBeenCalledWith('blob:recording');
  });

  it('reports draft activity to the host even while the compact surface is folded', async () => {
    const onAudioMessageActiveChange = vi.fn();
    const props = { audioMessageTarget: 'YUI', onComposerAudioMessage: vi.fn(), onAudioMessageActiveChange };
    const view = render(<App {...props} chatSurfaceMode="compact" />);
    expect(onAudioMessageActiveChange).toHaveBeenLastCalledWith(false, 'idle');
    await act(async () => { fireEvent.click(screen.getByRole('button', { name: 'Record a voice message' })); });
    expect(onAudioMessageActiveChange).toHaveBeenLastCalledWith(true, 'recording');
    view.rerender(<App {...props} chatSurfaceMode="minimized" />);
    // The control is gone, but the recording is still held by the root.
    expect(screen.queryByRole('button', { name: 'Stop and send' })).toBeNull();
    expect(onAudioMessageActiveChange).toHaveBeenLastCalledWith(true, 'recording');
    view.unmount();
    expect(onAudioMessageActiveChange).toHaveBeenLastCalledWith(false, 'idle');
  });

  it('transfers a retained preview between store handlers and releases only the active handler on unmount', async () => {
    const oldHost = vi.fn();
    const nextHost = vi.fn();
    const send = vi.fn();
    const store = createChatStore({
      chatSurfaceMode: 'full', audioMessageTarget: 'YUI',
      onComposerAudioMessage: send, onAudioMessageActiveChange: oldHost,
    });
    const view = render(<StoreChatWindowRoot store={store} />);
    fireEvent.click(screen.getByRole('button', { name: 'Record a voice message' }));
    await screen.findByRole('button', { name: 'Stop and send' });
    await act(async () => { vi.mocked(recordAudio).mock.lastCall?.[0](); });
    expect(oldHost).toHaveBeenLastCalledWith(true, 'preview');
    expect(oldHost.mock.calls.filter(([active]) => !active)).toEqual([[false, 'idle']]);

    act(() => store.setHandlers({ onComposerAudioMessage: send, onAudioMessageActiveChange: nextHost }));
    expect(oldHost).toHaveBeenLastCalledWith(false, 'idle');
    expect(nextHost.mock.calls).toEqual([[true, 'preview']]);
    view.unmount();
    expect(nextHost.mock.calls).toEqual([[true, 'preview'], [false, 'idle']]);
    expect(oldHost.mock.calls.filter(([active]) => !active)).toHaveLength(2);
    expect(send).not.toHaveBeenCalled();
    store.dispose();
  });

  it('keeps a recorded draft while the composer is disabled', async () => {
    const send = vi.fn();
    const props = { target: 'YUI', send, onBusyChange: () => {} };
    const view = render(<AudioMessageComposer {...props} disabled={false} />);
    fireEvent.click(screen.getByRole('button', { name: 'Record a voice message' }));
    await screen.findByRole('button', { name: 'Stop and send' });
    await act(async () => { vi.mocked(recordAudio).mock.lastCall?.[0](); });
    await screen.findByRole('button', { name: 'Send recording' });
    // Realtime voice hides the composer: the preview draft must survive.
    view.rerender(<AudioMessageComposer {...props} disabled />);
    expect(screen.getByRole('button', { name: 'Send recording' })).toBeDisabled();
    expect(URL.revokeObjectURL).not.toHaveBeenCalled();
    view.rerender(<AudioMessageComposer {...props} disabled={false} />);
    expect(screen.getByRole('button', { name: 'Send recording' })).toBeEnabled();
    expect(send).not.toHaveBeenCalled();
  });

  it('stops a recording in progress when the composer is disabled', async () => {
    const cancel = vi.fn();
    vi.mocked(recordAudio).mockResolvedValue({ stop: vi.fn(async () => new Int16Array(16000)), cancel });
    const props = { target: 'YUI', send: vi.fn(), onBusyChange: () => {} };
    const view = render(<AudioMessageComposer {...props} disabled={false} />);
    fireEvent.click(screen.getByRole('button', { name: 'Record a voice message' }));
    await screen.findByRole('button', { name: 'Stop and send' });
    view.rerender(<AudioMessageComposer {...props} disabled />);
    expect(cancel).toHaveBeenCalledOnce();
    expect(screen.queryByRole('button', { name: 'Stop and send' })).toBeNull();
  });

  it('discards a draft when its character changes', async () => {
    const send = vi.fn();
    const props = { disabled: false, send, onBusyChange: () => {} };
    const view = render(<AudioMessageComposer {...props} target="YUI" />);
    fireEvent.click(screen.getByRole('button', { name: 'Record a voice message' }));
    await screen.findByRole('button', { name: 'Stop and send' });
    await act(async () => { vi.mocked(recordAudio).mock.lastCall?.[0](); });
    await screen.findByRole('button', { name: 'Send recording' });
    expect(screen.getByRole('button', { name: 'Preview recording' })).toHaveTextContent('0:01');
    expect(send).not.toHaveBeenCalled();
    view.rerender(<AudioMessageComposer {...props} target="Other" />);
    expect(screen.queryByRole('button', { name: 'Send recording' })).toBeNull();
    expect(send).not.toHaveBeenCalled();
    expect(URL.revokeObjectURL).toHaveBeenCalledWith('blob:recording');
  });

  it('releases the microphone when the host hides the chat and can record on reopen', async () => {
    const cancel = vi.fn();
    vi.mocked(recordAudio).mockResolvedValueOnce({ stop: vi.fn(), cancel });
    const send = vi.fn();
    render(<AudioMessageComposer target="YUI" disabled={false} send={send} onBusyChange={() => {}} />);
    fireEvent.click(screen.getByRole('button', { name: 'Record a voice message' }));
    await screen.findByRole('button', { name: 'Stop and send' });

    act(() => { window.dispatchEvent(new Event('react-chat-window:closed')); });
    expect(cancel).toHaveBeenCalledOnce();
    expect(send).not.toHaveBeenCalled();

    fireEvent.click(screen.getByRole('button', { name: 'Record a voice message' }));
    expect(await screen.findByRole('button', { name: 'Stop and send' })).toBeVisible();
  });

  it('does not give the bar the locked (half-transparent) look while a voice message is being recorded', async () => {
    const props = { audioMessageTarget: 'YUI', onComposerAudioMessage: vi.fn() };
    const view = render(<App {...props} chatSurfaceMode="compact" />);
    const shell = () => view.container.querySelector('.compact-chat-surface-shell');
    expect(shell()).not.toHaveAttribute('data-compact-locked');
    await act(async () => { fireEvent.click(screen.getByRole('button', { name: 'Record a voice message' })); });
    // 录音中输入区算禁用，但这一条正在用（计时、取消、停止并发送）：不挂「被锁住」，不然整条被压成半透明
    expect(screen.getByRole('button', { name: 'Stop and send' })).toBeVisible();
    expect(view.container.querySelector('.compact-chat-surface-frame')).toHaveAttribute('data-audio-message-active', 'true');
    expect(shell()).not.toHaveAttribute('data-compact-locked');
    // 录音中途别的来源把输入锁住（引导、剧场、宿主锁紧凑输入）：那种锁照旧显示
    view.rerender(<App {...props} chatSurfaceMode="compact" compactInputLocked />);
    expect(view.container.querySelector('.compact-chat-surface-frame')).toHaveAttribute('data-audio-message-active', 'true');
    expect(shell()).toHaveAttribute('data-compact-locked', 'true');
    // 宿主自己把输入区锁住的时候照旧
    view.rerender(<App chatSurfaceMode="compact" composerDisabled />);
    expect(shell()).toHaveAttribute('data-compact-locked', 'true');
  });

  it('takes the hidden compact microphone out of the tab order, and puts it back when it shows', () => {
    const props = { audioMessageTarget: 'YUI', onComposerAudioMessage: vi.fn() };
    const view = render(<App {...props} chatSurfaceMode="compact" compactChatState="default" />);
    const composer = view.container.querySelector('.compact-chat-surface-frame > .audio-message-composer');
    expect(composer).not.toBeNull();
    // 没聚焦、没打字：麦克风藏着，Tab 也到不了它
    expect(composer).toHaveAttribute('inert');
    view.rerender(<App {...props} chatSurfaceMode="compact" compactChatState="input" />);
    fireEvent.change(screen.getByPlaceholderText('Type a message...'), { target: { value: 'hi' } });
    expect(view.container.querySelector('.compact-chat-surface-frame > .audio-message-composer')).not.toHaveAttribute('inert');
  });

  it('keeps the microphone in the input layout until the compact chat finishes folding', () => {
    const props = { audioMessageTarget: 'YUI', onComposerAudioMessage: vi.fn(), onCompactMinimizeRequest: vi.fn() };
    const view = render(<App {...props} chatSurfaceMode="compact" compactChatState="input" />);
    const microphone = screen.getByRole('button', { name: 'Record a voice message' });

    fireEvent.click(screen.getByRole('button', { name: 'Collapse into a ball' }));
    // 条正往小球里收：字和小麦克风藏起来（淡掉、不接鼠标），但还在原来的位置上
    expect(view.container.querySelector('.compact-chat-surface-shell')).toHaveAttribute('data-compact-yarn-folded');
    expect(screen.getByRole('button', { name: 'Record a voice message' })).toBe(microphone);

    view.rerender(<App {...props} chatSurfaceMode="minimized" />);
    expect(microphone).not.toBeInTheDocument();
  });

  it('keeps recording across folding and unfolding, then stops at the limit while folded', async () => {
    vi.stubGlobal('fetch', vi.fn(async () => new Response(null, { status: 404 })));
    const stop = vi.fn(async () => new Int16Array(AUDIO_MAX_SAMPLES));
    const cancel = vi.fn();
    const send = vi.fn();
    vi.mocked(recordAudio).mockResolvedValueOnce({ stop, cancel });
    const onCompactMinimizeRequest = vi.fn();
    const props = { audioMessageTarget: 'YUI', onComposerAudioMessage: send, onCompactMinimizeRequest };
    vi.useFakeTimers();
    try {
      const view = render(<App {...props} chatSurfaceMode="compact" />);
      await act(async () => { fireEvent.click(screen.getByRole('button', { name: 'Record a voice message' })); });
      expect(screen.getByRole('button', { name: 'Stop and send' })).toBeVisible();
      fireEvent.click(screen.getByRole('button', { name: 'Collapse into a ball' }));
      // 条收成小球（拉线头）播完才请宿主换成小球
      expect(onCompactMinimizeRequest).not.toHaveBeenCalled();
      await act(async () => { await vi.advanceTimersByTimeAsync(1000); });
      expect(onCompactMinimizeRequest).toHaveBeenCalledOnce();
      view.rerender(<App {...props} chatSurfaceMode="minimized" />);
      expect(screen.queryByRole('button', { name: 'Stop and send' })).toBeNull();
      await act(async () => { await vi.advanceTimersByTimeAsync(200); });
      expect(stop).not.toHaveBeenCalled();
      expect(cancel).not.toHaveBeenCalled();
      view.rerender(<App {...props} chatSurfaceMode="compact" />);
      expect(screen.getByRole('button', { name: 'Stop and send' })).toBeVisible();
      expect(screen.getByText('0:01')).toBeVisible();

      fireEvent.click(screen.getByRole('button', { name: 'Collapse into a ball' }));
      view.rerender(<App {...props} chatSurfaceMode="minimized" />);
      await act(async () => { await vi.advanceTimersByTimeAsync(28_800); });
      expect(stop).toHaveBeenCalledOnce();
      view.rerender(<App {...props} chatSurfaceMode="compact" />);
      expect(screen.getByRole('button', { name: 'Preview recording' })).toHaveTextContent('0:30');
      expect(screen.getByRole('button', { name: 'Send recording' })).toBeEnabled();
      expect(send).not.toHaveBeenCalled();
    } finally {
      vi.useRealTimers();
    }
  });

  it.each([
    ['a generic failure', new Error('socket closed'), 'The recording could not be sent'],
    ['a busy rejection', Object.assign(new Error('busy'), { name: 'AudioMessageRejected' }), 'The conversation is busy'],
  ])('keeps the preview after %s and retries with the same request ID', async (_label, failure, message) => {
    const send = vi.fn<(_payload: AudioMessagePayload) => Promise<unknown>>()
      .mockRejectedValueOnce(failure)
      .mockResolvedValueOnce({});
    const busy = vi.fn();
    render(<AudioMessageComposer target="YUI" disabled={false} send={send} onBusyChange={busy} />);
    fireEvent.click(screen.getByRole('button', { name: 'Record a voice message' }));
    fireEvent.click(await screen.findByRole('button', { name: /Stop/ }));
    await waitFor(() => expect(screen.getByRole('alert')).toHaveTextContent(message));
    expect(showStatusToast).toHaveBeenCalledWith(screen.getByRole('alert').textContent, expect.any(Number));
    expect(screen.getByRole('button', { name: 'Preview recording' })).toBeVisible();
    fireEvent.click(screen.getByRole('button', { name: 'Send recording' }));
    await screen.findByRole('button', { name: 'Record a voice message' });
    expect(send).toHaveBeenCalledTimes(2);
    expect(send.mock.calls[1][0]).toEqual(send.mock.calls[0][0]);
    expect(busy).toHaveBeenLastCalledWith(false);
  });

  it('blocks a retry while the composer is disabled', async () => {
    let rejectSend!: (error: Error) => void;
    const send = vi.fn<(_payload: AudioMessagePayload) => Promise<unknown>>()
      .mockImplementationOnce(() => new Promise((_resolve, reject) => { rejectSend = reject; }))
      .mockResolvedValueOnce({});
    const props = { target: 'YUI', send, onBusyChange: () => {} };
    const view = render(<AudioMessageComposer {...props} disabled={false} />);
    fireEvent.click(screen.getByRole('button', { name: 'Record a voice message' }));
    fireEvent.click(await screen.findByRole('button', { name: /Stop/ }));
    await waitFor(() => expect(send).toHaveBeenCalledTimes(1));
    // The host can disable the composer while a send is in flight.
    view.rerender(<AudioMessageComposer {...props} disabled />);
    await act(async () => { rejectSend(new Error('offline')); });
    const retry = screen.getByRole('button', { name: 'Send recording' });
    expect(retry).toBeDisabled();
    fireEvent.click(retry);
    expect(send).toHaveBeenCalledTimes(1);
    view.rerender(<AudioMessageComposer {...props} disabled={false} />);
    expect(retry).toBeEnabled();
    fireEvent.click(retry);
    await screen.findByRole('button', { name: 'Record a voice message' });
    expect(send).toHaveBeenCalledTimes(2);
    expect(send.mock.calls[1][0].requestId).toBe(send.mock.calls[0][0].requestId);
  });

  it.each(['full', 'compact'] as const)('hides the microphone in the %s chat until the host provides a send path', mode => {
    const { rerender } = render(<App chatSurfaceMode={mode} audioMessageTarget="YUI" />);
    expect(screen.queryByRole('button', { name: 'Record a voice message' })).toBeNull();
    rerender(<App chatSurfaceMode={mode} audioMessageTarget="YUI" onComposerAudioMessage={vi.fn()} />);
    expect(screen.getByRole('button', { name: 'Record a voice message' })).toBeEnabled();
  });
});
