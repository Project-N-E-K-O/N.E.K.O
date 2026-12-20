import { useEffect, useMemo, useRef } from 'react';
import { useChatScreenVisibility } from './ChatScreenVisibility';
import { extractBlockPreviewParts, hasRichCompanionPreviewBlock, leavesBlocksOut, spokenWords } from './messagePreview';
import { i18n } from '../i18n';
import type { ChatMessage } from '../message-schema';

type PreviewMessage = { key: string; text: string };

function getMessagePreviewText(message: ChatMessage): string {
  const streaming = message.status === 'streaming';
  if (typeof message.spokenStreamText === 'string') {
    const spoken = spokenWords(message.spokenStreamText.replace(/\[play_music:[^\]]*(\]|$)/g, ''), streaming);
    const companionParts = extractBlockPreviewParts(message.blocks, { skipText: true })
      .map((part) => part.replace(/\[play_music:[^\]]*(\]|$)/g, '').trim())
      .filter(Boolean);
    return [spoken, ...companionParts].filter(Boolean).join('\n').trim();
  }
  return extractBlockPreviewParts(message.blocks, { streaming })
    .filter((part) => part.trim())
    .join('\n')
    .replace(/\[play_music:[^\]]*(\]|$)/g, '')
    .trim();
}

function getLatestReply(messages: ChatMessage[], isMessageHidden: (message: ChatMessage) => boolean): PreviewMessage | null {
  let key = '';
  let turnId = '';
  let onlyInChat = false;
  const parts: string[] = [];
  for (let index = messages.length - 1; index >= 0; index -= 1) {
    const message = messages[index];
    if (message.role === 'assistant' && message.id.startsWith('yui-guide-')) continue;
    if (key && (message.role === 'user' || (message.role === 'assistant' && message.turnId !== turnId))) break;
    if (isMessageHidden(message)) continue;
    if (message.role === 'system') {
      if (!key && hasRichCompanionPreviewBlock(message)) {
        const systemText = getMessagePreviewText(message);
        if (systemText) {
          return { key: `message:${message.id}`, text: systemText };
        }
      }
      continue;
    }
    if (message.role !== 'assistant') continue;
    const text = getMessagePreviewText(message);
    // A reply without words is the latest one all the same, while it is still arriving or because it is code or
    // a table: an older turn must not stand in for it.
    const written = !text && message.status !== 'streaming' && leavesBlocksOut(message);
    if (!text && !written && message.status !== 'streaming') continue;
    onlyInChat ||= written;
    if (!key) {
      turnId = message.turnId ?? '';
      key = turnId ? `turn:${turnId}` : `message:${message.id}`;
    }
    if (text) parts.push(text);
    if (!turnId) break;
  }
  // A turn without any words says where the rest is; one that is still arriving may yet have some.
  if (!parts.length && onlyInChat) parts.push(i18n('chat.writtenInChat', "It's in the chat"));
  return parts.length ? { key, text: parts.reverse().join('\n') } : null;
}

export function MinimizedChatMessageReport({ messages, onChange }: {
  messages: ChatMessage[];
  onChange?: (message: PreviewMessage | null) => void;
}) {
  const { isMessageHidden } = useChatScreenVisibility();
  const preview = useMemo(() => getLatestReply(messages, isMessageHidden), [messages, isMessageHidden]);
  const reported = useRef<PreviewMessage | null | undefined>(undefined);
  useEffect(() => {
    if (!onChange) return;
    const previous = reported.current;
    if (previous !== undefined && previous?.key === preview?.key && previous?.text === preview?.text) return;
    reported.current = preview;
    onChange(preview);
  }, [onChange, preview]);
  return null;
}
