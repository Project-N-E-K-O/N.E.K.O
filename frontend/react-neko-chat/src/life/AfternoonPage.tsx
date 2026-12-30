import ReactMarkdown from 'react-markdown';
import type { LifeMemoryArticle } from '@neko/shared-contracts';
import { i18n } from '../i18n';
import { NekoIcon } from '../ui/NekoIcon';
import './AfternoonPage.css';

type Props = {
  article: LifeMemoryArticle | null;
  cover: boolean;
  turn: () => void;
};

const storyElements = ['h1', 'h2', 'p', 'em', 'strong', 'hr', 'br'];

export function AfternoonPage({ article, cover, turn }: Props) {
  const album = i18n('lifeSurface.afternoons', 'Those Strange Afternoons We Spent Together');
  const inspiration = i18n('lifeSurface.inspiration', 'Inspiration');
  const shared = i18n('lifeSurface.sharedName', 'Our title');
  const original = i18n('lifeSurface.originalName', 'Original title');
  const image = article?.source_image?.startsWith('data:image/svg+xml;base64,') ? article.source_image : null;

  return <article className="afternoon-page" data-life-afternoons="" aria-label={album}>
    <header>
      <NekoIcon name="sun" />
      <strong>{album}</strong>
    </header>
    {!article ? <p className="afternoon-empty">{i18n('lifeSurface.afternoonsEmpty', 'No stories in this collection yet.')}</p> : <>
      <div className="afternoon-story" aria-label={article.title} role="region" tabIndex={0} hidden={cover}>
        <time dateTime={article.created}>{article.created}</time>
        <ReactMarkdown allowedElements={storyElements} skipHtml unwrapDisallowed>{article.text}</ReactMarkdown>
      </div>
      {cover ? <>
        <figure>
          {image && <img src={image} alt={article.original_title} />}
          <figcaption>
            <small>{article.original_title === article.source_title ? shared + ' · ' + original : shared}</small>
            <strong>{article.source_title}</strong>
            {article.original_title !== article.source_title && <small>{original} · {article.original_title}</small>}
          </figcaption>
        </figure>
        <button type="button" data-life-action="back_to_story" onClick={turn}>
          <NekoIcon name="chev-left" />{i18n('lifeSurface.backToStory', 'Back to story')}
        </button>
      </> : <button type="button" className="life-inspiration" data-life-action="view_source" onClick={turn}
        aria-label={i18n('lifeSurface.viewSource', 'See what inspired it')}>
        {image ? <img src={image} alt="" /> : <NekoIcon name="palette" />}
        <span><small>{inspiration}</small>{article.source_title}</span>
        <NekoIcon name="chev-right" />
      </button>}
    </>}
  </article>;
}
