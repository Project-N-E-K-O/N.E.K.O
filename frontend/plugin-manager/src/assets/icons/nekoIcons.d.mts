import type { Plugin } from 'vite'

export type PackedNekoIconCut = string | [string, string, string]

export interface NekoIconRecord {
  name: string
  exportName: string
  entryExportName: string
  line: string
  /** 登记表 cut(name, NEKO_ICON_MASK) 的原样输出；没有剪纸层是空串 */
  cut: string
  /** 拆开存的样子（见 packNekoIconCuts） */
  packedCut: PackedNekoIconCut
}

export declare const VIRTUAL_NEKO_ICONS_ID: string
export declare const NEKO_ICON_MASK: string
export declare const DEFAULT_NEKO_ICONS_REGISTRY: string
export declare const NEKO_ICONS_DTS_PATH: string

export declare function resolveNekoIconsRegistryPath(env?: Record<string, string | undefined>): string
export declare function nekoIconExportName(name: string): string
export declare function splitNekoIconCut(
  cut: string,
): { pre: string; body: string; mid: string; post: string } | null
export declare function packNekoIconCuts(
  icons: ReadonlyArray<{ name: string; cut: string }>,
): { shared: string[] | null; packed: Map<string, PackedNekoIconCut> }
export declare function joinNekoIconCut(cut: PackedNekoIconCut, shared: readonly string[] | null): string
export declare function readNekoIconsRegistry(
  source: string,
  filename?: string,
): { icons: NekoIconRecord[]; byExport: Map<string, string>; cutShared: string[] | null }
export declare function renderNekoIconsModule(
  icons: readonly NekoIconRecord[],
  options?: { split?: boolean; cutShared?: readonly string[] | null },
): string
export declare function renderNekoIconModule(icon: NekoIconRecord, options?: { entry?: boolean; owner?: string }): string
export declare function rewriteNekoIconImports(code: string, records: readonly NekoIconRecord[], owner: string): string | null
export declare function renderNekoIconsDts(icons: readonly NekoIconRecord[]): string
export declare function findUnknownNekoIconImports(code: string, byExport: Map<string, string>): string[]
export declare function nekoIconsPlugin(options?: { registryPath?: string; writeDts?: boolean }): Plugin
