import { useMemo, type ReactNode } from 'react';
import ExportHistoryPanel from '../../messages/ExportHistoryPanel';
import { i18n } from '../../i18n';
import type { ChatMessage, MessageAction, TheaterPresentation } from '../../message-schema';
import type { CompactHistoryResize } from './useCompactHistoryResize';
import type { CompactHistory } from './useCompactHistory';

function formatTheaterBlockText(
  type: 'player_action' | 'narration' | 'dialogue' | 'ending',
  text: string,
  displayKind?: 'action' | 'scene',
): string {
  const normalized = text.trim();
  if (type !== 'narration' || displayKind !== 'action' || !normalized) return normalized;
  // 旧记录可能已经自带括号；展示层只补一层，不能改写服务端保存的原始正文。
  const alreadyWrapped = (
    (normalized.startsWith('（') && normalized.endsWith('）'))
    || (normalized.startsWith('(') && normalized.endsWith(')'))
  );
  return alreadyWrapped ? normalized : `（${normalized}）`;
}

type CompactInlineExportHistoryProps = {
  history: CompactHistory;
  resize: Partial<CompactHistoryResize>;
  messages: ChatMessage[];
  assistantName: string;
  failedStatusLabel: string;
  composerDisabled: boolean;
  compactCollapsing: boolean;
  theaterPresentation: TheaterPresentation;
  theaterReplyPending: boolean;
  focusThinking: boolean;
  onMessageAction?: (message: ChatMessage, action: MessageAction) => void;
  onTheaterEnd?: () => void;
  children: ReactNode;
};

export function CompactInlineExportHistory({
  history,
  resize,
  messages,
  assistantName,
  failedStatusLabel,
  composerDisabled,
  compactCollapsing,
  theaterPresentation,
  theaterReplyPending,
  focusThinking,
  onMessageAction,
  onTheaterEnd,
  children,
}: CompactInlineExportHistoryProps) {
  const {
    compactExportHistoryOpen,
    compactExportHistoryMounted,
    compactExportHistoryClosingMessages,
    compactExportHistoryToggleLabel,
    handleCompactHistoryVisibilityPress,
    handleCompactHistoryVisibilityPointerCancel,
    handleCompactHistoryVisibilityClick,
  } = history;
  const theaterActive = theaterPresentation.active === true;

  const theaterHistoryMessages = useMemo<ChatMessage[]>(() => (
    (theaterPresentation.history ?? []).map((entry, index) => ({
      id: `theater:${entry.id}`,
      role: entry.type === 'player_action' ? 'user' : entry.type === 'dialogue' ? 'assistant' : 'system',
      author: entry.author || (entry.type === 'player_action'
        ? i18n('theater.player', 'Player')
        : entry.type === 'dialogue'
          ? (assistantName || 'Neko')
          : i18n('theater.narration', 'Narration')),
      time: '',
      status: entry.status,
      createdAt: index,
      blocks: [{
        type: 'text',
        text: formatTheaterBlockText(entry.type, entry.text, entry.displayKind),
      }],
    }))
  ), [assistantName, theaterPresentation.history]);
  const compactExportHistoryMessages = theaterActive
    ? theaterHistoryMessages
    : compactExportHistoryOpen
      ? messages
      : (compactExportHistoryClosingMessages || messages);
  return (
    <>
      {compactExportHistoryMounted ? (
        <ExportHistoryPanel
          {...history.panelProps}
          {...resize}
          messages={compactExportHistoryMessages}
          mode={theaterActive ? 'theater' : 'chat'}
          theaterTitle={theaterPresentation.storyTitle}
          theaterEnded={theaterPresentation.sessionEnded === true}
          theaterError={theaterPresentation.errorMessage}
          onTheaterEnd={onTheaterEnd}
          // 选项被迫在上方时，历史整体让到选项上面（--compact-choice-above-reserve），不再被选项盖住
          choiceLayerAbove={false}
          visibilityState={compactExportHistoryOpen ? 'open' : 'closing'}
          thinking={theaterActive ? theaterReplyPending : focusThinking}
          thinkingLabel={theaterActive ? i18n('theater.waitingReply', 'Preparing the next reply…') : undefined}
          failedStatusLabel={failedStatusLabel}
          onAction={onMessageAction}
        />
      ) : children}
      <button
        className={`compact-history-visibility-handle${compactExportHistoryOpen ? ' is-open' : ''}${compactCollapsing ? ' is-collapsing' : ''}`}
        type="button"
        aria-label={compactExportHistoryToggleLabel}
        aria-expanded={compactExportHistoryOpen}
        data-neko-tooltip={compactExportHistoryToggleLabel}
        disabled={composerDisabled || theaterActive}
        data-compact-geometry-owner="surface"
        data-compact-geometry-item="historyHandle"
        data-compact-no-drag="true"
        data-compact-history-open={compactExportHistoryOpen ? 'true' : 'false'}
        onPointerDown={handleCompactHistoryVisibilityPress}
        onPointerCancel={handleCompactHistoryVisibilityPointerCancel}
        onClick={handleCompactHistoryVisibilityClick}
      >
        <span className="compact-history-visibility-handle-seg compact-history-visibility-handle-seg-left" aria-hidden="true" />
        <span className="compact-history-visibility-handle-seg compact-history-visibility-handle-seg-right" aria-hidden="true" />
      </button>
    </>
  );
}
