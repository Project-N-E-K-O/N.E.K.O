import { ART, ROLE_PARTS, SHADOW_PARTS, artUrl } from './familiarArt'
import type { ArtPose, Box, Profession } from './familiarArt'

const MIN_EFFECT_WIDTH_PX = 6
/** The three z of a sleeper are one picture: cut apart (in its 256 px square) so that they can rise one after another. */
const SLEEP_Z = ['inset(46px 234px 0 0)', 'inset(23px 203px 202px 23px)', 'inset(0 0 219px 53px)']

type Matrix = [number, number, number, number, number, number]
export interface RigLayer {
  key: string
  src: string
  matrix: string
  part: string
  group: 'body' | 'face' | 'prop' | 'paper' | 'mark'
  className: string
  origin: string
  clip?: string
}
function affine(from: Box, to: Box, roll = 0): Matrix {
  const angle = (roll * Math.PI) / 180,
    c = Math.cos(angle),
    s = Math.sin(angle)
  const cx = (from[0] + from[2]) / 2,
    cy = (from[1] + from[3]) / 2
  const w = from[2] - from[0],
    h = from[3] - from[1]
  const sx = to[2] / (Math.abs(c) * w + Math.abs(s) * h)
  const sy = to[3] / (Math.abs(s) * w + Math.abs(c) * h)
  const a = sx * c,
    b = sy * s,
    cc = -sx * s,
    d = sy * c
  return [a, b, cc, d, to[0] + to[2] / 2 - a * cx - cc * cy, to[1] + to[3] / 2 - b * cx - d * cy]
}
export function headAttachment(m: Matrix, anchor = ART.anchors.head): Matrix {
  const [a, b, c, d, e, f] = m,
    [x, y] = anchor
  return [a, b, -b, a, a * x + c * y + e - a * x + b * y, b * x + d * y + f - b * x - a * y]
}
const transform = (matrix: Matrix) => `matrix(${matrix.join(',')})`

/** Register the approved pose before motion, so costumes stay attached to the skull. */
export function familiarRig(
  role: Profession,
  clone: boolean,
  pose: ArtPose,
  size: number
): RigLayer[] {
  const p = ART.profiles[pose]
  const family = clone
    ? role === 'boss'
      ? 'shadow-boss'
      : 'shadow'
    : role === 'boss'
      ? 'boss'
      : 'common'
  const bodyBox: Box = [...p.body]
  if (role === 'worker') {
    const top = p.foreheadTop
    bodyBox[3] += bodyBox[1] - top
    bodyBox[1] = top
  }
  const body = affine(ART.anchors.body[family]!, bodyBox, p.roll * 0.65)
  const head = headAttachment(body)
  const cap = affine(ART.anchors.cap, p.cap, p.roll)
  const layers: RigLayer[] = []
  const add = (
    key: string,
    matrix: Matrix,
    group: RigLayer['group'],
    part: string,
    className = '',
    clip?: string
  ) => {
    const bounds = ART.assets[key]!.content
    const x = bounds[2] / 2,
      y = group === 'paper' ? bounds[3] : bounds[3] / 2
    const origin = `${matrix[0] * x + matrix[2] * y + matrix[4]}px ${matrix[1] * x + matrix[3] * y + matrix[5]}px`
    layers.push({
      key: `${group}:${part}:${layers.length}`,
      src: artUrl(key),
      matrix: transform(matrix),
      group,
      part,
      className,
      origin,
      clip,
    })
  }
  const native = (key: string, matrix: Matrix, source = family, className = '', clip?: string) =>
    add(`${source}/${key}`, matrix, source === family ? 'body' : 'prop', key, className, clip)
  if (role === 'boss') {
    native('bow-left', body)
    native('bow-right', body)
  }
  if (family !== 'shadow-boss') {
    native('ear-left', body)
    native('ear-right', body)
  }
  native('body', body)
  const feature = (key: string, box: Box, className = '') => {
    const blue = clone && !/^(happy|intent)-/.test(key)
    const source = `face/${blue ? 'blue-' : ''}${key}`
    add(
      source,
      affine(ART.assets[source]!.content, box),
      'face',
      key,
      `${className}${clone && /^(happy|intent)-/.test(key) ? ' blue-ink' : ''}`
    )
  }
  if (p.star) feature('star', p.star, 'chest-star')
  p.cheeks.forEach((b, i) => feature(`cheek-${i ? 'right' : 'left'}`, b))
  p.eyes.forEach((b, i) =>
    feature(
      `${p.eyeKind}-${i ? 'right' : 'left'}`,
      b,
      `eye ${pose === 'working' ? 'work-closed' : ''}`
    )
  )
  if (pose === 'working')
    p.openEyes.forEach((b, i) => feature(`round-${i ? 'right' : 'left'}`, b, 'eye work-open'))
  if (p.eyeKind === 'round')
    p.eyes.forEach((b, i) =>
      feature(
        `closed-${i ? 'right' : 'left'}`,
        [b[0], b[1] + b[3] * 0.55, b[2], b[3] * 0.3],
        'blink-eye'
      )
    )
  feature('nose', p.nose)
  if (p.mouth) feature('mouth', p.mouth)
  const eyeCx = (p.eyes[0]![0] + p.eyes[1]![0] + p.eyes[1]![2]) / 2
  const eyeCy = (p.eyes[0]![1] + p.eyes[1]![1] + p.eyes[0]![3]) / 2
  const face: Matrix = [
    body[0],
    0,
    0,
    Math.abs(body[3]),
    eyeCx - ART.anchors.gaze[0] * body[0],
    eyeCy - ART.anchors.gaze[1] * Math.abs(body[3]),
  ]
  for (const key of (clone ? SHADOW_PARTS : ROLE_PARTS)[role]) {
    const source = role === 'boss' ? family : clone ? 'shadow-props' : 'props'
    const matrix =
      key === 'crown'
        ? headAttachment(body, ART.anchors.crown)
        : ['glasses', 'moustache', 'planner-kit'].includes(key)
          ? face
          : ['tie', 'satchel', 'whistle', 'inspector-kit'].includes(key)
            ? body
            : head
    if (key === 'inspector-kit') {
      native(key, head, source, '', 'inset(0 0 128px 0)')
      native(key, body, source, '', 'inset(128px 0 0 0)')
    } else if (key === 'hardhat') {
      const top = ART.anchors.cap[1],
        bottom = ART.anchors.cap[3]
      const seam = top + ((p.brim - p.cap[1]) / p.cap[3]) * (bottom - top)
      const upper = (seam - top) / (ART.anchors.capSeam - top),
        lower = (bottom - seam) / (bottom - ART.anchors.capSeam)
      const multiply = (sy: number, ty: number): Matrix => [
        cap[0],
        cap[1],
        cap[2] * sy,
        cap[3] * sy,
        cap[2] * ty + cap[4],
        cap[3] * ty + cap[5],
      ]
      native(key, multiply(upper, top - top * upper), source, '', 'inset(0 0 132px 0)')
      native(
        key,
        multiply(lower, seam - ART.anchors.capSeam * lower),
        source,
        '',
        'inset(120px 0 0 0)'
      )
    } else native(key, matrix, source)
  }
  for (const [key, box] of p.papers)
    add(`papers/${key}`, affine(ART.assets[`papers/${key}`]!.content, box), 'paper', key)
  for (const [key, original] of p.effects) {
    let box: Box = [...original]
    if ((box[2] * size) / 256 < MIN_EFFECT_WIDTH_PX) {
      const factor = MIN_EFFECT_WIDTH_PX / ((box[2] * size) / 256),
        w = box[2] * factor,
        h = box[3] * factor
      box = [box[0] + (box[2] - w) / 2, box[1] + box[3] - h, w, h]
    }
    const at = affine(ART.assets[`fx/${key}`]!.content, box)
    if (key === 'sleep-z') SLEEP_Z.forEach((clip, i) => add(`fx/${key}`, at, 'mark', key, `z-${i + 1}`, clip))
    else add(`fx/${key}`, at, 'mark', key, pose === 'dragging' && key === 'send-arrow' ? 'lift-arrow' : '')
  }
  return layers
}
