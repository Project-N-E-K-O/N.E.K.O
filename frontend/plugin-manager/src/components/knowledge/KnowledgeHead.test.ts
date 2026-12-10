// @vitest-environment happy-dom
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { createApp, markRaw, nextTick } from 'vue'
import { createI18n } from 'vue-i18n'
import ElementPlus from 'element-plus'
import enUS from '@/i18n/locales/en-US'
import words from '@/i18n/knowledge-console/en-US'
import { knowledgeStatusLine } from '@/components/layout/knowledgeStatus'
import { KNOWLEDGE_CONSOLE_MESSAGES } from './words'
import { claimKnowledgeHead, knowledgeHead, knowledgeView } from './knowledgeView'

const push = vi.hoisted(() => vi.fn())
vi.mock('vue-router', async (original) => ({ ...(await original<typeof import('vue-router')>()), useRouter: () => ({ push }) }))
import KnowledgeHeadActions from './KnowledgeHeadActions.vue'

const NativeMutationObserver = globalThis.MutationObserver
let cleanup: (() => void) | undefined
let release: (() => void) | undefined

async function flush() { for (let index = 0; index < 10; index++) { await Promise.resolve(); await nextTick() } }

async function mount() {
  const root = document.createElement('div')
  document.body.append(root)
  const app = createApp(KnowledgeHeadActions)
  app.use(ElementPlus)
  app.use(createI18n({ legacy: false, locale: 'en-US', messages: { 'en-US': enUS } }))
  app.mount(root)
  cleanup = () => { app.unmount(); root.remove() }
  await flush()
  return root
}

const button = (root: ParentNode, text: string) => [...root.querySelectorAll<HTMLButtonElement>('button')].find((row) => row.textContent?.trim() === text)!

async function choose(root: HTMLElement, action: string) {
  root.querySelector<HTMLElement>('[data-testid="knowledge-more"]')!.click()
  await vi.waitFor(() => expect(document.querySelector(`[data-action="${action}"]`)).not.toBeNull())
  document.querySelector<HTMLElement>(`[data-action="${action}"]`)!.click()
  await flush()
}

beforeEach(() => {
  vi.stubGlobal('MutationObserver', class extends NativeMutationObserver {
    constructor(callback: MutationCallback) { super(callback); markRaw(this) }
  })
  push.mockClear()
})
afterEach(() => {
  release?.(); release = undefined
  cleanup?.(); cleanup = undefined
  document.body.innerHTML = ''; vi.unstubAllGlobals()
})

describe('the knowledge base’s buttons in the head', () => {
  it('wait until the page is there, then ask it', async () => {
    const root = await mount()
    expect(button(root, words.head.market).disabled).toBe(true)
    expect(button(root, enUS.knowledge.importPack).disabled).toBe(true)
    const page = { importFile: vi.fn(), openMarket: vi.fn(), refresh: vi.fn() }
    release = claimKnowledgeHead(page)
    await flush()
    button(root, words.head.market).click()
    expect(page.openMarket).toHaveBeenCalledTimes(1)
    const input = root.querySelector<HTMLInputElement>('input[type="file"]')!
    expect(input.accept.split(',')).toEqual(['.json', '.zip', '.txt', '.md', '.docx', '.pdf'])
    const file = new File(['{}'], 'pack.json')
    Object.defineProperty(input, 'files', { value: [file], configurable: true })
    input.dispatchEvent(new Event('change', { bubbles: true }))
    expect(page.importFile).toHaveBeenCalledExactlyOnceWith(file)
    await choose(root, 'refresh')
    expect(page.refresh).toHaveBeenCalledTimes(1)
  })

  it('lead to the diagnostics', async () => {
    const root = await mount()
    await choose(root, 'diagnostics')
    expect(push).toHaveBeenCalledExactlyOnceWith('/knowledge/diagnostics')
  })

  it('leave one button lit: the import button, not while a drawer is open over the page', async () => {
    release = claimKnowledgeHead({ importFile: vi.fn(), openMarket: vi.fn(), refresh: vi.fn() })
    const root = await mount()
    expect(root.querySelectorAll('.el-button--primary')).toHaveLength(1)
    knowledgeView.drawerOpen = true
    await flush()
    expect(root.querySelectorAll('.el-button--primary')).toHaveLength(0)
  })

  it('belong to the page that took them last: one still fading out takes nothing away', () => {
    const first = { importFile: vi.fn(), openMarket: vi.fn(), refresh: vi.fn() }
    const second = { importFile: vi.fn(), openMarket: vi.fn(), refresh: vi.fn() }
    const releaseFirst = claimKnowledgeHead(first)
    release = claimKnowledgeHead(second)
    knowledgeStatusLine.value = 'said by the second'
    releaseFirst()
    expect(knowledgeView.ready).toBe(true)
    expect(knowledgeStatusLine.value).toBe('said by the second')
    knowledgeHead.refresh()
    expect(second.refresh).toHaveBeenCalledTimes(1)
    expect(first.refresh).not.toHaveBeenCalled()
    release()
    expect(knowledgeView.ready).toBe(false)
    expect(knowledgeStatusLine.value).toBe('')
  })
})

describe('the knowledge base’s own words', () => {
  type Tree = { [key: string]: string | Tree }
  const leaves = (tree: Tree, prefix = ''): [string, string][] => Object.entries(tree).flatMap(([key, value]) =>
    typeof value === 'string' ? [[prefix + key, value] as [string, string]] : leaves(value, `${prefix}${key}.`))
  const holes = (text: string) => [...new Set([...text.matchAll(/\{(\w+)\}/g)].map((match) => match[1]))].sort()

  it.each(Object.keys(KNOWLEDGE_CONSOLE_MESSAGES))('%s has every word, with the same blanks to fill in', (locale) => {
    const reference = leaves(words as unknown as Tree)
    const own = new Map(leaves(KNOWLEDGE_CONSOLE_MESSAGES[locale as keyof typeof KNOWLEDGE_CONSOLE_MESSAGES] as unknown as Tree))
    expect([...own.keys()].sort()).toEqual(reference.map(([key]) => key).sort())
    for (const [key, text] of reference) expect(holes(own.get(key)!), key).toEqual(holes(text))
  })
})
