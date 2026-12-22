import type {
  AppShellDomainDefinition,
  AppShellDomainName,
  AppShellRegistry,
} from '@neko/shared-contracts';

export const APP_SHELL_REGISTRY_GLOBAL = '__NEKO_APP_SHELL__' as const;

// A host starts once. Later phases run inside a dependency's load/error
// event, where document.currentScript is normally null. Small pages still
// have an individual init.js tag with their own attributes.
export function getShellInitScript(): HTMLScriptElement | null {
  if (typeof document === 'undefined') return null;
  return (document.currentScript as HTMLScriptElement | null)
    ?? document.querySelector?.<HTMLScriptElement>('script[data-init-domain="pet-all"],script[data-init-domain="chat-all"]')
    ?? null;
}

export function getShellAssetVersion(): string {
  try {
    const src = getShellInitScript()?.src;
    return src ? new URL(src, document.baseURI || window.location.href).searchParams.get('v') ?? '' : '';
  } catch {
    return '';
  }
}

interface StoredDomainDefinition {
  readonly requiresGlobals: readonly string[];
  readonly init: () => void;
}

function resolveDefaultHost(): Record<string, unknown> {
  if (typeof window !== 'undefined' && window !== null) {
    return window as unknown as Record<string, unknown>;
  }
  return globalThis as unknown as Record<string, unknown>;
}

function normalizeDomainName(name: unknown, context: string): string {
  if (typeof name !== 'string') {
    throw new TypeError(`[app-shell] ${context}: domain name must be a non-empty string.`);
  }
  const trimmed = name.trim();
  if (!trimmed || trimmed !== name) {
    throw new TypeError(
      `[app-shell] ${context}: domain name must be a non-empty string without leading/trailing whitespace, got ${JSON.stringify(name)}.`,
    );
  }
  return trimmed;
}

function normalizeRequiresGlobals(
  requiresGlobals: readonly string[] | undefined,
  domainName: string,
): readonly string[] {
  if (requiresGlobals === undefined) {
    return Object.freeze([]);
  }
  if (!Array.isArray(requiresGlobals)) {
    throw new TypeError(
      `[app-shell] registerDomain("${domainName}"): requiresGlobals must be an array of strings.`,
    );
  }
  const normalized: string[] = [];
  const seen = new Set<string>();
  for (const entry of requiresGlobals) {
    if (typeof entry !== 'string' || !entry.trim() || entry.trim() !== entry) {
      throw new TypeError(
        `[app-shell] registerDomain("${domainName}"): invalid requiresGlobals entry ${JSON.stringify(entry)}.`,
      );
    }
    if (!seen.has(entry)) {
      seen.add(entry);
      normalized.push(entry);
    }
  }
  return Object.freeze(normalized);
}

function isRegistryLike(value: unknown): value is AppShellRegistry {
  if (!value || typeof value !== 'object') {
    return false;
  }
  const candidate = value as Record<string, unknown>;
  return (
    typeof candidate.registerDomain === 'function' &&
    typeof candidate.initDomain === 'function' &&
    typeof candidate.hasDomain === 'function' &&
    typeof candidate.isDomainInitialized === 'function'
  );
}

export function createAppShellRegistry(
  host?: Record<string, unknown>,
): AppShellRegistry {
  const targetHost = host ?? resolveDefaultHost();
  const domains = new Map<string, StoredDomainDefinition>();
  const initialized = new Set<string>();
  const initializing = new Set<string>();

  const registry: AppShellRegistry = {
    registerDomain(name: AppShellDomainName, definition: AppShellDomainDefinition): void {
      const domainName = normalizeDomainName(name, 'registerDomain');
      if (!definition || typeof definition !== 'object' || typeof definition.init !== 'function') {
        throw new TypeError(
          `[app-shell] registerDomain("${domainName}"): definition must provide an init() function.`,
        );
      }
      const requiresGlobals = normalizeRequiresGlobals(definition.requiresGlobals, domainName);
      if (domains.has(domainName)) {
        // Idempotent registration: shared domains (e.g. cat-resource-registry) may be
        // bundled into multiple entry points loaded on the same page.
        return;
      }
      domains.set(domainName, {
        requiresGlobals,
        init: definition.init,
      });
    },

    initDomain(name: AppShellDomainName): boolean {
      const domainName = normalizeDomainName(name, 'initDomain');
      if (initialized.has(domainName)) {
        return false;
      }
      if (initializing.has(domainName)) {
        throw new Error(
          `[app-shell] Circular initialization detected for domain "${domainName}".`,
        );
      }
      const definition = domains.get(domainName);
      if (!definition) {
        throw new Error(
          `[app-shell] Domain "${domainName}" is not registered. Ensure the corresponding static/dist/app-shell/*.iife.js bundle loaded before init.js.`,
        );
      }

      const missingGlobals = definition.requiresGlobals.filter(
        (globalName) => !(globalName in targetHost) || targetHost[globalName] == null,
      );
      if (missingGlobals.length > 0) {
        throw new Error(
          `[app-shell] Domain "${domainName}" missing required global(s): ${missingGlobals.join(', ')}. Ensure upstream scripts load before init.js[data-init-domain="${domainName}"].`,
        );
      }

      initializing.add(domainName);
      try {
        definition.init();
        initialized.add(domainName);
        return true;
      } finally {
        initializing.delete(domainName);
      }
    },

    hasDomain(name: AppShellDomainName): boolean {
      return typeof name === 'string' && domains.has(name);
    },

    isDomainInitialized(name: AppShellDomainName): boolean {
      return typeof name === 'string' && initialized.has(name);
    },

    listRegisteredDomains(): string[] {
      return Array.from(domains.keys());
    },

    listInitializedDomains(): string[] {
      return Array.from(initialized.values());
    },
  };

  return Object.freeze(registry);
}

export function ensureAppShellRegistry(
  host?: Record<string, unknown>,
): AppShellRegistry {
  const targetHost = host ?? resolveDefaultHost();
  const existing = targetHost[APP_SHELL_REGISTRY_GLOBAL];
  if (isRegistryLike(existing)) {
    return existing;
  }
  const registry = createAppShellRegistry(targetHost);
  targetHost[APP_SHELL_REGISTRY_GLOBAL] = registry;
  return registry;
}
