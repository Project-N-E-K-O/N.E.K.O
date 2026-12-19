import { i18n } from '../i18n';
import type { UiNoticeNode } from '../message-schema';

const MISSING_UI_NOTICE_SENTINEL = '__NEKO_UI_NOTICE_MISSING__';

function renderUiNoticePart(part: string | UiNoticeNode | unknown, depth = 0): string {
  if (depth > 8) return '';
  if (typeof part === 'string') return part;
  if (!part || typeof part !== 'object' || Array.isArray(part)) return '';
  const node = part as UiNoticeNode;
  if (Array.isArray(node.parts)) {
    const joiner = typeof node.joiner === 'string' ? node.joiner : '';
    return node.parts.map((child) => renderUiNoticePart(child, depth + 1)).join(joiner);
  }
  if (typeof node.key === 'string' && node.key.trim()) {
    const key = node.key.trim();
    const rawParams = node.params && typeof node.params === 'object' && !Array.isArray(node.params)
      ? node.params
      : null;
    let resolved: Record<string, string> | undefined;
    if (rawParams) {
      resolved = {};
      for (const [k, v] of Object.entries(rawParams)) {
        if (v === null || v === undefined) {
          resolved[k] = '';
        } else if (typeof v === 'object') {
          resolved[k] = renderUiNoticePart(v, depth + 1);
        } else {
          resolved[k] = String(v);
        }
      }
    }
    const translated = i18n(key, MISSING_UI_NOTICE_SENTINEL, resolved);
    if (translated && translated !== MISSING_UI_NOTICE_SENTINEL) {
      return translated;
    }
    return typeof node.fallback === 'string' ? node.fallback : '';
  }
  return typeof node.fallback === 'string' ? node.fallback : '';
}

function renderUiNoticeFallbackPart(part: string | UiNoticeNode | unknown, depth = 0): string {
  if (depth > 8) return '';
  if (typeof part === 'string') return part;
  if (!part || typeof part !== 'object' || Array.isArray(part)) return '';
  const node = part as UiNoticeNode;
  if (Array.isArray(node.parts)) {
    const joiner = typeof node.joiner === 'string' ? node.joiner : '';
    return node.parts.map((child) => renderUiNoticeFallbackPart(child, depth + 1)).join(joiner);
  }
  return typeof node.fallback === 'string' ? node.fallback : '';
}

/** Whether the notice carries (or carried) a separate report prefix ahead of structured parts. */
export function hasUiNoticePrefix(notice: UiNoticeNode | null | undefined): boolean {
  if (!notice || typeof notice !== 'object') return false;
  return notice.has_prefix === true
    || (typeof notice.prefix_text === 'string' && Boolean(notice.prefix_text.trim()));
}

/** Render only the structured localized parts of a `ui_notice` (omitting any report `prefix_text`). */
export function renderUiNoticeParts(notice: UiNoticeNode | null | undefined): string {
  if (!notice || typeof notice !== 'object') return '';
  const body = Array.isArray(notice.parts)
    ? notice.parts.map((child) => renderUiNoticePart(child, 1)).join('')
    : renderUiNoticePart(notice, 0);
  return body.trim();
}

/** Return only the untranslated fallback string of a `ui_notice`'s structured parts. */
export function renderUiNoticePartsFallback(notice: UiNoticeNode | null | undefined): string {
  if (!notice || typeof notice !== 'object') return '';
  const body = Array.isArray(notice.parts)
    ? notice.parts.map((child) => renderUiNoticeFallbackPart(child, 1)).join('')
    : renderUiNoticeFallbackPart(notice, 0);
  return body.trim();
}

/**
 * Render a backend structured `ui_notice` (`{ parts, prefix_text?, joiner? }`)
 * into the active frontend UI language via `i18n`, falling back to the node's
 * English fallback text when a locale key is absent.
 */
export function renderUiNotice(notice: UiNoticeNode | null | undefined): string {
  if (!notice || typeof notice !== 'object') return '';
  const body = renderUiNoticeParts(notice);
  const prefix = typeof notice.prefix_text === 'string' ? notice.prefix_text : '';
  const joiner = typeof notice.joiner === 'string' ? notice.joiner : '\n\n';
  const combined = prefix && body ? `${prefix}${joiner}${body}` : (body || prefix);
  return combined.trim();
}

/** Return the untranslated fallback string embedded in a `ui_notice`. */
export function renderUiNoticeFallback(notice: UiNoticeNode | null | undefined): string {
  if (!notice || typeof notice !== 'object') return '';
  const body = renderUiNoticePartsFallback(notice);
  const prefix = typeof notice.prefix_text === 'string' ? notice.prefix_text : '';
  const joiner = typeof notice.joiner === 'string' ? notice.joiner : '\n\n';
  const combined = prefix && body ? `${prefix}${joiner}${body}` : (body || prefix);
  return combined.trim();
}

/** First non-empty line of a rendered `ui_notice`, suitable for compact badges/chips. */
export function firstUiNoticeLine(rendered: string): string {
  if (!rendered) return '';
  return rendered.split('\n').map((s) => s.trim()).find(Boolean) || rendered.trim();
}
