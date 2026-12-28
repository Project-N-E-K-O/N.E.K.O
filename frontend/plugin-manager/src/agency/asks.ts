/** What a familiar asks, in a sentence: at the head of the card, and on its line in the list. */
import { askLines, askQuestions, askShape, askSummary, isHostAsk, isPlanApprovalAsk, partnerOf } from '@/components/power/ask'
import type { BoardAsk } from '@/api/console'
import type { Words } from './words'

type Translate = (key: string, named?: Record<string, unknown>) => string
type Exists = (key: string) => boolean

function categoryWords(ask: BoardAsk, tt: Translate, te: Exists): string {
  for (const key of [`power.runtime.permissions.categories.${ask.category}`, `power.ask.categories.${ask.category}`]) if (te(key)) return tt(key)
  return ''
}
/** What it is about, by the name its sentence has: N.E.K.O's own data is said to be that, which its folder may hold. */
function subjectOf(ask: BoardAsk): string {
  if (ask.detail?.own_data !== true) return ask.category ?? ''
  return ask.detail.tool === 'write' || ask.detail.tool === 'edit' ? 'own_write' : 'own_read'
}
/** "猫小弟想跑一条命令": of the kinds the agency has a sentence for; the name of the kind otherwise. */
export function askTitle(ask: BoardAsk, name: string, { t, has }: Pick<Words, 't' | 'has'>, tt: Translate, te: Exists): string {
  const partner = partnerOf(ask)
  if (partner) return t('kinds.asks.title', { name, partner })
  const key = `ask.title.${subjectOf(ask)}`
  if (ask.category && has(key)) return t(key, { name })
  const what = categoryWords(ask, tt, te)
  return what ? t('ask.title.named', { name, what }) : t('ask.title.other', { name })
}
/** One line for the list: what it wants to do, or the question it put. */
export function askLine(ask: BoardAsk, { t, has }: Pick<Words, 't' | 'has'>, tt: Translate, te: Exists): string {
  if (isHostAsk(ask)) return askSummary(ask, tt, te)
  if (isPlanApprovalAsk(ask)) return t('ask.line.plan')
  if (askShape(ask) === 'permission') {
    const partner = partnerOf(ask)
    if (partner) return t('kinds.asks.line', { partner })
    const key = `ask.line.${subjectOf(ask)}`
    return ask.category && has(key) ? t(key) : askSummary(ask, tt, te)
  }
  const first = askQuestions(ask, tt, te)[0]?.text || askLines(ask, tt, te)[0] || ''
  return first ? t('ask.line.asks', { question: first.replace(/\s+/g, ' ') }) : t('ask.line.other')
}
