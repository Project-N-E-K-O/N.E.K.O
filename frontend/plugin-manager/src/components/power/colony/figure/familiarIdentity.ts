import type { Board } from '@/api/console'

export const PROFESSIONS = [
  'boss',
  'worker',
  'scout',
  'inspector',
  'planner',
  'general',
  'messenger',
] as const
export type Profession = (typeof PROFESSIONS)[number]
/** Costume lookup includes sources outside the currently selected project. */
export function costumesOf(board: Board | null) {
  const cards = [
    ...(board?.projects ?? []).flatMap((project) => project.members),
    ...(board?.loose ?? []),
    ...(board?.channels ?? []).map((channel) => channel.card),
  ]
  return new Map(cards.filter((card) => Boolean(card?.id)).map((card) => [card.id, card]))
}
export function professionOf(value?: string | null): Profession | null {
  return PROFESSIONS.includes(value as Profession) ? (value as Profession) : null
}
interface CostumeSource {
  id: string
  avatar: string
  preset: string
  preset_was?: string | null
  parent: string | null
}
/** Resolve a pending copy's costume from its source, including nested copies. */
export function sourceProfession(
  id: string,
  cards: ReadonlyMap<string, CostumeSource>
): Profession {
  const source = cards.get(id)
  return source ? originalProfession(source, cards) : 'general'
}
/** A copy inherits costume from its source, without changing the copy's identity or permissions. */
export function originalProfession(
  card: CostumeSource,
  cards: ReadonlyMap<string, CostumeSource>
): Profession {
  const seen = new Set<string>()
  let source: CostumeSource | undefined = card
  while (source && !seen.has(source.id)) {
    seen.add(source.id)
    const role =
      professionOf(source.avatar) ?? professionOf(source.preset_was) ?? professionOf(source.preset)
    if (role) return role
    source = source.parent ? cards.get(source.parent) : undefined
  }
  return 'general'
}
