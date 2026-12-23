import { useCallback, useEffect, useLayoutEffect, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import { i18n } from '../i18n';
import './BrowserPairing.css';

type Operation = 'status' | 'begin' | 'cancel' | 'forget';
type PairingFrame = {
  state: 'disabled' | 'unpaired' | 'pending' | 'paired' | 'forget_failed' | 'changed' | 'error';
  pairing_id?: string;
  request_id?: string;
  prompt?: boolean;
  code?: string;
  expiresIn?: number;
};
type Panel = { state: PairingFrame['state'] | 'connecting' | 'expired' | 'confirmForget'; code?: string; pairingId?: string };
type PairingWindow = Window & {
  appWebSocket?: { sendBrowserPairing: (op: Operation, requestId: string, pairingId?: string) => boolean };
  nekoBrowserPairing?: {
    open: () => void;
    receive: (frame: PairingFrame) => void;
    reset: () => void;
  };
};

function send(op: Operation, id = crypto.randomUUID(), pairingId?: string) {
  const dispatch = (window as PairingWindow).appWebSocket?.sendBrowserPairing;
  return (op === 'forget' ? dispatch?.(op, id, pairingId) : dispatch?.(op, id)) === true;
}

// Keep the local management command out of conversation, uploads and rollback drafts.
export function openBrowserPairing(text: string) {
  if (text !== '/neko pair') return false;
  (window as PairingWindow).nekoBrowserPairing?.open();
  return true;
}

const tr = (key: string, fallback: string) => i18n('browserPairing.' + key, fallback);

export default function BrowserPairing() {
  const [panel, setPanel] = useState<Panel | null>(null);
  const [copy, setCopy] = useState<'copy' | 'copied' | 'manualCopy'>('copy');
  const dialog = useRef<HTMLDialogElement>(null);
  const input = useRef<HTMLInputElement>(null);
  const active = useRef<{ op: Operation; id: string; pairingId?: string } | null>(null);
  const timeout = useRef<number>();

  const reset = useCallback(() => {
    window.clearTimeout(timeout.current);
    active.current = null;
    setPanel(null);
  }, []);

  const close = useCallback(() => {
    if (active.current?.op === 'begin') send('cancel');
    reset();
  }, [reset]);

  const request = useCallback((op: Operation, pairingId?: string) => {
    window.clearTimeout(timeout.current);
    const id = crypto.randomUUID();
    active.current = { op, id, pairingId };
    setCopy('copy');
    const failure = op === 'forget' ? 'forget_failed' : 'error';
    if (!send(op, id, pairingId)) {
      active.current = null;
      setPanel({ state: failure, pairingId });
      return;
    }
    setPanel({ state: 'connecting' });
    timeout.current = window.setTimeout(() => {
      if (op === 'begin') send('cancel');
      active.current = null;
      setPanel({ state: failure, pairingId });
    }, 8000);
  }, []);

  useEffect(() => {
    const host = window as PairingWindow;
    host.nekoBrowserPairing = {
      open: () => request('status'),
      reset,
      receive(frame) {
        // /neko watch uses a chat request. Management replies, including
        // completion of a pending code, must belong to this panel's request.
        const current = active.current;
        if (frame.prompt ? !!current : !current || frame.request_id !== current.id) return;
        if (frame.state === 'pending' && frame.code) {
          // Desktop windows may share one transport. Only the requesting panel shows a code.
          if (current?.op !== 'begin') return;
          window.clearTimeout(timeout.current);
          const ttl = Math.min(Number(frame.expiresIn) || 0, 300_000);
          if (ttl <= 0) {
            active.current = null;
            setPanel({ state: 'expired' });
            return;
          }
          setPanel({ state: 'pending', code: frame.code });
          timeout.current = window.setTimeout(() => {
            active.current = null;
            setPanel({ state: 'expired' });
          }, ttl);
          return;
        }
        window.clearTimeout(timeout.current);
        const busy = frame.state === 'pending' && current?.op === 'begin';
        active.current = null;
        if (frame.state === 'paired' || frame.state === 'forget_failed') {
          const pairingId = frame.pairing_id;
          // Never transfer an old confirmation or retry to a replacement pairing.
          if (!pairingId || !/^[0-9a-f]{32}$/.test(pairingId)
              || (current?.op === 'forget' && current.pairingId !== pairingId)) {
            setPanel({ state: 'changed' });
          } else {
            setPanel({ state: frame.state, pairingId });
          }
          return;
        }
        setPanel({ state: busy ? 'error' : frame.state === 'pending' ? 'unpaired' : frame.state });
      },
    };
    const onRole = (event: Event) => {
      const reason = (event as CustomEvent).detail?.reason;
      if (reason === 'switch-start' || reason === 'identity') close();
    };
    window.addEventListener('chat-avatar-display-updated', onRole);
    window.addEventListener('react-chat-window:closed', close);
    window.addEventListener('pagehide', close);
    return () => {
      delete host.nekoBrowserPairing;
      window.removeEventListener('chat-avatar-display-updated', onRole);
      window.removeEventListener('react-chat-window:closed', close);
      window.removeEventListener('pagehide', close);
      close();
    };
  }, [close, request, reset]);

  useLayoutEffect(() => {
    const node = dialog.current;
    if (!node) return;
    if (!node.open) node.showModal();
    const refresh = () => { window.dispatchEvent(new Event('neko:compact-interaction-geometry-refresh')); };
    refresh();
    return () => { window.requestAnimationFrame(refresh); };
  }, [panel, copy]);

  if (!panel) return null;

  async function copyCode() {
    const field = input.current;
    if (!field) return;
    try {
      await navigator.clipboard.writeText(field.value);
      if (field === input.current) setCopy('copied');
    } catch {
      if (field === input.current) {
        field.select();
        setCopy('manualCopy');
      }
    }
  }

  const state = panel.state;
  const messages = {
    disabled: tr('disabled', 'Enable browser co-watching and configure the extension ID first.'),
    unpaired: tr('intro', 'Generate a code below. You only need to pair this browser once.'),
    pending: tr('instructions', 'Within 5 minutes, paste the code in the N.E.K.O. extension and click Pair. Wait for confirmation in the extension before returning to chat. Do not share this code.'),
    paired: tr('paired', 'Paired on this device. Wait for the extension to confirm pairing before typing /neko watch in chat to invite this character.'),
    forget_failed: tr('forgetFailed', 'Could not clear the old pairing. Select Unpair again or the old pairing may return after a restart.'),
    changed: tr('changed', 'Pairing changed. Refresh the status before deciding whether to unpair.'),
    expired: tr('expired', 'The code expired. Generate a new one.'),
    error: tr('error', 'Could not pair. Check that this window is connected and can send messages, then try again.'),
    connecting: tr('connecting', 'Checking pairing status…'),
    confirmForget: tr('confirmForget', 'Unpairing stops sharing. You will need to pair again next time.'),
  };
  return createPortal(
    <dialog ref={dialog} data-browser-pairing="" data-pair-state={state}
      data-neko-capture-mask="browser-pairing" data-compact-geometry-owner="surface"
      data-compact-geometry-item="browserPairing" data-compact-no-drag="true"
      aria-labelledby="browser-pairing-title" onCancel={close}>
      <h2 id="browser-pairing-title">{tr('title', 'Pair browser extension')}</h2>
      <p role="status">{messages[state]}</p>
      {panel.code && (
        <input ref={input} data-pair-code="" readOnly autoComplete="off" spellCheck={false}
          aria-label={tr('code', 'Pairing code')} value={panel.code} onFocus={e => e.target.select()} />
      )}
      {copy === 'manualCopy' && panel.code && <p>{tr('manualCopy', 'Select the code and copy it manually.')}</p>}
      <div>
        <button type="button" data-pair-op="cancel"
          onClick={() => state === 'confirmForget' ? setPanel({ ...panel, state: 'paired' }) : close()}>
          {state === 'confirmForget' || state === 'pending' ? tr('cancel', 'Cancel') : tr('close', 'Close')}
        </button>
        {(state === 'unpaired' || state === 'expired') && (
          <button type="button" data-pair-op="begin" onClick={() => request('begin')}>
            {tr('begin', 'Generate pairing code')}
          </button>
        )}
        {panel.code && (
          <button type="button" data-pair-op="copy" onClick={copyCode}>
            {copy === 'copied' ? tr('copied', 'Copied') : tr('copy', 'Copy code')}
          </button>
        )}
        {state === 'changed' && (
          <button type="button" data-pair-op="status" onClick={() => request('status')}>
            {tr('refresh', 'Refresh status')}
          </button>
        )}
        {(state === 'paired' || state === 'confirmForget' || state === 'forget_failed') && (
          <button type="button" data-pair-op="forget"
            onClick={() => state === 'paired' ? setPanel({ ...panel, state: 'confirmForget' }) : request('forget', panel.pairingId)}>
            {tr('forget', 'Unpair')}
          </button>
        )}
      </div>
    </dialog>,
    document.body,
  );
}
