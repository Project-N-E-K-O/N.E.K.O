/** What was handed over: which of it is a picture, and how a file is called for what it is. */
import {
  iconArchive, iconFile, iconFileCode, iconFileDoc, iconFilePdf, iconFileSheet, iconFileSlides, iconFileText, iconImage,
} from 'virtual:neko-icons'
import type { NekoIconDef } from 'virtual:neko-icons'
import { formatBytes } from '@/components/power/powerFormat'
import { languageOf } from '../journal/highlight'
import type { Artifact } from '../journal/types'

const PICTURES = new Set(['image/png', 'image/jpeg', 'image/webp', 'image/gif'])
/** The host gives out these four as they are, and a PDF; of any other file it says what is in it. */
export const isPicture = ({ mime }: Pick<Artifact, 'mime'>) => PICTURES.has(mime.split(';', 1)[0]!.trim().toLowerCase())

const endOf = (name: string) => /\.([A-Za-z0-9]+)$/.exec(name)?.[1] ?? ''
/** What kind of file it is goes by its name: `PDF · 1.2 MB`. A long ending is no word for one. */
export const sizeOf = ({ name, bytes }: Pick<Artifact, 'name' | 'bytes'>): string => [endOf(name).length > 5 ? '' : endOf(name).toUpperCase(), formatBytes(bytes)].filter(Boolean).join(' · ')

/** The picture of a kind of file, and which of the five colors for telling things apart it has. */
export interface FileLook { icon: NekoIconDef; color: number }
const LOOKS: readonly [string, FileLook][] = [
  ['pdf', { icon: iconFilePdf, color: 5 }], ['doc docx', { icon: iconFileDoc, color: 1 }], ['xls xlsx csv tsv', { icon: iconFileSheet, color: 3 }],
  ['ppt pptx', { icon: iconFileSlides, color: 2 }], ['png jpg jpeg webp gif', { icon: iconImage, color: 2 }], ['zip', { icon: iconArchive, color: 4 }],
  ['md markdown txt log', { icon: iconFileText, color: 4 }],
]
const byEnd = new Map(LOOKS.flatMap(([ends, look]) => ends.split(' ').map((end) => [end, look] as const)))
export const lookOf = (name: string): FileLook => byEnd.get(endOf(name).toLowerCase()) ?? { icon: languageOf(endOf(name) || name) ? iconFileCode : iconFile, color: 4 }
