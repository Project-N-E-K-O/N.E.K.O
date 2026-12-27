import type { Said } from './words'

/**
 * What stands out in a sentence. In our own words it stands between `**` (`Words.said`); where only some of
 * what is put into them does, that is marked as it is put in. The order of a sentence is its language's, so
 * the words are never cut up for it. Both are drawn by `SaidText`.
 */
const FROM = '\u2068'
const TO = '\u2069'
export const strong = (value: string | number) => `${FROM}${value}${TO}`
/** The sentence in pieces. */
export const piecesOf = (said: string | readonly Said[]): readonly Said[] =>
  typeof said === 'string' ? said.split(new RegExp(`[${FROM}${TO}]`)).map((text, at) => ({ text, strong: at % 2 === 1 })).filter((piece) => piece.text) : said
