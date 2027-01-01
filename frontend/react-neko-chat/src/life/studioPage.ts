import type { LifeAction, LifeSnapshot } from '@neko/shared-contracts';

type LifeHost = Window & {
  __nekoLifeSurface?: LifeSnapshot | null;
  appWebSocket?: { sendLifeAction?: (snapshot: LifeSnapshot, action: LifeAction) => boolean };
};
const snapshot = () => (window as LifeHost).__nekoLifeSurface ?? null;
export const send = (view: LifeSnapshot, action: LifeAction) =>
  (window as LifeHost).appWebSocket?.sendLifeAction?.(view, action) === true;

type Stop = 'leisure' | 'disable';
type AcceptStory = () => 'article' | 'empty' | false;
type Request = { action: LifeAction; from: LifeSnapshot; interrupt?: Stop; acceptStory?: AcceptStory };
// A successful read reveals the original. Only a current feedback target has an ID.
type Card = { id: string | undefined; revision: string };
export type ArchivePage = { revision: string; entry: NonNullable<LifeSnapshot['archive']> | null };
type State = {
  view: LifeSnapshot | null;
  request?: Request;
  card?: Card;
  archive?: ArchivePage;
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
  let archiveForCard: string | undefined;
  const listeners = new Set<() => void>();

  function publish(next: Omit<State, 'card'>, card: Card | null = state.card ?? null) {
    // A request can fail before the host accepts it. Keep watching the
    // original until a different subject or a successful action replaces it.
    if (card && card === state.card) {
      // A save may finish before React paints the delivery. It can invalidate
      // a feedback ID, but a delivery without one still needs its first reveal.
      const changed = next.view?.revision !== card.revision || next.view?.work?.key !== state.view?.work?.key;
      if (!next.view || next.view.lanlan_name !== state.view?.lanlan_name
        || (changed && (card.id || revealed === card))) card = null;
    }
    // Folding the panel cancels navigation, but a successful read still
    // retires the original the server associated with that request.
    if (card && card === state.card && archiveForCard && next.view?.op === 'archive'
      && next.view.archive_request === archiveForCard && next.view.result === 'ok') card = null;
    if (card !== state.card) {
      revealed = undefined;
      archiveForCard = undefined;
    }
    if (next.request?.action !== state.request?.action) {
      window.clearTimeout(timer);
      if (next.request) {
        timer = window.setTimeout(() => {
          if (state.request?.action.op === 'work') ambiguousWork = true;
          // A timed-out page turn may already have moved the host cursor.
          const archive = state.request?.action.op === 'archive' ? undefined : state.archive;
          publish({ view: state.view, archive, error: 'unavailable' });
        }, 15000);
      }
    }
    state = { ...next, card: card ?? undefined };
    listeners.forEach(listener => listener());
  }

  function start(view: LifeSnapshot, action: LifeAction, interrupt?: Stop, acceptStory?: AcceptStory) {
    if (action.op === 'work') action = { op: 'work', work_request: 'work_' + ++workSequence };
    const archive = 'archive_request' in action ? state.archive : undefined;
    const sent = send(view, action);
    if (sent) {
      if (action.op === 'archive' && state.card) archiveForCard = action.archive_request;
      publish({ view, archive, request: { action, from: view, interrupt, acceptStory } });
    } else publish({ view, archive, error: 'unavailable' });
    return sent;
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
    const archive = view.can_browse_archive && state.archive?.revision === view.revision ? state.archive : undefined;
    if (!request) {
      if (view.op === 'work') ambiguousWork = false;
      publish({ ...state, view, archive });
      return;
    }
    const { action, from, interrupt } = request;
    if (action.op === 'show_source') {
      // Only the open reader has the article. The window matches the receipt
      // before allowing that reader to consume it, without caching the text.
      if (!view.can_read_memory || view.creation_enabled !== true || view.opening === 'pending'
        || from.revision !== view.revision || from.work?.key !== view.work?.key
        || from.work?.source_title !== view.work?.source_title) {
        publish({ view });
      } else if (view.op !== action.op || view.memory_request !== action.memory_request) {
        publish({ ...state, view });
      } else {
        // Only a delivered article replaces the cover. An empty collection
        // still opens the reader, but leaves the cover as the feedback target.
        const accepted = view.result === 'ok' && request.acceptStory?.();
        if (accepted) publish({ view }, accepted === 'article' ? null : state.card);
        else publish({ view, error: view.result === 'stale' ? 'stale' : 'unavailable' });
      }
      return;
    }
    if ('archive_request' in action) {
      if (!view.can_browse_archive || view.creation_enabled !== true || from.revision !== view.revision) {
        publish({ view });
        return;
      }
      if (view.archive_request !== action.archive_request) {
        publish({ ...state, view, archive });
        return;
      }
      if (view.op === action.op && view.result === 'stale') {
        publish({ view, error: 'stale' });
        return;
      }
    }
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
      publish({ view, archive, error: view.result === 'stale' ? 'stale' : 'unavailable' });
    } else if (action.op === 'archive') {
      if (view.archive === undefined) publish({ view, archive, error: 'unavailable' });
      else publish({ view, archive: { revision: view.revision, entry: view.archive } }, null);
    } else if (view.result === 'ok' && action.op.startsWith('show_')) {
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
    readStory(view: LifeSnapshot, action: Extract<LifeAction, { op: 'show_source' }>, accept: AcceptStory) {
      if (view !== state.view || state.request) return false;
      return start(view, action, undefined, accept);
    },
    dismissReading() {
      if (state.request?.action.op === 'show_source') publish({ view: state.view });
    },
    dismissArchive() {
      if (state.request && 'archive_request' in state.request.action) publish({ view: state.view });
      else if (state.archive) publish({ ...state, archive: undefined, error: undefined });
    },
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
      if (state.card !== card || !state.view || !card.id) return;
      if (send(state.view, { op: 'opened', request_id: card.id })) publish(state, null);
    },
  };
}
