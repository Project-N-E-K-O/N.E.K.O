/**
 * A name folded into lines and cut off after the last one (-webkit-line-clamp): the whole of it as the
 * element's title, and none while it all shows. For `@pointerenter` on the element with the text.
 */
export function titleWhenCut(event: Event) {
  const element = event.currentTarget as HTMLElement
  // More than half a line hidden: letters alone may reach a pixel or two past a tight line.
  const cut = element.scrollHeight - element.clientHeight > Number.parseFloat(getComputedStyle(element).lineHeight) / 2
    || element.scrollWidth > element.clientWidth
  if (cut) element.title = element.textContent?.trim() ?? ''
  else element.removeAttribute('title')
}
