// @vitest-environment happy-dom
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { createApp, h, nextTick } from 'vue'
import { createI18n } from 'vue-i18n'
import words from '@/i18n/power/en-US'
import PowerHome from '@/views/PowerHome.vue'

// What the home page shows is tested where each part is; here only which of the two views it is.
// The colony draws what it is given for the end of its line below it (the switch between the views).
const stub = vi.hoisted(() => (name: string) => async () => {
  const { defineComponent, h } = await import('vue')
  return {
    // Told to be a module, as a real one is: what loads a component when it is first needed looks for that.
    __esModule: true,
    default: defineComponent({
      name,
      setup: (_, { expose, slots }) => { expose({ load: () => {} }); return () => h('div', { 'data-stub': name }, slots.trail?.()) },
    }),
  }
})
vi.mock('@/components/power/colony/FamiliarColony.vue', stub('colony'))
vi.mock('@/components/power/home/FamiliarBoard.vue', stub('list'))
vi.mock('@/components/power/home/PowerBar.vue', stub('bar'))

let cleanup: (() => void) | undefined
async function flush() {
  for (let i = 0; i < 6; i++) { await Promise.resolve(); await nextTick() }
  await vi.dynamicImportSettled()
  for (let i = 0; i < 4; i++) { await Promise.resolve(); await nextTick() }
}
async function mount() {
  const container = document.createElement('div')
  document.body.append(container)
  const app = createApp({ render: () => h(PowerHome) })
  app.use(createI18n({ legacy: false, locale: 'en-US', messages: { 'en-US': { power: words } } }))
  app.mount(container)
  cleanup = () => { app.unmount(); container.remove() }
  await flush()
}
const shown = () => [...document.querySelectorAll('[data-stub]')].map(element => element.getAttribute('data-stub'))
const view = (name: string) => document.querySelector(`[data-view="${name}"]`) as HTMLElement
/** Where the switch is: in the colony's line (its stub), or in the line below the list (`.trail`). Fails where it is neither. */
function switchIn() {
  const button = view('colony')
  expect(button).toBeTruthy()
  const place = button!.closest('[data-stub], .trail')
  expect(place).toBeTruthy()
  return place!.getAttribute('data-stub') ?? (place!.classList.contains('trail') ? 'trail' : '')
}

beforeEach(() => localStorage.clear())
afterEach(() => { cleanup?.(); cleanup = undefined; document.body.innerHTML = '' })

describe('the two views of the familiars on the home page', () => {
  it('is the colony until the user chooses the list, and the choice is kept', async () => {
    await mount()
    // What NekoPower takes of the machine is said last, below whichever view.
    expect(shown()).toEqual(['colony', 'bar'])
    expect(switchIn()).toBe('colony')
    expect(view('colony').getAttribute('aria-pressed')).toBe('true')
    view('list').click()
    await flush()
    expect(shown()).toEqual(['list', 'bar'])
    expect(switchIn()).toBe('trail')
    expect(view('list').getAttribute('aria-pressed')).toBe('true')

    // Opened again, it is the list; and the colony again once that is chosen.
    cleanup?.()
    await mount()
    expect(shown()).toEqual(['list', 'bar'])
    view('colony').click()
    await flush()
    cleanup?.()
    await mount()
    expect(shown()).toEqual(['colony', 'bar'])
  })

  it('keeps the keyboard on the switch, drawn anew with the view chosen', async () => {
    await mount()
    view('list').focus()
    view('list').click()
    await flush()
    expect(shown()).toEqual(['list', 'bar'])
    expect(document.activeElement).toBe(view('list'))
    view('colony').focus()
    view('colony').click()
    await flush()
    expect(document.activeElement).toBe(view('colony'))
  })

  it('is the colony when what was kept is nothing it knows', async () => {
    localStorage.setItem('neko-power-home-view', 'grid')
    await mount()
    expect(shown()).toEqual(['colony', 'bar'])
  })

  it('keeps the button that summons a familiar where it is when there is no head to put it in', async () => {
    await mount()
    const create = document.querySelector('[data-testid="familiar-create"]')
    expect(create?.closest('.power-home')).toBeTruthy()
    // Lit: nothing is asked on the canvas (Element Plus is not installed here, so the type is what is passed on).
    expect(create?.getAttribute('type')).toBe('primary')
    // They are summoned in the agency's window.
    const opened = vi.spyOn(window, 'open').mockReturnValue(null)
    ;(create as HTMLElement).click()
    expect(opened).toHaveBeenCalledWith(expect.stringMatching(/agency\/summon$/), 'neko_agency', expect.any(String))
    opened.mockRestore()
  })
})
