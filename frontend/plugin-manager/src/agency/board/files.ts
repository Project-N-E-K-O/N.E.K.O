/** What was handed over: which of it is a picture, and how a file is called for what it is. */
import { formatBytes } from '@/components/power/powerFormat'
import type { Artifact } from '../journal/types'

const PICTURES = new Set(['image/png', 'image/jpeg', 'image/webp', 'image/gif'])
/** The host gives out these four as they are, and a PDF; of any other file it says what is in it. */
export const isPicture = ({ mime }: Pick<Artifact, 'mime'>) => PICTURES.has(mime.split(';', 1)[0]!.trim().toLowerCase())

/** What kind of file it is goes by its name: `PDF · 1.2 MB`. */
export function sizeOf({ name, bytes }: Pick<Artifact, 'name' | 'bytes'>): string {
  const kind = /\.([A-Za-z0-9]{1,5})$/.exec(name)?.[1]?.toUpperCase()
  return [kind, formatBytes(bytes)].filter(Boolean).join(' · ')
}
