/**
 * What the knowledge base's page (views/KnowledgeManager.vue) and its buttons in the head
 * (KnowledgeHeadActions) share: the head asks, the page does it, and the page says what is under way.
 */
import { reactive } from 'vue'
import { knowledgeStatusLine } from '@/components/layout/knowledgeStatus'

/** What can be imported: a pack (JSON, ZIP) or a document to make one of. */
export const IMPORT_TYPES = '.json,.zip,.txt,.md,.docx,.pdf'

/** What the head's buttons ask of the page. */
export interface KnowledgeHeadHandlers {
  importFile: (file: File) => void
  openMarket: () => void
  refresh: () => void
}

export const knowledgeView = reactive({
  /** The page is there to act: before that (its code still loading), the buttons wait. */
  ready: false,
  importing: false,
  marketOpening: false,
  refreshing: false,
  /** A drawer is open over the page: its own main button is the one lit. */
  drawerOpen: false,
})

let handlers: KnowledgeHeadHandlers | null = null

/** The page takes the head's buttons; the returned function gives them back (only its own). */
export function claimKnowledgeHead(mine: KnowledgeHeadHandlers): () => void {
  handlers = mine
  knowledgeView.ready = true
  return () => {
    // The next page took them already (one still fading out must not take them away again).
    if (handlers !== mine) return
    handlers = null
    Object.assign(knowledgeView, { ready: false, importing: false, marketOpening: false, refreshing: false, drawerOpen: false })
    knowledgeStatusLine.value = ''
  }
}

export const knowledgeHead = {
  importFile: (file: File) => handlers?.importFile(file),
  openMarket: () => handlers?.openMarket(),
  refresh: () => handlers?.refresh(),
}
