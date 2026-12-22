import type { InjectionKey } from 'vue'

/** The session a page was opened with. While the page fades out, the store holds the next one already. */
export const SESSION: InjectionKey<string> = Symbol('the session of this page')
