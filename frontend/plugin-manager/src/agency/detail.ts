/**
 * How much of a process is shown (docs/design/nekopower-agency/04-agency-ui.md, 4.2). There is no
 * setting for it yet: every window is `standard`. What the other two change is written where it is
 * drawn (`ProcessGroup.vue`, `StepRow.vue`); a setting only has to provide another value.
 *
 * `brief`: the line and, opened, the list of steps; no thoughts, and no step opens further.
 * `full`: nothing folds by itself, and thoughts are open.
 */
import { inject, readonly, ref } from 'vue'
import type { InjectionKey, Ref } from 'vue'

export type Detail = 'brief' | 'standard' | 'full'
export const DETAIL: InjectionKey<Readonly<Ref<Detail>>> = Symbol('how much of a process is shown')
const standard = readonly(ref<Detail>('standard'))
export const useDetail = () => inject(DETAIL, standard)
