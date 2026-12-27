/**
 * What a familiar writes, drawn: `marked` only takes it apart, and what it finds is drawn as nodes.
 * No markup of its own ever reaches the page: HTML in the text is shown as the text it is, a picture as its link.
 */
import { Fragment, h } from 'vue'
import type { VNodeChild } from 'vue'
import { Lexer } from 'marked'
import type { Token, Tokens } from 'marked'
import CodeBlock from '../components/CodeBlock.vue'
import { handleExternalLinkClick } from '@/utils/openExternal'

const LINK = /^(?:https?:|mailto:)/i
/** Whether an address that came with a text or a result may be gone to. */
export const isLink = (href: string) => LINK.test(href)
/** `marked` hands back what was escaped with the five entities written out; code it leaves as it stands. */
const ENTITIES: Record<string, string> = { '&amp;': '&', '&lt;': '<', '&gt;': '>', '&quot;': '"', '&#39;': "'" }
const plain = (text: string) => text.replace(/&(?:amp|lt|gt|quot|#39);/g, (found) => ENTITIES[found] ?? found)

/** Of something to do, where it stands in the text: in a list with room between its lines that is in a paragraph. */
const checkbox = ({ checked }: Tokens.Checkbox) => h('i', { class: ['prose-box', { 'is-done': checked }], role: 'img', 'aria-label': checked ? '✓' : '–' })

function inline(tokens: readonly Token[] | undefined): VNodeChild[] {
  return (tokens ?? []).map((token): VNodeChild => {
    switch (token.type) {
      case 'text': case 'escape': {
        const inner = (token as Tokens.Text).tokens
        return inner?.length ? h(Fragment, inline(inner)) : plain((token as Tokens.Text).text)
      }
      case 'strong': return h('strong', inline((token as Tokens.Strong).tokens))
      case 'em': return h('em', inline((token as Tokens.Em).tokens))
      case 'del': return h('del', inline((token as Tokens.Del).tokens))
      case 'codespan': return h('code', (token as Tokens.Codespan).text)
      case 'br': return h('br')
      case 'checkbox': return checkbox(token as Tokens.Checkbox)
      case 'link': return link((token as Tokens.Link).href, inline((token as Tokens.Link).tokens))
      case 'image': return link((token as Tokens.Image).href, [(token as Tokens.Image).text || (token as Tokens.Image).href])
      default: return token.raw
    }
  })
}
function link(href: string, inner: VNodeChild[]): VNodeChild {
  if (!isLink(href)) return h(Fragment, inner)
  return h('a', { href, target: '_blank', rel: 'noopener noreferrer', onClick: (event: MouseEvent) => handleExternalLinkClick(event, href) }, inner)
}

function block(token: Token, index: number): VNodeChild {
  const key = `${index}:${token.type}`
  switch (token.type) {
    case 'space': case 'def': return null
    case 'checkbox': return checkbox(token as Tokens.Checkbox)
    case 'heading': {
      // Inside a conversation under the page's own headings: never larger than those.
      const { depth, tokens } = token as Tokens.Heading
      return h(`h${Math.min(6, depth + 3)}`, { key, class: `prose-h prose-h--${Math.min(3, depth)}` }, inline(tokens))
    }
    case 'paragraph': return h('p', { key }, inline((token as Tokens.Paragraph).tokens))
    case 'text': {
      const { tokens, text } = token as Tokens.Text
      return h('p', { key }, tokens?.length ? inline(tokens) : plain(text))
    }
    case 'code': return h(CodeBlock, { key, text: (token as Tokens.Code).text, lang: (token as Tokens.Code).lang ?? '', class: 'prose-code' })
    case 'blockquote': return h('blockquote', { key }, blocks((token as Tokens.Blockquote).tokens))
    case 'hr': return h('hr', { key })
    case 'list': {
      const { ordered, start, items } = token as Tokens.List
      return h(ordered ? 'ol' : 'ul', { key, start: ordered && start !== 1 ? start || undefined : undefined }, items.map((item, at) => h('li', { key: at, class: item.task && 'prose-task' }, [
        // A tight list has no paragraphs in it: its words stand in the line.
        ...item.tokens.map((each, place) => (each.type === 'text' ? h('span', { key: place }, inline((each as Tokens.Text).tokens ?? [each])) : block(each, place))),
      ])))
    }
    case 'table': {
      const { header, rows, align } = token as Tokens.Table
      const cell = (tag: 'th' | 'td') => (each: Tokens.TableCell, at: number) =>
        h(tag, { key: at, style: align[at] ? { textAlign: align[at]! } : undefined }, inline(each.tokens))
      return h('div', { key, class: 'prose-table' }, h('table', [
        h('thead', h('tr', header.map(cell('th')))),
        h('tbody', rows.map((row, at) => h('tr', { key: at }, row.map(cell('td'))))),
      ]))
    }
    default: return h('p', { key }, token.raw)
  }
}
const blocks = (tokens: readonly Token[]) => tokens.map(block)

/** Text as nodes. Each paragraph keeps its place, so that while more is written only the last one is drawn anew. */
export function proseNodes(text: string): VNodeChild[] {
  return blocks(new Lexer({ gfm: true, breaks: true }).lex(text))
}
