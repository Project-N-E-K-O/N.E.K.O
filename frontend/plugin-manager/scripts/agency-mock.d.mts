/** What the tests use of the stand-in for the host (agency-mock.mjs). */
import type { Server, ServerResponse } from 'node:http'

// The fixtures are the host's answers as they come over the wire: checked where the pages read them, not here.
type Loose = Record<string, any>
export interface AgencyMock {
  state: {
    scene: string
    sessions: Loose[]
    archived: Loose[]
    journals: Map<string, Loose[]>
    cursor: number
    listeners: Set<{ response: ServerResponse; sessions: string[]; visible: boolean }>
    calls: { method: string; path: string; body: Loose }[]
    /** Whether what is refused and to be stopped goes on all the same. */
    unstoppable: boolean
    /** What there is to see of a file that was handed over, by its id; the PDFs' own bytes; whose directories were asked for. */
    files: Map<string, Loose>
    pdf: string | Uint8Array
    folders: string[]
    /** The words that were looked for. */
    searches: string[]
    kinds?: Loose
  }
  server: Server
  set: (scene: string) => void
  push: (event: string, data: Loose) => void
  listen: (port: number) => Promise<number>
  close: () => Promise<void>
}
export declare function createMock(options?: { scene?: string; pace?: number }): AgencyMock
