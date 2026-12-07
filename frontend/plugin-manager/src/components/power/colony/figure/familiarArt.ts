import base from '@/assets/familiars/base.png'
import crown from '@/assets/familiars/crown.png'
import clipboardBlue from '@/assets/familiars/clipboard-blue.png'
import hardhat from '@/assets/familiars/hardhat.png'
import toolbox from '@/assets/familiars/toolbox.png'
import binoculars from '@/assets/familiars/binoculars-front.png'
import collar from '@/assets/familiars/collar-whistle.png'
import clipboardGreen from '@/assets/familiars/clipboard-green.png'
import scroll from '@/assets/familiars/scroll.png'
import laptop from '@/assets/familiars/laptop.png'
import messengerBag from '@/assets/familiars/messenger-bag.png'
import type { CatLook } from '../activity'

export const ART_LAYERS = {
  base,
  crown,
  'clipboard-blue': clipboardBlue,
  hardhat,
  toolbox,
  'binoculars-front': binoculars,
  'collar-whistle': collar,
  'clipboard-green': clipboardGreen,
  scroll,
  laptop,
  'messenger-bag': messengerBag,
} as const

export const ROLE_PARTS = {
  boss: ['crown', 'clipboard-blue'],
  worker: ['hardhat', 'toolbox'],
  scout: ['binoculars-front'],
  inspector: ['collar-whistle', 'clipboard-green'],
  planner: ['scroll'],
  general: ['laptop'],
  messenger: ['messenger-bag'],
  shadow: ['crown', 'clipboard-blue'],
} as const satisfies Record<string, readonly (keyof typeof ART_LAYERS)[]>

export type ArtAvatar = keyof typeof ROLE_PARTS
export type ArtPose =
  'idle' | 'working' | 'waiting' | 'sleeping' | 'thinking' | 'delivering' | 'unborn'

export const POSES: Record<CatLook, ArtPose> = {
  idle: 'idle',
  working: 'working',
  waiting_user: 'waiting',
  asleep: 'sleeping',
  resting: 'sleeping',
  queued: 'sleeping',
  compacting: 'thinking',
  landing: 'delivering',
  resolving: 'delivering',
  held: 'delivering',
  unlanded: 'delivering',
  unborn: 'unborn',
}

export const DELIVERY_SYMBOLS: Partial<Record<CatLook, string>> = {
  landing: '↑',
  resolving: '↔',
  held: '?',
  unlanded: '!',
}
