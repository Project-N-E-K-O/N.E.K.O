import { describe, expect, it } from 'vitest'
import { SUPPORTED_LOCALES } from '@/i18n'
import { POWER_CARD_MESSAGES } from './powerCardWords'

describe('the words of the card that asks before NekoPower is switched off', () => {
  it('are there in every language the console speaks', () => {
    expect(Object.keys(POWER_CARD_MESSAGES).sort()).toEqual([...SUPPORTED_LOCALES].sort())
    for (const [locale, words] of Object.entries(POWER_CARD_MESSAGES)) {
      expect(Object.keys(words), locale).toEqual(['ask', 'sleep', 'then'])
      for (const word of Object.values(words)) expect(word.trim(), locale).not.toBe('')
    }
  })
})
