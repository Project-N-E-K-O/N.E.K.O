/**
 * The agency's window, and the pages of the console that are made of the same parts. A page asked for in
 * the router itself has every chunk it needs listed in the console's bootstrap; these have theirs here.
 */
export const agency = () => import('@/agency/pages')
export const runtime = () => import('@/views/FamiliarRuntime.vue')
export const kind = () => import('@/views/FamiliarKind.vue')
