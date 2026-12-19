// Zero-inline, strict-CSP-safe (`script-src 'self'`) external domain activator.
// Usage in HTML templates / static pages:
//   <script src="/static/dist/app-shell/init.js" data-init-domain="interpage"></script>
// Supports comma-separated domain lists (e.g. `data-init-domain="a,b"`).

interface CurrentScriptLike {
  readonly dataset?: Readonly<Record<string, string | undefined>>;
  getAttribute?: (name: string) => string | null;
}

interface AppShellHostLike {
  __NEKO_APP_SHELL__?: {
    initDomain(name: string): boolean;
  };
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

  const domains = raw
    .split(',')
    .map((entry) => entry.trim())
    .filter((entry) => entry.length > 0);
  if (domains.length === 0) {
    return;
  }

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
})();
