import type { LifeAction, LifeSnapshot } from '@neko/shared-contracts';

type LifeHost = Window & {
  __nekoLifeSurface?: LifeSnapshot | null;
  appWebSocket?: { sendLifeAction?: (snapshot: LifeSnapshot, action: LifeAction) => boolean };
};
const snapshot = () => (window as LifeHost).__nekoLifeSurface ?? null;
export const send = (view: LifeSnapshot, action: LifeAction) =>
  (window as LifeHost).appWebSocket?.sendLifeAction?.(view, action) === true;

type Stop = 'leisure' | 'disable';
type Request = { action: LifeAction; from: LifeSnapshot; interrupt?: Stop };
type Card = { id: string; revision: string };
type State = {
  view: LifeSnapshot | null;
  request?: Request;
  card?: Card;
  error?: 'stale' | 'unavailable';
};
let workSequence = 0;

// One chat root, including the time it spends folded or in local practice.
// Consume receipts as they arrive, even if React batches several snapshots.
export function createStudioPage() {
  let state: State = { view: snapshot() };
  let timer: number | undefined;
  let ambiguousWork = false;
  let revealed: Card | undefined;
  const listeners = new Set<() => void>();

  function publish(next: Omit<State, 'card'>, card: Card | null = state.card ?? null) {
    // A request can fail before the host accepts it. Keep watching the
    // original until a different subject or a successful action replaces it.
    if (card && card === state.card && (
      next.view?.lanlan_name !== state.view?.lanlan_name || next.view?.revision !== card.revision
      || next.view.work?.key !== state.view?.work?.key
    )) card = null;
    if (card !== state.card) revealed = undefined;
    if (next.request?.action !== state.request?.action) {
      window.clearTimeout(timer);
      if (next.request) {
        timer = window.setTimeout(() => {
          if (state.request?.action.op === 'work') ambiguousWork = true;
          publish({ view: state.view, error: 'unavailable' });
        }, 15000);
      }
    }
    state = { ...next, card: card ?? undefined };
    listeners.forEach(listener => listener());
  }

  function start(view: LifeSnapshot, action: LifeAction, interrupt?: Stop) {
    if (action.op === 'work') action = { op: 'work', work_request: 'work_' + ++workSequence };
    if (send(view, action)) publish({ view, request: { action, from: view, interrupt } });
    else publish({ view, error: 'unavailable' });
  }

  function receive() {
    const view = snapshot();
    const { request } = state;
    if (view === state.view) return;
    if (!view || view.lanlan_name !== state.view?.lanlan_name) {
      ambiguousWork = false;
      publish({ view });
      return;
    }
    if (!request) {
      if (view.op === 'work') ambiguousWork = false;
      publish({ ...state, view });
      return;
    }
    const { action, from, interrupt } = request;
    const entering = action.op === 'work';
    if (entering && (from.creation_enabled !== view.creation_enabled
      || from.creation_locked !== view.creation_locked)) {
      publish({ view });
      return;
    }
    // After a timeout or a confirmed mode change, an older host's untagged
    // receipt is ambiguous. Never forward a queued stop on a guess.
    if (entering && view.op === 'leisure' && view.result === 'ok' && view.mode === 'leisure'
      && view.revision !== from.revision) ambiguousWork = true;
    if (view.op !== action.op || (action.op === 'work' && view.work_request !== undefined
      && view.work_request !== action.work_request)) {
      publish({ ...state, view });
      return;
    }
    if (entering && interrupt && !view.work_request && ambiguousWork) {
      publish({ view, error: 'stale' });
      return;
    }
    // An accepted retry restores the boundary for the next work attempt.
    // Never use it to guess the target of an already queued interruption.
    if (entering && view.mode === 'work' && view.result === 'ok') ambiguousWork = false;
    if (entering && interrupt && view.mode === 'work' && view.revision !== from.revision
      && (view.result === 'ok' || view.result === 'unavailable')) {
      // Work mode can take effect even if opening the draft needs a retry.
      start(view, { op: interrupt }, interrupt);
    } else if (view.result !== 'ok' && !(entering && view.mode === 'work' && view.result === 'unavailable')) {
      publish({ view, error: view.result === 'stale' ? 'stale' : 'unavailable' });
    } else if (view.request_id && action.op.startsWith('show_')) {
      publish({ view }, { id: view.request_id, revision: view.revision });
    } else {
      publish({ view }, action.op === 'sync' ? state.card : null);
    }
  }

  return {
    connect() {
      window.addEventListener('neko:life-surface', receive);
      receive();
      return () => {
        window.removeEventListener('neko:life-surface', receive);
        window.clearTimeout(timer);
      };
    },
    read: () => state,
    subscribe(listener: () => void) {
      listeners.add(listener);
      return () => { listeners.delete(listener); };
    },
    act(view: LifeSnapshot, action: LifeAction, preparing: boolean) {
      if (state.view !== view) return;
      const interrupt = action.op === 'leisure' || action.op === 'disable' ? action.op : undefined;
      if (state.request) {
        if (state.request.action.op === 'work' && !state.request.interrupt && interrupt) {
          publish({ ...state, request: { ...state.request, interrupt } });
        }
        return;
      }
      start(view, action, preparing ? interrupt : undefined);
    },
    reveal(card: Card) {
      if (state.card !== card || revealed === card) return false;
      revealed = card;
      return true;
    },
    opened(card: Card) {
      if (state.card !== card || !state.view) return;
      if (send(state.view, { op: 'opened', request_id: card.id })) publish(state, null);
    },
  };
}
