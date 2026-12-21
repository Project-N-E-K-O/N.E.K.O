import { describe, expect, it } from 'vitest'
import { ART, PROFESSIONS, ROLE_PARTS, SHADOW_PARTS, originalProfession } from './familiarArt'
import { familiarRig, headAttachment } from './familiarRig'
import type { ArtPose } from './familiarArt'
import { sourceProfession } from './familiarIdentity'

describe('formal costume and registration', () => {
  it.each(PROFESSIONS)(
    'resolves the pending %s copy through its source instead of a generic costume',
    (role) => {
      const source = { id: 'source', avatar: role, preset: role, parent: null }
      const copy = { id: 'copy', avatar: 'shadow', preset: 'shadow', parent: 'source' }
      const cards = new Map([source, copy].map((card) => [card.id, card]))
      expect(sourceProfession('source', cards)).toBe(role)
      expect(sourceProfession('copy', cards)).toBe(role)
      expect(sourceProfession('missing', cards)).toBe('general')
    }
  )
  it('inherits the source profession through shadows and safely handles missing/cyclic parents', () => {
    const planner = { id: 'p', avatar: 'planner', preset: 'planner', parent: null }
    const clone = { id: 'c', avatar: 'shadow', preset: 'shadow', parent: 'p' }
    const nested = { id: 'n', avatar: 'shadow', preset: 'shadow', parent: 'c' }
    const cards = new Map([planner, clone, nested].map((c) => [c.id, c]))
    expect(originalProfession(nested, cards)).toBe('planner')
    expect(originalProfession(clone, new Map())).toBe('general')
    expect(originalProfession({ ...clone, parent: 'c' }, new Map([['c', clone]]))).toBe('general')
  })
  it('keeps a rigid crown attachment at the transformed head anchor during a slump', () => {
    const body: [number, number, number, number, number, number] = [0.9, -0.08, 0.04, 0.45, 12, 82]
    const [x, y] = ART.anchors.crown
    const head = headAttachment(body, [x, y])
    expect(head[0] * x + head[2] * y + head[4]).toBeCloseTo(body[0] * x + body[2] * y + body[4])
    expect(head[1] * x + head[3] * y + head[5]).toBeCloseTo(body[1] * x + body[3] * y + body[5])
    expect(head[3]).toBe(head[0])
  })
  it.each(PROFESSIONS)(
    '%s keeps its native costume across all poses, forms and target sizes',
    (role) => {
      for (const clone of [false, true])
        for (const size of [42, 54])
          for (const pose of Object.keys(ART.profiles) as ArtPose[]) {
            const layers = familiarRig(role, clone, pose, size)
            for (const part of (clone ? SHADOW_PARTS : ROLE_PARTS)[role])
              expect(layers.some((l) => l.part === part)).toBe(true)
            expect(layers.every((l) => l.src && !/NaN|Infinity/.test(l.matrix))).toBe(true)
            expect(layers.some((l) => l.part === 'body')).toBe(true)
            if (role === 'planner')
              expect(
                layers.find((l) => l.part === (clone ? 'planner-kit' : 'glasses'))?.className
              ).not.toContain('transparent')
            if (pose === 'success') expect(layers.some((l) => l.part === 'happy-left')).toBe(true)
            if (pose === 'resolving')
              expect(layers.some((l) => l.part === 'intent-left')).toBe(true)
            if (pose === 'dragging') expect(layers.some((l) => l.group === 'paper')).toBe(false)
          }
    }
  )
})
