import { nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import type { Ref } from 'vue'

export interface AskRect {
  left: number
  top: number
  right: number
  bottom: number
}
interface Anchor {
  x: number
  y: number
  leader: boolean
}
interface Bounds {
  width: number
  height: number
}
export interface AskSpot extends AskRect {
  below: boolean
}

export function overlaps(a: AskRect, b: AskRect, gap = 5): boolean {
  return (
    a.left < b.right + gap &&
    a.right > b.left - gap &&
    a.top < b.bottom + gap &&
    a.bottom > b.top - gap
  )
}

/** Keep the pointer over its familiar, trying both sides before falling back to a full question. */
export function placeAsk(
  anchor: Anchor,
  box: Bounds,
  bounds: Bounds,
  blockers: AskRect[],
  verticalOverflow = 0
): AskSpot | null {
  const clamp = (x: number) => Math.max(2, Math.min(bounds.width - box.width - 2, x))
  const base = clamp(anchor.x - box.width / 2)
  for (const below of anchor.y < 150 ? [true, false] : [false, true]) {
    const top = below ? anchor.y + 40 : anchor.y - (anchor.leader ? 52 : 44) - box.height
    if (
      top < (verticalOverflow ? -verticalOverflow : 32) ||
      top + box.height > bounds.height - 4 + verticalOverflow
    )
      continue
    for (const shift of [0, -32, 32, -64, 64, -96, 96]) {
      const left = clamp(base + shift)
      if (anchor.x - left < 10 || anchor.x - left > box.width - 10) continue
      const spot = { left, top, right: left + box.width, bottom: top + box.height, below }
      if (!blockers.some((other) => overlaps(spot, other))) return spot
    }
  }
  return null
}

interface Member {
  id: string
  leader: boolean
}
interface Placement {
  labels: Record<string, AskSpot>
  fallbacks: string[]
  card: { id: string; spot: AskSpot; width: number; anchor: number } | null
}

/** Measure real cards and moving cat hit boxes; never move the stored colony coordinates. */
export function useAskPlacement(options: {
  land: Ref<HTMLElement | null>
  members: Ref<Member[]>
  asking: Ref<Member[]>
  opened: Ref<string>
  held?: Ref<string>
  origin: (id: string) => { x: number; y: number }
  size: () => Bounds
  noRoom: (id: string) => void
}) {
  const placement = ref<Placement>({ labels: {}, fallbacks: [], card: null })
  let frame = 0
  let last = 0
  let fingerprint = ''
  let preparation: Promise<void> | undefined
  let disposed = false
  let cardObserver: ResizeObserver | undefined
  let observedCard: HTMLElement | undefined

  function observeCard(node?: HTMLElement) {
    if (observedCard === node) return
    cardObserver?.disconnect()
    observedCard = node
    if (node) cardObserver?.observe(node)
  }

  function publish(next: Placement) {
    const key = JSON.stringify(next)
    if (key !== fingerprint) {
      fingerprint = key
      placement.value = next
    }
  }

  function local(el: Element, host: DOMRect): AskRect {
    const box = el.getBoundingClientRect()
    return {
      left: box.left - host.left,
      top: box.top - host.top,
      right: box.right - host.left,
      bottom: box.bottom - host.top,
    }
  }

  function measure(): void | Promise<void> {
    if (preparation) return preparation
    const host = options.land.value
    if (!host || disposed) return
    const rect = host.getBoundingClientRect()
    const bounds = {
      width: host.clientWidth || options.size().width,
      height: host.clientHeight || options.size().height,
    }
    const catRects = new Map<string, AskRect>()
    const anchors = new Map<string, Anchor>()
    for (const member of options.members.value) {
      const node = [...host.querySelectorAll<HTMLElement>('[data-cat]')].find(
        (el) => el.dataset.cat === member.id
      )
      const box = node?.offsetWidth ? local(node, rect) : null
      const origin = options.origin(member.id)
      const x = box && box.right > box.left ? (box.left + box.right) / 2 : origin.x * bounds.width
      const y = box && box.bottom > box.top ? (box.top + box.bottom) / 2 : origin.y * bounds.height
      anchors.set(member.id, { x, y, leader: member.leader })
      catRects.set(
        member.id,
        box && box.right > box.left
          ? box
          : { left: x - 46, right: x + 46, top: y - 35, bottom: y + 35 }
      )
    }
    const labels: Record<string, AskSpot> = {}
    const fallbacks: string[] = []
    const occupied: AskRect[] = []
    for (const member of options.asking.value) {
      const node = [...host.querySelectorAll<HTMLElement>('[data-ask-label]')].find(
        (el) => el.dataset.askLabel === member.id
      )
      const anchor = anchors.get(member.id)!
      const box = { width: node?.offsetWidth || 72, height: node?.offsetHeight || 20 }
      const blockers = [...catRects.entries()]
        .filter(([id]) => id !== member.id)
        .map(([, box]) => box)
        .concat(occupied)
      const previous = placement.value.labels[member.id]
      const expectedTop = previous?.below
        ? anchor.y + 40
        : anchor.y - (anchor.leader ? 52 : 44) - box.height
      const reusable =
        previous &&
        previous.top >= 32 &&
        previous.bottom <= bounds.height - 4 &&
        previous.left >= 2 &&
        previous.right <= bounds.width - 2 &&
        Math.abs(previous.top - expectedTop) < 1 &&
        Math.abs(previous.right - previous.left - box.width) < 0.5 &&
        Math.abs(previous.bottom - previous.top - box.height) < 0.5 &&
        anchor.x - previous.left >= 10 &&
        previous.right - anchor.x >= 10 &&
        !blockers.some((other) => overlaps(previous, other))
      const spot = reusable ? previous : placeAsk(anchor, box, bounds, blockers)
      if (spot) {
        labels[member.id] = spot
        occupied.push(spot)
      } else fallbacks.push(member.id)
    }
    const id = options.opened.value
    const suspended = id && options.held?.value === id
    let card: Placement['card'] =
      suspended && placement.value.card?.id === id ? placement.value.card : null
    if (!id || (!suspended && !options.asking.value.some((member) => member.id === id)))
      observeCard()
    if (id && options.asking.value.some((member) => member.id === id)) {
      if (placement.value.card?.id !== id) {
        const rendered = [...host.querySelectorAll<HTMLElement>('[data-ask-fallback]')].map(
          (el) => el.dataset.askFallback
        )
        if (
          rendered.length !== fallbacks.length ||
          fallbacks.some((other) => !rendered.includes(other))
        ) {
          // Mount the current entrances before accepting the first card position.
          publish({ labels, fallbacks, card: null })
          preparation = nextTick().then(() => {
            preparation = undefined
            return measure()
          })
          return preparation
        }
      }
      const node = [...host.querySelectorAll<HTMLElement>('[data-ask-of]')]
        .find((el) => el.dataset.askOf === id)
        ?.querySelector<HTMLElement>('[data-ask-bubble]')
      observeCard(node ?? undefined)
      if (node) {
        const width = Math.min(216, bounds.width - 4)
        const anchor = anchors.get(id)!
        const blockers = [...catRects.entries()]
          .filter(([other]) => other !== id)
          .map(([, box]) => box)
          .concat(
            Object.entries(labels)
              .filter(([other]) => other !== id)
              .map(([, box]) => box)
          )
        const field = host.closest('[data-testid="colony-field"]')
        const title = host.querySelector<HTMLElement>('.land-name')
        if (title?.offsetWidth) blockers.push(local(title, rect))
        for (const other of field?.querySelectorAll<HTMLElement>(
          '[data-cat], [data-ask-label], [data-ask-fallback], .land-name'
        ) ?? []) {
          if (
            (other.closest('[data-territory]') !== host ||
              other.hasAttribute('data-ask-fallback')) &&
            other.dataset.askFallback !== id &&
            other.offsetWidth &&
            getComputedStyle(other).visibility !== 'hidden'
          )
            blockers.push(local(other, rect))
        }
        const height = node.offsetHeight || 80
        const spot =
          placeAsk(anchor, { width, height }, bounds, blockers) ??
          placeAsk(anchor, { width, height }, bounds, blockers, 128)
        if (spot) card = { id, spot, width, anchor: anchor.x }
        else if (placement.value.card?.id === id) {
          // Keep the mounted reply and draft when a later obstruction prevents a new placement.
          const previous = placement.value.card.spot
          const left = Math.max(2, Math.min(bounds.width - width - 2, previous.left))
          const top = previous.below ? previous.top : previous.bottom - height
          card = {
            id,
            width,
            anchor: anchor.x,
            spot: { ...previous, left, right: left + width, top, bottom: top + height },
          }
        } else options.noRoom(id)
      }
    }
    publish({ labels, fallbacks, card })
  }

  function tick(time: number) {
    frame = 0
    if (!document.hidden && options.asking.value.length && time - last > 100) {
      last = time
      measure()
    }
    if (options.asking.value.length) frame = requestAnimationFrame(tick)
  }
  function start() {
    if (!frame && options.asking.value.length) frame = requestAnimationFrame(tick)
  }
  onMounted(() => {
    if (typeof ResizeObserver !== 'undefined')
      cardObserver = new ResizeObserver(() => {
        void measure()
      })
    measure()
    start()
  })
  watch(
    () => options.asking.value.length,
    (count) => {
      if (count) start()
      else {
        cancelAnimationFrame(frame)
        frame = 0
      }
    }
  )
  onBeforeUnmount(() => {
    disposed = true
    cancelAnimationFrame(frame)
    cardObserver?.disconnect()
  })

  function style(id: string, label: boolean) {
    const bounds = options.size()
    const host = options.land.value
    const origin = options.origin(id)
    const spot = label
      ? placement.value.labels[id]
      : placement.value.card?.id === id
        ? placement.value.card.spot
        : null
    const anchorY = origin.y * (host?.clientHeight || bounds.height)
    const above = !label && spot && !spot.below
    const card = placement.value.card
    const tail = Math.max(
      10,
      Math.min((card?.width ?? 216) - 10, (card?.anchor ?? 0) - (spot?.left ?? 0))
    )
    return {
      left: `${(spot?.left ?? 0) - origin.x * (host?.clientWidth || bounds.width)}px`,
      top: above ? 'auto' : `${(spot?.top ?? 0) - anchorY}px`,
      bottom: above ? `${anchorY - spot.bottom}px` : 'auto',
      transform: 'none',
      visibility: spot ? 'visible' : 'hidden',
      ...(label ? {} : { '--tail': `${tail}px` }),
    } as const
  }
  return { placement, measure, style }
}
