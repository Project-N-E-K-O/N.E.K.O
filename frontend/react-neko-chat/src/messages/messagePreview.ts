import { i18n } from '../i18n';
import type { ChatMessage, MessageBlock } from '../message-schema';
import {
  firstUiNoticeLine,
  hasUiNoticePrefix,
  renderUiNoticeParts,
  renderUiNoticePartsFallback,
} from './uiNotice';

export function hasRichCompanionPreviewBlock(message: ChatMessage): boolean {
  if (!Array.isArray(message.blocks)) return false;
  return message.blocks.some(
    (block) => block.type === 'task_outcome' || block.type === 'image' || block.type === 'sticker' || block.type === 'html_card',
  );
}

export function formatTaskOutcomePreviewText(
  block: Extract<MessageBlock, { type: 'task_outcome' }>,
): string {
  const statusMap: Record<typeof block.status, [string, string]> = {
    completed: ['agent.taskOutcome.statusCompleted', 'Completed'],
    failed: ['agent.taskOutcome.statusFailed', 'Failed'],
    blocked: ['agent.taskOutcome.statusBlocked', 'Blocked'],
    cancelled: ['agent.taskOutcome.statusCancelled', 'Cancelled'],
  };
  const [key, fallback] = statusMap[block.status];
  const statusLabel = i18n(key, fallback);
  const hasPrefix = hasUiNoticePrefix(block.uiNotice);
  const localizedNotice = firstUiNoticeLine(renderUiNoticeParts(block.uiNotice));
  const fallbackParts = localizedNotice ? renderUiNoticePartsFallback(block.uiNotice) : '';
  const fallbackLine = firstUiNoticeLine(fallbackParts);
  const firstRawHighlight = block.highlights?.find((item) => {
    const trimmed = item.trim();
    if (!trimmed) return false;
    if (localizedNotice) {
      if (trimmed === localizedNotice || trimmed === fallbackLine) return false;
      const cleanPrefix = trimmed.replace(/(?:…|\.{3})$/, '').trimEnd();
      if (cleanPrefix && fallbackParts && fallbackParts.startsWith(cleanPrefix)) return false;
    }
    return true;
  })?.trim() || '';
  const isFailureLike = block.status === 'failed' || block.status === 'blocked';
  const firstHighlight = hasPrefix && !isFailureLike
    ? (firstRawHighlight || localizedNotice)
    : (localizedNotice || firstRawHighlight);
  return [block.title.trim(), firstHighlight || statusLabel].filter(Boolean).join(' · ');
}

type CaptionPart = { held?: boolean } & (
  | { text: string; block?: undefined }
  | { block: 'code' | 'table' }
);

const writtenInChat = () => i18n('chat.writtenInChat', "It's in the chat");

/**
 * What is left of a message for the chat bar and the yarn ball: her words. Code blocks and tables are for
 * the open chat; a message that has nothing else says where it is. While it is still arriving, words may yet
 * follow, so it does not say that, and the end that may yet turn into either is left out as well (`held`, see
 * splitCaptionParts in app-chat-text-utils.ts).
 */
export function spokenWords(text: string, streaming = false): string {
  const split = (window as Window & {
    appChatTextUtils?: { splitCaptionParts?: (text: string) => CaptionPart[] };
  }).appChatTextUtils?.splitCaptionParts;
  if (typeof split !== 'function') return text.trim();
  const parts = split(text).filter((part) => !streaming || !part.held);
  const words = parts.map((part) => (part.block ? '\n\n' : part.text)).join('').replace(/\n\s*\n/g, '\n\n').trim();
  return words || (!streaming && parts.some((part) => part.block) ? writtenInChat() : '');
}

/**
 * A message may have several text blocks, and a turn several messages: that sentence is for one without any
 * words, and then once. Join both with this, the message first.
 */
export function joinPreview(texts: string[], separator: string): string {
  const said = texts.filter((text) => text.trim());
  const words = said.filter((text) => text !== writtenInChat());
  return (words.length ? words : said.slice(0, 1)).join(separator);
}

export function extractBlockPreviewParts(
  blocks: MessageBlock[],
  options: { includeStatusAndLink?: boolean; skipText?: boolean; streaming?: boolean } = {},
): string[] {
  const includeStatusAndLink = options.includeStatusAndLink === true;
  const skipText = options.skipText === true;
  return blocks.flatMap((block) => {
    switch (block.type) {
      case 'text':
        return skipText ? [] : [spokenWords(block.text, options.streaming)];
      case 'status':
        return includeStatusAndLink ? [block.text] : [];
      case 'link':
        return includeStatusAndLink ? [block.title || block.description || block.url] : [];
      case 'audio_message':
        return includeStatusAndLink ? [i18n('chat.audioHistoryMessage', 'Voice message')] : [];
      case 'task_outcome':
        return [formatTaskOutcomePreviewText(block)];
      case 'image':
        return [block.alt?.trim() || i18n('chat.imagePreviewLabel', '[Image]')];
      case 'sticker': {
        const stickerLabel = block.label?.trim();
        return [
          stickerLabel
            ? i18n('chat.stickerPreviewNamed', '[Sticker: {{label}}]', { label: stickerLabel })
            : i18n('chat.stickerPreviewLabel', '[Sticker]'),
        ];
      }
      case 'html_card':
        return [block.summary?.trim() || i18n('chat.cardPreviewLabel', '[Card]')];
      default:
        return [];
    }
  });
}
