/** A name or a number that is to stand out in a sentence: marked as it is put into the words, drawn by `SaidText`. The order of a sentence is its language's, so the words are never cut up for it. */
const FROM = '\u2068'
const TO = '\u2069'
export const strong = (value: string | number) => `${FROM}${value}${TO}`
/** The sentence in pieces; every other one stands out. */
export const piecesOf = (text: string) => text.split(new RegExp(`[${FROM}${TO}]`))
