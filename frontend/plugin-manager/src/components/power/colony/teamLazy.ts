/**
 * The views of a team's list, for the colony and for the list of what happened, loaded when first opened.
 *
 * Both are loaded from this one place: the chunk they come in, and what it needs, are then named
 * once on the first screen instead of once for each page that opens them.
 */
import { defineAsyncComponent } from 'vue'

const views = () => import('./teamViews')

export const TeamTaskPanel = defineAsyncComponent(() => views().then(loaded => loaded.TeamTaskPanel))
export const TeamFormedDetail = defineAsyncComponent(() => views().then(loaded => loaded.TeamFormedDetail))
