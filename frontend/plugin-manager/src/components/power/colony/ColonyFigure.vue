<template>
  <span
    class="figure"
    :class="[`figure--${look}`, `figure--${kind}`, { 'figure--lead': leader }]"
    :data-avatar="kind"
    aria-hidden="true"
  >
    <svg class="cat-svg" viewBox="0 0 64 64" fill="none" xmlns="http://www.w3.org/2000/svg">
      <!-- Ears -->
      <path d="M13 28 L10 11 L25 19 Z" :fill="palette.coat" :stroke="palette.stroke" stroke-width="2.2" stroke-linejoin="round" />
      <path d="M51 28 L54 11 L39 19 Z" :fill="palette.coat" :stroke="palette.stroke" stroke-width="2.2" stroke-linejoin="round" />
      <path d="M14.5 23.5 L13.5 15 L21.5 19.5 Z" :fill="palette.ear" />
      <path d="M49.5 23.5 L50.5 15 L42.5 19.5 Z" :fill="palette.ear" />
      <!-- Head -->
      <ellipse cx="32" cy="36" rx="22" ry="18.5" :fill="palette.coat" :stroke="palette.stroke" stroke-width="2.2" />
      <!-- Cheek blush & muzzle -->
      <ellipse cx="32" cy="43.5" rx="9" ry="5.5" :fill="palette.muzzle" />
      <circle cx="17.5" cy="40" r="3" fill="#f7a8b8" fill-opacity="0.45" />
      <circle cx="46.5" cy="40" r="3" fill="#f7a8b8" fill-opacity="0.45" />
      <!-- Forehead tabby marks for scout/general -->
      <path v-if="kind === 'scout' || kind === 'general'" d="M27 21 v5 M32 19.5 v6.5 M37 21 v5" :stroke="palette.stripe" stroke-width="2" stroke-linecap="round" />
      <!-- Eyes: sleepy arc vs alert circles -->
      <template v-if="sleepy">
        <path d="M19 35 Q23 39 27 35" :stroke="palette.eye" stroke-width="2.2" stroke-linecap="round" />
        <path d="M37 35 Q41 39 45 35" :stroke="palette.eye" stroke-width="2.2" stroke-linecap="round" />
      </template>
      <template v-else>
        <circle cx="23" cy="35" r="3.4" :fill="palette.eye" />
        <circle cx="41" cy="35" r="3.4" :fill="palette.eye" />
        <circle cx="21.8" cy="33.8" r="1.15" fill="#fff" />
        <circle cx="39.8" cy="33.8" r="1.15" fill="#fff" />
      </template>
      <!-- Nose & mouth -->
      <path d="M30 40.5 L34 40.5 L32 43 Z" fill="#e57373" />
      <path d="M28.5 44.5 Q32 47 32 43.2 Q32 47 35.5 44.5" :stroke="palette.stroke" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" />
      <!-- Whiskers -->
      <path d="M10 38 L17 39 M9 43 L17 42.5 M54 38 L47 39 M55 43 L47 42.5" :stroke="palette.stroke" stroke-width="1.5" stroke-linecap="round" stroke-opacity="0.65" />

      <!-- Role props -->
      <!-- boss: golden crown -->
      <path v-if="kind === 'boss' || leader" d="M22 17 L24 8 L29 13 L32 6 L35 13 L40 8 L42 17 Z" fill="#f6c445" stroke="#b47b09" stroke-width="1.8" stroke-linejoin="round" />
      <!-- worker: safety hard hat -->
      <g v-else-if="kind === 'worker'">
        <path d="M18 22 C18 12 46 12 46 22 Z" fill="#facc15" stroke="#a16207" stroke-width="1.8" />
        <rect x="15" y="20.5" width="34" height="3.2" rx="1.6" fill="#eab308" stroke="#a16207" stroke-width="1.4" />
      </g>
      <!-- scout: aviator goggles on forehead -->
      <g v-else-if="kind === 'scout'">
        <path d="M16 24 H48" stroke="#0f766e" stroke-width="2.4" stroke-linecap="round" />
        <circle cx="24.5" cy="24" r="5" fill="#99f6e4" stroke="#0f766e" stroke-width="2" />
        <circle cx="39.5" cy="24" r="5" fill="#99f6e4" stroke="#0f766e" stroke-width="2" />
      </g>
      <!-- planner: round spectacles -->
      <g v-else-if="kind === 'planner'">
        <circle cx="23" cy="35" r="6" stroke="#312e81" stroke-width="1.8" fill="#e0e7ff" fill-opacity="0.28" />
        <circle cx="41" cy="35" r="6" stroke="#312e81" stroke-width="1.8" fill="#e0e7ff" fill-opacity="0.28" />
        <path d="M29 35 H35" stroke="#312e81" stroke-width="1.8" />
      </g>
      <!-- inspector: magnifying glass badge -->
      <g v-else-if="kind === 'inspector'">
        <circle cx="47.5" cy="48" r="6" fill="#e0f2fe" stroke="#0369a1" stroke-width="2" />
        <path d="M52 52.5 L57 57.5" stroke="#0369a1" stroke-width="2.6" stroke-linecap="round" />
      </g>
      <!-- messenger: warm postal satchel strap and sealed envelope badge -->
      <g v-else-if="kind === 'messenger'">
        <path d="M16 49 L41 56" stroke="#c2410c" stroke-width="2.2" stroke-linecap="round" />
        <rect x="39" y="45" width="16" height="11.5" rx="2.2" fill="#fff7ed" stroke="#c2410c" stroke-width="1.8" />
        <path d="M40 46.5 L47 51.5 L54 46.5" stroke="#ea580c" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" />
        <circle cx="47" cy="51.2" r="1.4" fill="#ef4444" />
      </g>
      <!-- shadow: crescent moon collar charm for shadow/copy sessions -->
      <g v-else-if="kind === 'shadow'">
        <path d="M34 51 A4.5 4.5 0 1 0 34 59 A3.4 3.4 0 1 1 34 51 Z" fill="#fde047" stroke="#ca8a04" stroke-width="1.2" />
      </g>
      <!-- general: brand blue bow tie -->
      <g v-else>
        <path d="M25 53 L32 56 L25 59 Z M39 53 L32 56 L39 59 Z" fill="#3b82f6" stroke="#1d4ed8" stroke-width="1.4" stroke-linejoin="round" />
        <circle cx="32" cy="56" r="2" fill="#60a5fa" stroke="#1d4ed8" stroke-width="1.2" />
      </g>
    </svg>
  </span>
</template>

<script setup lang="ts">
import { computed } from 'vue'
import type { CatLook } from './activity'

type KnownKind = 'boss' | 'general' | 'worker' | 'scout' | 'planner' | 'inspector' | 'messenger' | 'shadow'

interface Palette {
  coat: string
  ear: string
  muzzle: string
  stripe: string
  stroke: string
  eye: string
}

const PALETTES: Record<KnownKind, Palette> = {
  boss: { coat: '#ffcf86', ear: '#f9a8a8', muzzle: '#fff7e6', stripe: '#d97706', stroke: '#5b3a1a', eye: '#5b3a1a' },
  general: { coat: '#d7e3f4', ear: '#f4b6c2', muzzle: '#f8fafc', stripe: '#64748b', stroke: '#2c3e55', eye: '#2c3e55' },
  worker: { coat: '#fde68a', ear: '#f9a8a8', muzzle: '#fffbeb', stripe: '#ca8a04', stroke: '#573c11', eye: '#573c11' },
  scout: { coat: '#d1fae5', ear: '#fda4af', muzzle: '#f0fdf4', stripe: '#0f766e', stroke: '#134e4a', eye: '#134e4a' },
  planner: { coat: '#e0e7ff', ear: '#f5b7c8', muzzle: '#f8fafc', stripe: '#4338ca', stroke: '#1e1b4b', eye: '#1e1b4b' },
  inspector: { coat: '#e2e8f0', ear: '#f4b6c2', muzzle: '#ffffff', stripe: '#475569', stroke: '#1e293b', eye: '#1e293b' },
  messenger: { coat: '#fed7aa', ear: '#fda4af', muzzle: '#fff7ed', stripe: '#c2410c', stroke: '#6b3410', eye: '#5a2d0c' },
  shadow: { coat: '#2b3345', ear: '#64748b', muzzle: '#475569', stripe: '#0f172a', stroke: '#0f172a', eye: '#fde047' },
}

const SLEEPY = new Set<CatLook>(['asleep', 'resting', 'queued'])

/**
 * Custom SVG familiar illustrations for the colony, preserving the `{ avatar, look, leader }` contract.
 */
const props = defineProps<{ avatar: string; look: CatLook; leader: boolean }>()

const kind = computed<KnownKind>(() => {
  const key = props.avatar as KnownKind
  return key in PALETTES ? key : 'general'
})
const palette = computed(() => PALETTES[kind.value])
const sleepy = computed(() => SLEEPY.has(props.look))
</script>

<style scoped>
.figure { display: inline-flex; align-items: center; justify-content: center; width: 42px; height: 42px; filter: drop-shadow(0 3px 3px rgb(0 0 0 / 16%)); }
.figure--lead { width: 54px; height: 54px; }
.cat-svg { width: 100%; height: 100%; display: block; overflow: visible; }
.figure--working { animation: colony-bob 0.9s ease-in-out infinite; }
.figure--waiting_user, .figure--held, .figure--unlanded { animation: colony-nudge 1.6s ease-in-out infinite; }
.figure--idle { opacity: 0.92; }
.figure--asleep, .figure--resting, .figure--queued { opacity: 0.58; }
@keyframes colony-bob { 0%, 100% { transform: translateY(0); } 50% { transform: translateY(-5px); } }
@keyframes colony-nudge { 0%, 100% { transform: rotate(0deg); } 25% { transform: rotate(-4deg); } 75% { transform: rotate(4deg); } }
@media (prefers-reduced-motion: reduce) { .figure--working, .figure--waiting_user, .figure--held, .figure--unlanded { animation: none; } }
</style>
