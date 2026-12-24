/** What was changed in a file, line by line, out of a unified diff or of the text before and after. */
import { parsePatch, structuredPatch } from 'diff'

export interface ChangeLine { kind: 'add' | 'del' | 'same' | 'gap'; no: number | null; text: string }

type Hunk = { oldStart: number; newStart: number; lines: string[] }
function linesOf(hunks: readonly Hunk[]): ChangeLine[] {
  const out: ChangeLine[] = []
  hunks.forEach((hunk, index) => {
    if (index) out.push({ kind: 'gap', no: null, text: '⋯' })
    let before = hunk.oldStart
    let after = hunk.newStart
    for (const line of hunk.lines) {
      const text = line.slice(1)
      if (line.startsWith('+')) out.push({ kind: 'add', no: after++, text })
      else if (line.startsWith('-')) out.push({ kind: 'del', no: before++, text })
      else if (line.startsWith('\\')) continue
      else {
        out.push({ kind: 'same', no: after++, text })
        before += 1
      }
    }
  })
  return out
}
/** A diff that cannot be read, or one cut in the middle of a hunk, as far as it goes. */
export function changesOf(patch: string): ChangeLine[] {
  try {
    const hunks = parsePatch(patch).flatMap((file) => file.hunks)
    if (hunks.length) return linesOf(hunks)
  } catch {
    // A preview may end inside a hunk, which the reader takes for a broken one: read by hand below.
  }
  const hunks: Hunk[] = []
  for (const line of patch.split('\n')) {
    const head = /^@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@/.exec(line)
    if (head) hunks.push({ oldStart: Number(head[1]), newStart: Number(head[2]), lines: [] })
    else if (/^[ +-]/.test(line)) hunks[hunks.length - 1]?.lines.push(line)
  }
  return linesOf(hunks)
}
export const changesBetween = (before: string, after: string): ChangeLine[] =>
  linesOf(structuredPatch('a', 'b', before, after, '', '', { context: 2 }).hunks)
/** Only what was changed, for a few lines' room: what stands around it is left out. */
export const onlyChanged = (lines: readonly ChangeLine[]) => lines.filter((line) => line.kind === 'add' || line.kind === 'del')
