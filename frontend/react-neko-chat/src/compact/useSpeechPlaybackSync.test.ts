import { act, renderHook } from '@testing-library/react';
import { useSpeechPlaybackSync } from './useSpeechPlaybackSync';

const key = 'neko_speech_playback_state';

function storageUpdate(value: string, storageKey = key) {
  window.dispatchEvent(new StorageEvent('storage', { key: storageKey, newValue: value }));
}

describe('compact speech playback transport', () => {
  afterEach(() => {
    vi.unstubAllGlobals();
    localStorage.removeItem(key);
  });

  it('prefers the host snapshot and ignores invalid or unrelated storage updates', () => {
    vi.stubGlobal('NekoSpeechPlaybackState', { active: true, turnId: 'host' });
    vi.stubGlobal('BroadcastChannel', undefined);
    localStorage.setItem(key, JSON.stringify({ turnId: 'storage' }));
    const { result, unmount } = renderHook(() => useSpeechPlaybackSync(true));
    const initial = result.current.speechPlaybackState;
    expect(initial).toMatchObject({ active: true, turnId: 'host', audioContextTime: 0 });
    act(() => {
      storageUpdate('bad json');
      storageUpdate('{}', 'another-key');
      storageUpdate('null');
    });
    expect(result.current.speechPlaybackState).toBe(initial);

    act(() => storageUpdate(JSON.stringify({ active: false, turnId: 'new' })));
    const received = result.current.speechPlaybackState;
    expect(received).toMatchObject({ active: false, turnId: 'new' });
    unmount();
    act(() => storageUpdate('{}'));
    expect(result.current.speechPlaybackStateRef.current).toBe(received);
  });

  it('listens once across visibility changes and closes the channel on unmount', () => {
    const channels: TestChannel[] = [];
    class TestChannel extends EventTarget {
      close = vi.fn();
      constructor(readonly name: string) {
        super();
        channels.push(this);
      }
    }
    vi.stubGlobal('BroadcastChannel', TestChannel);
    localStorage.setItem(key, JSON.stringify({ turnId: 'restored' }));
    const { result, rerender, unmount } = renderHook(
      (visible) => useSpeechPlaybackSync(visible), { initialProps: true },
    );
    expect(result.current.speechPlaybackState?.turnId).toBe('restored');
    expect(channels[0].name).toBe('neko_speech_playback_channel');
    rerender(false);
    act(() => {
      channels[0].dispatchEvent(new MessageEvent('message', { data: { turnId: 'hidden' } }));
    });
    expect(result.current.speechPlaybackStateRef.current?.turnId).toBe('hidden');
    expect(result.current.speechPlaybackState?.turnId).toBe('restored');
    rerender(true);
    act(() => {
      window.dispatchEvent(new CustomEvent('neko-speech-playback-state', {
        detail: { turnId: 'visible', playbackEndAudioTime: '4.2' },
      }));
    });
    expect(result.current.speechPlaybackState).toMatchObject({ turnId: 'visible', playbackEndAudioTime: 4.2 });
    expect(channels).toHaveLength(1);
    unmount();
    expect(channels[0].close).toHaveBeenCalledTimes(1);
  });
});
