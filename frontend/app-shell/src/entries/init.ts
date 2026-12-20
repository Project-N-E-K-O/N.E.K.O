// A single self-hosted script arms the ordered Pet or Chat startup plan.
// Small pages can still activate one or more domains at a single script slot.
import { hostPlans } from '../../domain-sources.json';

interface CurrentScriptLike {
  readonly dataset?: Readonly<Record<string, string | undefined>>;
  getAttribute?: (name: string) => string | null;
}

interface AppShellHostLike {
  __NEKO_APP_SHELL__?: {
    initDomain(name: string): boolean;
  };
}

type Phase = { after: string | null; domains: readonly string[] };

function activate(domains: readonly string[]): void {
  const host = (
    typeof window !== 'undefined' && window !== null ? window : globalThis
  ) as AppShellHostLike;
  const registry = host.__NEKO_APP_SHELL__;
  if (!registry || typeof registry.initDomain !== 'function') {
    throw new Error(
      `[app-shell] Cannot initialize domain(s) "${domains.join(', ')}": window.__NEKO_APP_SHELL__ is not defined. Load the page app-shell bundle before init.js.`,
    );
  }

  // Separate classic script tags report a failed initializer and keep parsing.
  // Preserve that isolation when adjacent slots share one external script.
  const failures: unknown[] = [];
  for (const domain of domains) {
    try {
      registry.initDomain(domain);
    } catch (error) {
      failures.push(error);
    }
  }
  if (failures.length) {
    for (const error of failures.slice(1)) {
      if (typeof reportError === 'function') reportError(error);
      else console.error('[app-shell] Additional initialization failure', error);
    }
    throw failures[0];
  }
}

// Load and resource-error events are delivered after each parser-blocking
// script and before the next one runs. Modules, background fetches and dynamic
// copies without the template marker must not advance this cursor.
function startHost(name: string, phases: readonly Phase[]): void {
  const base = new URL(document.baseURI);
  const entry = document.currentScript as HTMLScriptElement | null;
  const assetQuery = entry?.src ? new URL(entry.src, base).search : null;
  let next = 1;

  function detach(): void {
    document.removeEventListener('load', onDependency, true);
    document.removeEventListener('error', onDependency, true);
    document.removeEventListener('DOMContentLoaded', onParsed);
  }

  function onParsed(): void {
    detach();
    if (next < phases.length) {
      throw new Error(`[app-shell] ${name}: missing startup dependency ${phases[next].after}`);
    }
  }

  function onDependency(event: Event): void {
    if (!event.isTrusted) return;
    const script = event.target as HTMLScriptElement | null;
    if (script?.tagName !== 'SCRIPT' || !script.hasAttribute('data-shell-dependency')
      || script.async || script.defer || script.noModule
      || !/^(?:text\/javascript|application\/javascript|)$/i.test(script.type)) return;
    const src = script.getAttribute('src');
    if (!src) return;
    const url = new URL(script.src || src, base);
    if (url.origin !== base.origin || url.pathname !== phases[next]?.after) return;
    // React rolls independently from the static bundle. Its version becomes
    // available after this entry runs, when the host emits the stylesheet.
    if (url.pathname === '/static/react/neko-chat/neko-chat-window.iife.js') {
      const version = (window as Window & { __NEKO_REACT_CHAT_ASSET_VERSION__?: string })
        .__NEKO_REACT_CHAT_ASSET_VERSION__;
      if (version && url.searchParams.get('v') !== version) return;
    } else if (assetQuery !== null && url.search !== assetQuery) {
      return;
    }
    const phase = phases[next++];
    if (next === phases.length) detach();
    activate(phase.domains);
  }

  // Arm later steps even if an early domain reports an initialization error.
  document.addEventListener('load', onDependency, true);
  document.addEventListener('error', onDependency, true);
  document.addEventListener('DOMContentLoaded', onParsed);
  activate(phases[0].domains);
}

(function activateCurrentScriptDomains(): void {
  if (typeof document === 'undefined' || !document) {
    return;
  }

  const currentScript = document.currentScript as CurrentScriptLike | null | undefined;
  if (!currentScript) {
    return;
  }

  const rawFromDataset =
    currentScript.dataset && typeof currentScript.dataset.initDomain === 'string'
      ? currentScript.dataset.initDomain
      : null;
  const raw =
    rawFromDataset ??
    (typeof currentScript.getAttribute === 'function'
      ? currentScript.getAttribute('data-init-domain')
      : null);

  if (!raw || !raw.trim()) {
    return;
  }

  if (raw === 'pet-all' || raw === 'chat-all') {
    startHost(raw, hostPlans[raw]);
    return;
  }

  const domains = raw
    .split(',')
    .map((entry) => entry.trim())
    .filter((entry) => entry.length > 0);
  if (domains.length === 0) {
    return;
  }
  activate(domains);
})();
