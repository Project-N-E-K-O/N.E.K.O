import { useEffect, useRef } from 'react';
import ReactMarkdown from 'react-markdown';
import type { LifeAction, LifeMemoryArticle } from '@neko/shared-contracts';
import { i18n } from '../i18n';
import { NekoIcon, type NekoIconName } from '../ui/NekoIcon';
import './AfternoonPage.css';

export type AlbumTurn = NonNullable<Extract<LifeAction, { op: 'show_source' }>['album']>;
type Props = {
  article: LifeMemoryArticle | null;
  cover: boolean;
  turn: () => void;
  busy: boolean;
  zoom: boolean;
  toggleZoom: () => void;
  navigate?: (direction: AlbumTurn) => void;
};

const storyElements = ['h1', 'h2', 'p', 'em', 'strong', 'hr', 'br'];
const imageUrl = (url?: string) => url?.startsWith('data:image/svg+xml;base64,') ? url : undefined;

/** Keep the same print inside the page. Keyboard movement stays in the enlarged image. */
function Print({ url, title, zoom, toggleZoom }: Pick<Props, 'zoom' | 'toggleZoom'> & { url: string; title: string }) {
  const pane = useRef<HTMLSpanElement>(null);
  const label = zoom ? i18n('chat.pinZoomOut', 'Zoom out') : i18n('chat.pinZoomIn', 'Zoom in');
  return <button type="button" className="afternoon-zoom" data-life-action="album_zoom" title={label}
    aria-label={label} aria-expanded={zoom} onClick={toggleZoom}
    onKeyDown={event => {
      if (!zoom || !pane.current) return;
      switch (event.key) {
        case 'ArrowLeft': pane.current.scrollLeft -= 56; break;
        case 'ArrowRight': pane.current.scrollLeft += 56; break;
        case 'ArrowUp': pane.current.scrollTop -= 56; break;
        case 'ArrowDown': pane.current.scrollTop += 56; break;
        default: return;
      }
      event.preventDefault();
      event.stopPropagation();
    }}>
    <span ref={pane}><img src={url} alt={title} draggable={false} /></span>
    <NekoIcon name={zoom ? 'zoom-out' : 'zoom-in'} />
  </button>;
}

export function AfternoonPage({ article: page, cover, turn, busy, navigate, zoom, toggleZoom }: Props) {
  const article = page?.kind === 'unavailable' ? null : page;
  const album = i18n('lifeSurface.afternoons', 'Those Strange Afternoons We Spent Together');
  const inspiration = i18n('lifeSurface.inspiration', 'Inspiration');
  const shared = i18n('lifeSurface.sharedName', 'Our title');
  const original = i18n('lifeSurface.originalName', 'Original title');
  const sourceImage = imageUrl(article?.source_image);
  const image = imageUrl(article?.image);
  const picture = article?.kind === 'cover';
  const related = picture ? i18n('lifeSurface.previousStory', 'Earlier story')
    : i18n('lifeSurface.continuation', 'Follow-up illustration');
  const position = page?.position ?? 0;
  const total = page?.total ?? 0;
  const paged = !!(navigate && page?.key && position > 0 && total >= position);
  const first = position === 1;
  const last = position === total;
  const content = useRef<HTMLDivElement>(null);
  const originalCover = useRef<HTMLElement>(null);

  useEffect(() => {
    // The page key resets a new work. Hiding the story for its original
    // cover preserves the reader's exact scroll position on the return trip.
    (cover ? originalCover : content).current?.focus({ preventScroll: true });
  }, [page, cover]);

  function step(direction: Exclude<AlbumTurn, 'related'>, label: string, icon: NekoIconName) {
    const disabled = direction === 'first' || direction === 'prev' ? first : last;
    return <button type="button" title={label} aria-label={label} disabled={busy || disabled}
      data-life-action={'album_' + direction} onClick={() => navigate?.(direction)}><NekoIcon name={icon} /></button>;
  }

  return <article className={'afternoon-page' + (paged ? ' is-paged' : '') + (zoom ? ' is-zoomed' : '')}
    data-life-afternoons="" aria-label={album}
    onKeyDown={event => {
      if (!paged || zoom || event.ctrlKey || event.metaKey || event.altKey || event.shiftKey) return;
      const earlier = event.key === 'ArrowLeft';
      if (!earlier && event.key !== 'ArrowRight') return;
      event.preventDefault();
      event.stopPropagation();
      if (!busy && !event.repeat && !(earlier ? first : last)) navigate?.(earlier ? 'prev' : 'next');
    }}>
    <header><NekoIcon name="sun" /><strong>{album}</strong></header>
    {!article ? <div className="afternoon-empty" role="status" ref={content} tabIndex={0}>
      {page ? i18n('lifeSurface.pageUnavailable', 'This page is temporarily unavailable.')
        : i18n('lifeSurface.afternoonsEmpty', 'No works in this collection yet.')}
    </div> : <>
      <div ref={content} className={'afternoon-story' + (picture ? ' is-illustration' : '')}
        aria-label={article.title} role="region" tabIndex={0} hidden={cover}>
        <div className="afternoon-date">
          <time dateTime={article.created}>{article.created}</time>
          {paged && <small>{picture ? i18n('lifeSurface.continuation', 'Follow-up illustration')
            : sourceImage ? i18n('lifeSurface.story', 'Short story') : i18n('lifeSurface.soloStory', 'Original story')}</small>}
          {picture && <strong>{article.title}</strong>}
        </div>
        {picture ? <figure>
          {image && <Print url={image} title={article.title} zoom={zoom} toggleZoom={toggleZoom} />}
          {article.text && <figcaption>{article.text}</figcaption>}
        </figure> : <>
          {!article.text?.trimStart().startsWith('# ') && <h1>{article.title}</h1>}
          <ReactMarkdown allowedElements={storyElements} skipHtml unwrapDisallowed>{article.text}</ReactMarkdown>
        </>}
      </div>
      {cover && <figure className="afternoon-original" ref={originalCover} tabIndex={0}>
        {sourceImage && <Print url={sourceImage} title={article.original_title ?? article.title}
          zoom={zoom} toggleZoom={toggleZoom} />}
        <figcaption>
          <small>{article.original_title === article.source_title ? shared + ' · ' + original : shared}</small>
          <strong>{article.source_title}</strong>
          {article.original_title !== article.source_title && <small>{original} · {article.original_title}</small>}
        </figcaption>
      </figure>}
      <div className="afternoon-links">
        {cover ? <button type="button" data-life-action="back_to_story" onClick={turn}>
          <NekoIcon name="chev-left" />{i18n('lifeSurface.backToStory', 'Back to story')}
        </button> : <>
          {sourceImage && article.source_title && <button type="button" className="life-inspiration"
            data-life-action="view_source" onClick={turn} disabled={busy} title={article.source_title}
            aria-label={i18n('lifeSurface.viewSource', 'See what inspired it')}>
            <img src={sourceImage} alt="" />
            <span><small>{inspiration}</small>{article.source_title}</span>
            <NekoIcon name="chev-right" />
          </button>}
          {paged && article.related_title && <button type="button" className="life-inspiration"
            data-life-action="album_related" title={article.related_title} onClick={() => navigate?.('related')} disabled={busy}>
            <NekoIcon name={picture ? 'book' : 'palette'} />
            <span><small>{related}</small>{article.related_title}</span>
            <NekoIcon name="chev-right" />
          </button>}
        </>}
      </div>
    </>}
    {paged && <nav aria-label={album}>
      {step('first', i18n('lifeSurface.firstPage', 'First page'), 'chevs-left')}
      {step('prev', i18n('lifeSurface.previousPage', 'Previous page'), 'chev-left')}
      <span aria-live="polite" aria-atomic="true">
        <span aria-hidden="true">{position} / {total}</span>
        <span className="afternoon-position">{i18n('lifeSurface.readingPosition', 'Page {{current}} of {{total}}',
          { current: String(position), total: String(total) })}</span>
      </span>
      {step('next', i18n('lifeSurface.nextPage', 'Next page'), 'chev-right')}
      {step('last', i18n('lifeSurface.lastPage', 'Latest page'), 'chevs-right')}
    </nav>}
  </article>;
}
