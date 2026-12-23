// Hand-written types for the plain-ESM shared hosted-TSX compiler/linker
// (hostedTsxModule.mjs). The .mjs stays plain JS so the Node check gate can
// import it without a TS loader; this file gives vue-tsc the types the runtime
// relies on.

export type HostedTsxDependency = {
  path: string
  source: string
}

export type HostedTsxScanOptions = {
  allowJsx?: boolean
  /** Module path used in error locations (`path:line:column`). */
  path?: string
}

/**
 * Compile and link a hosted TSX entry and its relative dependencies into one
 * self-contained JS bundle defining `__Panel`.
 */
export function compileHostedTsxBundle(
  source: string,
  dependencies?: HostedTsxDependency[],
  entryPath?: string,
): string

export function bundleHostedTsxSource(
  source: string,
  dependencies?: HostedTsxDependency[],
  entryPath?: string,
): string

/**
 * Collect a hosted module's relative import/re-export specifiers, split into
 * runtime (bundled) and type-only (erased) sets. Throws on dynamic import.
 */
export function findHostedRelativeImportSpecifiers(
  source: string,
  options?: HostedTsxScanOptions,
): {
  runtime: string[]
  typeOnly: string[]
}

/** Throw if a hosted module uses an export form Sucrase cannot compile safely. */
export function assertHostedExportContract(
  source: string,
  options?: HostedTsxScanOptions,
): void

/**
 * Throw if a hosted module declares a top-level runtime binding named
 * `require`, `exports` or `module` (reserved by the module linker). The error
 * names `path:line:column`.
 */
export function assertHostedReservedBindings(
  source: string,
  options?: HostedTsxScanOptions,
): void

/** Throw if a hosted module uses dynamic import() or a bare external module. */
export function assertHostedImportContract(
  source: string,
  options?: HostedTsxScanOptions,
): void
