import { useEffect, useId, useRef, useState, useSyncExternalStore } from 'react';
import type { LifeAction, LifeMemoryArticle, LifePlan, LifeSnapshot } from '@neko/shared-contracts';
import { AfternoonPage, type AlbumTurn } from './AfternoonPage';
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
type ArchivePage = { revision: string; entry: NonNullable<LifeSnapshot['archive']> | null };
type Reading = {
  revision: string; workKey?: string; source?: string; article: LifeMemoryArticle | null;
  cover: boolean; album: boolean; zoom: boolean;
};
type MemoryResponse = { lanlan_name: string; revision: string; memory_request: string; article: LifeMemoryArticle | null };
let memorySequence = 0;
let archiveSequence = 0;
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
  const [feedbackFor, setFeedbackFor] = useState<string | null>(null);
  const [request, setRequest] = useState<{
    action: LifeAction; from: LifeSnapshot; interrupt?: 'leisure' | 'disable';
  } | null>(null);
  const [archive, setArchive] = useState<ArchivePage | null>(null);
  const [reading, setReading] = useState<Reading | null>(null);
  const returnTo = useRef<'album' | 'afternoons' | null>(null);
  const inbox = useRef<{ id: string; article?: LifeMemoryArticle | null } | null>(null);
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
  const canRead = open && enabled && !preparing && view.can_read_memory === true;
  const canPage = canRead && view.can_browse_album === true;
  const source = work?.kind === 'journal' ? work.source_title : undefined;
  // Only the host can retain a finished page across a draft stage. A preview
  // or an outstanding read still belongs to its exact desk revision.
  const retained = view.album_continues && !busy && reading?.album && reading.article?.key && work && !work.complete;
  const issue = canRead && reading && (reading.revision === revision || retained)
    && reading.workKey === work?.key && reading.source === source && (!reading.album || canPage) ? reading : null;
  const canBrowse = enabled && !preparing && view.can_browse_archive === true;
  const page = canBrowse && archive?.revision === revision ? archive : null;
  const activity = enabled && !preparing ? view.activity : null;
  const resting = activity?.state === 'resting' && !working;
  const canResume = (kind: NonNullable<LifeSnapshot['work']>['kind']) =>
    activity?.resumable.includes(kind) || (resting && work?.kind === kind && !work.complete);
  const feedbackOpen = !!work && feedbackFor === work.key;
  const locked = view.creation_locked !== false || typeof view.creation_enabled !== 'boolean';
  const shelf = tr('shelf', 'Studio');
  const kind = work?.kind === 'cover' ? tr('cover', 'Playlist cover') : tr('story', 'Short story');
  const status = preparing ? tr('preparing', 'Preparing')
    : resting ? tr('resting', 'On a break')
    : !work ? tr('idle', 'No draft yet.') : work.complete ? tr('ready', 'Finished')
    : working ? tr('working', 'Creating') : tr('paused', 'Paused');
  const activeLabel = work?.kind === 'cover' ? tr('coverShort', 'Cover') : kind;
  const label = discover ? tr('discover', 'New work') : preparing || resting ? status : working && work ? activeLabel : shelf;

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
  }, [compact, open, view, error, entering, feedbackOpen, page, issue]);

  useEffect(() => {
    if (reading && !issue) setReading(null);
    else if (issue && issue.revision !== revision) setReading({ ...issue, revision });
    if (!issue && returnTo.current) {
      root.current?.querySelector<HTMLButtonElement>('[data-life-action="' + returnTo.current + '"]')?.focus();
      returnTo.current = null;
    }
    if (!canRead) return;
    // The host emits the article once, immediately before its matching
    // snapshot. Keep it off the window, transcript and persistent state.
    const receive = (event: Event) => {
      const detail = (event as CustomEvent<MemoryResponse>).detail;
      const pending = inbox.current;
      if (pending && pending.article === undefined && detail?.memory_request === pending.id
        && detail.lanlan_name === view.lanlan_name && detail.revision === revision) {
        pending.article = detail.article;
      }
    };
    const visit = (event: Event) => {
      const status = (event as CustomEvent).detail;
      if ((issue || inbox.current) && status?.active && status.phase !== 'ending') setOpen(false);
    };
    window.addEventListener('neko:life-memory', receive);
    window.addEventListener('neko-visit-status-change', visit);
    return () => {
      window.removeEventListener('neko:life-memory', receive);
      window.removeEventListener('neko-visit-status-change', visit);
    };
  }, [canRead, issue, reading, revision, view.lanlan_name]);

  useEffect(() => {
    const action = request?.action;
    if (action?.op !== 'show_source') return;
    return () => {
      if (inbox.current?.id !== action.memory_request) return;
      inbox.current = null;
      window.dispatchEvent(new CustomEvent('neko:life-memory-closed', { detail: { memory_request: action.memory_request } }));
    };
  }, [request]);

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
      if (issue?.zoom) {
        setReading({ ...issue, zoom: false });
        root.current?.querySelector<HTMLButtonElement>('[data-life-action="album_zoom"]')?.focus({ preventScroll: true });
        return;
      }
      setOpen(false);
      toggle.current?.focus();
    };
    document.addEventListener('pointerdown', dismiss, true);
    document.addEventListener('keydown', escape, true);
    return () => {
      document.removeEventListener('pointerdown', dismiss, true);
      document.removeEventListener('keydown', escape, true);
    };
  }, [open, issue]);

  useEffect(() => {
    if (!busy) return;
    const timer = window.setTimeout(() => {
      if (busy === 'work') ambiguousWork.current = true;
      setRequest(null);
      setError('unavailable');
    }, 15000);
    return () => window.clearTimeout(timer);
  }, [request?.action]);

  useEffect(() => {
    if (archive && (!open || !canBrowse || archive.revision !== revision)) setArchive(null);
  }, [archive, open, canBrowse, revision]);

  useEffect(() => {
    if (!request && view.op === 'work') ambiguousWork.current = false;
    if (!request) return;
    if (request.action.op === 'show_source') {
      if (!canRead || (request.action.album && !canPage)
        || request.from.revision !== revision || request.from.work?.key !== work?.key
        || request.from.work?.source_title !== work?.source_title) {
        setRequest(null);
        return;
      }
      if (view.memory_request !== request.action.memory_request) return;
    }
    if ('archive_request' in request.action) {
      // A dismissed read must not move a new cursor or reopen chat history.
      if (!open || !canBrowse || request.from.revision !== revision) {
        setRequest(null);
        return;
      }
      if (view.archive_request !== request.action.archive_request) return;
    }
    if (request.from === view) return;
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
    } else if (request.action.op === 'show_source') {
      const article = inbox.current?.article;
      inbox.current = null;
      const album = !!request.action.album;
      // A collection page has its own provenance, independent of the draft on the desk.
      const invalid = article?.kind === 'unavailable'
        ? !album || !article.key || !Number.isSafeInteger(article.position) || !Number.isSafeInteger(article.total)
          || article.position < 1 || article.position > article.total
        : !album && source && article?.source_title !== source;
      if (view.result !== 'ok' || article === undefined || invalid) {
        setError(view.result === 'stale' ? 'stale' : 'unavailable');
      } else setReading({ revision, workKey: work?.key, source, article, album, cover: false, zoom: false });
    } else if (view.result !== 'ok' && !unavailableWork) {
      // A withdrawn opening can still be draining after the stop took effect.
      // A stop sent during active work can instead have unsaved time.
      if (view.result === 'unavailable' && request.from.opening === 'pending' && !view.working && !view.opening
        && ((request.interrupt === 'leisure' && view.mode === 'leisure')
          || (request.interrupt === 'disable' && view.creation_enabled === false))) return;
      setError(view.result === 'stale' ? 'stale' : 'unavailable');
    } else if (busy === 'archive') {
      if (view.archive === undefined) setError('unavailable');
      else setArchive({ revision, entry: view.archive });
    } else if (view.request_id && busy?.startsWith('show_')) {
      setCard({ id: view.request_id, revision: view.revision });
      openHistory?.({ persist: false });
      setOpen(false);
    }
  }, [busy, request, view, openHistory, open, canBrowse, revision, entering, unavailableWork, canRead, canPage, work?.key, source]);

  function act(action: LifeAction) {
    const interrupt = action.op === 'leisure' || action.op === 'disable' ? action.op : undefined;
    if (blocked && !(canInterrupt && interrupt)) return;
    if (request) {
      setRequest({ ...request, interrupt });
      return;
    }
    setError(null);
    if (action.op === 'work') action = { op: 'work', work_request: 'work_' + ++workSequence };
    if (action.op === 'show_source') inbox.current = { id: action.memory_request };
    if (!send(view, action)) {
      inbox.current = null;
      setError('unavailable');
    } else setRequest({ action, from: view, interrupt: preparing ? interrupt : undefined });
  }
  function readArchive(direction?: 'older' | 'newer' | 'show') {
    const archive_request = 'archive_' + ++archiveSequence;
    if (!direction) act({ op: 'archive', archive_request });
    else if (page?.entry) {
      const ref = { archive_request, archive_key: page.entry.key };
      act(direction === 'show' ? { op: 'show_archive', ...ref } : { op: 'archive', direction, ...ref });
    }
  }
  const readStory = () => act({ op: 'show_source', memory_request: 'story_' + ++memorySequence,
    ...(source && work ? { work_key: work.key } : {}) });
  function readAlbum(album: AlbumTurn) {
    if (!canPage || busy) return;
    const memory_request = 'story_' + ++memorySequence;
    if (album === 'first' || album === 'last') act({ op: 'show_source', memory_request, album });
    else if (issue?.article?.key) act({ op: 'show_source', memory_request, album, article_key: issue.article.key });
  }
  const button = (op: Exclude<LifeAction['op'], 'opened' | 'choose' | 'feedback' | 'archive' | 'show_archive' | 'show_source'>, text: React.ReactNode) =>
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
        <NekoIcon name={resting ? 'cup' : !working ? 'book' : work?.kind === 'cover' ? 'palette' : 'pen'} entry />
        <span>{label}</span>
      </button>
      {open && <section key={issue ? 'reading' : 'desk'} id={panelId} aria-label={shelf} data-life-panel="" aria-busy={!!busy}
        data-compact-geometry-owner="surface" data-compact-geometry-item="lifePanel">
        <div className={'life-row life-heading' + (issue ? ' is-reading' : '')}>
          {!issue && <strong>{page?.entry ? tr('archiveNumber', 'Draft {{number}}', { number: String(page.entry.position) }) : shelf}</strong>}
          {issue ? <button type="button" data-life-action="afternoons_back" onClick={() => {
            returnTo.current = issue.album ? 'album' : 'afternoons';
            setReading(null);
            setRequest(null);
            setError(null);
          }}>
            <NekoIcon name="chev-left" />{tr('backToDesk', 'Back to studio')}</button>
            : page ? <button type="button" data-life-action="archive_back" onClick={() => {
            setArchive(null);
            setRequest(null);
            setError(null);
          }}>{tr('backToDesk', 'Back to studio')}</button>
            : entering || view.mode === 'work' ? button('leisure', tr('leisure', 'Back to leisure'))
            : button('work', tr('work', 'Work together'))}
          <button type="button" data-life-action="close" aria-label={tr('close', 'Close')}
            onClick={() => { setOpen(false); toggle.current?.focus(); }}><NekoIcon name="x" /></button>
        </div>
        {issue ? <AfternoonPage key={issue.article?.key} article={issue.article} cover={issue.cover}
          navigate={issue.album ? readAlbum : undefined} busy={!!busy}
          zoom={issue.zoom} toggleZoom={() => setReading({ ...issue, zoom: !issue.zoom })}
          turn={() => setReading({ ...issue, cover: !issue.cover })} />
          : page ? <Archive entry={page.entry} read={readArchive} busy={!!busy} /> : enabled && <>
          <div className="life-draft">
            <NekoIcon name={resting ? 'cup' : !work ? 'book' : work.kind === 'cover' ? 'palette' : 'pen'} entry />
            <div>
              {work && <b>{work.title}</b>}
              <span role={preparing ? 'status' : undefined}>{[work && kind, status, work && !work.complete &&
                tr('stage', 'Stage {{stage}}', { stage: String(work.stage) })].filter(Boolean).join(' · ')}</span>
              {activity && <Activity activity={activity} />}
              {work?.key && work.feedback !== undefined &&
                <WorkFeedback key={work.key} work={work} busy={!!busy} open={feedbackOpen}
                  toggle={() => setFeedbackFor(feedbackOpen ? null : work.key)} act={act} />}
            </div>
          </div>
          {canRead && source && <button type="button" className="life-inspiration" data-life-action="afternoons"
            disabled={!!busy} onClick={readStory}>
            <NekoIcon name="book" entry />
            <span><small>{canPage && tr('currentDraft', 'Current work') + ' · '}{tr('inspiration', 'Inspiration')}</small>{source}</span>
            <NekoIcon name="chev-right" />
          </button>}
          <div className="life-row">
            {work && button('show_work', tr('open', 'View original'))}
            {button('show_book', tr('book', 'Sketchbook'))}
            {canPage ? <button type="button" className="life-album" data-life-action="album" disabled={!!busy}
              onClick={() => readAlbum('last')}><NekoIcon name="book" />{tr('afternoonsLabel', 'Afternoon album')}</button>
              : canRead && !source && <button type="button" data-life-action="afternoons" disabled={!!busy}
              onClick={readStory}>{tr('afternoonsLabel', 'Afternoon album')}</button>}
            {canBrowse && <button type="button" data-life-action="archive" disabled={!!busy}
              onClick={() => readArchive()}>{tr('viewDraft', 'View earlier drafts')}</button>}
            {canResume('cover') ? button('choose_cover', tr('resumeCover', 'Reopen cover draft'))
              : (!work || work.complete || work.kind !== 'cover') && button('choose_cover', tr('chooseCover', 'Draw a cover'))}
            {canResume('journal') ? button('choose_journal', tr('resumeJournal', 'Reopen story draft'))
              : (!work || work.complete || work.kind !== 'journal') && button('choose_journal', tr('chooseJournal', 'Write a story'))}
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
        {!page && !issue && <div className="life-row life-setting">
          <span>{tr('creation', 'Creative projects for all characters')}</span>
          {locked ? <small>{view.creation_locked ? tr('locked', 'Disabled by the system')
            : tr('unavailable', 'Unavailable. Please try again later.')}</small> :
            <button type="button" role="switch" aria-checked={enabled} disabled={enabled ? !canInterrupt : blocked}
              aria-label={tr('creation', 'Creative projects for all characters')}
              data-life-action={enabled ? 'disable' : 'enable'}
              onClick={() => act({ op: enabled ? 'disable' : 'enable' })} />}
        </div>}
      </section>}
    </div>
  );
}

function Archive({ entry, read, busy }: {
  entry: ArchivePage['entry'];
  read: (direction: 'older' | 'newer' | 'show') => void;
  busy: boolean;
}) {
  if (!entry) return <span>{tr('archiveEmpty', 'No earlier drafts yet.')}</span>;
  const duration = [Math.floor(entry.seconds / 3600), Math.floor(entry.seconds / 60) % 60, Math.floor(entry.seconds) % 60]
    .map(value => String(value).padStart(2, '0')).join(':');
  return <>
    <div className="life-draft" data-life-archive="">
      <NekoIcon name={entry.kind === 'cover' ? 'palette' : 'pen'} entry />
      <div>
        <b>{entry.title}</b>
        <span>{tr('archivedDraft', 'Earlier draft (unfinished)')} · {tr('stage', 'Stage {{stage}}', { stage: String(entry.stage) })}</span>
        <span>{tr('archiveDate', 'Started on {{date}}', { date: entry.created })}</span>
        <span>{tr('archiveTime', 'Worked on for {{duration}}', { duration })}</span>
      </div>
    </div>
    <small>{tr('viewOnly', 'A new draft uses this edition number. This earlier draft is view-only and can’t be resumed.')}</small>
    <button type="button" data-life-action="show_archive" disabled={busy}
      onClick={() => read('show')}>{tr('open', 'View original')}</button>
    {(entry.has_prev || entry.has_next) && <div className="life-row">
      <button type="button" data-life-action="archive_older" disabled={busy || !entry.has_next}
        onClick={() => read('older')}>{tr('archiveOlder', 'Older draft')}</button>
      <button type="button" data-life-action="archive_newer" disabled={busy || !entry.has_prev}
        onClick={() => read('newer')}>{tr('archiveNewer', 'Newer draft')}</button>
    </div>}
  </>;
}

type ActivitySnapshot = NonNullable<LifeSnapshot['activity']>;
const reasons: Record<NonNullable<ActivitySnapshot['reason']>, [string, string]> = {
  requested: ['reasonRequested', 'You picked this one.'],
  commitment: ['reasonCommitment', 'I’ll pick up this draft first.'],
  continue: ['reasonContinue', 'There’s an unfinished draft.'],
  interest: ['reasonInterest', 'I’ve been into this lately.'],
  practice: ['reasonPractice', 'I’d like a bit more practice.'],
  feedback: ['reasonFeedback', 'Your feedback on a piece helped me decide.'],
  disposition: ['reasonDisposition', 'It suits my mood right now.'],
  variety: ['reasonVariety', 'I feel like trying something different.'],
  fatigue: ['reasonFatigue', 'A breather would feel good.'],
  try_another: ['reasonTryAnother', 'Another idea caught my eye.'],
  set_aside: ['reasonSetAside', 'The draft is saved for viewing later.'],
  fresh_start: ['reasonFreshStart', 'I started a new draft. You can still view the earlier one.'],
  checkpoint: ['reasonCheckpoint', 'The last step ran long. I’d like to check my progress sooner.'],
  naming_due: ['reasonNamingDue', 'It’s time to pick the title together.'],
  finished: ['reasonFinished', 'This piece is done. I haven’t picked the next one yet.'],
};

function Activity({ activity }: { activity: ActivitySnapshot }) {
  // The last choice can coexist with active work on a different draft.
  const change = activity.state === 'switched' ? tr('switched', 'Trying a new direction')
    : activity.state === 'shelved' ? tr('shelved', 'A draft is on hold') : null;
  const mood = activity.mood === 'steady' ? tr('moodSteady', 'Feeling calm')
    : activity.mood === 'hopeful' ? tr('moodHopeful', 'Looking forward to it')
    : activity.mood === 'discouraged' ? tr('moodDiscouraged', 'Considering a new direction')
    : activity.mood === 'tired' ? tr('moodTired', 'A bit tired') : null;
  const next = activity.next === 'cover' ? tr('nextCover', 'I’d like to work on this cover')
    : activity.next === 'journal' ? tr('nextJournal', 'I’d like to work on this story')
    : activity.next === 'rest' && activity.state !== 'resting' ? tr('nextRest', 'I’d like a short break next') : null;
  const reason = activity.reason && reasons[activity.reason];
  return <>
    {(change || mood) && <span>{[change, mood].filter(Boolean).join(' · ')}</span>}
    {next && activity.reason !== 'naming_due' && <span className="life-next">{next}</span>}
    {Array.isArray(reason) && <span>{tr(...reason)}</span>}
  </>;
}

function WorkFeedback({ work, open, busy, toggle, act }: {
  work: NonNullable<LifeSnapshot['work']>;
  open: boolean;
  busy: boolean;
  toggle: () => void;
  act: (action: LifeAction) => void;
}) {
  const id = useId();
  const label = tr('feedback', 'Your take on this work');
  const choice = (value: Extract<LifeAction, { op: 'feedback' }>['value'], text: string) =>
    <button type="button" data-life-action="feedback" data-life-value={value}
      disabled={busy || work.feedback === value} aria-pressed={value === 'clear' ? undefined : work.feedback === value}
      onClick={() => act({ op: 'feedback', value, work_key: work.key })}>{text}</button>;
  return <>
    <button type="button" data-life-action="feedback_options" aria-expanded={open}
      aria-controls={open ? id : undefined} onClick={toggle}>
      {label}<NekoIcon name={open ? 'chev-up' : 'chev-down'} />
    </button>
    {open && <div className="life-feedback" role="group" id={id} aria-label={label}>
      {choice('encourage', tr('encourage', 'I like this direction'))}
      {choice('redirect', tr('redirect', 'I’d like to see another idea'))}
      {work.feedback && choice('clear', tr('undoFeedback', 'Undo feedback'))}
    </div>}
  </>;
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
