import { expect, test, type FrameLocator, type Page } from '@playwright/test'
import { PREVIEW_ORIGIN, stubCorePluginManagerApis, stubPluginPageApis } from './plugin-manager-test-helpers'

/**
 * Forms inside a Hosted TSX panel, in the built console: the real iframe with the real sandbox.
 *
 * A browser decides whether a form may submit before it dispatches the submit event, so a panel
 * whose sandbox forbids submission never runs `onSubmit`, and nothing but a real frame shows it.
 * A sandbox that allows it brings the browser's own submission along, which must neither reload the
 * panel nor leave it (hostedSandbox.ts, ui-kit/runtime.js).
 */

const PLUGIN_ID = 'form_demo'
const OUTSIDE = 'http://outside.example'

const SOURCE = `
import { ActionForm, Form, Page, useLocalState } from '@neko/plugin-ui'
const documentToken = Math.random()
export default function Panel(props) {
  const [sent, setSent] = useLocalState('sent', '')
  const [draft, setDraft] = useLocalState('draft', '')
  const onSubmit = (event) => setSent((previous) => previous + '[' + (event.submitter ? event.submitter.id : 'none') + ':' + event.isTrusted + ']')
  return <Page>
    <p id="document-token">{String(documentToken)}</p>
    <div id="action-form"><ActionForm action={props.actions[0]} submitLabel="Send" successMessage="Saved" /></div>
    <Form onSubmit={onSubmit}>
      <input id="own-input" />
      <button id="own-save">save</button>
      <button id="own-publish">publish</button>
      <button id="own-off" disabled>off</button>
    </Form>
    <Form onSubmit={onSubmit}><input id="only-input" /></Form>
    <p id="sent">{sent}</p>
    <form id="bare-form"><input id="draft" value={draft} onInput={(event) => setDraft(event.target.value)} /><button id="bare">bare</button></form>
    <form onSubmit={(event) => event.stopPropagation()}><button id="stopped">stopped</button></form>
    <button id="by-script" type="button" onClick={() => document.getElementById('bare-form').submit()}>submit()</button>
    <button id="by-request" type="button" onClick={() => document.getElementById('bare-form').requestSubmit()}>requestSubmit()</button>
    <button id="by-hiding-field" type="button" onClick={() => {
      // Made on the click: Playwright calls getAttribute of the forms it meets, and this field hides it.
      const form = document.createElement('form')
      form.innerHTML = '<input type="hidden" name="getAttribute">'
      document.body.append(form)
      form.requestSubmit()
    }}>hiding field</button>
    <form id="outside" method="post" action="${OUTSIDE}/collect"><input name="secret" value="1" /><button id="post-outside">post</button></form>
    <button id="script-outside" type="button" onClick={() => document.getElementById('outside').submit()}>script</button>
    <button id="nested-outside" type="button" onClick={() => {
      const nested = document.createElement('iframe')
      nested.srcdoc = '<form method="post" action="${OUTSIDE}/nested"></form><script>document.forms[0].submit()<' + '/script>'
      document.body.append(nested)
    }}>nested</button>
    <button id="open-note" type="button" onClick={() => document.getElementById('note').showModal()}>note</button>
    <dialog id="note"><form method="dialog"><input name="method" type="hidden" /><button id="close-note">close</button></form></dialog>
  </Page>
}`

/**
 * Wait until the browser gives the panel what the pointer does over it.
 *
 * The panel's sandbox makes it a page of its own, in a process of its own. Its elements are there before its first picture
 * is, and what is pressed until then goes to the page around it (Google Chrome; the browser that comes with Playwright draws
 * it sooner). Nobody presses a button that is not to be seen yet, but a test does.
 */
async function underThePointer(page: Page, frame: FrameLocator) {
  const at = (await page.locator('[data-surface-slot="panel"] iframe').boundingBox())!
  let moves = 0
  await expect.poll(async () => {
    await page.mouse.move(at.x + 2 + (moves++ % 2), at.y + 2)
    return frame.locator('html').evaluate((el) => el.matches(':hover'))
  }, { intervals: [20, 50, 100] }).toBe(true)
}

async function openPanel(page: Page) {
  const calls: unknown[] = []
  const outside: string[] = []
  await page.addInitScript(() => localStorage.setItem('locale', 'en-US'))
  await page.routeWebSocket('**/*', () => {})
  await stubCorePluginManagerApis(page)
  await stubPluginPageApis(page, PLUGIN_ID)
  const plugin = { id: PLUGIN_ID, name: 'Form demo', description: '', version: '1.0.0', type: 'plugin', status: 'running', entries: [] }
  await page.route('**/plugins?*', (route) => route.fulfill({ json: { plugins: [plugin], message: '' } }))
  await page.route('**/plugin/status*', (route) => route.fulfill({ json: { plugins: { [PLUGIN_ID]: 'running' } } }))
  await page.route(`**/plugin/${PLUGIN_ID}/surfaces*`, (route) => route.fulfill({ json: {
    surfaces: [{ id: 'main', kind: 'panel', mode: 'hosted-tsx', entry: 'ui/panel.tsx', title: 'Form demo', available: true }],
    warnings: [],
  } }))
  await page.route(`**/plugin/${PLUGIN_ID}/hosted-ui/source*`, (route) => route.fulfill({ json: { source: SOURCE, dependencies: [] } }))
  await page.route(`**/plugin/${PLUGIN_ID}/hosted-ui/context*`, (route) => route.fulfill({ json: {
    plugin, state: {}, entries: [], config: { schema: {}, value: {}, readonly: true }, warnings: [],
    actions: [{
      id: 'save', entry_id: 'save', label: 'Save', confirm: 'Really save?',
      input_schema: { type: 'object', required: ['name'], properties: { name: { type: 'string', title: 'Name' } } },
    }],
  } }))
  await page.route(`**/plugin/${PLUGIN_ID}/hosted-ui/action/save`, (route) => {
    calls.push(route.request().postDataJSON().args)
    return route.fulfill({ json: { plugin_id: PLUGIN_ID, action_id: 'save', result: { ok: true } } })
  })
  await page.route(`${OUTSIDE}/**`, (route) => {
    outside.push(`${route.request().method()} ${route.request().url()}`)
    return route.fulfill({ contentType: 'text/html', body: 'outside' })
  })
  await page.goto(`${PREVIEW_ORIGIN}/ui/plugins/${PLUGIN_ID}?tab=panel`)
  const frame = page.frameLocator('[data-surface-slot="panel"] iframe')
  await expect(frame.locator('#document-token')).toBeVisible({ timeout: 15_000 })
  await underThePointer(page, frame)
  return { frame, calls, outside, token: await frame.locator('#document-token').textContent() }
}

const nameInput = (frame: FrameLocator) => frame.locator('#action-form input')

test('ActionForm: the submit button validates, asks the host and calls the action', async ({ page }) => {
  const { frame, calls } = await openPanel(page)
  const send = frame.getByRole('button', { name: 'Send', exact: true })
  await send.click()
  await expect(frame.locator('#action-form .neko-field-error')).toBeVisible()
  expect(calls).toEqual([])

  await nameInput(frame).fill('mochi')
  await send.click()
  await expect(page.getByTestId('action-confirm-dialog')).toContainText('Really save?')
  expect(calls, 'called before the user confirmed').toEqual([])
  await page.getByTestId('action-confirm-ok').click()
  await expect(frame.locator('#action-form')).toContainText('Saved')
  expect(calls).toEqual([{ name: 'mochi' }])
})

test('ActionForm: Enter in a field submits like the button', async ({ page }) => {
  const { frame, calls } = await openPanel(page)
  await nameInput(frame).fill('mochi')
  await nameInput(frame).press('Enter')
  await page.getByTestId('action-confirm-ok').click()
  await expect(frame.locator('#action-form')).toContainText('Saved')
  expect(calls).toEqual([{ name: 'mochi' }])
})

test('Form: onSubmit runs as a user action and knows which button submitted', async ({ page }) => {
  const { frame } = await openPanel(page)
  const sent = frame.locator('#sent')
  await frame.locator('#own-publish').click()
  await expect(sent).toHaveText('[own-publish:true]')
  await frame.locator('#own-off').click({ force: true })
  await frame.locator('#own-input').press('Enter')
  await expect(sent).toHaveText('[own-publish:true][own-save:true]')
  await frame.locator('#only-input').press('Enter')
  await expect(sent).toHaveText('[own-publish:true][own-save:true][none:true]')
})

test('Enter that commits an input method composition does not submit', async ({ page }) => {
  const { frame } = await openPanel(page)
  const input = frame.locator('#own-input')
  await input.click()
  const cdp = await page.context().newCDPSession(page)
  await cdp.send('Input.imeSetComposition', { text: '你好', selectionStart: 2, selectionEnd: 2 })
  await cdp.send('Input.dispatchKeyEvent', { type: 'rawKeyDown', key: 'Process', code: 'Enter', windowsVirtualKeyCode: 229 })
  await cdp.send('Input.insertText', { text: '你好' })
  await cdp.send('Input.dispatchKeyEvent', { type: 'keyUp', key: 'Enter', code: 'Enter', windowsVirtualKeyCode: 13 })
  await expect(input).toHaveValue('你好')
  await input.press('Enter')
  await expect(frame.locator('#sent')).toHaveText('[own-save:true]')
})

test('a form left to itself neither reloads the panel nor loses what was typed', async ({ page }) => {
  const { frame, token } = await openPanel(page)
  await frame.locator('#draft').fill('keep me')
  await frame.locator('#draft').press('Enter')
  for (const id of ['bare', 'stopped', 'by-request', 'by-script', 'by-hiding-field']) await frame.locator(`#${id}`).click()
  // A reload starts after the event; give it the time to show.
  await page.waitForTimeout(500)
  await expect(frame.locator('#document-token')).toHaveText(token!)
  await expect(frame.locator('#draft')).toHaveValue('keep me')
})

test('no form of a panel reaches another address', async ({ page }) => {
  const { frame, outside, token } = await openPanel(page)
  for (const id of ['post-outside', 'script-outside', 'nested-outside']) await frame.locator(`#${id}`).click()
  await page.waitForTimeout(500)
  await expect(frame.locator('#document-token')).toHaveText(token!)
  expect(outside).toEqual([])
})

test('a form with method="dialog" still closes its dialog', async ({ page }) => {
  const { frame, token } = await openPanel(page)
  await frame.locator('#open-note').click()
  await frame.locator('#close-note').click()
  await expect(frame.locator('#note')).toBeHidden()
  await expect(frame.locator('#document-token')).toHaveText(token!)
})
