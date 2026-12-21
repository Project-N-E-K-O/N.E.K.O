/**
 * The style of a select marked `select-fit` (el-skins/select.css): everything it may show, so it keeps room for the
 * longest of the words in any language and picking another moves nothing. The page's CSS gives the least width.
 */
export function selectFit(words: string[]): Record<'--fit', string> {
  const quoted = words.map((word) => word.replace(/\s+/g, ' ').replace(/["\\]/g, '\\$&'))
  // One to a line: `\a` is a line break in a CSS string, and the space after it ends the escape.
  return { '--fit': `"${quoted.join('\\a ')}"` }
}
