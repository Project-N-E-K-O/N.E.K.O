import { transform } from 'sucrase'
import type { PluginUiContext, PluginUiSurface } from '@/types/api'
import { buildUiKitBundle } from './uiKitBundle'
import { bundleHostedTsxSource } from './hostedTsxModule.mjs'
import type { HostedTsxDependency } from './hostedTsxModule.mjs'

export type HostedTsxErrorLabels = {
  renderFailed?: string
  rerender?: string
  copyError?: string
  openLogs?: string
}

type BuildHostedTsxDocumentOptions = {
  source: string
  dependencies?: HostedTsxDependency[]
  pluginId: string
  surface: PluginUiSurface
  context?: PluginUiContext | null
  locale: string
  errorLabels?: HostedTsxErrorLabels
}

const DEFAULT_HOSTED_ERROR_LABELS: Required<HostedTsxErrorLabels> = {
  renderFailed: 'Plugin UI failed to render',
  rerender: 'Re-render',
  copyError: 'Copy error',
  openLogs: 'View logs',
}

function escapeScriptContent(value: string) {
  return value
    .replace(/<\/(script)/gi, '<\\/$1')
    .replace(/<!--/g, '<\\!--')
}

function escapeJsonForInlineScript(json: string) {
  return json
    .replace(/</g, '\\u003c')
    .replace(/>/g, '\\u003e')
    .replace(/\u2028/g, '\\u2028')
    .replace(/\u2029/g, '\\u2029')
}

function escapeHtmlAttribute(value: string) {
  return value
    .replace(/&/g, '&amp;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&#39;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
}

// Bundling, dependency linking, and the import/export contract live in the
// shared hostedTsxModule.mjs so this runtime and the check gate
// (scripts/check-hosted-tsx.mjs) never drift. This file only owns the
// browser-specific steps: compiling the bundled source with sucrase and
// assembling the sandboxed iframe document.
function compileHostedTsx(source: string, dependencies: HostedTsxDependency[] = [], entryPath = 'entry.tsx') {
  const compiled = transform(bundleHostedTsxSource(source, dependencies, entryPath), {
    transforms: ['typescript', 'jsx'],
    jsxPragma: 'h',
    jsxFragmentPragma: 'Fragment',
    production: true,
  }).code

  const defaultFunctionPattern = /\bexport\s+default\s+function\s+([A-Za-z_$][\w$]*)?\s*\(/
  const defaultAsyncFunctionPattern = /\bexport\s+default\s+async\s+function\s+([A-Za-z_$][\w$]*)?\s*\(/
  const defaultExpressionPattern = /\bexport\s+default\s+/

  if (defaultFunctionPattern.test(compiled)) {
    return compiled.replace(
      defaultFunctionPattern,
      (_match, name) => `const __Panel = function ${name || ''}(`,
    )
  }
  if (defaultAsyncFunctionPattern.test(compiled)) {
    return compiled.replace(
      defaultAsyncFunctionPattern,
      (_match, name) => `const __Panel = async function ${name || ''}(`,
    )
  }
  if (defaultExpressionPattern.test(compiled)) {
    return compiled.replace(defaultExpressionPattern, 'const __Panel = ')
  }

  return `${compiled}\nconst __Panel = typeof Panel === 'function' ? Panel : null;`
}

function buildPayload(options: BuildHostedTsxDocumentOptions) {
  return {
    plugin: options.context?.plugin || { id: options.pluginId },
    host: { origin: window.location.origin },
    surface: options.surface,
    state: (options.context?.state && typeof options.context.state === 'object') ? options.context.state : {},
    stateSchema: options.context?.state_schema || null,
    actions: Array.isArray(options.context?.actions) ? options.context.actions : [],
    entries: Array.isArray(options.context?.entries) ? options.context.entries : [],
    config: options.context?.config || { schema: { type: 'object', properties: {} }, value: {}, readonly: true },
    warnings: options.context?.warnings || [],
    locale: options.locale,
    i18n: options.context?.i18n || { locale: options.locale, messages: {}, default_locale: 'en' },
  }
}

export function buildHostedTsxDocument(options: BuildHostedTsxDocumentOptions) {
  const compiled = compileHostedTsx(options.source, options.dependencies, options.surface.entry || 'entry.tsx')
  const payload = escapeJsonForInlineScript(JSON.stringify(buildPayload(options)))
  const errorLabels = escapeJsonForInlineScript(JSON.stringify({
    renderFailed: options.errorLabels?.renderFailed || DEFAULT_HOSTED_ERROR_LABELS.renderFailed,
    rerender: options.errorLabels?.rerender || DEFAULT_HOSTED_ERROR_LABELS.rerender,
    copyError: options.errorLabels?.copyError || DEFAULT_HOSTED_ERROR_LABELS.copyError,
    openLogs: options.errorLabels?.openLogs || DEFAULT_HOSTED_ERROR_LABELS.openLogs,
  }))
  const locale = escapeHtmlAttribute(options.locale)
  const uiKit = buildUiKitBundle()

  return `<!doctype html>
<html lang="${locale}">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <style>${uiKit.styles}</style>
</head>
<body>
  <main id="root"></main>
  <script>
    let __NEKO_PAYLOAD = ${payload};
    window.__NEKO_PAYLOAD = __NEKO_PAYLOAD;
    const __NEKO_HOSTED_ERROR_LABELS = ${errorLabels};
${escapeScriptContent(uiKit.runtime)}
    const __requiredUiKitApis = ['h', 'render', 'useLocalState'];
    if (!window.NekoUiKit || __requiredUiKitApis.some((name) => typeof window.NekoUiKit[name] !== 'function')) {
      throw new Error('N.E.K.O UI Kit failed to initialize with the required hosted TSX APIs.');
    }
    if (!window.NekoUiKit.api || typeof window.NekoUiKit.api.call !== 'function' || typeof window.NekoUiKit.api.refresh !== 'function') {
      throw new Error('N.E.K.O UI Kit failed to initialize the hosted API bridge.');
    }
    function __hostedTargetOrigin() {
      const host = __NEKO_PAYLOAD && typeof __NEKO_PAYLOAD.host === 'object' ? __NEKO_PAYLOAD.host : {};
      const origin = typeof host.origin === 'string' ? host.origin.trim() : '';
      return origin || window.location.origin;
    }
    function __normalizeHostedPayload(context) {
      const next = context && typeof context === 'object' ? context : {};
      return {
        plugin: next.plugin || __NEKO_PAYLOAD.plugin,
        host: next.host || __NEKO_PAYLOAD.host,
        surface: next.surface || __NEKO_PAYLOAD.surface,
        state: next.state && typeof next.state === 'object' ? next.state : {},
        stateSchema: next.state_schema || next.stateSchema || null,
        actions: Array.isArray(next.actions) ? next.actions : [],
        entries: Array.isArray(next.entries) ? next.entries : [],
        config: next.config || __NEKO_PAYLOAD.config,
        warnings: Array.isArray(next.warnings) ? next.warnings : [],
        locale: __NEKO_PAYLOAD.locale,
        i18n: next.i18n && typeof next.i18n === 'object' ? next.i18n : __NEKO_PAYLOAD.i18n,
      };
    }
    function __hostedProps() {
      return {
        plugin: __NEKO_PAYLOAD.plugin,
        host: __NEKO_PAYLOAD.host,
        surface: __NEKO_PAYLOAD.surface,
        state: __NEKO_PAYLOAD.state,
        stateSchema: __NEKO_PAYLOAD.stateSchema,
        actions: __NEKO_PAYLOAD.actions,
        entries: __NEKO_PAYLOAD.entries,
        config: __NEKO_PAYLOAD.config,
        warnings: __NEKO_PAYLOAD.warnings,
        locale: __NEKO_PAYLOAD.locale,
        i18n: __NEKO_PAYLOAD.i18n,
        ...window.NekoUiKit,
        api: window.NekoUiKit.api,
        useLocalState: window.NekoUiKit.useLocalState,
      };
    }
    function __hostedSurfaceMeta(extra) {
      return {
        pluginId: __NEKO_PAYLOAD.plugin && (__NEKO_PAYLOAD.plugin.id || __NEKO_PAYLOAD.plugin.plugin_id),
        surface: __NEKO_PAYLOAD.surface && (__NEKO_PAYLOAD.surface.kind + ':' + __NEKO_PAYLOAD.surface.id),
        entry: __NEKO_PAYLOAD.surface && __NEKO_PAYLOAD.surface.entry,
        ...(extra || {}),
      };
    }
    function __serializeHostedConsoleArg(arg) {
      if (arg instanceof Error) return { name: arg.name, message: arg.message, stack: arg.stack };
      if (arg === null || arg === undefined) return arg;
      if (typeof arg === 'string' || typeof arg === 'number' || typeof arg === 'boolean') return arg;
      try { return JSON.parse(JSON.stringify(arg)); } catch (_) { return String(arg); }
    }
    function __postHostedDiagnostic(type, payload) {
      try {
        parent.postMessage({ type, payload }, __hostedTargetOrigin());
      } catch (_) {}
    }
    function __installHostedConsoleBridge() {
      if (window.__NekoHostedConsoleBridgeInstalled) return;
      window.__NekoHostedConsoleBridgeInstalled = true;
      ['debug', 'log', 'info', 'warn', 'error'].forEach((level) => {
        const original = console[level] && console[level].bind(console);
        console[level] = function(...args) {
          try {
            __postHostedDiagnostic('neko-hosted-surface-console', {
              level,
              args: args.map(__serializeHostedConsoleArg),
              surface: __hostedSurfaceMeta(),
              timestamp: new Date().toISOString(),
            });
          } catch (_) {}
          if (original) original(...args);
        };
      });
    }
    function __showHostedError(error) {
      const message = error && error.stack ? error.stack : String(error);
      const meta = __hostedSurfaceMeta();
      try {
        console.error('[plugin-ui] fatal surface render error', { ...meta, message, error });
      } catch (_) {}
      const root = document.getElementById('root');
      if (root) window.NekoUiKit.render(window.NekoUiKit.h('div', { className: 'neko-error', role: 'alert' },
          window.NekoUiKit.h('strong', null, __NEKO_HOSTED_ERROR_LABELS.renderFailed),
          window.NekoUiKit.h('pre', null, message),
          window.NekoUiKit.h('div', { className: 'neko-error-actions' },
            window.NekoUiKit.h('button', { className: 'neko-button', type: 'button', onClick: () => window.__NekoRenderHostedSurface && window.__NekoRenderHostedSurface() }, __NEKO_HOSTED_ERROR_LABELS.rerender),
            window.NekoUiKit.h('button', { className: 'neko-button', type: 'button', onClick: () => navigator.clipboard && navigator.clipboard.writeText(message).catch(() => {}) }, __NEKO_HOSTED_ERROR_LABELS.copyError),
            window.NekoUiKit.h('button', { className: 'neko-button', type: 'button', onClick: () => parent.postMessage({ type: 'neko-hosted-surface-open-logs', payload: meta }, __hostedTargetOrigin()) }, __NEKO_HOSTED_ERROR_LABELS.openLogs)
          ),
          window.NekoUiKit.h('div', { className: 'neko-error-meta' }, JSON.stringify(meta))
        ), root);
      __postHostedDiagnostic('neko-hosted-surface-error', {
        message,
        fatal: true,
        scope: 'surface.render',
        details: meta,
        surface: meta,
        code: error && error.code,
        status: error && error.status,
      });
    }
    window.__NekoRefreshHostedPayload = function(context) {
      __NEKO_PAYLOAD = __normalizeHostedPayload(context);
      window.__NEKO_PAYLOAD = __NEKO_PAYLOAD;
      if (typeof window.__NekoRenderHostedSurface === 'function') {
        window.__NekoRenderHostedSurface();
      }
      return __NEKO_PAYLOAD;
    };
    __installHostedConsoleBridge();
    try {
      const __HostedPanel = (() => {
${escapeScriptContent(compiled)}
        return typeof __Panel === 'function' ? __Panel : null;
      })();
      if (typeof __HostedPanel !== 'function') throw new Error('Hosted TSX must export a default function component.');
      let __renderVersion = 0;
      window.__NekoRenderHostedSurface = function() {
        const root = document.getElementById('root');
        if (!root) return;
        const version = ++__renderVersion;
        try {
          window.NekoUiKit.render(window.NekoUiKit.h(__HostedPanel, __hostedProps()), root);
        } catch (error) {
          __showHostedError(error);
        }
      };
      window.__NekoRenderHostedSurface();
    } catch (error) {
      __showHostedError(error);
    }
  </script>
</body>
</html>`
}
