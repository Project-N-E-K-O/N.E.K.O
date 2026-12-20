import { useEffect, useRef, useState } from 'react';
import type { HtmlCard } from '../../message-schema';
import { openExternalUrl } from '../../browser/openExternal';
import { i18n } from '../../i18n';
import { getCardErrorMessage } from './htmlCardErrors';

// Installed plugins supply HTML/CSS, not executable page scripts. The parent
// owns DOM listeners; do not add allow-scripts to this iframe.
const DOCUMENT = '<!doctype html><html><head><meta charset="utf-8"><meta http-equiv="Content-Security-Policy" content="script-src \'none\'; object-src \'none\'; frame-src \'none\'; form-action \'none\'"></head><body></body></html>';

// An entry without a timeout of its own may run for 300 s. The proxy in
// main_routers/plugin_card_router.py waits 310 s and this card 315 s, so the
// entry's own answer arrives first.
const CARD_ACTION_TIMEOUT_MS = 315000;

type PendingAction = {
  binding: string;
  controller: AbortController;
  timeout: number;
};

type CardActionResponse = {
  response: Response;
  payload: unknown;
};

function csrfErrorCode(payload: unknown): string {
  if (!payload || typeof payload !== 'object') return '';
  const record = payload as Record<string, unknown>;
  if (typeof record.error_code === 'string') return record.error_code;
  const detail = record.detail;
  if (detail && typeof detail === 'object' && typeof (detail as Record<string, unknown>).error_code === 'string') {
    return (detail as Record<string, unknown>).error_code as string;
  }
  return '';
}

async function requestCardAction(
  url: string,
  init: RequestInit,
  retry = false,
): Promise<CardActionResponse> {
  const security = window.nekoLocalMutationSecurity;
  const mutationHeaders = security?.getMutationHeaders
    ? await security.getMutationHeaders()
    : {};
  const response = await fetch(url, {
    ...init,
    headers: { ...(init.headers || {}), ...mutationHeaders },
  });
  let payload: unknown = {};
  try {
    payload = await response.json();
  } catch {
    // Preserve the response status when the server sends a non-JSON failure.
  }
  if (
    !retry
    && response.status === 403
    && csrfErrorCode(payload) === 'csrf_validation_failed'
    && security?.refreshToken
  ) {
    await security.refreshToken();
    return requestCardAction(url, init, true);
  }
  return { response, payload };
}

// One observer for all mounted cards. Only theme changes schedule work; no
// subtree observation, polling or per-card observer. The transition ending also
// needs a sync so we do not retain an intermediate computed text color.
const themeListeners = new Set<() => void>();
let themeObserver: MutationObserver | null = null;
let themeFrame: number | null = null;
function subscribeCardTheme(listener: () => void) {
  themeListeners.add(listener);
  if (!themeObserver) {
    const root = document.documentElement;
    const signature = () => `${root.getAttribute('data-theme')}|${root.getAttribute('data-nk-palette')}|${root.classList.contains('theme-transitioning')}`;
    let previous = signature();
    themeObserver = new MutationObserver(() => {
      const next = signature();
      if (next === previous) return;
      previous = next;
      if (themeFrame !== null) return;
      themeFrame = window.requestAnimationFrame(() => {
        themeFrame = null;
        themeListeners.forEach(sync => sync());
      });
    });
    themeObserver.observe(root, { attributes: true, attributeFilter: ['data-theme', 'data-nk-palette', 'class'] });
  }
  return () => {
    themeListeners.delete(listener);
    if (!themeListeners.size) {
      themeObserver?.disconnect();
      themeObserver = null;
      if (themeFrame !== null) window.cancelAnimationFrame(themeFrame);
      themeFrame = null;
    }
  };
}

export default function HtmlCardBlock({ block }: { block: HtmlCard }) {
  const frameRef = useRef<HTMLIFrameElement>(null);
  const updateRef = useRef<((card: HtmlCard) => void) | null>(null);
  const [feedback, setFeedback] = useState('');
  const identity = JSON.stringify([block.pluginId, block.cardId, block.targetLanlan, block.presentation || 'chat']);
  // Schema parsing recreates objects on every chat update. Compare content,
  // and keep request lifetime separate from rendering a partial card update.
  const definition = JSON.stringify(block);

  useEffect(() => {
    const frame = frameRef.current;
    if (!frame) return;
    const [pluginId, cardId, targetLanlan, presentation] = JSON.parse(identity) as string[];
    let card: HtmlCard | null = null;
    let doc: Document | null = null;
    let renderedHtml: string | undefined;
    let renderedCss: string | undefined;
    let disposed = false;
    let detach = () => {};
    const requests = new Map<string, PendingAction>();
    const disabledStates = new WeakMap<HTMLButtonElement, boolean>();
    let feedbackOwner: PendingAction | null = null;
    setFeedback('');

    const syncButtons = () => {
      doc?.querySelectorAll<HTMLButtonElement>('button[data-neko-action]').forEach(button => {
        if (requests.has(button.dataset.nekoAction || '')) {
          if (!disabledStates.has(button)) disabledStates.set(button, button.disabled);
          button.disabled = true;
        } else if (disabledStates.has(button)) {
          button.disabled = disabledStates.get(button)!;
          disabledStates.delete(button);
        }
      });
    };
    const resize = () => {
      if (!disposed && doc?.body) frame.style.height = `${Math.min(640, Math.max(48, doc.body.scrollHeight))}px`;
    };
    const syncAppearance = () => {
      if (!doc?.body || disposed) return;
      const parentStyle = getComputedStyle(frame.parentElement || frame);
      if (doc.documentElement) {
        if (parentStyle.colorScheme) {
          doc.documentElement.style.setProperty('--neko-card-color-scheme', parentStyle.colorScheme);
        } else {
          doc.documentElement.style.removeProperty('--neko-card-color-scheme');
        }
        if (parentStyle.fontSize) {
          doc.documentElement.style.setProperty('--neko-card-font-size', parentStyle.fontSize);
        } else {
          doc.documentElement.style.removeProperty('--neko-card-font-size');
        }
        const fs = Number.parseFloat(parentStyle.fontSize || '');
        const lh = Number.parseFloat(parentStyle.lineHeight || '');
        if (Number.isFinite(fs) && fs > 0 && Number.isFinite(lh) && lh > 0) {
          doc.documentElement.style.setProperty('--neko-card-line-height', String(Number((lh / fs).toFixed(4))));
        } else {
          doc.documentElement.style.removeProperty('--neko-card-line-height');
        }
      }
      doc.body.style.color = parentStyle.color;
      doc.body.style.fontFamily = parentStyle.fontFamily;
    };
    // i18n updates the parent lang before dispatching localechange on window.
    const syncLanguage = () => {
      if (doc?.documentElement && !disposed) doc.documentElement.lang = document.documentElement.lang;
    };
    const renderDocument = () => {
      if (!card || !doc?.body || disposed) return;
      if (renderedCss !== card.css) {
        doc.head.querySelector('[data-card-style]')?.remove();
        const style = doc.createElement('style');
        style.dataset.cardStyle = '';
        style.textContent = ':root{color-scheme:var(--neko-card-color-scheme,normal)}body{margin:0;padding:12px;overflow-wrap:anywhere;background:transparent;font-size:var(--neko-card-font-size,inherit);line-height:var(--neko-card-line-height,normal)}*{box-sizing:border-box}img{max-width:100%}button:disabled{opacity:.6}' + card.css;
        doc.head.appendChild(style);
        renderedCss = card.css;
      }
      if (renderedHtml !== card.html) {
        doc.body.innerHTML = card.html;
        renderedHtml = card.html;
      }
      syncLanguage();
      syncAppearance();
      syncButtons();
      resize();
    };
    const update = (next: HtmlCard) => {
      card = next;
      for (const [actionId, pending] of requests) {
        if (JSON.stringify(next.actions[actionId]) === pending.binding) continue;
        // Changing/removing the action invalidates its response, independently
        // of cosmetic HTML/CSS/summary changes to the same running action.
        requests.delete(actionId);
        window.clearTimeout(pending.timeout);
        pending.controller.abort('card-action-changed');
        if (feedbackOwner === pending) feedbackOwner = null;
      }
      if (!feedbackOwner) setFeedback('');
      renderDocument();
    };

    const click = async (event: MouseEvent) => {
      const target = event.target as Element | null;
      if (!target?.closest || !card) return;
      const button = target.closest<HTMLButtonElement>('button[data-neko-action]');
      if (!button) {
        const link = target.closest<HTMLAnchorElement>('a[href]');
        if (link) { event.preventDefault(); openExternalUrl(link.getAttribute('href') || ''); }
        return;
      }
      event.preventDefault();
      const actionId = button.dataset.nekoAction || '';
      const action = card.actions[actionId];
      if (!action || button.disabled || requests.has(actionId)) return;
      const controller = new AbortController();
      const pending: PendingAction = {
        binding: JSON.stringify(action), controller,
        timeout: window.setTimeout(() => controller.abort('timeout'), CARD_ACTION_TIMEOUT_MS),
      };
      requests.set(actionId, pending);
      feedbackOwner = pending;
      syncButtons();
      setFeedback(i18n('chat.cardActionRunning', 'Working…'));
      const isCurrent = () => !disposed && requests.get(actionId) === pending;
      try {
        const { response, payload } = await requestCardAction(`/api/plugin-cards/${encodeURIComponent(pluginId)}/action/${encodeURIComponent(action.entry)}`, {
          method: 'POST', headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ card_id: cardId, target_lanlan: targetLanlan, presentation,
            args: action.args || {}, locale: document.documentElement.lang || 'en' }),
          signal: controller.signal,
        });
        if (!response.ok) {
          throw new Error(getCardErrorMessage(payload, response.headers?.get?.('X-Error-Code')));
        }
        const result = payload && typeof payload === 'object'
          ? (payload as Record<string, unknown>).result
          : undefined;
        const resultMessage = result && typeof result === 'object'
          ? (result as Record<string, unknown>).message
          : undefined;
        if (isCurrent() && feedbackOwner === pending) setFeedback(typeof resultMessage === 'string'
          ? resultMessage : i18n('chat.cardActionDone', 'Done'));
      } catch (error) {
        if (isCurrent() && feedbackOwner === pending) setFeedback(controller.signal.reason === 'timeout'
          ? i18n('chat.cardActionTimeout', 'Request timed out; the action may have completed.')
          : error instanceof Error ? error.message : getCardErrorMessage(error));
      } finally {
        window.clearTimeout(pending.timeout);
        if (isCurrent()) {
          requests.delete(actionId);
          if (feedbackOwner === pending) feedbackOwner = null;
          syncButtons();
        }
      }
    };
    const mount = () => {
      detach();
      doc = frame.contentDocument;
      renderedHtml = renderedCss = undefined;
      if (!doc?.body || disposed) return;
      const mountedDoc = doc;
      const observer = typeof ResizeObserver !== 'undefined' ? new ResizeObserver(resize) : null;
      observer?.observe(mountedDoc.body);
      mountedDoc.addEventListener('load', resize, true);
      mountedDoc.addEventListener('click', click);
      detach = () => {
        observer?.disconnect();
        mountedDoc.removeEventListener('load', resize, true);
        mountedDoc.removeEventListener('click', click);
      };
      renderDocument();
    };
    updateRef.current = update;
    const unsubscribeTheme = subscribeCardTheme(syncAppearance);
    window.addEventListener('localechange', syncLanguage);
    frame.addEventListener('load', mount);
    if (frame.contentDocument?.readyState === 'complete') mount();
    return () => {
      disposed = true;
      unsubscribeTheme();
      window.removeEventListener('localechange', syncLanguage);
      updateRef.current = null;
      frame.removeEventListener('load', mount);
      detach();
      requests.forEach(pending => {
        window.clearTimeout(pending.timeout);
        pending.controller.abort('card-disposed');
      });
      requests.clear();
    };
  }, [identity]);

  useEffect(() => {
    updateRef.current?.(JSON.parse(definition));
  }, [definition]);

  return <div className="message-block message-block-html-card">
    <iframe ref={frameRef} srcDoc={DOCUMENT} sandbox="allow-same-origin"
      title={block.summary || block.pluginId} style={{ width: '100%', height: 48, border: 0, display: 'block' }} />
    {feedback ? <div role="status" className="message-card-feedback">{feedback}</div> : null}
  </div>;
}
