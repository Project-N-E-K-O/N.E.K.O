import clsx from 'clsx';
import { memo, type ReactNode } from 'react';
import { i18n } from './i18n';
import MessageBlockView, { isGuideMessage } from './MessageBlockView';
import MessageReactions from './MessageReactions';
import TopicHintBubble, { isTopicHintMessage } from './TopicHintBubble';
import {
  type ChatMessage,
  type MessageAction,
  type MessageBlock,
} from './message-schema';

type MessageBubbleProps = {
  message: ChatMessage;
  isGroupedWithPrevious?: boolean;
  failedStatusLabel?: string;
  onAction?: (message: ChatMessage, action: MessageAction) => void;
  exposure?: ReactNode;
};

function getAvatarLabel(message: ChatMessage) {
  if (message.avatarLabel) return message.avatarLabel;
  return message.author.trim().slice(0, 1).toUpperCase() || '?';
}

function getBubbleClassName(message: ChatMessage) {
  return clsx('message-bubble', {
    'message-bubble-user': message.role === 'user',
    'message-bubble-system': message.role === 'system',
    'message-bubble-tool': message.role === 'tool',
    'message-bubble-assistant': message.role === 'assistant',
  });
}

function getRowClassName(message: ChatMessage) {
  return clsx('message-row', {
    'message-row-user': message.role === 'user',
    'message-row-system': message.role === 'system',
    'message-row-assistant': message.role === 'assistant' || message.role === 'tool',
  });
}

function getAvatarClassName(message: ChatMessage) {
  return clsx('avatar', {
    'avatar-user': message.role === 'user',
    'avatar-tool': message.role === 'tool',
    'avatar-assistant': message.role === 'assistant',
  });
}

// Prefer a stable business id over the array index so React can keep block
// state (e.g. a downloaded image or an in-flight card) attached to the same
// block while a message is re-rendered during streaming.
function getBlockKey(messageId: string, block: MessageBlock, index: number): string {
  switch (block.type) {
    case 'image':
      return `${messageId}:image:${block.url}`;
    case 'link':
      return `${messageId}:link:${block.url}`;
    case 'html_card':
      return `${messageId}:html_card:${block.cardId}`;
    case 'buttons':
      return `${messageId}:buttons:${block.buttons[0]?.id ?? index}`;
    case 'music_recommendation':
      return `${messageId}:music_recommendation:${block.recommendationId}`;
    case 'proactive_recommendation':
      return `${messageId}:proactive_recommendation:${block.recommendationId}`;
    case 'nekopower_ask':
      return `${messageId}:nekopower_ask:${block.taskId}:${block.questionId}`;
    case 'audio_message':
      return `${messageId}:audio_message:${block.audioUrl ?? index}`;
    case 'text':
    case 'status':
    case 'topic-hint':
      return `${messageId}:${block.type}:${index}`;
    default:
      return `${messageId}:${(block as { type: string }).type}:${index}`;
  }
}

// A business id is not guaranteed to be unique inside one message (two images
// with the same url, two cards with the same cardId...). Two blocks sharing a
// key make React drop one of them and remount the other, so disambiguate the
// repeats while keeping the id-based key as the common case.
function getBlockKeys(messageId: string, blocks: MessageBlock[]): string[] {
  const seen = new Map<string, number>();
  return blocks.map((block, index) => {
    const base = getBlockKey(messageId, block, index);
    const count = (seen.get(base) ?? 0) + 1;
    seen.set(base, count);
    return count === 1 ? base : `${base}#${count}`;
  });
}

function MessageBubble({
  message,
  isGroupedWithPrevious = false,
  failedStatusLabel = i18n('chat.messageFailed', 'Failed'),
  onAction,
  exposure,
}: MessageBubbleProps) {
  const blockKeys = getBlockKeys(message.id, message.blocks);
  const bubbleClassName = getBubbleClassName(message);
  const rowClassName = getRowClassName(message);
  const showAvatar = message.role !== 'system' && !isGroupedWithPrevious;
  const showMeta = message.role !== 'system' && !isGroupedWithPrevious;
  const showFailed = message.role !== 'system' && message.status === 'failed';

  if (isTopicHintMessage(message)) {
    return <TopicHintBubble message={message} />;
  }

  if (message.role === 'system') {
    return (
      <article
        className={rowClassName}
        data-message-id={message.id}
        data-message-role={message.role}
        data-guide-message={isGuideMessage(message) ? 'true' : undefined}
        data-message-sort-key={message.sortKey ?? ''}
      >
        <div className={clsx("system-chip", { "system-chip-card": message.blocks.some(block => block.type === "html_card" || block.type === "nekopower_ask" || block.type === "task_outcome") })}>
          <span className="system-chip-time">{message.time}</span>
          {message.author ? (
            // Where this came from. A plugin may phrase its text in the
            // character's voice, so without a source the reader cannot tell it
            // apart from something she actually said — and for blind pushes she
            // has no memory of it at all.
            <span className="system-chip-source">{message.author}</span>
          ) : null}
          <div className="system-chip-content">
            {message.blocks.map((block, index) => (
              <MessageBlockView
                key={blockKeys[index]}
                block={block}
                message={message}
                onAction={onAction}
              />
            ))}
          </div>
        </div>
      </article>
    );
  }

  const streaming = message.status === 'streaming';

  return (
    <article
      className={rowClassName}
      data-message-id={message.id}
      data-message-role={message.role}
      data-message-status={message.status || ''}
      data-guide-message={isGuideMessage(message) ? 'true' : undefined}
      data-message-sort-key={message.sortKey ?? ''}
    >
      {showAvatar ? (
        message.avatarUrl ? (
          <img className={`${getAvatarClassName(message)} avatar-image`} src={message.avatarUrl} alt={message.author} />
        ) : (
          <div className={getAvatarClassName(message)}>{getAvatarLabel(message)}</div>
        )
      ) : (
        <div className="avatar avatar-placeholder" aria-hidden="true" />
      )}

      <div className="message-stack">
        {(showMeta || showFailed) ? (
          <div className="message-meta">
            {showMeta ? <span className="message-author">{message.author}</span> : null}
            {showMeta ? <span className="message-time">{message.time}</span> : null}
            {showFailed ? <span className="message-delivery message-delivery-failed">{failedStatusLabel}</span> : null}
          </div>
        ) : null}
        <div className={bubbleClassName}>
          {message.blocks.map((block, index) => (
            <MessageBlockView
              key={blockKeys[index]}
              block={block}
              message={message}
              isStreaming={streaming}
              onAction={onAction}
            />
          ))}
          {exposure}
        </div>
        <MessageReactions message={message} />
        {message.actions && message.actions.length > 0 ? (
          <div className="message-inline-actions">
            {message.actions.map((action) => (
              <button
                key={action.id}
                className={`message-action-button variant-${action.variant || 'secondary'}`}
                type="button"
                disabled={action.disabled}
                onClick={() => onAction?.(message, action)}
              >
                {action.label}
              </button>
            ))}
          </div>
        ) : null}
      </div>
    </article>
  );
}

export default memo(MessageBubble);
