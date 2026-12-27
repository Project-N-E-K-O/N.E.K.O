import type { InjectionKey } from 'vue'
import type { Artifact } from './journal/types'

/** The session a page was opened with. While the page fades out, the store holds the next one already. */
export const SESSION: InjectionKey<string> = Symbol('the session of this page')
/** Opens something that was handed over beside the conversation: which of them, out of what a turn of a commission handed over; as a `file`, or among the pictures. */
export interface Viewed { commission: string; made: readonly Artifact[]; at: string; file: boolean }
export const VIEW: InjectionKey<(what: Viewed) => void> = Symbol('look at what was handed over')
