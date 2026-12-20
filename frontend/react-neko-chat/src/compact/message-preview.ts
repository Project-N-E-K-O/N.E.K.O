import { extractBlockPreviewParts, hasRichCompanionPreviewBlock, joinPreview, spokenWords } from '../messages/messagePreview';
import { type CaptionPause, normalizeCompactCaptionText } from '../chat-store';
import type { ChatMessage } from '../message-schema';

const COMPACT_SPEECH_TURN_MERGE_WINDOW_MS = 12000;

// 「是不是同一轮」：同一轮在字幕预览和消息预览里 turnStartId 前缀不同（compact-caption: / assistant-turn:），
// 优先比原始的 turnId，没有才退回 turnStartId
export function getCompactPreviewTurnKey(preview: { turnId?: string; turnStartId?: string } | null | undefined): string {
  return preview?.turnId || preview?.turnStartId || '';
}

export type CompactMessagePreview = {
  messageId: string;
  // Stable identity of the whole merged turn: the id of the earliest message
  // folded into this preview. Unchanged as more bubbles stream into the same
  // turn (messageId re-keys to the latest bubble, this does not), and changes
  // when a genuinely new turn begins. Used to tell an appended bubble from a
  // new turn without relying on text-prefix matching.
  turnStartId: string;
  turnId?: string;
  author: string;
  text: string;
  fullText: string;
  isStreaming: boolean;
  isAssistant: boolean;
  isGuide: boolean;
  isRichCompanion?: boolean;
  pauses?: readonly CaptionPause[];
};

export const normalizeCompactPreviewText = normalizeCompactCaptionText;

function getMessageBlockPreviewText(message: ChatMessage): string {
  const streaming = message.status === 'streaming';
  if (typeof message.spokenStreamText === 'string') {
    const spoken = spokenWords(message.spokenStreamText.replace(/\[play_music:[^\]]*(\]|$)/g, ''), streaming);
    const companionParts = Array.isArray(message.blocks)
      ? extractBlockPreviewParts(message.blocks, { skipText: true })
          .map((part) => part.replace(/\[play_music:[^\]]*(\]|$)/g, '').trim())
          .filter(Boolean)
      : [];
    return normalizeCompactPreviewText(joinPreview([spoken, ...companionParts].filter(Boolean), ' '));
  }
  if (!Array.isArray(message.blocks)) {
    return '';
  }

  const text = joinPreview(extractBlockPreviewParts(message.blocks, { includeStatusAndLink: true, streaming }), ' ');

  return normalizeCompactPreviewText(text);
}

function isGuideMessageId(id: unknown): boolean {
  return typeof id === 'string' && id.startsWith('yui-guide-');
}

export function getCompactMessagePreview(messages: ChatMessage[]): CompactMessagePreview | null {
  let latestStreamingAssistantIndex = -1;
  for (let index = messages.length - 1; index >= 0; index -= 1) {
    const message = messages[index];
    if (
      message?.role === 'assistant'
      && message.status === 'streaming'
      && getMessageBlockPreviewText(message)
    ) {
      latestStreamingAssistantIndex = index;
      break;
    }
  }

  if (latestStreamingAssistantIndex >= 0) {
    const turnTexts: string[] = [];
    let turnAuthor = '';
    const latestStreamingMessage = messages[latestStreamingAssistantIndex];
    const latestStreamingTurnId = latestStreamingMessage?.turnId;
    const turnMessageId = String(latestStreamingMessage?.id || 'assistant-streaming');
    const latestStreamingIsGuide = isGuideMessageId(turnMessageId);
    // Walks backward to the earliest merged bubble, so the last assignment in
    // the loop is the turn's anchor id.
    let turnStartId = latestStreamingTurnId ? `assistant-turn:${latestStreamingTurnId}` : turnMessageId;
    let previousIncludedCreatedAt = typeof latestStreamingMessage?.createdAt === 'number'
      && Number.isFinite(latestStreamingMessage.createdAt)
      ? latestStreamingMessage.createdAt
      : null;
    const turnMessages: ChatMessage[] = [];
    for (let index = latestStreamingAssistantIndex; index >= 0; index -= 1) {
      const message = messages[index];
      if (!message) continue;
      if (message.role !== 'assistant') {
        break;
      }
      if (
        index !== latestStreamingAssistantIndex
        && (
          (latestStreamingTurnId && message.turnId !== latestStreamingTurnId)
          || latestStreamingIsGuide
          || isGuideMessageId(message.id)
        )
      ) {
        break;
      }
      if (index !== latestStreamingAssistantIndex && message.status !== 'streaming') {
        const createdAt = typeof message.createdAt === 'number' && Number.isFinite(message.createdAt)
          ? message.createdAt
          : null;
        if (!latestStreamingTurnId && (
          previousIncludedCreatedAt === null
          || createdAt === null
          || Math.abs(previousIncludedCreatedAt - createdAt) > COMPACT_SPEECH_TURN_MERGE_WINDOW_MS
        )) {
          break;
        }
        previousIncludedCreatedAt = createdAt;
      }
      // Anchor the turn to every message folded in, before the empty-text skip.
      // A bubble can be momentarily text-less (still streaming, image-only) then
      // gain text; if the anchor only moved on text-bearing bubbles it would
      // drift to a later bubble and back, re-keying the same turn as a new one
      // and replaying the caption.
      if (!latestStreamingTurnId) {
        turnStartId = String(message.id || turnMessageId);
      }
      turnMessages.unshift(message);
    }
    for (const message of turnMessages) {
      const text = getMessageBlockPreviewText(message);
      if (!text) continue;
      turnTexts.push(text);
      turnAuthor = message.author || turnAuthor;
    }
    const turnText = normalizeCompactPreviewText(joinPreview(turnTexts, ' '));
    if (turnText) {
      return {
        messageId: turnMessageId || 'assistant-streaming',
        turnStartId,
        turnId: latestStreamingTurnId,
        author: turnAuthor,
        text: turnText,
        fullText: turnText,
        isStreaming: true,
        isAssistant: true,
        isGuide: latestStreamingIsGuide,
      };
    }
  }

  for (let index = messages.length - 1; index >= 0; index -= 1) {
    const latest = messages[index];
    if (!latest || isGuideMessageId(latest.id)) continue;
    if (latest.blocks.length === 1 && latest.blocks[0]?.type === 'topic-hint') continue;
    if ((latest.role === 'assistant' || latest.role === 'system') && hasRichCompanionPreviewBlock(latest)) {
      const summaryText = getMessageBlockPreviewText(latest);
      if (summaryText) {
        const messageId = String(latest.id || 'companion-preview');
        return {
          messageId,
          turnStartId: latest.turnId ? `assistant-turn:${latest.turnId}` : messageId,
          turnId: latest.turnId,
          author: latest.author || '',
          text: summaryText,
          fullText: summaryText,
          isStreaming: false,
          isAssistant: latest.role === 'assistant',
          isGuide: false,
          isRichCompanion: true,
        };
      }
    }
    break;
  }

  return null;
}
