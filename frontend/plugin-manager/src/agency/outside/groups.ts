/** The list in groups: by the project they are of, else by the folder they were in; the one last moved in first. */
import { folderName } from './store'
import type { OutsideRow } from './types'

export interface OutsideGroup {
  key: string
  name: string
  /** The folder, where it is no project of the host's. */
  folder: string
  rows: OutsideRow[]
  shown: OutsideRow[]
}
export const SHOWN = 6

export function groupOutside(rows: readonly OutsideRow[], open: ReadonlySet<string>, all = false): OutsideGroup[] {
  const by = new Map<string, OutsideGroup>()
  for (const row of [...rows].sort((a, b) => (b.updated_at ?? 0) - (a.updated_at ?? 0))) {
    // Windows writes the same folder in more than one way.
    const key = row.project ? `project:${row.project}` : `folder:${row.workdir.replace(/\\/g, '/').replace(/\/+$/, '').toLocaleLowerCase()}`
    const group = by.get(key) ?? { key, name: row.project || (row.workdir ? folderName(row.workdir) : ''), folder: row.project ? '' : row.workdir, rows: [], shown: [] }
    group.rows.push(row)
    by.set(key, group)
  }
  for (const group of by.values()) group.shown = all || open.has(group.key) || group.rows.length <= SHOWN + 1 ? group.rows : group.rows.slice(0, SHOWN)
  return [...by.values()]
}
