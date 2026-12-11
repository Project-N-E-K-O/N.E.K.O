import registration from '@/assets/familiars/formal/manifest.json'
import type { CatLook } from '../activity'

import type { Profession } from './familiarIdentity'
export { PROFESSIONS, professionOf, originalProfession } from './familiarIdentity'
export type { Profession } from './familiarIdentity'

export type ArtPose =
  | 'idle'
  | 'working'
  | 'waiting'
  | 'sleeping'
  | 'thinking'
  | 'dragging'
  | 'landing'
  | 'resolving'
  | 'held'
  | 'unlanded'
  | 'success'
  | 'unborn'
export type Box = [number, number, number, number]
export interface Profile {
  body: Box
  cap: Box
  nose: Box
  star: Box | null
  mouth: Box | null
  eyes: Box[]
  cheeks: Box[]
  openEyes: Box[]
  eyeKind: string
  roll: number
  brim: number
  foreheadTop: number
  papers: [string, Box][]
  effects: [string, Box][]
}
export const ART = registration as unknown as {
  canvas: [number, number]
  assets: Record<string, { file: string; content: Box }>
  anchors: {
    body: Record<string, Box>
    cap: Box
    head: [number, number]
    crown: [number, number]
    gaze: [number, number]
    capSeam: number
  }
  profiles: Record<ArtPose, Profile>
}
const urls = import.meta.glob<string>('@/assets/familiars/formal/**/*.png', {
  eager: true,
  query: '?url',
  import: 'default',
})
export function artUrl(key: string): string {
  const file = ART.assets[key]?.file
  if (!file) throw new Error(`Unknown familiar layer: ${key}`)
  return urls[`/src/assets/familiars/formal/${file}`]!
}
export const ROLE_PARTS: Record<Profession, readonly string[]> = {
  boss: ['crown'],
  worker: ['hardhat'],
  scout: ['scout-cap', 'goggles'],
  inspector: ['inspector-cap', 'whistle', 'lamp-frame', 'lamp-green'],
  planner: ['glasses', 'moustache'],
  general: ['tie'],
  messenger: ['post-cap', 'satchel'],
}
export const SHADOW_PARTS: Record<Profession, readonly string[]> = {
  boss: ['crown'],
  worker: ['hardhat'],
  scout: ['scout-kit'],
  inspector: ['inspector-kit'],
  planner: ['planner-kit'],
  general: ['tie'],
  messenger: ['post-cap', 'satchel'],
}
export const WORK_SECONDS: Record<Profession, number> = {
  boss: 3.8,
  worker: 2,
  scout: 2.8,
  inspector: 3.4,
  planner: 4.5,
  general: 1.8,
  messenger: 3,
}
export const POSES: Record<CatLook, Exclude<ArtPose, 'dragging' | 'success'>> = {
  idle: 'idle',
  working: 'working',
  waiting_user: 'waiting',
  asleep: 'sleeping',
  resting: 'sleeping',
  queued: 'sleeping',
  compacting: 'thinking',
  landing: 'landing',
  resolving: 'resolving',
  held: 'held',
  unlanded: 'unlanded',
  unborn: 'unborn',
}
