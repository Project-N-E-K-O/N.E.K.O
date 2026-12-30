import { useEffect, useId, useRef, useState, useSyncExternalStore } from 'react';
import type { LifeAction, LifePlan, LifeSnapshot } from '@neko/shared-contracts';
import { i18n } from '../i18n';
import type { ChatMessage } from '../message-schema';
import { NekoIcon } from '../ui/NekoIcon';
import './LifeSurface.css';

type LifeHost = Window & {
  __nekoLifeSurface?: LifeSnapshot | null;
  appWebSocket?: { sendLifeAction?: (snapshot: LifeSnapshot, action: LifeAction) => boolean };
};
type Props = {
  messages: ChatMessage[];
  openHistory?: (opts: { persist: boolean }) => void;
  historyOpen?: boolean;
};
let workSequence = 0;
const tr = (key: string, fallback: string, vars?: Record<string, string>) => i18n('lifeSurface.' + key, fallback, vars);
const snapshot = () => (window as LifeHost).__nekoLifeSurface ?? null;
const send = (view: LifeSnapshot, action: LifeAction) =>
  (window as LifeHost).appWebSocket?.sendLifeAction?.(view, action) === true;

function subscribe(refresh: () => void) {
  window.addEventListener('neko:life-surface', refresh);
  return () => window.removeEventListener('neko:life-surface', refresh);
}

// A frame is not a view. A hidden history, collapsed shell, background tab or
// unrendered image must not earn a display/open receipt.
function whenVisible(element: Element | null, visible: () => void) {
  if (!element || !window.IntersectionObserver) return;
  let intersecting = false;
  let disposed = false;
  const row = element.closest('[data-compact-export-history-message-id], [data-message-id]');
  const ready = () => {
    if (disposed || !intersecting || document.hidden || !element.isConnected) return;
    if (element.closest('[hidden], .is-minimized, .neko-e-collapsed')) return;
    if (element.checkVisibility && !element.checkVisibility({ visibilityProperty: true, opacityProperty: true })) return;
    if (element instanceof HTMLImageElement && (!element.complete || !element.naturalWidth)) return;
    cleanup();
    visible();
  };
  const observer = new IntersectionObserver(([entry]) => {
    intersecting = entry.isIntersecting && entry.intersectionRatio > 0;
    ready();
  });
  function cleanup() {
    disposed = true;
    observer.disconnect();
    document.removeEventListener('visibilitychange', ready);
    element?.removeEventListener('load', ready);
    row?.removeEventListener('animationend', ready);
  }
  observer.observe(element);
  document.addEventListener('visibilitychange', ready);
  element.addEventListener('load', ready);
  row?.addEventListener('animationend', ready);
  return cleanup;
}

export function LifeSurface(props: Props) {
  const view = useSyncExternalStore(subscribe, snapshot);
  if (!view) return null;
  return <Studio key={view.lanlan_name} view={view} {...props} />;
}

function Studio({ view, messages, openHistory, historyOpen = true }: Props & { view: LifeSnapshot }) {
  const panelId = useId();
  const [open, setOpen] = useState(false);
  const [request, setRequest] = useState<{
    action: LifeAction; from: LifeSnapshot; interrupt?: 'leisure' | 'disable';
  } | null>(null);
  const busy = request?.action.op;
  const ambiguousWork = useRef(false);
  const [error, setError] = useState<'stale' | 'unavailable' | null>(null);
  const [card, setCard] = useState<{ id: string; revision: string } | null>(null);
  const root = useRef<HTMLDivElement>(null);
  const toggle = useRef<HTMLButtonElement>(null);
  const { revision } = view;
  const enabled = view.creation_enabled === true;
  const entering = busy === 'work';
  const opening = enabled && view.mode === 'work' ? view.opening : undefined;
  // A retry can succeed. Scope this failure to the snapshot reporting it.
  const unavailableWork = view.mode === 'work' && view.op === 'work' && view.result === 'unavailable';
  const preparing = enabled && (entering || opening === 'pending' || !!request?.interrupt);
  const failed = !preparing && (opening === 'failed' || unavailableWork);
  const blocked = !!busy || preparing;
  const canInterrupt = !busy || (entering && !request?.interrupt);
  const work = preparing ? null : view.work;
  const working = !preparing && view.working;
  const discover = view.discover && view.mode === 'leisure' && work?.complete;
  const locked = view.creation_locked !== false || typeof view.creation_enabled !== 'boolean';
  const shelf = tr('shelf', 'Studio');
  const kind = work?.kind === 'cover' ? tr('cover', 'Playlist cover') : tr('story', 'Short story');
  const status = preparing ? tr('preparing', 'Preparing')
    : !work ? tr('idle', 'No draft yet.') : work.complete ? tr('ready', 'Finished')
    : working ? tr('working', 'Creating') : tr('paused', 'Paused');
  const activeLabel = work?.kind === 'cover' ? tr('coverShort', 'Cover') : kind;
  const label = preparing ? status : discover ? tr('discover', 'New work') : working && work ? activeLabel : shelf;

  const compact = !!openHistory;
  useEffect(() => {
    if (!compact) return;
    const refresh = () => window.dispatchEvent(new CustomEvent('neko:compact-interaction-geometry-refresh'));
    refresh();
    return () => {
      // Passive cleanup runs after DOM removal. Updates keep the ref, and a
      // replacement studio in the same commit will report its own geometry.
      if (!root.current && !document.querySelector('.life-studio.is-compact')) refresh();
    };
  }, [compact, open, view, error, entering]);

  useEffect(() => {
    if (!view.reserved_for) return;
    const resume = () => {
      if (!document.hidden && !blocked) send(view, { op: 'sync' });
    };
    document.addEventListener('visibilitychange', resume);
    return () => document.removeEventListener('visibilitychange', resume);
  }, [view, blocked]);

  useEffect(() => {
    if (!discover) return;
    return whenVisible(toggle.current, () => send(view, { op: 'displayed' }));
  }, [discover, view]);

  useEffect(() => {
    // Compact history replaces its DOM after closing, often without a new message.
    if (!historyOpen || !card || card.revision !== revision) return;
    // The existing adapter assigns system posts plugin-blocks-<request_id>-<time>-<seq>.
    const prefix = 'plugin-blocks-' + card.id + '-';
    const item = messages.find(message => message.role === 'system' && message.id.startsWith(prefix));
    if (!item) return;
    const row = Array.from(document.querySelectorAll<HTMLElement>('[data-message-id],[data-compact-export-history-message-id]'))
      .find(node => (node.dataset.messageId || node.dataset.compactExportHistoryMessageId) === item.id);
    const content = row?.querySelector('.system-chip-content, .compact-export-history-content') ?? row;
    const media = item.blocks.some(block => block.type === 'image');
    return whenVisible((media ? content?.querySelector('img') : content) ?? null, () => {
      send(view, { op: 'opened', request_id: card.id });
      setCard(null);
    });
  }, [card, messages, view, revision, historyOpen]);

  useEffect(() => {
    if (!open) return;
    const dismiss = (event: PointerEvent) => {
      if (!root.current?.contains(event.target as Node)) setOpen(false);
    };
    const escape = (event: KeyboardEvent) => {
      if (event.key !== 'Escape') return;
      event.stopPropagation();
      setOpen(false);
      toggle.current?.focus();
    };
    document.addEventListener('pointerdown', dismiss, true);
    document.addEventListener('keydown', escape, true);
    return () => {
      document.removeEventListener('pointerdown', dismiss, true);
      document.removeEventListener('keydown', escape, true);
    };
  }, [open]);

  useEffect(() => {
    if (!busy) return;
    const timer = window.setTimeout(() => {
      if (busy === 'work') ambiguousWork.current = true;
      setRequest(null);
      setError('unavailable');
    }, 15000);
    return () => window.clearTimeout(timer);
  }, [busy]);

  useEffect(() => {
    if (!request && view.op === 'work') ambiguousWork.current = false;
    if (!request || request.from === view) return;
    if (entering && (request.from.creation_enabled !== view.creation_enabled
      || request.from.creation_locked !== view.creation_locked)) {
      setRequest(null);
      return;
    }
    // Older hosts do not echo an id. A timeout or a confirmed mode change
    // makes the next untagged receipt ambiguous for a queued interruption.
    if (entering && view.op === 'leisure' && view.result === 'ok' && view.mode === 'leisure'
      && view.revision !== request.from.revision) ambiguousWork.current = true;
    if (view.op !== busy) return;
    if (request.action.op === 'work' && view.work_request !== undefined
      && view.work_request !== request.action.work_request) return;
    setRequest(null);
    if (entering && request.interrupt && !view.work_request && ambiguousWork.current) {
      setError('stale');
      return;
    }
    // Work mode can take effect even if opening the draft needs a retry.
    // Interrupt once on the mode receipt, never on a stale or unrelated update.
    if (entering && request.interrupt && view.mode === 'work' && view.revision !== request.from.revision
      && (view.result === 'ok' || view.result === 'unavailable')) {
      const op = request.interrupt;
      if (send(view, { op })) setRequest({ action: { op }, from: view, interrupt: op });
      else setError('unavailable');
    } else if (view.result !== 'ok' && !unavailableWork) {
      // A withdrawn opening can still be draining after the stop took effect.
      // A stop sent during active work can instead have unsaved time.
      if (view.result === 'unavailable' && request.from.opening === 'pending' && !view.working && !view.opening
        && ((request.interrupt === 'leisure' && view.mode === 'leisure')
          || (request.interrupt === 'disable' && view.creation_enabled === false))) return;
      setError(view.result === 'stale' ? 'stale' : 'unavailable');
    } else if (view.request_id && busy?.startsWith('show_')) {
      setCard({ id: view.request_id, revision: view.revision });
      openHistory?.({ persist: false });
      setOpen(false);
    }
  }, [busy, request, view, openHistory, entering, unavailableWork]);

  function act(action: LifeAction) {
    const interrupt = action.op === 'leisure' || action.op === 'disable' ? action.op : undefined;
    if (blocked && !(canInterrupt && interrupt)) return;
    if (request) {
      setRequest({ ...request, interrupt });
      return;
    }
    setError(null);
    if (action.op === 'work') action = { op: 'work', work_request: 'work_' + ++workSequence };
    if (!send(view, action)) setError('unavailable');
    else setRequest({ action, from: view, interrupt: preparing ? interrupt : undefined });
  }
  const button = (op: Exclude<LifeAction['op'], 'opened' | 'choose'>, text: React.ReactNode) =>
    <button type="button" disabled={op === 'leisure' ? !canInterrupt : blocked}
      data-life-action={op} onClick={() => act({ op })}>{text}</button>;

  return (
    <div ref={root} className={'life-studio' + (compact ? ' is-compact' : '')} data-compact-no-drag="true"
      data-neko-capture-mask="history" data-life-working={working} data-life-discover={!!discover}>
      <button ref={toggle} type="button" data-life-action="toggle" aria-expanded={open} aria-controls={open ? panelId : undefined}
        title={[shelf, work?.title, work && status].filter(Boolean).join(' · ')}
        aria-label={label === shelf ? shelf : shelf + ' · ' + label}
        data-compact-geometry-owner="surface" data-compact-geometry-item="lifeStudio"
        onClick={() => {
          // The promised day belongs to the role's clock, not the browser's.
          if (!open && view.reserved_for) act({ op: 'sync' });
          setOpen(!open);
        }}>
        <NekoIcon name={!working ? 'book' : work?.kind === 'cover' ? 'palette' : 'pen'} entry />
        <span>{label}</span>
      </button>
      {open && <section id={panelId} aria-label={shelf} data-life-panel="" aria-busy={!!busy}
        data-compact-geometry-owner="surface" data-compact-geometry-item="lifePanel">
        <div className="life-row life-heading">
          <strong>{shelf}</strong>
          {entering || view.mode === 'work' ? button('leisure', tr('leisure', 'Back to leisure'))
            : button('work', tr('work', 'Work together'))}
          <button type="button" data-life-action="close" aria-label={tr('close', 'Close')}
            onClick={() => { setOpen(false); toggle.current?.focus(); }}><NekoIcon name="x" /></button>
        </div>
        {enabled && <>
          <div className="life-draft">
            <NekoIcon name={!work ? 'book' : work.kind === 'cover' ? 'palette' : 'pen'} entry />
            <div>
              {work && <b>{work.title}</b>}
              <span role={preparing ? 'status' : undefined}>{[work && kind, status, work && !work.complete &&
                tr('stage', 'Stage {{stage}}', { stage: String(work.stage) })].filter(Boolean).join(' · ')}</span>
            </div>
          </div>
          <div className="life-row">
            {work && button('show_work', tr('open', 'View original'))}
            {button('show_book', tr('book', 'Sketchbook'))}
            {(!work || work.complete || work.kind !== 'cover') && button('choose_cover', tr('chooseCover', 'Draw a cover'))}
            {(!work || work.complete || work.kind !== 'journal') && button('choose_journal', tr('chooseJournal', 'Write a story'))}
          </div>
          {view.can_reserve && button('reserve', tr('reserve', 'Name the cover together tomorrow'))}
          {view.reserved_for && <div className="life-section">
            <b>{tr('reserved', 'Name the cover together')} · <time>{view.reserved_for}</time></b>
            <span>{view.reserved_title}</span>
            {view.choices && <div className="life-row" role="group" aria-label={tr('choose', 'Choose a title')}>
              <span>{tr('choose', 'Choose a title')}</span>
              {view.choices.map((name, index) => <button type="button" key={index} disabled={blocked}
                data-life-action="choose" data-life-choice={index}
                onClick={() => act({ op: 'choose', choice: index === 0 ? 0 : 1 })}>{name}</button>)}
            </div>}
            <div className="life-row">
              {button('show_reserved', tr('showReserved', 'View the reserved cover'))}
              {view.can_reschedule && button('reschedule', tr('tomorrow', 'Move to tomorrow'))}
              {view.can_postpone && button('postpone', tr('postpone', 'Postpone by one day'))}
              {button('cancel', tr('cancel', 'Cancel plan'))}
            </div>
          </div>}
          {view.latest_alias && <div className="life-section">
            <b>{tr('sharedName', 'Our title')} · {view.latest_alias}</b>
            {view.latest_title !== view.latest_alias &&
              <span>{tr('originalName', 'Original title')} · {view.latest_title}</span>}
            <div className="life-row">
              {button('show_named', tr('open', 'View original'))}
              {button('restore', view.latest_title === view.latest_alias
                ? tr('undoName', 'Undo title choice') : tr('clearName', 'Restore original title'))}
            </div>
          </div>}
          {view.can_compare && <div className="life-section">
            {!view.plan ? button('compare', tr('compare', 'Which draft comes first?'))
              : <Plan plan={view.plan} review={button('review', <>
                {tr('review', 'Ask for advice')}
                <small>{tr('fee', 'One request. Model fees may apply.')}</small>
              </>)} />}
          </div>}
        </>}
        {(error || failed) && <span role="status">{error === 'stale' ? tr('stale', 'The work changed. Choose again.')
          : tr('unavailable', 'Unavailable. Please try again later.')}</span>}
        <div className="life-row life-setting">
          <span>{tr('creation', 'Creative projects for all characters')}</span>
          {locked ? <small>{view.creation_locked ? tr('locked', 'Disabled by the system')
            : tr('unavailable', 'Unavailable. Please try again later.')}</small> :
            <button type="button" role="switch" aria-checked={enabled} disabled={enabled ? !canInterrupt : blocked}
              aria-label={tr('creation', 'Creative projects for all characters')}
              data-life-action={enabled ? 'disable' : 'enable'}
              onClick={() => act({ op: enabled ? 'disable' : 'enable' })} />}
        </div>
      </section>}
    </div>
  );
}

function Plan({ plan, review }: { plan: LifePlan; review: React.ReactNode }) {
  const { advice } = plan;
  const minutes = (seconds: number) => tr('remaining', '{{minutes}} min to next stage', { minutes: String(Math.ceil(seconds / 60)) });
  const next = plan.next === 'cover_layout' ? tr('coverLayout', 'Lay out the cover first. Pick a title together on the agreed day.')
    : plan.next === 'journal' ? tr('journalFirst', 'Work on the story first') : tr('nameTogether', 'Name it together');
  return <>
    <b>{tr('next', 'Next')} · {next}</b>
    <span>{tr('cover', 'Playlist cover')} · {minutes(plan.cover_needed_s)}</span>
    <span>{tr('story', 'Short story')} · {minutes(plan.journal_needed_s)}</span>
    {plan.status === 'available' && review}
    {plan.status === 'pending' && <span role="status">{tr('waiting', 'Thinking…')}</span>}
    {plan.status === 'ready' && advice && <div className="life-section">
      <small>{tr('adviceTiming',
        'The times above are current. This advice reflects your progress when you asked and is kept for up to {{seconds}} seconds from then.',
        { seconds: '120' })}</small>
      <b>{advice.judgment}</b>
      <span>{advice.suggestion}</span>
      {advice.tradeoff && <span>{tr('tradeoff', 'Trade-off')} · {advice.tradeoff}</span>}
      {advice.conditions && <span>{tr('conditions', 'When it applies')} · {advice.conditions}</span>}
      {advice.uncertainty && <span>{tr('uncertainty', 'Uncertain')} · {advice.uncertainty}</span>}
      {advice.ask_user && <span>{tr('askUser', 'Your choice')} · {advice.ask_user}</span>}
    </div>}
  </>;
}
