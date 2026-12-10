import { expect, type Page } from '@playwright/test'
import { PREVIEW_ORIGIN, appearanceTest } from './plugin-manager-test-helpers'

/**
 * The knowledge base as a user meets it: its three tabs in the console's row of tabs, the entries'
 * search and pages, a pack's drawer, importing a document, and the way to the diagnostics.
 * Every request is answered here (appearanceTest fails on any other).
 */

type Mutation = { path: string; body: unknown }

function pack(id: string, name: string, extra: Record<string, unknown> = {}) {
  return {
    pack_id: id, pack_sha256: 'a'.repeat(64), policy_revision: { epoch: 'e2e', counter: 1 }, source: { name, homepage: '', license: '' },
    declared_material_type: 'knowledge', material_type_override: null, effective_material_type: 'knowledge',
    entries: 12, disabled_entries: 0, auto_context: false, local_embedding: true, enabled: true, origin: 'imported', sources_managed: true, retained: false,
    chunks_total: 24, chunks_ready: 24, chunks_failed: 0, export_ready: true, vector_state: 'complete', broken: false, subscription: null,
    installed_at: '', updated_at: '', ...extra,
  }
}

async function knowledgeFixture(page: Page, morePacks = 0) {
  const packs = [
    pack('imp.appliances', 'Appliance manuals'),
    pack('mkt.plants', 'House plants', { origin: 'market', sources_managed: false, enabled: false }),
    ...Array.from({ length: morePacks }, (_, index) => pack(`imp.more-${index}`, `Pack ${index}`)),
  ]
  const entries = Array.from({ length: 45 }, (_, index) => ({
    pack_id: 'imp.appliances', title: `Entry ${index + 1}`, terms: { alias: ['other name'], recognition: [] }, tags: [], summary: '',
    content_preview: `What entry ${index + 1} says`, material_type: 'knowledge', source: packs[0]!.source, disabled: false,
  }))
  const jobs = [{
    job_id: 'export-1', pack_id: 'imp.appliances', kind: 'pack_export', state: 'active', reason: '', entries_total: 12, chunks_total: 24,
    created_at: '2026-12-08T09:20:00Z', updated_at: '',
    result: { artifact_id: 'f'.repeat(64), sha256: 'f'.repeat(64), bytes: 2048, filename: 'x.neko-knowledge.zip', format_version: 2, pack_id: 'imp.appliances', version: '1', name: 'Appliance manuals' },
  }]
  const mutations: Mutation[] = []
  const searches: string[] = []
  await page.route('**/market/knowledge/**', async (route) => {
    const request = route.request()
    const url = new URL(request.url())
    const path = url.pathname.replace('/market/knowledge/', '')
    if (request.method() === 'POST') {
      const json = request.headers()['content-type']?.includes('json') && path !== 'packs/import'
      mutations.push({ path, body: json ? request.postDataJSON() : null })
    }
    switch (path) {
      case 'status':
        return route.fulfill({ json: { ok: true, status: {
          state: 'ready', error_code: '', embedding: { state: 'ready', model_id: 'fixture-model' }, ready: true, enabled: true, tool_available: true,
          packs: packs.length, entries: 24, disabled_entries: 0, knowledge_packs: 2, corpus_packs: 0, knowledge_entries: 24, corpus_entries: 0,
          chunks_total: 48, chunks_ready: 36, chunks_failed: 0, indexed_percent: 75, broken_packs: [], sources: [],
        } } })
      case 'packs': return route.fulfill({ json: { ok: true, packs } })
      case 'packs/jobs': return route.fulfill({ json: { ok: true, jobs } })
      case 'entries': {
        const query = decodeURIComponent(request.headers()['x-knowledge-query'] || '')
        searches.push(query)
        const found = entries.filter((entry) => entry.title.includes(query))
        const offset = Number(url.searchParams.get('offset') || 0)
        const limit = Number(url.searchParams.get('limit') || 50)
        return route.fulfill({ json: { ok: true, total: query ? null : found.length, offset, limit, has_more: offset + limit < found.length, items: found.slice(offset, offset + limit) } })
      }
      case 'entry': {
        const title = decodeURIComponent(request.headers()['x-knowledge-title'] || '')
        return route.fulfill({ json: { ok: true, entry: { ...entries.find((entry) => entry.title === title), content: `All that ${title} says` } } })
      }
      case 'entry/disabled': {
        const body = request.postDataJSON()
        entries.find((entry) => entry.title === body.title)!.disabled = body.disabled
        return route.fulfill({ json: { ok: true, disabled: body.disabled } })
      }
      case 'sources': return route.fulfill({ json: { ok: true, sources: [{ doc_id: 'd1', name: 'washer.pdf', current_version: 2, versions_count: 2, chars: 18240, updated_at: '' }] } })
      case 'sources/preview': return route.fulfill({ json: { ok: true, pack_id: 'imp.new', preview: { preview_id: 'p1', doc_id: 'd9', sha256: 'c'.repeat(64), name: 'vacuum.txt', content: 'Clear the dust box weekly.', chars: 26, sections: [] } } })
      case 'sources/commit': return route.fulfill({ json: { ok: true, pack_id: 'imp.new', job_id: 'job-new', state: 'active' } })
      case 'packs/index-policy': return route.fulfill({ json: { ok: true, local_embedding: request.postDataJSON().local_embedding_enabled } })
      case 'diagnostics/recent': return route.fulfill({ json: { ok: true, queries: [{ timestamp: '2026-12-10T08:00:00Z', mode: 'lookup', result: 'matched', retrieval_mode: 'hybrid', hits: 2, entry_title: 'Entry 1', pack_id: 'imp.appliances', elapsed_ms: 9, error_type: '' }], index_batches: [] } })
      default: return route.fulfill({ json: { ok: true } })
    }
  })
  return { mutations, searches }
}

const live = '.console-page:not([aria-hidden="true"])'
const tabLink = (page: Page, id: string) => page.locator(`${live} .console-tabs [data-tab="${id}"]`)
const currentTab = (page: Page) => page.locator(`${live} .console-tabs [aria-current="page"]`)
const panel = (page: Page, id: string) => page.locator(`.knowledge-tab[data-tab-panel="${id}"]:not([inert])`)
const packRow = (page: Page, id: string) => page.locator(`[data-pack-id="${id}"]`).first()
const drawer = (page: Page) => page.locator('.knowledge-pack-drawer.open')

appearanceTest('its tabs have addresses, and the old address opens the first of them', async ({ page }) => {
  await knowledgeFixture(page)
  await page.emulateMedia({ reducedMotion: 'reduce' })
  // The main program's link, with what it adds to it (main_routers/agent_router.py).
  await page.goto(`${PREVIEW_ORIGIN}/ui/knowledge?v=7`)
  await expect(currentTab(page)).toHaveText('Overview')
  await expect(panel(page, 'overview')).toContainText('Look things up while chatting')
  await expect(page.getByTestId('console-status')).toHaveText('What she can look up while chatting: 12 entries in use')
  await expect(page.getByTestId('knowledge-index')).toHaveText('Vectors 36 / 48, 75%')

  await tabLink(page, 'entries').click()
  await expect(page).toHaveURL(/\/ui\/knowledge\?tab=entries$/)
  await expect(panel(page, 'entries').locator('[data-entry]')).toHaveCount(20)

  await page.goto(`${PREVIEW_ORIGIN}/ui/knowledge?tab=packs`)
  await expect(currentTab(page)).toHaveText('Data packs')
  await expect(panel(page, 'packs').getByTestId('knowledge-pack-count')).toHaveText('2 data packs, 1 on')
  // What was exported has a part of its own here.
  await expect(page.getByTestId('knowledge-completed-exports').locator('.artifact-name')).toHaveText('Appliance manuals')
})

appearanceTest('one tab gives way to another under a head that stays: never empty, only the new one moves, back to the top', async ({ page }) => {
  // Both tabs longer than the window: the next one would otherwise stay scrolled where the last one was.
  await knowledgeFixture(page, 30)
  await page.emulateMedia({ reducedMotion: 'no-preference' })
  await page.goto(`${PREVIEW_ORIGIN}/ui/knowledge?tab=entries`)
  await expect(panel(page, 'entries').locator('[data-entry]')).toHaveCount(20)
  await page.evaluate(() => { document.querySelector('.app-main')!.scrollTop = 500 })
  const swap = await page.evaluate(async () => {
    const scope = document.querySelector<HTMLElement>('.console-page:not([aria-hidden="true"])')!
    const head = scope.querySelector<HTMLElement>('.console-head')!
    const actions = scope.querySelector<HTMLElement>('[data-testid="knowledge-head-actions"]')!
    const frames: { best: number; oldLeft: number | null; oldTop: number | null; newLeft: number | null }[] = []
    const old = document.querySelector<HTMLElement>('[data-tab-panel="entries"]')!
    const at = old.getBoundingClientRect()
    scope.querySelector<HTMLElement>('.console-tabs [data-tab="packs"]')!.click()
    const from = performance.now()
    while (performance.now() - from < 900) {
      await new Promise(requestAnimationFrame)
      const leaving = document.querySelector<HTMLElement>('[data-tab-panel="entries"]')
      const entering = document.querySelector<HTMLElement>('[data-tab-panel="packs"]')
      const seen = (element: HTMLElement | null) => (element ? Number(getComputedStyle(element).opacity) : 0)
      frames.push({
        best: Math.max(seen(leaving), seen(entering)),
        oldLeft: leaving && entering ? leaving.getBoundingClientRect().left - at.left : null,
        oldTop: leaving && entering ? leaving.getBoundingClientRect().top - at.top : null,
        newLeft: entering ? entering.getBoundingClientRect().left : null,
      })
    }
    const end = frames.at(-1)!.newLeft!
    return {
      minBest: Math.min(...frames.map((frame) => frame.best)),
      oldMoved: Math.max(0, ...frames.flatMap((frame) => [frame.oldLeft, frame.oldTop]).filter((value) => value !== null).map((value) => Math.abs(value!))),
      shifts: frames.filter((frame) => frame.newLeft !== null).map((frame) => frame.newLeft! - end),
      sawBoth: frames.some((frame) => frame.oldLeft !== null),
      headKept: head.isConnected && actions.isConnected,
      scrolled: document.querySelector('.app-main')!.scrollTop,
    }
  })
  expect(swap.sawBoth).toBe(true)
  expect(swap.minBest).toBeGreaterThan(0.3)
  expect(swap.oldMoved).toBeLessThanOrEqual(1)
  // In from the right (its tab is on the right), by no more than twelve pixels.
  expect(Math.max(...swap.shifts)).toBeGreaterThan(0)
  expect(Math.max(...swap.shifts.map(Math.abs))).toBeLessThanOrEqual(12.5)
  expect(Math.min(...swap.shifts)).toBeGreaterThanOrEqual(-0.5)
  expect(swap.headKept).toBe(true)
  expect(swap.scrolled).toBe(0)
})

appearanceTest('finding an entry: typing searches once it pauses, a page turned starts at its top, its drawer turns it off', async ({ page }) => {
  const { mutations, searches } = await knowledgeFixture(page)
  await page.emulateMedia({ reducedMotion: 'reduce' })
  await page.goto(`${PREVIEW_ORIGIN}/ui/knowledge?tab=entries`)
  const rows = panel(page, 'entries').locator('[data-entry]')
  await expect(rows).toHaveCount(20)
  await expect(page.getByTestId('knowledge-entry-count')).toHaveText('45 entries')

  await page.evaluate(() => { const main = document.querySelector('.app-main')!; main.scrollTop = main.scrollHeight })
  await page.locator('[data-pager="next"]').click()
  await expect(rows.first()).toHaveAttribute('data-entry', 'Entry 21')
  await expect(page.getByTestId('knowledge-search')).toBeInViewport()
  await expect(rows.first()).toBeInViewport()

  await page.getByTestId('knowledge-search').pressSequentially('Entry 4', { delay: 15 })
  await expect(rows).toHaveCount(7)
  // Not a request for every key.
  expect(searches.filter(Boolean)).toEqual(['Entry 4'])
  await page.getByTestId('knowledge-search').fill('nothing like it')
  await expect(page.getByTestId('knowledge-no-match')).toBeVisible()
  await page.getByRole('button', { name: 'Show all' }).click()
  await expect(rows).toHaveCount(20)

  await rows.first().click()
  const entry = page.locator('.knowledge-entry-drawer.open')
  await expect(entry.getByTestId('knowledge-entry-content')).toHaveText('All that Entry 1 says')
  await entry.getByTestId('knowledge-entry-switch').click()
  await expect(entry.locator('.console-drawer__sub .state-dot')).toHaveText('Off')
  await expect(rows.first().locator('.state-dot')).toHaveText('Off')
  expect(mutations).toEqual([{ path: 'entry/disabled', body: { pack_id: 'imp.appliances', title: 'Entry 1', disabled: true } }])
})

appearanceTest('a pack: its row opens the drawer, its switch does not; what is set there is sent', async ({ page }) => {
  const { mutations } = await knowledgeFixture(page)
  await page.emulateMedia({ reducedMotion: 'reduce' })
  await page.goto(`${PREVIEW_ORIGIN}/ui/knowledge?tab=packs`)
  // Turning one on asks first (what it says may reach a cloud model); saying no changes nothing.
  await packRow(page, 'mkt.plants').locator('.el-switch').click()
  const confirm = page.locator('.el-message-box')
  await expect(confirm).toBeVisible()
  await expect(drawer(page)).toHaveCount(0)
  await confirm.getByRole('button', { name: 'Cancel' }).click()
  await expect(confirm).toBeHidden()
  expect(mutations).toEqual([])

  // Anywhere on the row: its far middle here.
  const row = await packRow(page, 'imp.appliances').boundingBox()
  await page.mouse.click(row!.x + row!.width / 2, row!.y + row!.height / 2)
  await expect(drawer(page).locator('.console-drawer__title')).toHaveText('Appliance manuals')
  await drawer(page).getByTestId('pack-drawer-vectors').click()
  await expect.poll(() => mutations).toEqual([{ path: 'packs/index-policy', body: { pack_id: 'imp.appliances', local_embedding_enabled: false } }])
  await drawer(page).locator('[data-tab="documents"]').click()
  await expect(drawer(page).locator('.doc-row__name')).toHaveText('washer.pdf')
  await expect(drawer(page).locator('.doc-row__meta')).toHaveText('18,240 characters, version 2')
  await drawer(page).locator('[data-tab="exports"]').click()
  await expect(drawer(page).getByRole('button', { name: 'Export data package' })).toBeEnabled()
  await page.keyboard.press('Escape')
  await expect(drawer(page)).toHaveCount(0)
})

appearanceTest('a document is read through before it is imported, from any of the tabs', async ({ page }) => {
  const { mutations } = await knowledgeFixture(page)
  await page.emulateMedia({ reducedMotion: 'reduce' })
  await page.goto(`${PREVIEW_ORIGIN}/ui/knowledge?tab=entries`)
  await expect(panel(page, 'entries').locator('[data-entry]')).toHaveCount(20)
  const picker = page.waitForEvent('filechooser')
  await page.getByTestId('knowledge-import').getByRole('button').click()
  await (await picker).setFiles({ name: 'vacuum.txt', mimeType: 'text/plain', buffer: Buffer.from('Clear the dust box weekly.') })
  const dialog = page.getByRole('dialog', { name: 'Import a document' })
  // A new pack is what it goes into unless another is chosen.
  await expect(dialog.locator('.el-select')).toContainText('Create a new pack')
  await dialog.getByRole('button', { name: 'Preview document' }).click()
  await expect(dialog.getByTestId('source-preview')).toHaveText('Clear the dust box weekly.')
  expect(mutations.map(({ path }) => path)).toEqual(['sources/preview'])
  await dialog.getByRole('button', { name: 'Confirm import' }).click()
  await expect(dialog).toBeHidden()
  expect(mutations.at(-1)).toEqual({ path: 'sources/commit', body: { preview_id: 'p1', sha256: 'c'.repeat(64), enabled: false, enabled_confirmed: false } })
})

appearanceTest('the diagnostics are found under "more", with a way back', async ({ page }) => {
  await knowledgeFixture(page)
  await page.emulateMedia({ reducedMotion: 'reduce' })
  await page.goto(`${PREVIEW_ORIGIN}/ui/knowledge`)
  await page.getByTestId('knowledge-more').click()
  await page.locator('.action-menu__popper:visible [data-action="diagnostics"]').click()
  await expect(page).toHaveURL(/\/ui\/knowledge\/diagnostics$/)
  await expect(page.getByRole('heading', { name: 'Knowledge diagnostics' })).toBeVisible()
  await expect(page.locator('.diagnostics-table')).toContainText('Entry 1')
  await page.getByTestId('knowledge-diagnostics-back').click()
  await expect(currentTab(page)).toHaveText('Overview')
})
