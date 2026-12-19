import { useState } from 'react';
import { i18n } from '../../i18n';
import { NekoIcon } from '../../ui/NekoIcon';
import MessageImageBlock from './MessageImageBlock';
import { usePowerDetailOpener, type OpenPowerDetailHandler } from '../PowerDetailContext';
import type { ChatMessage, PowerDetailRef, TaskOutcomeBlock as TaskOutcomeBlockData } from '../../message-schema';
import {
  firstUiNoticeLine,
  hasUiNoticePrefix,
  renderUiNoticeFallback,
  renderUiNoticeParts,
  renderUiNoticePartsFallback,
} from '../uiNotice';

const STATUS_META: Record<TaskOutcomeBlockData['status'], { key: string; fallback: string }> = {
  completed: { key: 'agent.taskOutcome.statusCompleted', fallback: 'Completed' },
  failed: { key: 'agent.taskOutcome.statusFailed', fallback: 'Failed' },
  blocked: { key: 'agent.taskOutcome.statusBlocked', fallback: 'Blocked' },
  cancelled: { key: 'agent.taskOutcome.statusCancelled', fallback: 'Cancelled' },
};

const SAFE_IMAGE_MIMES = new Set([
  'image/png',
  'image/jpeg',
  'image/jpg',
  'image/webp',
  'image/gif',
  'image/bmp',
  'image/avif',
]);

function isImageArtifact(artifact: { url: string; mime?: string }): boolean {
  if (!artifact.mime) return false;
  const baseMime = artifact.mime.split(';')[0].trim().toLowerCase();
  return SAFE_IMAGE_MIMES.has(baseMime);
}

function clampErrorPreview(raw: string): string {
  const lines = raw.replace(/\r\n/g, '\n').split('\n');
  if (lines.length <= 5) return lines.join('\n').trim();
  return `${lines.slice(0, 5).join('\n').trim()}\n…`;
}

export default function TaskOutcomeBlock({
  block,
  message,
  interactive = true,
  presentation = 'card',
  onOpenPowerDetail,
}: {
  block: TaskOutcomeBlockData;
  message: ChatMessage;
  interactive?: boolean;
  presentation?: 'card' | 'bubble';
  onOpenPowerDetail?: OpenPowerDetailHandler;
}) {
  const [errorOpen, setErrorOpen] = useState(false);
  const openPowerDetail = usePowerDetailOpener(onOpenPowerDetail);
  const statusInfo = STATUS_META[block.status];
  const statusLabel = i18n(statusInfo.key, statusInfo.fallback);
  const compact = presentation === 'bubble';
  const hit = (suffix: string) => (compact ? {
    'data-compact-hit-region': 'true',
    'data-compact-hit-region-id': `task-outcome:${message.id}:${block.commissionId}:${suffix}`,
    'data-compact-hit-region-kind': 'message-action',
    'data-compact-no-drag': 'true',
  } : {});

  const hasPrefix = hasUiNoticePrefix(block.uiNotice);
  const noticeParts = renderUiNoticeParts(block.uiNotice);
  const noticeLine = firstUiNoticeLine(noticeParts);
  const rawHighlights = block.highlights ?? [];
  const isFailureLike = block.status === 'failed' || block.status === 'blocked';
  let highlights: string[];
  if (noticeLine) {
    const fallbackParts = renderUiNoticePartsFallback(block.uiNotice);
    const fallbackPartsLine = firstUiNoticeLine(fallbackParts);
    const fallbackFull = renderUiNoticeFallback(block.uiNotice);
    const fallbackFullLine = firstUiNoticeLine(fallbackFull);
    const extraHighlights = rawHighlights.filter((item) => {
      const trimmed = item.trim();
      if (!trimmed || trimmed === noticeLine || trimmed === fallbackPartsLine) return false;
      if (!hasPrefix && trimmed === fallbackFullLine) return false;
      const cleanPrefix = trimmed.replace(/(?:…|\.{3})$/, '').trimEnd();
      if (cleanPrefix && fallbackParts && fallbackParts.startsWith(cleanPrefix)) return false;
      if (!hasPrefix && cleanPrefix && fallbackFull && fallbackFull.startsWith(cleanPrefix)) return false;
      return true;
    });
    highlights = hasPrefix && !isFailureLike && extraHighlights.length > 0
      ? [...extraHighlights.slice(0, 2), noticeLine]
      : [noticeLine, ...extraHighlights].slice(0, 3);
  } else {
    highlights = rawHighlights.slice(0, 3);
  }
  const artifacts = (block.artifacts ?? []).slice(0, 4);
  const rawError = (block.errorPreview || '').trim();
  let errorPreviewSource = '';
  if (isFailureLike && noticeParts) {
    const fallbackParts = renderUiNoticePartsFallback(block.uiNotice);
    const fallbackFull = renderUiNoticeFallback(block.uiNotice);
    const cleanRawErr = rawError.replace(/(?:…|\.{3})$/, '').trimEnd();
    const rawIsRedundant = !rawError
      || rawError === noticeParts
      || (Boolean(fallbackParts) && (rawError === fallbackParts || (Boolean(cleanRawErr) && fallbackParts.startsWith(cleanRawErr))))
      || (Boolean(fallbackFull) && (rawError === fallbackFull || (Boolean(cleanRawErr) && fallbackFull.startsWith(cleanRawErr))));
    errorPreviewSource = rawIsRedundant ? noticeParts : `${noticeParts}\n\n${rawError}`;
  } else if (rawError) {
    errorPreviewSource = rawError;
  }
  const errorPreview = errorPreviewSource ? clampErrorPreview(errorPreviewSource) : '';
  const levelToShow = block.familiar?.leveled
    ? (block.familiar.reached ?? block.familiar.level)
    : block.familiar?.level;

  const openDetail = (tabOverride?: PowerDetailRef['tab']) => {
    if (!interactive || !openPowerDetail) return;
    const needsCommissionPage = (tabOverride === 'trace' || tabOverride === 'artifacts') && Boolean(block.commissionId);
    if (needsCommissionPage && block.detailRef.page !== 'commission') {
      const targetRef: PowerDetailRef = {
        page: 'commission',
        commission: block.commissionId,
        ...(block.detailRef.familiar ? { familiar: block.detailRef.familiar } : {}),
        ...(block.detailRef.project ? { project: block.detailRef.project } : {}),
        tab: tabOverride,
      };
      openPowerDetail(targetRef);
      return;
    }
    const baseRef: PowerDetailRef = block.detailRef.page === 'commission' && !block.detailRef.commission
      ? { ...block.detailRef, commission: block.commissionId }
      : block.detailRef;
    const targetRef: PowerDetailRef = tabOverride
      ? { ...baseRef, tab: tabOverride }
      : baseRef;
    openPowerDetail(targetRef);
  };

  const detailButtonLabel = block.status === 'failed'
    ? i18n('agent.taskOutcome.openErrorLog', 'View full log')
    : i18n('agent.taskOutcome.openDetail', 'View familiar details');
  const defaultDetailTab: PowerDetailRef['tab'] | undefined = block.status === 'failed' ? 'trace' : undefined;

  return (
    <section
      className={`message-block task-outcome task-outcome-${presentation} is-${block.status}`}
      data-task-outcome={block.commissionId}
      data-task-outcome-status={block.status}
      data-compact-no-drag="true"
    >
      <header className="task-outcome-head">
        {block.familiar ? (
          <span className="task-outcome-familiar">
            <span className="task-outcome-familiar-name">{block.familiar.title}</span>
            {block.familiar.preset ? (
              <span className="task-outcome-familiar-preset">{block.familiar.preset}</span>
            ) : null}
            {typeof levelToShow === 'number' ? (
              <span className={`task-outcome-level${block.familiar.leveled ? ' is-leveled' : ''}`}>
                {block.familiar.leveled
                  ? i18n('agent.taskOutcome.leveledUp', 'Lv.{{level}} ↑', { level: String(levelToShow) })
                  : `Lv.${levelToShow}`}
              </span>
            ) : null}
          </span>
        ) : null}
        <span className={`task-outcome-status is-${block.status}`}>{statusLabel}</span>
      </header>

      <div className="task-outcome-title">{block.title}</div>

      {highlights.length > 0 ? (
        <ul className="task-outcome-highlights">
          {highlights.map((item, index) => (
            <li key={`${index}-${item}`} className="task-outcome-chip">{item}</li>
          ))}
        </ul>
      ) : null}

      {artifacts.length > 0 ? (
        <div className="task-outcome-artifacts">
          {artifacts.map((artifact, index) => (
            isImageArtifact(artifact) ? (
              <div key={`${artifact.url}-${index}`} className="task-outcome-artifact-image">
                <MessageImageBlock
                  block={{ type: 'image', url: artifact.url, alt: artifact.caption || block.title }}
                  interactive={interactive}
                />
                {artifact.caption ? (
                  <div className="task-outcome-artifact-caption">{artifact.caption}</div>
                ) : null}
              </div>
            ) : (
              <button
                key={`${artifact.url}-${index}`}
                type="button"
                className="task-outcome-artifact-file has-trailing-icon"
                disabled={!interactive || !openPowerDetail}
                data-compact-history-ignore-selection="true"
                {...hit(`artifact-${index}`)}
                onClick={() => openDetail('artifacts')}
              >
                <span>{artifact.caption || artifact.url}</span>
                <NekoIcon name="external" className="chat-trailing-icon" />
              </button>
            )
          ))}
        </div>
      ) : null}

      {errorPreview ? (
        <div className="task-outcome-error">
          <button
            type="button"
            className="task-outcome-error-toggle"
            aria-expanded={errorOpen}
            data-task-outcome-error-toggle="true"
            data-compact-history-ignore-selection="true"
            {...hit('error-toggle')}
            onClick={() => setErrorOpen((open) => !open)}
          >
            {errorOpen
              ? i18n('agent.taskOutcome.hideError', 'Hide error')
              : i18n('agent.taskOutcome.showError', 'Show error preview')}
          </button>
          {errorOpen ? (
            <pre className="task-outcome-error-body" data-task-outcome-error-body="true">{errorPreview}</pre>
          ) : null}
        </div>
      ) : null}

      <footer className="task-outcome-footer">
        <button
          type="button"
          className="task-outcome-detail-button has-trailing-icon"
          disabled={!interactive || !openPowerDetail}
          data-task-outcome-open-detail="true"
          data-compact-history-ignore-selection="true"
          {...hit('open-detail')}
          onClick={() => openDetail(defaultDetailTab)}
        >
          <span>{detailButtonLabel}</span>
          <NekoIcon name="external" className="chat-trailing-icon" />
        </button>
      </footer>
    </section>
  );
}
