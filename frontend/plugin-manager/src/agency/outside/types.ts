/**
 * The sessions the user has in other programs, as the host tells of them
 * (`docs/design/nekopower-agency/08-outside-sessions.md`). What is said in one is read as in any
 * session of the host's own (`../journal`).
 */
export interface OutsideRow {
  id: string
  /** Which program: the name of its kind. */
  runtime: string
  /** Whose it is gone on with, and all it was seen in; `own` is the sign-in that was on this computer already. */
  account: string
  accounts: string[]
  title: string
  workdir: string
  project: string
  created_at: number | null
  updated_at: number | null
  archived: boolean
  hidden: boolean
  /** Its program lists it no more. */
  missing: boolean
  /** How often it was written anew from its beginning. */
  epoch: number
  /** It is one of the host's own by now. */
  continued: boolean
  only_read: boolean
}
/** What can be done with those of one program. */
export interface OutsideKind {
  runtime: string
  display: string
  lists: 'all' | 'by_folder' | 'partly'
  renames: boolean
  archives: boolean
  deletes: 'for_good' | 'with_children' | 'hidden' | ''
  timed: boolean
  shares: 'links' | 'already' | ''
  shared: boolean
  tried: boolean
}
export interface OutsidePlace {
  runtime: string
  account: string
  state: 'waiting' | 'asking' | 'done' | 'failed'
  code: string | null
  detail: string
  count: number
  at: number | null
}
export interface OutsideList {
  sessions: OutsideRow[]
  total: number
  /** How many of each kind there are, whichever kinds were asked for. */
  kinds: Record<string, number>
  asking: boolean
  asked_at: number | null
  /** What the user calls the accounts, by their ids. */
  accounts?: Record<string, string>
  places: OutsidePlace[]
  abilities: OutsideKind[]
}
/** Pushed: the list changed; or one session has more to read, or was written anew. */
export type OutsideEvent = { listed: true } | { session: string; cursor: number; epoch: number }
