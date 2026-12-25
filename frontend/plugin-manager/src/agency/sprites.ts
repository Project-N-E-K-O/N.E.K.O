/** The familiars' small pictures, one for each costume and pose: the same the task HUD on the main page draws. */
import { professionOf } from '@/components/power/colony/figure/familiarIdentity'
import type { Pose } from './sessions/status'

// Files of their own, never written into the script: there are 42 of them, and a window shows a few.
const files = import.meta.glob<string>('@neko-hud-familiars/*.webp', { eager: true, query: '?url&no-inline', import: 'default' })
const byName = new Map(Object.entries(files).map(([path, url]) => [path.slice(path.lastIndexOf('/') + 1, -'.webp'.length), url]))

/** What it does decides what it wears, how it is doing how it stands; one nobody drew is the plain one. */
export function spriteOf(avatar: string, preset: string, pose: Pose): string {
  const role = professionOf(avatar) ?? professionOf(preset) ?? 'general'
  return byName.get(`${role}-${pose}`) ?? byName.get(`general-${pose}`) ?? ''
}

// The plain one again, three times as large, for where one stands on its own.
const stages = import.meta.glob<string>('@neko-stage-familiars/*.webp', { eager: true, query: '?url&no-inline', import: 'default' })
const large = new Map(Object.entries(stages).map(([path, url]) => [path.slice(path.lastIndexOf('/') + 1, -'.webp'.length), url]))
export const figureOf = (pose: Pose): string => large.get(`general-${pose}`) ?? large.get('general-idle') ?? ''
