/**
 * The makers' own marks, by the name of the kind. As their makers draw them: nothing is recolored or cut. Where each comes
 * from, and by which rules, is in `src/assets/agency/marks/README.md` and in the NOTICE at the root of the repository.
 */
// Files of their own, never written into the script: a page shows a few of them, and most pages none.
const files = import.meta.glob<string>(['@/assets/agency/marks/*.svg', '@/assets/agency/marks/*.png'], { eager: true, query: '?url&no-inline', import: 'default' })
const byKind = new Map(Object.entries(files).map(([path, url]) => [path.slice(path.lastIndexOf('/') + 1, path.lastIndexOf('.')), url]))
/** The same program under another sign-in. */
const LIKE: Record<string, string> = { 'qoder-cn': 'qoder' }
export const markOf = (kind: string): string => byKind.get(LIKE[kind] ?? kind) ?? ''
