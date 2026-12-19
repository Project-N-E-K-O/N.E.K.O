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

export function extractBlockPreviewParts(
  blocks: MessageBlock[],
  options: { includeStatusAndLink?: boolean; skipText?: boolean } = {},
): string[] {
  const includeStatusAndLink = options.includeStatusAndLink === true;
  const skipText = options.skipText === true;
  return blocks.flatMap((block) => {
    switch (block.type) {
      case 'text':
        return skipText ? [] : [block.text];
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
