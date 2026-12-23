import { describe, expect, it } from 'vitest'
import type en from './locales/en-US'

const packs = import.meta.glob<{ default: typeof en }>('./locales/*.ts', { eager: true })

describe('hints about a project that is not loaded', () => {
  it.each(Object.entries(packs))('name the switch and the button as the page does (%s)', (_, { default: words }) => {
    const { refresh, unloadedRuntimeInactive, unloadedNotRegistered } = words.authoring
    expect(unloadedRuntimeInactive).toContain(words.power.home.power)
    expect(unloadedRuntimeInactive).toContain(refresh)
    expect(unloadedNotRegistered).toContain(refresh)
  })
})
