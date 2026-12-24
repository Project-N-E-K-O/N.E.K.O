import { describe, expect, it } from 'vitest'
import { selectFit } from './selectFit'

describe('selectFit', () => {
  it('writes one line for each of the words', () => {
    expect(selectFit(['Allow', "Don't allow"])['--fit']).toBe('"Allow\\a Don\'t allow"')
  })

  it('keeps quotes, backslashes and line breaks of a translation inside the CSS string', () => {
    expect(selectFit(['a "b"', 'c\\d', 'e\nf'])['--fit']).toBe('"a \\"b\\"\\a c\\\\d\\a e f"')
  })
})
