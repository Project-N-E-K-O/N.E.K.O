// @vitest-environment happy-dom
import { createPinia } from 'pinia'
import { createApp, defineComponent, h, nextTick, reactive } from 'vue'
import type { Component } from 'vue'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { getCommissionArtifactView, openCommissionArtifactFolder } from '@/api/console'
import type { HandedFileView } from '@/api/console'
import { lookOf } from './files'
import { i18n } from '@/i18n'
import FileFolder from './FileFolder.vue'
import FileView from './FileView.vue'
import MadeList from './MadeList.vue'
import OverviewBar from './OverviewBar.vue'
import type { Artifact, SessionRow } from '../journal/types'
import { AGENCY_WORDS, provideWords } from '../words'

vi.mock('@/api/console', async (load) => ({ ...(await load<typeof import('@/api/console')>()), getCommissionArtifactView: vi.fn(), openCommissionArtifactFolder: vi.fn(), getCommissionPlan: vi.fn(async () => ({ available: false, content: '' })) }))
const words = AGENCY_WORDS['zh-CN'].board.file
const settle = async () => { for (let turn = 0; turn < 6; turn += 1) { await Promise.resolve(); await nextTick() } }
let unmount: (() => void) | null = null
function show(component: Component, props: Record<string, unknown>) {
  const host = document.createElement('div')
  document.body.append(host)
  const app = createApp(defineComponent({ setup: () => { provideWords(); return () => h(component, props) } }))
  app.use(i18n)
  app.use(createPinia())
  app.mount(host)
  unmount = () => { app.unmount(); host.remove() }
  return host
}
beforeEach(() => { (i18n.global.locale as unknown as { value: string }).value = 'zh-CN' })
afterEach(() => { unmount?.(); unmount = null; vi.resetAllMocks(); vi.useRealTimers() })

const item = (name: string): Artifact => ({ id: 'a1', name, mime: 'text/plain', bytes: 2048 })
async function open(name: string, view: HandedFileView) {
  vi.mocked(getCommissionArtifactView).mockResolvedValue(view)
  const host = show(FileView, { commission: 'c 1', item: item(name) })
  await settle()
  return host
}
const texts = (host: Element, of: string) => [...host.querySelectorAll(of)].map((each) => each.textContent)

describe('a file that was handed over, beside the talk', () => {
  it('is, as a PDF, what the browser makes of it, without its bars', async () => {
    // (Nothing is fetched into a frame here, and that is said.)
    vi.spyOn(console, 'error').mockImplementation(() => {})
    const frame = (await open('合同.pdf', { kind: 'pdf' })).querySelector('iframe')!
    expect(frame.getAttribute('src')).toMatch(/\/console\/commissions\/c%201\/artifacts\/a1\/content#toolbar=0&navpanes=0&view=FitH$/)
    expect(frame.title).toBe('合同.pdf')
  })

  it('is, as a document, its headings, lists and tables, and says what is left out', async () => {
    const host = await open('清单.docx', { kind: 'document', truncated: false, blocks: [
      { type: 'heading', level: 1, runs: [{ text: 'Moving' }] }, { type: 'heading', level: 6, marker: '1.', runs: [{ text: 'Rooms' }] },
      { type: 'paragraph', runs: [{ text: 'Mind ' }, { text: 'the glass', bold: true }, { text: ' <b>x</b>', italic: true }, { text: 'both', bold: true, italic: true }] },
      { type: 'item', level: 1, marker: '•', runs: [{ text: 'pots' }] },
      { type: 'table', rows: [[{ text: 'Room', bold: true }, { text: 'Boxes', span: 2 }], [{ text: 'Hall' }, { text: '14' }, { text: '3' }]] },
    ] })
    expect(texts(host, 'h3')).toEqual(['Moving'])
    expect(texts(host, 'h6 span > span')).toEqual(['Rooms'])
    expect(texts(host, 'strong')).toEqual(['the glass', 'both'])
    expect(texts(host, 'strong > em')).toEqual(['both'])
    // What looks like markup in it is the text it is.
    expect(host.querySelector('b')).toBeNull()
    expect(texts(host, 'em')).toEqual([' <b>x</b>', 'both'])
    expect(host.querySelector<HTMLElement>('.fdoc__item')!.style.getPropertyValue('--in')).toBe('1')
    expect([...host.querySelectorAll('td')].map((cell) => [cell.textContent, cell.className, cell.getAttribute('colspan')])).toEqual([
      ['Room', 'is-bold', null], ['Boxes', '', '2'], ['Hall', '', null], ['14', '', null], ['3', '', null],
    ])
    expect(texts(host, '.fview__note')).toEqual([words.only.document])
  })

  it('is, as a workbook, one sheet at a time, each line as long as the longest, and says where there is more', async () => {
    const host = await open('报价.xlsx', { kind: 'sheets', truncated: true, sheets: [
      { name: 'Offers', truncated: false, rows: [['Company', { text: 'Sum', bold: true }], ['One', { text: '1,280.00', number: true }], ['Two', { text: '990.00', number: true }], ['Three']] },
      { name: 'Nothing', truncated: false, rows: [] }, { name: 'Long', truncated: true, rows: [['x']] }, { name: 'Last', truncated: false, rows: [['y']] },
    ] })
    const tabs = [...host.querySelectorAll<HTMLElement>('[data-testid="file-sheets"] button')]
    expect(tabs.map((tab) => [tab.textContent, tab.getAttribute('aria-pressed')])).toEqual([['Offers', 'true'], ['Nothing', 'false'], ['Long', 'false'], ['Last', 'false']])
    expect([...host.querySelectorAll('tr')].map((row) => row.children.length)).toEqual([2, 2, 2, 2])
    // What stands over numbers stands to the right as they do.
    expect(texts(host, '.is-number')).toEqual(['Sum', '1,280.00', '990.00', ''])
    expect(texts(host, '.is-bold')).toEqual(['Sum'])
    expect(host.querySelector('[data-testid="file-cut"]')).toBeNull()
    tabs[1]!.click()
    await nextTick()
    expect(texts(host, '.fview__note')).toEqual([words.emptySheet])
    // Of one there is more, and after the last there are more of them.
    for (const at of [2, 3]) {
      tabs[at]!.click()
      await nextTick()
      expect(host.querySelector('[data-testid="file-cut"]')!.textContent).toBe(words.cut)
    }
  })

  it('says of a sheet that is too large only that, and shows the others', async () => {
    const host = await open('a.xlsx', { kind: 'sheets', truncated: false, sheets: [{ name: 'Big', truncated: true, large: true, rows: [] }, { name: 'Small', truncated: false, rows: [['y']] }] })
    expect(texts(host, '.fview__note')).toEqual([words.why.large])
    host.querySelectorAll<HTMLElement>('[data-testid="file-sheets"] button')[1]!.click()
    await nextTick()
    expect(texts(host, 'td')).toEqual(['y'])
    unmount!()
    // After the last of them there are more all the same.
    const many = await open('a.xlsx', { kind: 'sheets', truncated: true, sheets: [{ name: 'Big', truncated: true, large: true, rows: [] }] })
    expect(texts(many, '.fview__note')).toEqual([words.why.large, words.cut])
  })

  it('that is a picture after all is that, and says what became of it where it is gone in that while', async () => {
    const host = await open('a.png', { kind: 'picture' })
    expect(host.querySelector('img')!.getAttribute('src')).toMatch(/\/artifacts\/a1\/content$/)
    vi.mocked(getCommissionArtifactView).mockResolvedValue({ kind: 'closed', why: 'gone' })
    host.querySelector('img')!.dispatchEvent(new Event('error'))
    await nextTick()
    expect(host.textContent).toContain(words.unread)
    host.querySelector('button')!.click()
    await settle()
    expect(host.querySelector('[data-testid="file-closed"]')!.textContent).toBe(words.why.gone)
  })

  it('of one sheet has nothing to choose', async () => {
    expect((await open('a.csv', { kind: 'sheets', truncated: false, sheets: [{ name: '', truncated: false, rows: [['a']] }] })).querySelector('[data-testid="file-sheets"]')).toBeNull()
  })

  it('is, as slides, what is written on each', async () => {
    const host = await open('a.pptx', { kind: 'slides', truncated: false, slides: [{ number: 1, lines: ['One', 'more'] }, { number: 2, lines: [] }] })
    expect(texts(host, 'li')).toEqual(['第 1 页Onemore', '第 2 页'])
    expect(texts(host, '.fview__text > .fview__note')).toEqual([words.only.slides])
  })

  it('is, as text, that text: a page or a script is not run, and Markdown is drawn', async () => {
    const page = await open('page.html', { kind: 'text', text: '<img src=x onerror=alert(1)>', truncated: true })
    expect(page.querySelector('img')).toBeNull()
    expect(page.querySelector('pre')!.textContent).toBe('<img src=x onerror=alert(1)>')
    expect(page.querySelector('[data-testid="file-cut"]')).not.toBeNull()
    unmount!()
    expect((await open('a.txt', { kind: 'text', text: 'a long line', truncated: false })).querySelector('.nk-code--wrap')).not.toBeNull()
    unmount!()
    const drawn = await open('a.md', { kind: 'markdown', text: '**x** <script>y</script>', truncated: false })
    expect([drawn.querySelector('strong')!.textContent, drawn.querySelector('script')]).toEqual(['x', null])
  })

  it.each([
    { kind: 'text', text: ' \n', truncated: false }, { kind: 'document', blocks: [], truncated: false }, { kind: 'slides', slides: [{ number: 1, lines: [] }], truncated: false },
  ] as HandedFileView[])('says so where there is nothing in it: $kind', async (view) => {
    expect(texts(await open('a', view), '.fview__note')[0]).toBe(words.empty)
  })

  it.each(['kind', 'locked', 'large', 'broken', 'changed', 'gone'] as const)('says why there is nothing to see: %s', async (why) => {
    const said = (await open('a.zip', { kind: 'closed', why })).querySelector('[data-testid="file-closed"]')!
    expect(said.querySelector('p')!.textContent).toBe(words.why[why])
    // What can be done about it stands with it, unless the file is not there.
    vi.mocked(openCommissionArtifactFolder).mockResolvedValue({ success: true })
    said.querySelector<HTMLElement>('[data-testid="file-folder-here"]')?.click()
    expect(vi.mocked(openCommissionArtifactFolder).mock.calls).toEqual(why === 'gone' ? [] : [['c 1', 'a1']])
  })

  it('is asked for again where it could not be read', async () => {
    vi.mocked(getCommissionArtifactView).mockRejectedValueOnce(new Error('down')).mockResolvedValueOnce({ kind: 'text', text: 'here', truncated: false })
    const host = show(FileView, { commission: 'c1', item: item('a.txt') })
    expect(host.textContent).toBe(words.opening)
    await settle()
    expect(host.textContent).toContain(words.unread)
    host.querySelector('button')!.click()
    await settle()
    expect(host.querySelector('pre')!.textContent).toBe('here')
  })
})

describe('where a file lies', () => {
  it('is shown on request, and what is in the way of that is said for a while', async () => {
    vi.useFakeTimers()
    const host = show(FileFolder, { commission: 'c1', item: 'a1' })
    const button = host.querySelector('button')!
    let answer!: (value: { success: boolean }) => void
    vi.mocked(openCommissionArtifactFolder).mockReturnValueOnce(new Promise((done) => { answer = done }))
    button.click()
    await nextTick()
    // Asked for once, however often it is pressed; the keys stay on it.
    expect([button.disabled, button.getAttribute('aria-disabled')]).toEqual([false, 'true'])
    button.click()
    answer({ success: true })
    await settle()
    expect([vi.mocked(openCommissionArtifactFolder).mock.calls, button.getAttribute('aria-disabled'), host.querySelector('[role="status"]')]).toEqual([[['c1', 'a1']], null, null])
    for (const [code, said] of [['place_missing', words.folderGone], ['remote_backend', words.folderElsewhere], ['open_failed', words.folderFailed]] as const) {
      vi.mocked(openCommissionArtifactFolder).mockRejectedValueOnce({ response: { data: { detail: { code } } } })
      button.click()
      await settle()
      expect(host.querySelector('[role="status"]')!.textContent).toBe(said)
    }
    vi.advanceTimersByTime(5000)
    await nextTick()
    expect(host.querySelector('[role="status"]')).toBeNull()
  })
})

describe('the overview, where a file is opened', () => {
  const made: Artifact[] = [{ id: 'a0', name: '动线.png', mime: 'image/png', bytes: 1 }, { id: 'a1', name: '合同.pdf', mime: 'application/pdf', bytes: 2 }, { id: 'a2', name: '说明.txt', mime: 'text/plain', bytes: 3 }]
  it('has it in the place of all of that, under its name, and another one in turn', async () => {
    vi.mocked(getCommissionArtifactView).mockResolvedValue({ kind: 'text', text: 'here', truncated: false })
    const view = vi.fn()
    const props = reactive<Record<string, unknown>>({ row: { id: 's', commission: { id: 'c9' } } as SessionRow, task: null, meter: null, fresh: false, panel: 'made', viewed: { commission: 'c1', made, at: 'a0', file: false }, onView: view })
    const host = show(defineComponent({ setup: () => () => h(OverviewBar, { ...props } as never) }), {})
    expect(host.querySelector('h2')!.textContent).toBe('交付物')
    expect(host.querySelector('[data-testid="file-folder"]')).toBeNull()
    host.querySelector<HTMLElement>('[data-made="a2"] button')!.click()
    expect(view).toHaveBeenCalledWith({ commission: 'c1', made, at: 'a2', file: true })
    props.viewed = { commission: 'c1', made, at: 'a2', file: true }
    await settle()
    const panel = () => host.querySelector('.over__panel.is-file')!
    expect(panel().querySelector('h2')!.textContent).toBe('说明.txt')
    expect(panel().getAttribute('aria-label')).toBe('说明.txt')
    expect(panel().querySelector('pre')!.textContent).toBe('here')
    expect(panel().querySelector('[data-made]')).toBeNull()
    vi.mocked(openCommissionArtifactFolder).mockResolvedValue({ success: true })
    panel().querySelector<HTMLElement>('[data-testid="file-folder"]')!.click()
    expect(openCommissionArtifactFolder).toHaveBeenCalledWith('c1', 'a2')
  })

  it('opens a picture that cannot be fetched any more as a file, which says why', async () => {
    const open = vi.fn()
    const host = show(MadeList, { commission: 'c1', made, look: 'talk', onOpen: open })
    host.querySelector('img')!.dispatchEvent(new Event('error'))
    await nextTick()
    host.querySelector<HTMLElement>('[data-made="a0"] button')!.click()
    expect(open).toHaveBeenCalledWith('a0', true)
  })
})

it('tells the kinds of files apart by their pictures; what it does not know is a plain file', () => {
  const names = ['a.pdf', 'b.DOCX', 'c.csv', 'd.pptx', 'my script.py', 'README.markdown', 'g.zip', 'h.png', 'i.xyz', 'no-end']
  expect(names.map((name) => lookOf(name).icon.name)).toEqual(['file-pdf', 'file-doc', 'file-sheet', 'file-slides', 'file-code', 'file-text', 'archive', 'image', 'file', 'file'])
})
