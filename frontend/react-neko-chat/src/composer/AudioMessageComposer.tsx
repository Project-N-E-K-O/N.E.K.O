import { useEffect, useLayoutEffect, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import { i18n } from '../i18n';
import { NekoIcon } from '../ui/NekoIcon';
import {
  AUDIO_MAX_SAMPLES, AUDIO_SAMPLE_RATE, recordAudio, recordingBase64, recordingWav,
  type AudioMessagePayload, type Recording,
} from './audioRecording';

const RECORDING_LIMIT_SECONDS = AUDIO_MAX_SAMPLES / AUDIO_SAMPLE_RATE;

type AudioMessageHost = Window & { showStatusToast?: (message: string, duration?: number) => void };

type Props = {
  target?: string;
  disabled: boolean;
  send?: (payload: AudioMessagePayload) => Promise<unknown>;
};

// The chat root owns capture and the draft so both survive the compact surface being folded away.
export function useAudioMessageComposer({ target, disabled, send }: Props) {
  const [phase, setPhase] = useState<'idle' | 'starting' | 'recording' | 'preview' | 'sending'>('idle');
  const [preview, setPreview] = useState('');
  const [beganAt, setBeganAt] = useState(0);
  const [durationSeconds, setDurationSeconds] = useState(0);
  const [error, setError] = useState('');
  const audio = useRef<HTMLAudioElement>(null);
  const generation = useRef(0);
  const recording = useRef<Recording>();
  const pcm = useRef<Int16Array>();
  const url = useRef('');
  const messageId = useRef('');
  const submitted = useRef(false);
  const limitTimer = useRef<ReturnType<typeof setTimeout>>();

  const dispose = () => {
    generation.current += 1;
    recording.current?.cancel();
    recording.current = undefined;
    clearTimeout(limitTimer.current);
    if (url.current) URL.revokeObjectURL(url.current);
    url.current = '';
    pcm.current = undefined;
  };
  useEffect(() => {
    cancel();
    window.addEventListener('react-chat-window:closed', cancel);
    return () => {
      window.removeEventListener('react-chat-window:closed', cancel);
      dispose();
    };
  }, [target]);
  // Disabling (e.g. realtime voice hides the composer) only stops a capture
  // that holds the microphone. A recorded draft is kept: sending stays blocked
  // while disabled and the user can send or discard it once it is enabled.
  useEffect(() => {
    if (disabled && (phase === 'starting' || phase === 'recording')) cancel();
  }, [disabled]);

  function cancel() {
    dispose();
    messageId.current = '';
    submitted.current = false;
    setPhase('idle');
    setPreview('');
    setError('');
  }

  function reportError(message: string) {
    setError(message);
    const host = window as AudioMessageHost;
    if (typeof host.showStatusToast === 'function') host.showStatusToast(message, 5000);
  }

  async function stop(sendImmediately: boolean) {
    const current = recording.current;
    if (!current) return;
    recording.current = undefined;
    const own = generation.current;
    clearTimeout(limitTimer.current);
    setPhase('starting');
    const samples = await current.stop();
    if (own !== generation.current) return;
    if (samples.length < AUDIO_SAMPLE_RATE / 10) {
      cancel();
      return;
    }
    pcm.current = samples;
    url.current = URL.createObjectURL(recordingWav(samples));
    setPreview(url.current);
    setDurationSeconds(samples.length / AUDIO_SAMPLE_RATE);
    if (sendImmediately) {
      await submit();
    } else {
      setPhase('preview');
    }
  }

  async function start() {
    if (disabled || !target || !send || phase !== 'idle') return;
    if (globalThis.isSecureContext === false) {
      reportError(i18n('instanceAccess.httpsRequired', 'Use HTTPS or a trusted HTTPS tunnel to connect securely.'));
      return;
    }
    const own = ++generation.current;
    try {
      setError('');
      setPhase('starting');
      submitted.current = false;
      const capture = await recordAudio(() => { void stop(false); }, () => own === generation.current);
      if (own !== generation.current) { capture.cancel(); return; }
      recording.current = capture;
      setBeganAt(Date.now());
      setPhase('recording');
      limitTimer.current = setTimeout(() => { void stop(false); }, RECORDING_LIMIT_SECONDS * 1000);
    } catch {
      if (own !== generation.current) return;
      dispose();
      setPhase('idle');
      reportError(i18n('chat.audioMessageMicrophoneError', 'Microphone unavailable. Check its permission and try again.'));
    }
  }

  async function submit() {
    if (disabled || !target || !send || submitted.current || !pcm.current) return;
    if (!messageId.current) messageId.current = `${Date.now()}-${crypto.randomUUID()}`;
    submitted.current = true;
    if (audio.current && !audio.current.paused) audio.current.pause();
    const own = generation.current;
    setError('');
    setPhase('sending');
    try {
      await send({ requestId: messageId.current, target, audio: recordingBase64(pcm.current), sampleRateHz: AUDIO_SAMPLE_RATE });
      if (own === generation.current) cancel();
    } catch (failure) {
      if (own !== generation.current) return;
      // Keep the draft and its request ID so a retry can be recognised by the host.
      submitted.current = false;
      setPhase('preview');
      reportError(failure instanceof Error && failure.name === 'AudioMessageRejected' && failure.message === 'busy'
        ? i18n('chat.audioMessageBusy', 'The conversation is busy. Try sending the recording again when it is ready.')
        : i18n('chat.audioMessageSendError', 'The recording could not be sent. Try again.'));
    }
  }

  return {
    phase, preview, beganAt, durationSeconds, error, audio, disabled,
    active: phase !== 'idle',
    start, stop, submit, cancel,
  };
}

// entryMic：话筒按入口图标画（full 形态 22px）；compact 形态 20px 是小图标，不传，只出细线
export default function AudioMessageComposer({ composer, entryMic = false }: {
  composer: ReturnType<typeof useAudioMessageComposer>;
  entryMic?: boolean;
}) {
  const {
    phase, preview, beganAt, durationSeconds, error, audio, disabled, active,
    start, stop, submit, cancel,
  } = composer;
  const [elapsed, setElapsed] = useState(0);
  const [playing, setPlaying] = useState(false);
  useLayoutEffect(() => {
    if (phase !== 'recording') return;
    const tick = () => setElapsed(Math.min(RECORDING_LIMIT_SECONDS, (Date.now() - beganAt) / 1000));
    tick();
    const timer = setInterval(tick, 250);
    return () => clearInterval(timer);
  }, [beganAt, phase]);
  useLayoutEffect(() => {
    setPlaying(false);
    const player = audio.current;
    return () => {
      if (player && !player.paused) player.pause();
    };
  }, [audio, preview]);

  function togglePlayback() {
    const player = audio.current;
    if (!player) return;
    if (player.paused) {
      void player.play().catch(() => {
        if (audio.current === player) setPlaying(false);
      });
    } else {
      player.pause();
    }
  }

  const displayedSeconds = preview ? Math.ceil(durationSeconds) : Math.floor(elapsed);
  const duration = `0:${String(displayedSeconds).padStart(2, '0')}`;
  const recordLabel = i18n('chat.audioMessageRecord', 'Record a voice message');
  const stopLabel = i18n('chat.audioMessageStop', 'Stop and send');
  const sendLabel = i18n('chat.audioMessageSend', 'Send recording');
  const cancelLabel = i18n('chat.audioMessageCancel', 'Discard recording');
  const playbackLabel = playing ? i18n('common.pause', 'Pause') : i18n('chat.audioMessagePreview', 'Preview recording');
  const showFallback = typeof window !== 'undefined' && typeof (window as AudioMessageHost).showStatusToast !== 'function';
  const announcement = <span className="audio-message-announcement"
    data-visible={showFallback && !!error ? 'true' : undefined} role="alert">{error}</span>;
  return <div className="audio-message-composer" data-compact-no-drag="true"
    data-audio-message-active={active ? 'true' : undefined}
    data-compact-hit-region="true" data-compact-geometry-item="audio-message"
    onPointerDown={event => event.stopPropagation()}>
    {phase === 'idle' ? <button type="button" className="composer-tool-btn audio-message-mic"
      aria-label={recordLabel} title={recordLabel}
      disabled={disabled} onClick={() => { void start(); }}>
      {/* 登记表的话筒。full 形态 22px 按入口图标画；compact 形态 20px 是小图标，只出细线 */}
      <NekoIcon name="mic" entry={entryMic} className="audio-message-mic-icon" />
    </button> : <div className="audio-message-strip" data-recording={phase === 'recording' || undefined}>
      {phase === 'recording' ? (
        <>
          <span className="audio-message-clock">
            <span className="audio-message-recording-dot" aria-hidden="true" />
            {duration}
          </span>
          <span className="audio-message-track" aria-hidden="true">
            <span style={{ inlineSize: `${elapsed / RECORDING_LIMIT_SECONDS * 100}%` }} />
          </span>
        </>
      ) : null}
      {phase === 'starting' ? <span className="audio-message-state" role="status">{i18n('chat.audioMessagePreparing', 'Preparing…')}</span> : null}
      {preview ? <>
        <audio ref={audio} src={preview} preload="metadata" hidden
          onPlay={() => setPlaying(true)} onPause={() => setPlaying(false)}
          onEnded={() => setPlaying(false)} onError={() => setPlaying(false)} />
        <button type="button" className="audio-message-play" aria-label={playbackLabel}
          data-playing={playing} disabled={phase === 'sending'} onClick={togglePlayback}>
          <NekoIcon name={playing ? 'media-pause' : 'media-play'} className="audio-message-play-icon" />
          {duration}
        </button>
      </> : null}
      {phase === 'sending' ? <span className="audio-message-state" role="status">{i18n('chat.audioMessageSending', 'Sending…')}</span> : null}
      {phase !== 'sending' ? <button type="button" className="audio-message-cancel" onClick={cancel}
        aria-label={cancelLabel} title={cancelLabel}>
        <NekoIcon name="x" className="audio-message-cancel-icon" />
      </button> : null}
      {phase === 'recording' ? <button type="button" className="audio-message-stop"
        aria-label={stopLabel} title={stopLabel} onClick={() => { void stop(true); }}>
        <NekoIcon name="media-stop" className="audio-message-stop-icon" />
        <span className="audio-message-stop-label">{stopLabel}</span>
      </button> : null}
      {phase === 'preview' ? <button type="button" className="audio-message-send" disabled={disabled}
        aria-label={sendLabel} title={sendLabel} onClick={() => { void submit(); }}>
        <span className="audio-message-send-label">{i18n('chat.send', 'Send')}</span>
      </button> : null}
    </div>}
    {showFallback ? createPortal(announcement, document.body) : announcement}
  </div>;
}
