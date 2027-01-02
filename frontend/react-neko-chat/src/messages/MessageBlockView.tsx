import HtmlCardBlock from './blocks/HtmlCardBlock';
import MusicRecommendationBlock from './blocks/MusicRecommendationBlock';
import NekoPowerAskBlock from './blocks/NekoPowerAskBlock';
import ProactiveRecommendationBlock from './blocks/ProactiveRecommendationBlock';
import TaskOutcomeBlock from './blocks/TaskOutcomeBlock';
import type { OpenPowerDetailHandler } from './PowerDetailContext';
import type { SyntheticEvent } from 'react';
import { useState } from 'react';
import { i18n } from '../i18n';
import SmartTextBlock from './blocks/SmartTextBlock';
import MessageImageBlock from './blocks/MessageImageBlock';
import MessageStickerBlock from './blocks/MessageStickerBlock';
import AudioMessageBlockView from './blocks/AudioMessageBlockView';
import { normalizeExternalUrlHref, openExternalUrl } from '../browser/openExternal';
import {
  type ChatMessage,
  type MessageAction,
  type MessageBlock,
} from '../message-schema';

type MessageBlockViewProps = {
  block: MessageBlock;
  message: ChatMessage;
  isStreaming?: boolean;
  interactive?: boolean;
  presentation?: 'card' | 'bubble';
  onAction?: (message: ChatMessage, action: MessageAction) => void;
  onOpenPowerDetail?: OpenPowerDetailHandler;
};

const MUSIC_COVER_PLACEHOLDER_URL = '/static/assets/music/music-cover-placeholder.png';

function handleLinkThumbnailLoadError(
  event: SyntheticEvent<HTMLImageElement>,
  messageId: ChatMessage['id'],
) {
  if (typeof messageId !== 'string' || !messageId.startsWith('music-')) return;

  const image = event.currentTarget;
  const placeholderUrl = new URL(MUSIC_COVER_PLACEHOLDER_URL, window.location.href).href;
  if (image.src === placeholderUrl) return;
  image.src = MUSIC_COVER_PLACEHOLDER_URL;
}

export function isGuideMessage(message: ChatMessage) {
  return typeof message.id === 'string' && message.id.startsWith('yui-guide-');
}

function ChatVideo({ url }: { url: string }) {
  const [failed, setFailed] = useState(false);
  const [attempt, setAttempt] = useState(0);
  if (failed) {
    return (
      <span role="status">
        {i18n('chat.videoUnavailable', 'Video expired or unsupported on this device.')}{' '}
        <button type="button" onClick={() => { setFailed(false); setAttempt(value => value + 1); }}>
          {i18n('chat.videoRetry', 'Retry')}
        </button>
      </span>
    );
  }
  return (
    <video key={attempt} controls playsInline preload="none" src={url}
      onError={() => setFailed(true)}
      onLoadedMetadata={event => {
        if (!event.currentTarget.videoWidth) setFailed(true);
      }}
      style={{ display: 'block', width: 360, maxWidth: '100%', maxHeight: '50vh', borderRadius: 8 }} />
  );
}

export default function MessageBlockView({
  block,
  message,
  isStreaming,
  onAction,
  onOpenPowerDetail,
  interactive = true,
  presentation = 'card',
}: MessageBlockViewProps) {
  if (block.type === 'proactive_recommendation') {
    return <ProactiveRecommendationBlock block={block} message={message} interactive={interactive} onAction={onAction} presentation={presentation} />;
  }
  if (block.type === 'music_recommendation') {
    return <MusicRecommendationBlock block={block} message={message} interactive={interactive} onAction={onAction} presentation={presentation} />;
  }
  if (block.type === 'nekopower_ask') {
    return (
      <NekoPowerAskBlock
        block={block}
        message={message}
        interactive={interactive}
        onAction={onAction}
        onOpenPowerDetail={onOpenPowerDetail}
        presentation={presentation}
      />
    );
  }
  if (block.type === 'task_outcome') {
    return (
      <TaskOutcomeBlock
        block={block}
        message={message}
        interactive={interactive}
        presentation={presentation}
        onOpenPowerDetail={onOpenPowerDetail}
      />
    );
  }
  if (block.type === 'html_card') {
    return interactive ? <HtmlCardBlock block={block} /> : <div className="message-block message-block-text">{block.summary}</div>;
  }

  if (block.type === 'text') {
    // 纯文本分支在最前面：文本节点直出，不经 SmartTextBlock / ReactMarkdown（§3.6.6，串门台词）
    if (block.plain_text) return <div className="message-block message-block-text message-block-text-plain">{block.text}</div>;
    return (
      <SmartTextBlock
        text={block.text}
        isStreaming={isStreaming}
        disableStreamingReveal={isGuideMessage(message)}
      />
    );
  }

  if (block.type === 'video') {
    if (!/^\/media\/video\/[a-f0-9]{64}$/.test(block.url)) return null;
    if (!interactive) return <span>[{i18n('chat.exportVideoLabel', 'Video')}]</span>;
    return <ChatVideo key={block.url} url={block.url} />;
  }

  if (block.type === 'image') {
    return <MessageImageBlock key={block.url} block={block} interactive={interactive} />;
  }

  if (block.type === 'sticker') {
    return <MessageStickerBlock key={`${block.stickerId}-${block.url}`} block={block} />;
  }

  if (block.type === 'audio_message') {
    return <AudioMessageBlockView block={block} interactive={interactive} />;
  }

  if (block.type === 'link') {
    const safeHref = normalizeExternalUrlHref(block.url);
    return (
      <a
        className="message-block message-block-link"
        href={safeHref || undefined}
        target={safeHref ? '_blank' : undefined}
        rel={safeHref ? 'noreferrer' : undefined}
        onClick={(event) => {
          event.preventDefault();
          openExternalUrl(block.url);
        }}
      >
        {block.thumbnailUrl ? (
          <div className="message-link-thumb">
            <img
              key={block.thumbnailUrl}
              src={block.thumbnailUrl}
              alt=""
              loading="lazy"
              onError={(event) => handleLinkThumbnailLoadError(event, message.id)}
            />
          </div>
        ) : null}
        <div className="message-link-copy">
          <div className="message-link-title">{block.title || block.url}</div>
          {block.description ? <div className="message-link-description">{block.description}</div> : null}
          <div className="message-link-url">{block.siteName || block.url}</div>
        </div>
      </a>
    );
  }

  if (block.type === 'status') {
    return (
      <div className={`message-block message-block-status tone-${block.tone || 'info'}`}>
        {block.text}
      </div>
    );
  }

  if (block.type === 'buttons') {
    return (
      <div className="message-block message-block-buttons">
        {block.buttons.map((action) => (
          <button
            key={action.id}
            className={`message-action-button variant-${action.variant || 'secondary'}`}
            type="button"
            disabled={action.disabled || !interactive}
            data-compact-hit-region={presentation === 'bubble' ? 'true' : undefined}
            data-compact-hit-region-id={presentation === 'bubble'
              ? `history:message-action:${message.id}:${action.id}`
              : undefined}
            data-compact-hit-region-kind={presentation === 'bubble' ? 'message-action' : undefined}
            data-compact-no-drag={presentation === 'bubble' ? 'true' : undefined}
            onClick={interactive ? () => onAction?.(message, action) : undefined}
          >
            {action.label}
          </button>
        ))}
      </div>
    );
  }

  return null;
}
