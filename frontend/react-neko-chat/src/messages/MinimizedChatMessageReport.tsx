import { useEffect, useMemo, useRef } from 'react';
import { useChatScreenVisibility } from './ChatScreenVisibility';
import { extractBlockPreviewParts, hasRichCompanionPreviewBlock, joinPreview, spokenWords } from './messagePreview';
import type { ChatMessage } from '../message-schema';

type PreviewMessage = { key: string; text: string };

function getMessagePreviewText(message: ChatMessage): string {
  const streaming = message.status === 'streaming';
  if (typeof message.spokenStreamText === 'string') {
    const spoken = spokenWords(message.spokenStreamText.replace(/\[play_music:[^\]]*(\]|$)/g, ''), streaming);
    const companionParts = extractBlockPreviewParts(message.blocks, { skipText: true })
      .map((part) => part.replace(/\[play_music:[^\]]*(\]|$)/g, '').trim())
      .filter(Boolean);
    return joinPreview([spoken, ...companionParts].filter(Boolean), '\n').trim();
  }
  return joinPreview(extractBlockPreviewParts(message.blocks, { streaming }), '\n')
    .replace(/\[play_music:[^\]]*(\]|$)/g, '')
    .trim();
}

function getLatestReply(messages: ChatMessage[], isMessageHidden: (message: ChatMessage) => boolean): PreviewMessage | null {
  let key = '';
  let turnId = '';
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
    if (!text) continue;
    if (!key) {
      turnId = message.turnId ?? '';
      key = turnId ? `turn:${turnId}` : `message:${message.id}`;
    }
    parts.push(text);
    if (!turnId) break;
  }
  return key ? { key, text: joinPreview(parts.reverse(), '\n') } : null;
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
