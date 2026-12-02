import { useEffect, useMemo, useRef } from 'react';
import { useChatScreenVisibility } from './ChatScreenVisibility';
import type { ChatMessage } from './message-schema';

type PreviewMessage = { key: string; text: string };

function getLatestReply(messages: ChatMessage[], isMessageHidden: (message: ChatMessage) => boolean): PreviewMessage | null {
  let key = '';
  let turnId = '';
  const parts: string[] = [];
  for (let index = messages.length - 1; index >= 0; index -= 1) {
    const message = messages[index];
    if (message.role === 'assistant' && message.id.startsWith('yui-guide-')) continue;
    if (key && (message.role === 'user' || (message.role === 'assistant' && message.turnId !== turnId))) break;
    if (message.role !== 'assistant' || isMessageHidden(message)) continue;
    const text = message.blocks
      .flatMap(block => block.type === 'text' ? [block.text] : [])
      .join('\n')
      .replace(/\[play_music:[^\]]*(\]|$)/g, '')
      .trim();
    if (!text) continue;
    if (!key) {
      turnId = message.turnId ?? '';
      key = turnId ? `turn:${turnId}` : `message:${message.id}`;
    }
    parts.push(text);
    if (!turnId) break;
  }
  return key ? { key, text: parts.reverse().join('\n') } : null;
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
