import { i18n } from '../../i18n';
import { normalizeExternalUrlHref, openExternalUrl } from '../../browser/openExternal';
import MessageImageBlock from './MessageImageBlock';
import { NekoIcon, type NekoIconName } from '../../ui/NekoIcon';
import { useRecommendationExposure } from '../useRecommendationExposure';
import { hasProactiveRecommendationContent, isDirectScreenObservation } from '../../message-schema';
import type { ChatMessage, MessageAction, MessageBlock } from '../../message-schema';

type ProactiveBlock = Extract<MessageBlock, { type: 'proactive_recommendation' }>;

// 卡头图标都走共享登记表。meme 不出卡头图标（直接是表情图）。
const icons: Record<ProactiveBlock['category'], NekoIconName | null> = {
  news: 'news',
  community: 'planet',
  video: 'video',
  personal: 'user',
  meme: null,
  vision: 'eye',
  window: 'window',
  chat: 'star',
  web: 'globe',
  work_break: 'cup',
  anti_slack: 'clock',
};

export default function ProactiveRecommendationBlock({ block, message, interactive, onAction, presentation = 'card' }: {
  block: ProactiveBlock; message: ChatMessage; interactive: boolean; presentation?: 'card' | 'bubble';
  onAction?: (message: ChatMessage, action: MessageAction) => void;
}) {
  // A direct screen observation repeats the spoken line; ScreenObservationExposure reports it from that bubble.
  const visible = hasProactiveRecommendationContent(block) && !isDirectScreenObservation(block);
  const root = useRecommendationExposure(message, block.recommendationId, interactive && visible, 'proactive_recommendation_shown', onAction);
  if (!visible) return null;
  const category = i18n(`proactiveCard.categories.${block.category}`, 'A thought for you');
  const url = normalizeExternalUrlHref(block.content.url);
  const isMeme = block.category === 'meme';
  const icon = icons[block.category];
  // 资讯、视频、个人动态三类的底是圆的（和推荐卡、音乐推荐同一种底），其余是圆角方块
  const roundBase = ['news', 'video', 'personal'].includes(block.category);
  const isScreenObservation = block.category === 'vision' && !block.content.url;
  const direct = !!block.directDelivery && isMeme;
  const showMeme = isMeme && (block.state === 'accepted' || (direct && block.state === 'pending'));
  const generatedMemeTitle = isMeme && /^(?:表情(?:包)?|meme|gif|image)[_\s-]*\d+(?:\.(?:gif|png|jpe?g|webp))?$/i.test(block.content.title.trim());
  const title = generatedMemeTitle ? i18n('proactiveCard.memeTitle', 'A meme I wanted to share with you')
    : block.content.title || i18n(`proactiveCard.hints.${block.category}`, 'Would you like to take a look?');
  const choose = (kind: 'accepted' | 'skipped') => onAction?.(message, {
    id: kind, action: 'proactive_recommendation_decision', label: kind,
    payload: { recommendationId: block.recommendationId, kind },
  });
  const status = block.state === 'saving' ? i18n('proactiveCard.saving', 'Saving your choice…')
    : block.state === 'skipped' ? i18n('proactiveCard.skipped', 'Skipped this time')
      : block.state === 'accepted' ? i18n(isScreenObservation ? 'proactiveCard.interestSaved' : 'proactiveCard.accepted', isScreenObservation ? 'Interest saved' : 'Choice saved')
        : block.state === 'unavailable' ? i18n('proactiveCard.unavailable', 'This recommendation is no longer available') : '';
  return <div ref={root} className={`proactive-recommendation proactive-recommendation-${presentation}`}
    data-recommendation-id={block.recommendationId} data-proactive-category={block.category}>
    <header className="proactive-recommendation-heading">
      {!isMeme && icon ? <span className={`proactive-recommendation-icon${roundBase ? ' neko-recommendation-icon' : ''}`} aria-hidden="true">
        <NekoIcon name={icon} entry={presentation === 'card'} className="proactive-recommendation-glyph" />
      </span> : null}
      <div><div className="proactive-recommendation-meta"><span className="proactive-recommendation-category">{category}</span>
        {block.content.source ? <><span aria-hidden="true">·</span><small title={block.content.source}>{block.content.source}</small></> : null}</div>
        <strong>{title}</strong>
      </div>
    </header>
    {showMeme && url && !block.dismissed ? <MessageImageBlock
      block={{ type: 'image', url: `/api/meme/proxy-image?url=${encodeURIComponent(url)}`, alt: title }}
      interactive={interactive} /> : null}
    {showMeme ? <button type="button" className="message-action-button proactive-recommendation-preview-toggle" disabled={!interactive}
      onClick={() => onAction?.(message, { id: 'preview', action: block.dismissed ? 'proactive_recommendation_reveal' : 'proactive_recommendation_dismiss', label: 'preview', payload: { recommendationId: block.recommendationId } })}>
      {block.dismissed ? i18n('proactiveCard.reveal', 'Show me') : i18n('proactiveCard.dismiss', 'Close preview')}</button> : null}
    {status && !direct ? <div role="status">{status}</div> : null}
    {block.error ? <div role="alert">{i18n(block.state === 'accepted' ? 'proactiveCard.openFailed' : 'proactiveCard.saveFailed',
      block.state === 'accepted' ? 'Could not open the content. Use the link below to try again.' : 'Could not save. Please try again.')}</div> : null}
    {!direct && (block.state === 'pending' || block.state === 'saving') ? <div className="proactive-recommendation-actions">
      <button type="button" className="message-action-button proactive-recommendation-action proactive-recommendation-accept" disabled={!interactive || block.state === 'saving'}
        onClick={() => choose('accepted')}>
        <NekoIcon name="check" />{i18n(isScreenObservation ? 'proactiveCard.interested' : isMeme ? 'proactiveCard.reveal' : url ? 'proactiveCard.view' : 'proactiveCard.acknowledge', isScreenObservation ? 'Interested' : isMeme ? 'Show me' : url ? 'View' : 'Got it')}
      </button>
      <button type="button" className="message-action-button proactive-recommendation-action proactive-recommendation-skip" disabled={!interactive || block.state === 'saving'}
        onClick={() => choose('skipped')}><NekoIcon name="x" />{i18n('proactiveCard.skip', 'Skip')}</button>
    </div> : null}
    {block.state === 'accepted' && !isMeme && url ? <a className="proactive-recommendation-link" href={url}
      target="_blank" rel="noreferrer" onClick={event => { event.preventDefault(); if (interactive) openExternalUrl(url); }}
      aria-disabled={!interactive} tabIndex={interactive ? 0 : -1}>{i18n('proactiveCard.view', 'View')}</a> : null}
  </div>;
}
