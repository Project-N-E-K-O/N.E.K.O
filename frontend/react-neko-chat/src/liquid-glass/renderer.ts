/**
 * GlassRenderer — WebGL2 material compositor, ported from the Lens design
 * system (design-systems/lens/lab/design-system/internal/renderer.js).
 *
 * Semantic DOM supplies the geometry: every `[data-glass]` descendant of the
 * stage becomes a rounded lens. The scene lives in a sampled framebuffer;
 * each lens refracts that actual image (Snell's law, chromatic dispersion,
 * pointer-tracked specular), then contributes to later lenses through
 * ping-pong compositing. It does not capture arbitrary DOM behind it.
 *
 * Adaptations for N.E.K.O:
 *  - optics.js control-state (toggles/sliders) is not ported; motion comes
 *    from a `motionSource` (jelly press springs) or nothing.
 *  - the GPU lease from context-budget.js is inlined as a single-host
 *    IntersectionObserver lease.
 *  - stage classes are `neko-lg-ready` / `neko-lg-fallback` so the CSS side
 *    can key off `[data-liquid-glass]` without touching Lens naming.
 */

export interface GlassSettings {
  /** Lens material strength (Lens "thick" default .90). */
  refraction: number;
  /** Scene fog under the lens (Lens "thick" default .24). */
  blur: number;
  /** Chromatic aberration split (Lens "thick" default .65). */
  dispersion: number;
  brightness: number;
  motion: boolean;
  opaque: boolean;
  dark: boolean;
  scene: string;
  /** Normalized RGB material colours supplied by a theme package. */
  tint?: [number, number, number];
  highlight?: [number, number, number];
  emission?: [number, number, number];
}

type RGB = [number, number, number];

const DEFAULT_TINT: RGB = [0.97, 0.985, 1];
const DEFAULT_DARK_TINT: RGB = [0.16, 0.24, 0.34];
const DEFAULT_HIGHLIGHT: RGB = [1, 1, 1];
const DEFAULT_EMISSION: RGB = [0.32, 0.73, 0.51];

export interface ScenePaintInfo {
  width: number;
  height: number;
  dpr: number;
  scene: string;
}

export type Artwork = ((ctx: CanvasRenderingContext2D, info: ScenePaintInfo) => void) & {
  dispose?: () => void;
};

export interface OpticMotion {
  bend: [number, number];
  pressure: number;
  energy: number;
}

export interface MotionSource {
  optics(element: Element): OpticMotion;
}

export type GlassState = 'ready' | 'lost';

export interface GlassRendererOptions {
  artwork?: Artwork;
  settings?: Partial<GlassSettings>;
  motionSource?: MotionSource;
  onState?: (state: GlassState) => void;
}

export interface GlassRenderStats {
  lenses: number;
  blits: number;
  blitPixels: number;
  unionPixels: number;
  drawCalls: number;
}

const VERTEX = `#version 300 es
in vec2 aPosition;
uniform vec2 uResolution;
uniform vec4 uQuad;
out vec2 vPixel;
void main(){
  vPixel = uQuad.xy + (aPosition * .5 + .5) * uQuad.zw;
  gl_Position = vec4(vPixel / uResolution * 2. - 1., 0., 1.);
}`;

const BACKGROUND = `#version 300 es
precision highp float;
in vec2 vPixel;
out vec4 outColor;
uniform sampler2D uArtwork;
uniform vec2 uResolution;
uniform float uTime;
uniform float uAnimate;
uniform float uBrightness;
uniform float uGrid;
void main(){
  vec2 uv = vPixel / uResolution;
  float movement = uAnimate * (1. - uGrid);
  uv.x += sin(uv.y * 5.8 + uTime * .21) * .012 * movement;
  uv.y += sin(uv.x * 5. + uTime * .16) * .010 * movement;
  vec3 c = texture(uArtwork, clamp(uv, .001, .999)).rgb;
  c *= uBrightness;
  outColor = vec4(c, 1.);
}`;

const COPY = `#version 300 es
precision highp float;
in vec2 vPixel;
out vec4 outColor;
uniform sampler2D uScene;
uniform vec2 uResolution;
uniform float uOpacity;
void main(){
  // Premultiplied window translucency: --neko-chat-opacity-factor thins the
  // whole glass scene the same way the CSS tier factors its own fills.
  vec3 c = texture(uScene, vPixel / uResolution).rgb;
  outColor = vec4(c * uOpacity, uOpacity);
}
`;

const LENS = `#version 300 es
precision highp float;
in vec2 vPixel;
out vec4 outColor;
uniform sampler2D uScene;
uniform vec2 uResolution;
uniform vec4 uBox;
uniform vec2 uLocalSize;
uniform mat2 uInverse;
uniform vec2 uBend;
uniform float uPressure;
uniform float uEnergy;
uniform vec2 uPointer;
uniform float uRadius;
uniform float uScale;
uniform float uRefraction;
uniform float uBlur;
uniform float uDispersion;
uniform float uTint;
uniform float uDark;
uniform float uCompare;
uniform float uHover;
uniform vec4 uAccent;
uniform float uOpacity;
uniform float uOpticKind;
uniform vec4 uOptic;
uniform vec3 uEmission;
uniform vec3 uTintColor;
uniform vec3 uHighlightColor;
uniform float uFlow;
uniform float uZoom;
uniform float uWaveTime;

float roundedBox(vec2 p, vec2 b, float r){
  vec2 q = abs(p) - b + r;
  return min(max(q.x,q.y),0.) + length(max(q,0.)) - r;
}
float surfaceDistance(vec2 world){
  vec2 p=uInverse*world;
  vec2 halfSize=uLocalSize*.5;
  vec2 q=clamp(p/max(halfSize,vec2(1.)),vec2(-1.3),vec2(1.3));
  // A dragged surface bows between its corners, then settles with the spring.
  // This same shape drives silhouette, refraction normals and specular light.
  p -= uBend * vec2(1.-q.y*q.y,1.-q.x*q.x)*.7;
  float r=min(uRadius*(1.+uPressure*.15),min(halfSize.x,halfSize.y));
  return roundedBox(p,halfSize,r);
}
vec3 sampleScene(vec2 px){
  return texture(uScene,clamp(px/uResolution,vec2(.001),vec2(.999))).rgb;
}
vec3 blurred(vec2 px, float blur){
  vec3 c = sampleScene(px) * .24;
  c += sampleScene(px + vec2(blur,0.)) * .12;
  c += sampleScene(px - vec2(blur,0.)) * .12;
  c += sampleScene(px + vec2(0.,blur)) * .12;
  c += sampleScene(px - vec2(0.,blur)) * .12;
  c += sampleScene(px + vec2(blur,blur)*.707) * .07;
  c += sampleScene(px - vec2(blur,blur)*.707) * .07;
  c += sampleScene(px + vec2(blur,-blur)*.707) * .07;
  c += sampleScene(px + vec2(-blur,blur)*.707) * .07;
  return c;
}
void main(){
  vec2 center = uBox.xy + uBox.zw * .5;
  vec2 p = vPixel - center;
  vec2 b = uLocalSize * .5;
  vec2 local = uInverse*p;
  vec2 opticalUV = clamp(local/max(uLocalSize,vec2(1.))+.5,0.,1.);
  float d = surfaceDistance(p);
  vec3 base = sampleScene(vPixel);
  bool progressGlass = uOpticKind > .5 && uOpticKind < 1.5;
  bool wellGlass = uOpticKind > 1.5 && uOpticKind < 2.5;
  bool fieldGlass = uOpticKind > 2.5 && uOpticKind < 3.5;
  bool magnifier = uOpticKind > 3.5;
  float filled = progressGlass ? (1.-smoothstep(uOptic.x-.007,uOptic.x+.007,opticalUV.x))*step(.0001,uOptic.x) : 0.;
  vec3 sourceColor = mix(vec3(.42,.86,1.),uEmission,uOptic.y);
  vec2 emitter = vec2(-b.x+uLocalSize.x*uOptic.x,0.);
  float sourceGlow = exp(-length((local-emitter)/vec2(23.,15.)/uScale)*1.6)*step(.0001,uOptic.x);
  float halo = exp(-max(d,0.)/(7.*uScale));
  if(progressGlass) base += sourceColor*(sourceGlow*.23+halo*uOptic.y*.075)*uOpacity;
  if(wellGlass) base += vec3(.37,.8,1.)*halo*uOptic.w*.14*uOpacity;
  if(uOptic.z>0.) base += uEmission*halo*uOptic.z*.055*uOpacity;
  float shadowD = surfaceDistance(p+vec2(0.,(5.+uPressure*3.)*uScale));
  float shadow = exp(-max(shadowD,0.)/((7.+uPressure*2.)*uScale))*.078;
  base *= 1. - shadow * uOpacity * smoothstep(-.5*uScale,1.5*uScale,d);
  if(d > 1.5*uScale){outColor=vec4(base,1.);return;}

  float e = .7 * uScale;
  vec2 n2 = normalize(vec2(
    surfaceDistance(p+vec2(e,0.))-surfaceDistance(p-vec2(e,0.)),
    surfaceDistance(p+vec2(0.,e))-surfaceDistance(p-vec2(0.,e))
  )+vec2(.00001));
  float bevel = min(min(b.x,b.y)*.48,19.*uScale);
  float edge = clamp(1.+d/bevel,0.,1.);
  float slope = pow(edge,1.65)*.94;
  vec2 faceNormal=clamp(p/max(b,vec2(1.)),vec2(-1.),vec2(1.))*.045*(1.-edge);
  vec2 normalXY=n2*slope+faceNormal;
  if(wellGlass) normalXY *= mix(-1.,1.,uOptic.z);
  vec3 normal = vec3(normalXY,sqrt(max(1.-dot(normalXY,normalXY),.001)));
  // Snell's law: air (1.0) -> a glass-like medium (1.45).
  vec3 ray = refract(vec3(0.,0.,-1.),normal,1./1.45);
  float thickness = (18.+uRefraction*57.)*uScale*(1.+uPressure*.13+uEnergy*.12);
  vec2 offset = ray.xy/max(-ray.z,.05)*thickness*uRefraction;
  offset -= p * .016 * uRefraction;
  offset *= 1.+filled*.85;
  if(progressGlass) offset.y += sin(opticalUV.x*24.-uWaveTime*2.2)*filled*2.4*uScale;
  offset *= 1.-uCompare;
  vec2 at = vPixel + offset;
  if(magnifier) at = center+p/max(uZoom,1.)+offset*.18;
  float blur = uBlur * 10. * uScale + uCompare * 5. * uScale;
  blur *= magnifier ? .12 : 1.-filled*.65;
  vec3 c = blurred(at,blur);
  vec2 split = n2*pow(edge,2.8)*uDispersion*2.6*uScale*(1.-uCompare);
  c.r += (sampleScene(at+split).r-sampleScene(at).r)*.8;
  c.b += (sampleScene(at-split).b-sampleScene(at).b)*.8;
  // Very slight saturation lift, matching the Lens material shader.
  float luma = dot(c,vec3(.2126,.7152,.0722));
  c = mix(vec3(luma),c,1.035);
  vec3 tint = uTintColor;
  c = mix(c,tint,clamp(uTint+uBlur*.12+uCompare*.11+uDark*.10,0.,.95));
  c = mix(c,uAccent.rgb,uAccent.a);
  if(fieldGlass){
    vec2 q=clamp((local+b-vec2(40.*uScale))/max(uLocalSize-vec2(80.*uScale),vec2(1.)),0.,1.);
    vec3 low=mix(vec3(.50,.66,.82),vec3(.89,.69,.47),q.x);
    vec3 high=mix(vec3(.60,.55,.69),vec3(.83,.58,.59),q.x);
    c=mix(low,high,q.y);
    vec2 lines=abs(fract(q*8.+.5)-.5)/max(fwidth(q*8.),vec2(.001));
    float grid=1.-smoothstep(.2,.9,min(lines.x,lines.y));
    float axes=1.-smoothstep(.002,.006,min(abs(q.x-.5),abs(q.y-.5)));
    c=mix(c,vec3(.97),grid*.18+axes*.26);
  }

  vec2 light = normalize(uPointer-center+vec2(-80.,150.)*uScale);
  float directional = pow(max(dot(n2,light),0.),7.);
  float opposite = pow(max(dot(n2,-light),0.),7.)*.52;
  float fresnel = .04+.96*pow(1.-normal.z,5.);
  float outline = 1.-smoothstep(.12*uScale,1.1*uScale,abs(d+.65*uScale));
  float edgeLight = (directional+opposite)*pow(edge,4.);
  float spec = edgeLight*.065 + outline*(.018+directional*.35+opposite*.15);
  spec += fresnel*.035;
  spec *= 1.-uCompare;
  vec3 environment=sampleScene(vPixel+n2*34.*uScale);
  c=mix(c,environment,fresnel*.12*(1.-uCompare));
  c += mix(uHighlightColor,environment,.18)*spec;
  // pow(x,2.) with a negative x is undefined in GLSL ES 3.00 — square by
  // hand everywhere the distance/face terms can go below zero.
  float causticX=(d+3.*uScale)/(1.65*uScale);
  float caustic=exp(-causticX*causticX);
  c += caustic*opposite*.038*(1.-uCompare);
  // A broad, quiet reflection follows the pointer inside the material.
  float glint = exp(-length((vPixel-uPointer)/vec2(180.,150.)/uScale)*2.);
  c += glint*.024*(.4+uHover)*(1.-uCompare);
  vec2 face=p/max(b,vec2(1.));
  float broadX=(face.x*.55+face.y*.8-light.x*.4)*1.6;
  float broadReflection=exp(-broadX*broadX);
  vec3 ambient=sampleScene(center+vec2(-b.x*.6,b.y*.55));
  c=mix(c,clamp(ambient+vec3(.15),0.,1.),broadReflection*(.045+uPressure*.035)*(1.-uCompare));
  c -= pow(edge,8.)*max(dot(n2,vec2(.45,-.89)),0.)*.085*(1.-uCompare);
  if(wellGlass){
    // Reverse the bevel and occlusion: the receiver sits below the glass plane.
    c -= pow(edge,2.)*max(dot(n2,normalize(vec2(-.4,.9))),0.)*.24*(1.-uOptic.z);
    c += pow(edge,4.)*max(dot(n2,normalize(vec2(.4,-.9))),0.)*.19*(1.-uOptic.z);
    c += vec3(.3,.76,1.)*uOptic.w*(pow(edge,3.)*.35+.04);
    c=mix(c,c*vec3(.89,1.04,.95)+uEmission*.045,uOptic.z*.55);
  }
  float phase=fract(atan(local.y/max(b.y,1.),local.x/max(b.x,1.))/6.2831853+.5);
  float travel=fract(phase-uFlow*1.15+1.);
  float flow=uFlow>=0. ? exp(-pow(travel/.105,2.))*sin(3.14159265*clamp(uFlow,0.,1.)) : 0.;
  float lightX=(d+1.4*uScale)/(1.25*uScale);
  float lightEdge=exp(-lightX*lightX);
  float innerX=(d+4.*uScale)/(3.*uScale);
  float innerEdge=exp(-innerX*innerX);
  if(progressGlass){
    float fiberY=local.y/uScale-sin(opticalUV.x*16.-uWaveTime*2.8)*1.5-sin(opticalUV.x*31.-uWaveTime*4.1)*.35;
    float fiberA=fiberY/1.0;
    float fiberB=(fiberY-5.)/.65;
    float fiber=exp(-fiberA*fiberA)*.24+exp(-fiberB*fiberB)*.11;
    float sparkX=(fract(opticalUV.x-uWaveTime*.12)-.08)/.065;
    float spark=exp(-sparkX*sparkX);
    c += sourceColor*(filled*(fiber*(1.+spark*.42)+innerEdge*.10)+sourceGlow*.42+lightEdge*uOptic.y*.26);
    c += mix(vec3(.8,.98,1.),uEmission,uOptic.y)*(lightEdge*.75+innerEdge*.15)*flow;
  }
  c += uEmission*uOptic.z*(lightEdge*.28+innerEdge*.045);
  if(!progressGlass) c += mix(uEmission,vec3(1.),.45)*uOptic.z*(lightEdge*.8+innerEdge*.18)*flow;
  float aa=max(fwidth(d)*.7,.5*uScale);
  float mask = 1.-smoothstep(-aa,aa,d);
  outColor=vec4(mix(base,c,mask*uOpacity),1.);
}`;

interface ProgramBundle {
  p: WebGLProgram;
  uniforms: Record<string, WebGLUniformLocation | null>;
}

interface Geometry {
  el: Element;
  kind: string;
  opacity: number;
  selected: number;
  x: number;
  y: number;
  w: number;
  h: number;
  r: number;
  localW: number;
  localH: number;
  inverse: number[];
  clip: { left: number; right: number; bottom: number; top: number };
}

interface FramebufferTarget {
  framebuffer: WebGLFramebuffer;
  texture: WebGLTexture;
}

/** Parses the --lg-emission colour (hex, rgb() or a bare "r g b" triple,
 * 0-255 or 0-1) used as the fill light of progress/streaming glass. */
function parseEmission(value: string): [number, number, number] | null {
  const text = (value || '').trim();
  if (!text) return null;
  let m = text.match(/^#([0-9a-f]{6})$/i);
  if (m) {
    const n = parseInt(m[1], 16);
    return [(n >> 16 & 255) / 255, (n >> 8 & 255) / 255, (n & 255) / 255];
  }
  m = text.match(/(-?[\d.]+)[\s,]+(-?[\d.]+)[\s,]+(-?[\d.]+)/);
  if (m) {
    const r = Number(m[1]), g = Number(m[2]), b = Number(m[3]);
    if (!Number.isFinite(r) || !Number.isFinite(g) || !Number.isFinite(b)) return null;
    const scale = r > 1 || g > 1 || b > 1 ? 255 : 1;
    return [r / scale, g / scale, b / scale];
  }
  return null;
}

/** Style changes made by the jelly spring are motion uniforms, not layout.
 * Everything else in the inline style remains a geometry invalidation. */
function geometryStyleSignature(style: CSSStyleDeclaration): string {
  return style.cssText.replace(/--(?:jelly-(?:matrix|opacity|scale)|glass-selection)\s*:[^;]*;?/g, '').trim();
}

function cornerRadius(value: string, width: number, height: number): number | null {
  const parts = value.trim().split(/\s+/);
  const resolve = (part: string | undefined, reference: number): number => {
    if (!part) return Number.NaN;
    const amount = parseFloat(part);
    if (!Number.isFinite(amount)) return Number.NaN;
    return part.endsWith('%') ? amount * reference / 100 : amount;
  };
  const horizontal = resolve(parts[0], width);
  const vertical = resolve(parts[1] ?? parts[0], height);
  if (!Number.isFinite(horizontal) || !Number.isFinite(vertical)) return null;
  return Math.max(0, Math.min(horizontal, vertical));
}

function cssTimeMs(value: string): number {
  const amount = parseFloat(value);
  if (!Number.isFinite(amount)) return 0;
  return value.trim().endsWith('ms') ? amount : amount * 1000;
}

interface PixelRect {
  x: number;
  y: number;
  right: number;
  top: number;
}

function unionRect(a: PixelRect | null, b: PixelRect): PixelRect {
  if (!a) return { ...b };
  return {
    x: Math.min(a.x, b.x),
    y: Math.min(a.y, b.y),
    right: Math.max(a.right, b.right),
    top: Math.max(a.top, b.top),
  };
}

function shader(gl: WebGL2RenderingContext, type: number, source: string): WebGLShader {
  const s = gl.createShader(type);
  if (!s) throw new Error('Shader allocation failed');
  gl.shaderSource(s, source);
  gl.compileShader(s);
  if (!gl.getShaderParameter(s, gl.COMPILE_STATUS)) {
    const message = gl.getShaderInfoLog(s) || 'Unknown shader error';
    gl.deleteShader(s);
    throw new Error(message);
  }
  return s;
}

function program(gl: WebGL2RenderingContext, fragment: string): ProgramBundle {
  const p = gl.createProgram();
  if (!p) throw new Error('Program allocation failed');
  let vs: WebGLShader | null = null;
  let fs: WebGLShader | null = null;
  let complete = false;
  try {
    vs = shader(gl, gl.VERTEX_SHADER, VERTEX);
    fs = shader(gl, gl.FRAGMENT_SHADER, fragment);
    gl.attachShader(p, vs);
    gl.attachShader(p, fs);
    gl.linkProgram(p);
    gl.deleteShader(vs);
    vs = null;
    gl.deleteShader(fs);
    fs = null;
    if (!gl.getProgramParameter(p, gl.LINK_STATUS)) throw new Error(gl.getProgramInfoLog(p) || 'Link failed');
    const uniforms: Record<string, WebGLUniformLocation | null> = {};
    const count = gl.getProgramParameter(p, gl.ACTIVE_UNIFORMS) as number;
    for (let i = 0; i < count; i++) {
      const u = gl.getActiveUniform(p, i);
      if (!u) continue;
      uniforms[u.name] = gl.getUniformLocation(p, u.name);
    }
    complete = true;
    return { p, uniforms };
  } finally {
    if (vs) gl.deleteShader(vs);
    if (fs) gl.deleteShader(fs);
    if (!complete) gl.deleteProgram(p);
  }
}

/** Single-host GPU lease: activate while the stage is on screen. */
function observeGPU(
  stage: Element,
  activate: () => void,
  suspend: () => void,
): { get active(): boolean; destroy(): void } {
  let intersecting = false;
  const observer = new IntersectionObserver(entries => {
    for (const entry of entries) {
      intersecting = entry.isIntersecting;
      if (entry.isIntersecting) activate();
      else suspend();
    }
  });
  observer.observe(stage);
  return {
    get active() {
      return intersecting;
    },
    destroy() {
      observer.disconnect();
    },
  };
}

export class GlassRenderer {
  canvas: HTMLCanvasElement;
  stage: HTMLElement;
  artwork: Artwork | null;
  settings: GlassSettings;
  motionSource?: MotionSource;
  onState?: (state: GlassState) => void;
  pointer = { x: 0, y: 0 };
  smoothPointer = { x: 0, y: 0 };
  time = 0;
  lastTime = 0;
  frame = 0;
  dirty = true;
  rectDirty = true;
  fullGeometryDirty = true;
  geometry: Geometry[] = [];
  visible = true;
  destroyed = false;
  animatingUntil = 0;
  geometryAnimationUntil = 0;
  reducedMotion: boolean;
  gl: WebGL2RenderingContext | null = null;
  suspended = true;
  lost = false;
  width = 0;
  height = 0;
  dpr = 1;
  private hasPointer = false;
  private pointerEventSeen = false;
  private lossTimes: number[] = [];
  /** Generation of the current intentional loss request. Delayed browser
   * events carry the generation in which they were queued. */
  private lossGeneration = 0;
  private lossObserved = false;
  private lossRequested = false;
  private resumePending = false;
  private contextExtension: WEBGL_lose_context | null = null;
  private programs: Record<string, ProgramBundle> = {};
  private buffer: WebGLBuffer | null = null;
  private vao: WebGLVertexArrayObject | null = null;
  private textures: Record<string, WebGLTexture> = {};
  private targets: FramebufferTarget[] = [];
  private resizeObserver: ResizeObserver;
  private mutationObserver: MutationObserver;
  private opacityObserver: MutationObserver;
  private intersectionObserver: IntersectionObserver;
  private abort = new AbortController();
  private gpuLease: { get active(): boolean; destroy(): void } | null = null;
  /** Clock for semantic glass: fill slosh, meniscus waves, crawling sparks.
   * Only advances while some element is streaming or pulsing. */
  private waveTime = 0;
  /** New bubbles get one perimeter flow pulse; a stream that just completed
   * fills to the brim and flashes. Both keyed weakly, both self-erasing. */
  private pulses = new WeakMap<Element, number>();
  private completions = new WeakMap<Element, number>();
  private wasStreaming = new WeakSet<Element>();
  private opticsActive = false;
  private emission: [number, number, number] = [0.32, 0.73, 0.51];
  private motionQuery: MediaQueryList;
  private noteEntryAnimation = (event: Event) => {
    const target = event.target;
    if (!(target instanceof Element) || !target.closest('[data-glass]')) return;
    const styles = getComputedStyle(target);
    const durations = styles.animationDuration.split(',').map(cssTimeMs);
    const iterations = styles.animationIterationCount.split(',').map(value => value.trim());
    let duration = 0;
    for (let i = 0; i < durations.length; i++) {
      // Infinite ambient loops must not turn the geometry cache into a
      // permanent full-history layout scan.
      if (iterations[i] === 'infinite') continue;
      duration = Math.max(duration, durations[i]);
    }
    if (duration <= 0) return;
    this.geometryAnimationUntil = Math.max(
      this.geometryAnimationUntil,
      performance.now() + Math.min(duration + 50, 2000),
    );
    this.invalidate(0, true);
  };
  private finishEntryAnimation = (event: Event) => {
    const target = event.target;
    if (!(target instanceof Element) || !target.closest('[data-glass]')) return;
    // CSS has applied its final keyframe (or removed a cancelled animation).
    // Refresh once more so the cache cannot retain the last animated box.
    this.invalidate(0, true);
  };
  private styleSignatures = new WeakMap<Element, string>();
  /** Jelly-only transform updates refresh those elements instead of rescanning
   * every lens in a long chat history. */
  private rectTargets = new Set<Element>();
  /** Per-frame compositing counters, useful for regression/perf tests. */
  stats: GlassRenderStats = { lenses: 0, blits: 0, blitPixels: 0, unionPixels: 0, drawCalls: 0 };
  /** User chat translucency from --neko-chat-opacity-factor (default 1). */
  private windowOpacity = 1;

  constructor(canvas: HTMLCanvasElement, stage: HTMLElement, options: GlassRendererOptions = {}) {
    this.canvas = canvas;
    this.stage = stage;
    this.artwork = typeof options.artwork === 'function' ? options.artwork : null;
    this.motionSource = options.motionSource;
    this.onState = options.onState;
    this.settings = {
      refraction: 0.90,
      blur: 0.24,
      dispersion: 0.65,
      brightness: 0.95,
      motion: true,
      opaque: false,
      dark: false,
      scene: 'aurora',
      ...options.settings,
    };
    this.motionQuery = matchMedia('(prefers-reduced-motion: reduce)');
    this.reducedMotion = this.motionQuery.matches;
    canvas.hidden = true;
    canvas.dataset.nekoLgState = 'idle';
    stage.classList.add('neko-lg-fallback');
    this.resizeObserver = new ResizeObserver(() => {
      const rect = stage.getBoundingClientRect();
      // A nonzero layout is not enough to reacquire the GPU: an offscreen
      // stage must wait for its IntersectionObserver lease to become active.
      if (rect.width > 0 && rect.height > 0 && this.suspended && this.gpuLease?.active) this.resumeGPU();
      this.resize();
      this.invalidate(150);
    });
    this.resizeObserver.observe(stage);
    this.mutationObserver = new MutationObserver(records => {
      const now = performance.now();
      let geometryChanged = false;
      let lensCountChanged = false;
      for (const record of records) {
        if (record.type === 'attributes') {
          if (record.attributeName === 'style' && record.target instanceof HTMLElement && record.target.hasAttribute('data-glass')) {
            // PressBody writes its spring matrix into style every frame. That
            // is shader motion, not DOM geometry; comparing the non-jelly
            // style signature avoids a layout/readback feedback loop.
            const signature = geometryStyleSignature(record.target.style);
            if (this.styleSignatures.get(record.target) === signature) {
              if (record.target.hasAttribute('data-neko-jelly')) {
                this.rectTargets.add(record.target);
                this.rectDirty = true;
                this.invalidate(0, false);
              }
              continue;
            }
            this.styleSignatures.set(record.target, signature);
          }
          geometryChanged = true;
          // A row leaving the 'streaming' state just finished filling in:
          // remember the moment so the lens pass can flash its bubble full.
          if (record.attributeName === 'data-message-status' && record.oldValue === 'streaming') {
            const target = record.target;
            if (target instanceof Element) {
              const bubble = target.matches('.message-bubble') ? target : target.querySelector('.message-bubble');
              if (bubble) this.completions.set(bubble, now);
            }
          }
          if (record.attributeName === 'data-message-status') {
            const target = record.target;
            const streaming = target instanceof Element && (
              (target as HTMLElement).dataset?.messageStatus === 'streaming'
              || target.closest('[data-message-status="streaming"]') !== null
            );
            if (streaming && target instanceof Element) {
              const bubble = target.matches('.message-bubble') ? target : target.querySelector('.message-bubble');
              if (bubble) {
                this.completions.delete(bubble);
                this.pulses.delete(bubble);
              }
            }
          }
          continue;
        }
        lensCountChanged ||= [...record.addedNodes, ...record.removedNodes].some(node =>
          node instanceof Element && (node.matches('[data-glass]') || node.querySelector('[data-glass]') !== null),
        );
        geometryChanged = true;
        for (const node of record.addedNodes) {
          if (!(node instanceof Element)) continue;
          const bubble = node.matches('.message-bubble') ? node : node.querySelector('.message-bubble');
          if (bubble) this.pulses.set(bubble, now);
        }
      }
      if (lensCountChanged) this.resize();
      this.invalidate(600, geometryChanged);
    });
    this.mutationObserver.observe(stage, {
      subtree: true,
      childList: true,
      attributes: true,
      attributeOldValue: true,
      attributeFilter: [
        'class', 'style', 'hidden', 'aria-selected', 'aria-pressed', 'aria-checked',
        'data-message-status', 'data-lg-progress', 'data-lg-streaming',
      ],
    });
    this.opacityObserver = new MutationObserver(this.refreshOpacity);
    this.opacityObserver.observe(document.documentElement, {
      attributes: true,
      attributeFilter: ['style'],
    });
    this.intersectionObserver = new IntersectionObserver(entries => {
      this.visible = entries[0]?.isIntersecting ?? true;
      if (this.visible) this.invalidate();
    });
    this.intersectionObserver.observe(stage);
    const signal = this.abort.signal;
    stage.addEventListener('pointermove', e => {
      const r = stage.getBoundingClientRect();
      this.pointer.x = (e.clientX - r.left) * this.dpr;
      this.pointer.y = (r.height - e.clientY + r.top) * this.dpr;
      if (!this.pointerEventSeen) {
        this.smoothPointer = { ...this.pointer };
        this.pointerEventSeen = true;
      }
      this.invalidate(this.reducedMotion ? 0 : 220, false);
    }, { signal, passive: true });
    stage.addEventListener('pointerdown', () => this.invalidate(650, false), { signal, passive: true });
    stage.addEventListener('pointerup', () => this.invalidate(650, false), { signal, passive: true });
    // Scroll does not bubble, so capture it at the stage. Descendant overflow
    // viewports otherwise leave cached lens rectangles at their old positions.
    stage.addEventListener('scroll', () => this.invalidate(), { capture: true, signal, passive: true });
    // CSS entry animations change the lens rectangle and opacity without
    // mutating DOM attributes. Keep geometry live until finite animations
    // settle; animationiteration extends the window for multi-run entrances.
    stage.addEventListener('animationstart', this.noteEntryAnimation, { capture: true, signal, passive: true });
    stage.addEventListener('animationiteration', this.noteEntryAnimation, { capture: true, signal, passive: true });
    stage.addEventListener('animationend', this.finishEntryAnimation, { capture: true, signal, passive: true });
    stage.addEventListener('animationcancel', this.finishEntryAnimation, { capture: true, signal, passive: true });
    window.addEventListener('neko-ui-opacity-changed', this.refreshOpacity, { signal });
    window.addEventListener('storage', this.refreshOpacity, { signal });
    window.addEventListener('resize', () => {
      this.resize();
      this.invalidate(300);
    }, { signal, passive: true });
    this.motionQuery.addEventListener('change', () => {
      this.reducedMotion = this.motionQuery.matches;
      this.lastTime = 0;
      this.invalidate(200);
    }, { signal });
    document.addEventListener('visibilitychange', () => {
      this.lastTime = 0;
      if (!document.hidden) this.invalidate();
    }, { signal });
    canvas.addEventListener('webglcontextlost', e => {
      if (this.destroyed) return;
      e.preventDefault();
      const generation = this.lossGeneration;
      this.lossObserved = true;
      this.lossRequested = false;
      this.lost = true;
      // Weak GPUs (software rasterizers) can keep losing the context. After
      // three losses inside a minute, stop restoring and keep the CSS glass
      // fallback instead of ping-ponging between restore and loss forever.
      const now = performance.now();
      // Self-inflicted losses (suspendGPU's loseContext while offscreen)
      // must not count toward the cap: they are expected, not GPU weakness.
      if (generation === this.lossGeneration && !this.suspended) {
        this.lossTimes = this.lossTimes.filter(t => now - t < 60000);
        this.lossTimes.push(now);
      }
      cancelAnimationFrame(this.frame);
      this.frame = 0;
      canvas.hidden = true;
      stage.classList.remove('neko-lg-ready');
      stage.classList.add('neko-lg-fallback');
      if (this.resumePending) {
        // A visibility flip can request re-entry while the intentional
        // loseContext event is still queued. The lost handler completes that
        // request instead of leaving the canvas stranded offscreen.
        // Do not call back into resumeGPU while the browser is dispatching the
        // loss: isContextLost() may already be true before restoration is
        // allowed, which used to strand the context in a lost/fallback state.
        queueMicrotask(() => {
          if (!this.destroyed && this.resumePending) this.resumeGPU();
        });
      } else if (!this.suspended) {
        options.onState?.('lost');
        if (this.gpuLease?.active && this.lossTimes.length < 3) this.resumeGPU();
      }
    }, { signal });
    canvas.addEventListener('webglcontextrestored', () => {
      if (this.destroyed) return;
      if (this.lossTimes.length >= 3) {
        this.contextExtension?.loseContext();
        if (!this.destroyed && !this.suspended) this.onState?.('lost');
        return;
      }
      this.lossObserved = false;
      this.lossRequested = false;
      // Offscreen: stay down quietly unless a resume raced the queued loss.
      if (!this.gpuLease?.active && !this.resumePending) return;
      this.startGPU();
    }, { signal });
    this.gpuLease = observeGPU(stage, () => this.resumeGPU(), () => this.suspendGPU());
  }

  resumeGPU(): void {
    if (this.destroyed) return;
    // Loss cap reached: permanent CSS fallback, never try to restore again.
    if (this.lossTimes.length >= 3) {
      this.resumePending = false;
      this.onState?.('lost');
      return;
    }
    this.resumePending = true;
    if (this.gl?.isContextLost()) {
      // A real loss is restored only after the browser has observed it. An
      // intentional suspend may have queued loseContext without updating the
      // GL query yet; waiting for webglcontextlost avoids reinitializing a
      // context that is about to disappear.
      this.canvas.dataset.nekoLgState = 'restoring';
      if (this.lossObserved) this.contextExtension?.restoreContext();
      return;
    }
    if (this.lossRequested) {
      this.canvas.dataset.nekoLgState = 'restoring';
      return;
    }
    this.startGPU();
  }

  startGPU(): void {
    try {
      // A context pending its 'lost' event must not be re-initialized here;
      // the restored path restarts us once the driver is actually back.
      if (this.gl?.isContextLost() || this.lossRequested) {
        this.canvas.dataset.nekoLgState = 'restoring';
        return;
      }
      this.gl ||= this.canvas.getContext('webgl2', {
        // alpha:true lets the composited glass honour the theme's window
        // translucency (premultiplied, see the COPY program's uOpacity).
        alpha: true,
        premultipliedAlpha: true,
        antialias: false,
        preserveDrawingBuffer: false,
        powerPreference: 'low-power',
      }) as WebGL2RenderingContext | null;
      if (!this.gl) throw new Error('WebGL2 unavailable');
      this.contextExtension = this.gl.getExtension('WEBGL_lose_context');
      this.suspended = false;
      this.resumePending = false;
      this.lost = false;
      this.initGL();
      this.resize();
      // resize() may have found the framebuffer unusable and suspended us —
      // publishing 'ready' then would strand a hidden canvas under a CSS
      // fallback that is no longer engaged.
      if (this.suspended) return;
      if (!this.hasPointer) {
        this.pointer = { x: this.width * 0.25, y: this.height * 0.85 };
        this.smoothPointer = { ...this.pointer };
        this.hasPointer = true;
      }
      this.canvas.hidden = false;
      this.canvas.dataset.nekoLgState = 'active';
      this.stage.classList.add('neko-lg-ready');
      this.stage.classList.remove('neko-lg-fallback');
      this.onState?.('ready');
      this.lastTime = 0;
      this.invalidate(150);
    } catch (error) {
      this.suspendGPU();
      console.warn('Glass initialization failed', error);
    }
  }

  suspendGPU(): void {
    if (this.destroyed) return;
    this.suspended = true;
    this.resumePending = false;
    const alreadyLost = !!this.gl?.isContextLost();
    this.lossGeneration++;
    this.lossObserved = alreadyLost;
    this.lossRequested = !!this.contextExtension && !!this.gl && !alreadyLost;
    cancelAnimationFrame(this.frame);
    this.frame = 0;
    this.canvas.hidden = true;
    this.canvas.dataset.nekoLgState = 'suspended';
    this.stage.classList.remove('neko-lg-ready');
    this.stage.classList.add('neko-lg-fallback');
    if (this.lossRequested) this.contextExtension?.loseContext();
    // Keep the CSS tier in charge while the GPU is down (canvas hidden):
    // otherwise data-liquid-glass stays 'webgl' and neutralizes the very
    // fallback layers that should be painting.
    this.onState?.('lost');
  }

  private initGL(): void {
    const gl = this.gl!;
    // A live context survives suspend/resume when WEBGL_lose_context is not
    // available. Drop the previous generation before allocating its replacement
    // so repeated GPU leases cannot leak programs, buffers, VAOs or targets.
    this.releaseGLResources();
    try {
      // Register each linked program immediately so a later failure can delete
      // the whole partially initialized generation.
      this.programs.background = program(gl, BACKGROUND);
      this.programs.copy = program(gl, COPY);
      this.programs.lens = program(gl, LENS);

      const buffer = gl.createBuffer();
      if (!buffer) throw new Error('Buffer allocation failed');
      this.buffer = buffer;
      gl.bindBuffer(gl.ARRAY_BUFFER, this.buffer);
      gl.bufferData(gl.ARRAY_BUFFER, new Float32Array([-1, -1, 1, -1, -1, 1, -1, 1, 1, -1, 1, 1]), gl.STATIC_DRAW);
      const vao = gl.createVertexArray();
      if (!vao) throw new Error('Vertex array allocation failed');
      this.vao = vao;
      gl.bindVertexArray(this.vao);
      this.textures = {};
      this.textures.art = this.makeTexture();
      this.textures.scene = this.makeTexture();
      this.textures.composite = this.makeTexture();
      this.targets = [];
      for (const name of ['scene', 'composite'] as const) {
        const framebuffer = gl.createFramebuffer();
        if (!framebuffer) throw new Error('Framebuffer allocation failed');
        const target = { framebuffer, texture: this.textures[name] };
        this.targets.push(target);
        gl.bindFramebuffer(gl.FRAMEBUFFER, framebuffer);
        gl.framebufferTexture2D(gl.FRAMEBUFFER, gl.COLOR_ATTACHMENT0, gl.TEXTURE_2D, target.texture, 0);
      }
      gl.bindFramebuffer(gl.FRAMEBUFFER, null);
      gl.disable(gl.DEPTH_TEST);
      gl.disable(gl.BLEND);
      this.width = 0;
      this.height = 0;
    } catch (error) {
      this.releaseGLResources();
      throw error;
    }
  }

  private releaseGLResources(): void {
    const gl = this.gl;
    if (!gl) return;
    for (const bundle of Object.values(this.programs)) gl.deleteProgram(bundle.p);
    for (const texture of Object.values(this.textures)) gl.deleteTexture(texture);
    for (const target of this.targets) gl.deleteFramebuffer(target.framebuffer);
    if (this.buffer) gl.deleteBuffer(this.buffer);
    if (this.vao) gl.deleteVertexArray(this.vao);
    this.programs = {};
    this.buffer = null;
    this.vao = null;
    this.textures = {};
    this.targets = [];
  }

  private makeTexture(): WebGLTexture {
    const gl = this.gl!;
    const t = gl.createTexture();
    if (!t) throw new Error('Texture allocation failed');
    gl.bindTexture(gl.TEXTURE_2D, t);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.LINEAR);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAG_FILTER, gl.LINEAR);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_S, gl.CLAMP_TO_EDGE);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE);
    return t;
  }

  resize(): void {
    // ResizeObserver can deliver after context loss or teardown.
    const gl = this.gl;
    if (this.destroyed || this.suspended || this.lost || !gl || gl.isContextLost()) return;
    const rect = this.stage.getBoundingClientRect();
    if (rect.width <= 0 || rect.height <= 0) {
      this.suspendGPU();
      return;
    }
    // Many lenses multiply fragment work. Keep the high-DPI tier for normal
    // pages, but step down before large chat histories turn the GPU lease
    // into a fill-rate problem.
    const lensCount = this.stage.querySelectorAll('[data-glass]').length;
    const dprCap = lensCount > 80 ? 1 : lensCount > 40 ? 1.25 : 1.75;
    const nextDpr = Math.min(devicePixelRatio || 1, dprCap);
    const dprChanged = nextDpr !== this.dpr;
    if (dprChanged) {
      const scale = nextDpr / this.dpr;
      this.pointer.x *= scale;
      this.pointer.y *= scale;
      this.smoothPointer.x *= scale;
      this.smoothPointer.y *= scale;
      this.dpr = nextDpr;
    }
    const width = Math.max(1, Math.round(rect.width * this.dpr));
    const height = Math.max(1, Math.round(rect.height * this.dpr));
    const sizeChanged = width !== this.width || height !== this.height;
    if (!sizeChanged && !dprChanged) return;
    if (sizeChanged) {
      this.width = width;
      this.height = height;
      this.canvas.width = width;
      this.canvas.height = height;
      for (const target of this.targets) {
        gl.bindTexture(gl.TEXTURE_2D, target.texture);
        gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, width, height, 0, gl.RGBA, gl.UNSIGNED_BYTE, null);
        gl.bindFramebuffer(gl.FRAMEBUFFER, target.framebuffer);
        if (gl.checkFramebufferStatus(gl.FRAMEBUFFER) !== gl.FRAMEBUFFER_COMPLETE) {
          // ResizeObserver callbacks must never throw (global error);
          // degrade to the CSS glass instead.
          console.warn('Liquid glass framebuffer incomplete; falling back to CSS glass.');
          this.suspendGPU();
          return;
        }
      }
    }
    gl.bindFramebuffer(gl.FRAMEBUFFER, null);
    // DPR can change while rounded dimensions stay fixed (for example a
    // quality-cap transition on a small stage). Repaint the baked scene so
    // its device-pixel details match the new scale even without an FBO resize.
    this.setScene(this.settings.scene);
    this.rectDirty = true;
  }

  setScene(name: string): void {
    this.settings.scene = name;
    const gl = this.gl;
    if (this.destroyed || this.suspended || !gl || gl.isContextLost()) return;
    const art = document.createElement('canvas');
    art.width = this.width;
    art.height = this.height;
    const ctx = art.getContext('2d');
    if (ctx) {
      if (this.artwork) {
        this.artwork(ctx, { width: this.width, height: this.height, dpr: this.dpr, scene: name });
      } else {
        paintPaletteScene(ctx, { width: this.width, height: this.height, dpr: this.dpr, scene: name });
      }
    }
    gl.bindTexture(gl.TEXTURE_2D, this.textures.art);
    gl.pixelStorei(gl.UNPACK_FLIP_Y_WEBGL, true);
    gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, gl.RGBA, gl.UNSIGNED_BYTE, art);
    gl.pixelStorei(gl.UNPACK_FLIP_Y_WEBGL, false);
    this.invalidate();
  }

  set(next: Partial<GlassSettings>): void {
    const previousScene = this.settings.scene;
    Object.assign(this.settings, next);
    if (next.scene && (next.scene !== previousScene || this.artwork)) this.setScene(next.scene);
    this.invalidate(400);
  }

  setMotionSource(source: MotionSource): void {
    this.motionSource = source;
    this.invalidate();
  }

  invalidate(duration = 0, geometry = true): void {
    if (this.destroyed || this.suspended || this.lost) return;
    this.dirty = true;
    if (geometry) {
      this.rectDirty = true;
      this.fullGeometryDirty = true;
      this.rectTargets.clear();
    }
    this.animatingUntil = Math.max(this.animatingUntil, performance.now() + duration);
    if (!this.frame) this.frame = requestAnimationFrame(t => this.render(t));
  }

  private readWindowOpacity(): void {
    const opacityRaw = parseFloat(
      getComputedStyle(document.documentElement).getPropertyValue('--neko-chat-opacity-factor'),
    );
    this.windowOpacity = Number.isFinite(opacityRaw)
      ? Math.min(Math.max(opacityRaw, 0), 2)
      : 1;
  }

  private refreshOpacity = (): void => {
    this.readWindowOpacity();
    this.invalidate(0, false);
  };

  private readGeometry(forceFull = false): void {
    const stage = this.stage.getBoundingClientRect();
    const s = this.dpr;
    const targeted = !forceFull && !this.fullGeometryDirty && this.rectTargets.size > 0;
    const retained = targeted ? this.geometry.filter(item => !this.rectTargets.has(item.el)) : [];
    const candidates = targeted
      ? [...this.rectTargets]
      : [...this.stage.querySelectorAll<HTMLElement>('[data-glass]')];
    this.rectTargets.clear();
    // Material fields come from the parsed theme package. The CSS custom
    // property remains a backward-compatible fallback for older themes.
    this.emission = [...(this.settings.emission
      ?? parseEmission(getComputedStyle(this.stage).getPropertyValue('--lg-emission'))
      ?? DEFAULT_EMISSION)];
    this.readWindowOpacity();
    const matrices = new Map<Element, DOMMatrix>();
    const transformFor = (el: Element | null): DOMMatrix => {
      if (!el || el === this.stage) return new DOMMatrix();
      const cached = matrices.get(el);
      if (cached) return cached;
      const transform = getComputedStyle(el).transform;
      const own = transform === 'none' ? new DOMMatrix() : new DOMMatrix(transform);
      own.e = 0;
      own.f = 0;
      const total = transformFor(el.parentElement).multiply(own);
      matrices.set(el, total);
      return total;
    };
    const rank: Record<string, number> = {
      panel: 2, dock: 3, small: 4, selected: 6, free: 7, menu: 8,
    };
    const depth = (el: Element): number => {
      let value = 0;
      for (let parent = el.parentElement; parent && parent !== this.stage; parent = parent.parentElement) {
        if ((parent as HTMLElement).dataset?.glass) value++;
      }
      return value;
    };
    const clipFor = (el: Element) => {
      let left = stage.left, top = stage.top, right = stage.right, bottom = stage.bottom;
      for (let parent = el.parentElement; parent && parent !== this.stage; parent = parent.parentElement) {
        const cs = getComputedStyle(parent);
        const explicit = (parent as HTMLElement).dataset?.lgClip === 'true';
        const clipX = explicit || /^(auto|scroll|hidden|clip)$/.test(cs.overflowX);
        const clipY = explicit || /^(auto|scroll|hidden|clip)$/.test(cs.overflowY);
        if (!clipX && !clipY) continue;
        const r = parent.getBoundingClientRect();
        const clientLeft = r.left + parent.clientLeft;
        const clientTop = r.top + parent.clientTop;
        if (clipX) {
          left = Math.max(left, clientLeft);
          right = Math.min(right, clientLeft + parent.clientWidth);
        }
        if (clipY) {
          top = Math.max(top, clientTop);
          bottom = Math.min(bottom, clientTop + parent.clientHeight);
        }
      }
      return {
        left: (left - stage.left) * s,
        right: (right - stage.left) * s,
        bottom: (stage.bottom - bottom) * s,
        top: (stage.bottom - top) * s,
      };
    };
    const updated = candidates
      .filter((el): el is HTMLElement => el instanceof HTMLElement)
      .filter(el => el.getClientRects().length && getComputedStyle(el).visibility !== 'hidden')
      .sort((a, b) => depth(a) - depth(b) || (rank[a.dataset.glass ?? ''] ?? 0) - (rank[b.dataset.glass ?? ''] ?? 0))
      .map(el => {
        const r = el.getBoundingClientRect();
        const cs = getComputedStyle(el);
        const kind = el.dataset.glass ?? '';
        const localW = el.offsetWidth;
        const localH = el.offsetHeight;
        // A single shader radius is conservative for non-uniform CSS corners:
        // use the smallest resolved corner. Percentages resolve against the
        // horizontal/vertical box dimensions, so `50%` remains circular.
        const radii = [
          cs.borderTopLeftRadius, cs.borderTopRightRadius,
          cs.borderBottomRightRadius, cs.borderBottomLeftRadius,
        ].map(value => cornerRadius(value, localW, localH)).filter((value): value is number => value !== null);
        const radiusRaw = radii.length ? Math.min(...radii) : Math.min(24, localW / 2, localH / 2);
        const radius = Math.min(Math.max(radiusRaw, 0), localW / 2, localH / 2) * s;
        this.styleSignatures.set(el, geometryStyleSignature(el.style));
        const m = transformFor(el);
        const det = m.a * m.d - m.b * m.c;
        // CSS transforms are top-down while the shader's local/world space is
        // bottom-up. With S=diag(1,-1), local_gl = S * M^-1 * S * world_gl.
        // In column-major mat2 order that inverse is [d, b, c, a] / det.
        const inverse = Math.abs(det) > 0.001 ? [m.d / det, m.b / det, m.c / det, m.a / det] : [1, 0, 0, 1];
        let opacity = 1;
        for (let parent: Element | null = el; parent && parent !== this.stage; parent = parent.parentElement) {
          opacity *= Number(getComputedStyle(parent).opacity);
        }
        const selected = Number(cs.getPropertyValue('--glass-selection')) || 0;
        return {
          el, kind, opacity, selected,
          x: (r.left - stage.left) * s,
          y: (stage.bottom - r.bottom) * s,
          w: r.width * s,
          h: r.height * s,
          r: radius,
          localW: localW * s,
          localH: localH * s,
          inverse,
          clip: clipFor(el),
        };
      });
    const merged = [...retained, ...updated];
    if (targeted) {
      // A jelly update changes geometry, not stacking order. Keep the existing
      // order so two lenses with the same depth/kind cannot swap places.
      const order = new Map(this.geometry.map((item, index) => [item.el, index]));
      merged.sort((a, b) => (order.get(a.el) ?? Number.MAX_SAFE_INTEGER)
        - (order.get(b.el) ?? Number.MAX_SAFE_INTEGER));
    } else {
      merged.sort((a, b) => depth(a.el) - depth(b.el) || (rank[a.kind] ?? 0) - (rank[b.kind] ?? 0));
    }
    this.geometry = merged;
    this.rectDirty = false;
    this.fullGeometryDirty = false;
  }

  private use(p: ProgramBundle, quad: number[] = [0, 0, this.width, this.height]): void {
    const gl = this.gl;
    if (!gl) return;
    gl.useProgram(p.p);
    gl.bindVertexArray(this.vao);
    gl.bindBuffer(gl.ARRAY_BUFFER, this.buffer);
    const a = gl.getAttribLocation(p.p, 'aPosition');
    gl.enableVertexAttribArray(a);
    gl.vertexAttribPointer(a, 2, gl.FLOAT, false, 0, 0);
    gl.uniform2f(p.uniforms.uResolution, this.width, this.height);
    gl.uniform4fv(p.uniforms.uQuad, quad);
  }

  private paintBackground(framebuffer: WebGLFramebuffer | null): void {
    const gl = this.gl!;
    const p = this.programs.background;
    gl.bindFramebuffer(gl.FRAMEBUFFER, framebuffer);
    gl.bindTexture(gl.TEXTURE_2D, this.textures.art);
    this.use(p);
    gl.uniform1i(p.uniforms.uArtwork, 0);
    gl.uniform1f(p.uniforms.uTime, this.time);
    // Pause freezes time, so the background never jumps back to an initial pose.
    gl.uniform1f(p.uniforms.uAnimate, this.reducedMotion ? 0 : 1);
    gl.uniform1f(p.uniforms.uGrid, this.settings.scene === 'grid' ? 1 : 0);
    gl.uniform1f(p.uniforms.uBrightness, this.settings.brightness);
    gl.drawArrays(gl.TRIANGLES, 0, 6);
    this.stats.drawCalls++;
  }

  private render(now: number): void {
    this.frame = 0;
    if (this.destroyed || this.suspended || this.lost || !this.gl || document.hidden || !this.visible) return;
    const dt = this.lastTime ? Math.min((now - this.lastTime) / 1000, 0.05) : 0.016;
    this.lastTime = now;
    if (this.settings.motion && !this.reducedMotion) this.time += dt;
    // Semantic-glass clock (fill slosh, meniscus waves, crawling sparks) runs
    // only while some element was streaming or pulsing on the previous frame.
    if (this.opticsActive && this.settings.motion && !this.reducedMotion) this.waveTime += dt;
    this.opticsActive = false;
    const lerp = this.reducedMotion ? 1 : 1 - Math.exp(-dt * 13);
    this.smoothPointer.x += (this.pointer.x - this.smoothPointer.x) * lerp;
    this.smoothPointer.y += (this.pointer.y - this.smoothPointer.y) * lerp;
    const geometryAnimating = now < this.geometryAnimationUntil;
    if (this.rectDirty || geometryAnimating) this.readGeometry(geometryAnimating);
    const gl = this.gl;
    const p = this.programs;
    this.stats = { lenses: 0, blits: 0, blitPixels: 0, unionPixels: 0, drawCalls: 0 };
    gl.viewport(0, 0, this.width, this.height);
    gl.activeTexture(gl.TEXTURE0);
    const source = this.targets[0];
    const destination = this.targets[1];
    let union: PixelRect | null = null;
    this.paintBackground(source.framebuffer);
    if (!this.settings.opaque) {
      for (const g of this.geometry) {
        const pad = 36 * this.dpr;
        // Round inward so an integer scissor never copies pixels outside a
        // fractional ancestor clip. The sub-pixel loss is covered by the pad.
        const x = Math.max(0, g.clip.left, Math.ceil(g.x - pad));
        const y = Math.max(0, g.clip.bottom, Math.ceil(g.y - pad));
        const right = Math.min(this.width, g.clip.right, Math.floor(g.x + g.w + pad));
        const top = Math.min(this.height, g.clip.top, Math.floor(g.y + g.h + pad));
        const width = right - x;
        const height = top - y;
        if (width <= 0 || height <= 0) continue;
        union = unionRect(union, { x, y, right, top });
        gl.enable(gl.SCISSOR_TEST);
        gl.scissor(x, y, width, height);
        gl.bindFramebuffer(gl.FRAMEBUFFER, destination.framebuffer);
        gl.bindTexture(gl.TEXTURE_2D, source.texture);
        this.use(p.lens, [x, y, width, height]);
        const u = p.lens.uniforms;
        gl.uniform1i(u.uScene, 0);
        gl.uniform4f(u.uBox, g.x, g.y, g.w, g.h);
        gl.uniform1f(u.uRadius, g.r);
        gl.uniform1f(u.uScale, this.dpr);
        gl.uniform2f(u.uLocalSize, g.localW, g.localH);
        gl.uniformMatrix2fv(u.uInverse, false, g.inverse);
        // The CSS/jelly tier keeps a reduced 65% press under reduced motion,
        // but the WebGL material must remain undeformed like the CSS fallback.
        const optical = this.reducedMotion
          ? { bend: [0, 0], pressure: 0, energy: 0 }
          : this.motionSource?.optics(g.el) || { bend: [0, 0], pressure: 0, energy: 0 };
        gl.uniform2f(u.uBend, optical.bend[0] * this.dpr, -optical.bend[1] * this.dpr);
        gl.uniform1f(u.uPressure, optical.pressure);
        gl.uniform1f(u.uEnergy, optical.energy);
        gl.uniform2f(u.uPointer, this.smoothPointer.x, this.smoothPointer.y);
        gl.uniform1f(u.uRefraction, this.settings.refraction);
        gl.uniform1f(u.uBlur, this.settings.blur);
        gl.uniform1f(u.uDispersion, this.settings.dispersion);
        const dark = (this.settings.dark || this.settings.scene === 'ocean') && g.kind !== 'thumb';
        gl.uniform3fv(u.uTintColor, this.settings.tint ?? (dark ? DEFAULT_DARK_TINT : DEFAULT_TINT));
        gl.uniform3fv(u.uHighlightColor, this.settings.highlight ?? DEFAULT_HIGHLIGHT);
        const tint: Record<string, number> = {
          panel: 0.14, dock: 0.095, small: 0.12, selected: 0.19, free: 0.012, menu: 0.60,
        };
        gl.uniform1f(u.uTint, tint[g.kind] ?? 0.13);
        gl.uniform1f(
          u.uDark,
          dark ? 1 : 0,
        );
        gl.uniform4f(u.uAccent, 0.25, 0.51, 0.87, g.selected * 0.17);
        gl.uniform1f(u.uOpacity, g.opacity);
        // Semantic glass: a streaming bubble is a vessel being filled, a fresh
        // bubble gets one perimeter pulse, a finished stream flashes to full.
        // All of it reads live from data attributes every frame — never cached
        // in geometry — so React stays the single source of truth.
        const el = g.el as HTMLElement;
        const explicitProgress = el.dataset.lgProgress !== undefined;
        let opticKind = 0;
        let optic: [number, number, number, number] = [0, 0, 0, 0];
        let flow = -1;
        const streaming = el.dataset.lgStreaming !== undefined
          || el.dataset.messageStatus === 'streaming'
          || el.closest('[data-message-status="streaming"]') !== null;
        if (explicitProgress) {
          // Determinate channel for future callers (tool progress, loading).
          const level = Math.max(0, Math.min(1, Number(el.dataset.lgProgress) || 0));
          opticKind = 1;
          optic = [level, 0.55, 0, 0];
          this.opticsActive = true;
          this.wasStreaming.add(el);
          this.completions.delete(el);
          this.pulses.delete(el);
        } else if (streaming) {
          // Indeterminate fill: the liquid level breathes slowly instead of
          // faking a percentage; the meniscus wave and sparks keep it alive.
          opticKind = 1;
          const slosh = 0.5 + 0.24 * Math.sin(this.waveTime * 0.9) * Math.sin(this.waveTime * 0.33 + 1.7);
          optic = [slosh, 0.3 + 0.18 * Math.sin(this.waveTime * 1.35 + 0.6), 0, 0];
          this.opticsActive = true;
          this.wasStreaming.add(el);
          // A reopened stream starts a new fill cycle. Otherwise a completion
          // left over from the previous run immediately overrides the live
          // liquid level until its 900 ms flash expires.
          this.completions.delete(el);
          this.pulses.delete(el);
        } else if (this.wasStreaming.has(el)) {
          // Fallback completion path: the status flipped without a mutation
          // record (element rebuilt, observer raced) — still fill and flash.
          this.wasStreaming.delete(el);
          // The observer may already have recorded the actual transition.
          // Overwriting it here would restart the flash late and erase its age.
          if (!this.completions.has(el)) this.completions.set(el, now);
        }
        const completed = this.completions.get(el);
        if (!explicitProgress && completed !== undefined) {
          const age = (now - completed) / 900;
          if (this.reducedMotion) {
            this.completions.delete(el);
          } else if (age < 1) {
            opticKind = 1;
            optic = [Math.min(1, 0.55 + age * 0.7), 0.5 * (1 - age), 0, 0];
            flow = 1 - Math.pow(1 - age, 3);
            this.opticsActive = true;
          } else {
            this.completions.delete(el);
          }
        }
        const pulsed = this.pulses.get(el);
        if (!explicitProgress && pulsed !== undefined) {
          const age = (now - pulsed) / 700;
          if (this.reducedMotion) {
            this.pulses.delete(el);
          } else if (age < 1) {
            if (flow < 0) flow = 1 - Math.pow(1 - age, 3);
            if (opticKind === 0) optic = [0, 0, 0.4 * (1 - age), 0];
            this.opticsActive = true;
          } else {
            this.pulses.delete(el);
          }
        }
        gl.uniform1f(u.uOpticKind, opticKind);
        gl.uniform4f(u.uOptic, optic[0], optic[1], optic[2], optic[3]);
        gl.uniform3fv(u.uEmission, this.emission);
        gl.uniform1f(u.uFlow, flow);
        gl.uniform1f(u.uZoom, 1);
        gl.uniform1f(u.uWaveTime, this.waveTime);
        gl.uniform1f(u.uCompare, 0);
        gl.uniform1f(u.uHover, g.el instanceof Element && (g.el as Element).matches?.(':hover') ? 1 : 0);
        gl.drawArrays(gl.TRIANGLES, 0, 6);
        this.stats.drawCalls++;
        // Read back only this lens's padded rectangle. The source target is
        // both the original scene and the accumulated composite, so the next
        // lens can refract earlier lenses without a full-canvas ping-pong blit.
        gl.bindFramebuffer(gl.READ_FRAMEBUFFER, destination.framebuffer);
        gl.bindFramebuffer(gl.DRAW_FRAMEBUFFER, source.framebuffer);
        gl.blitFramebuffer(x, y, right, top, x, y, right, top, gl.COLOR_BUFFER_BIT, gl.NEAREST);
        this.stats.lenses++;
        this.stats.blits++;
        this.stats.blitPixels += width * height;
      }
    }
    gl.bindFramebuffer(gl.FRAMEBUFFER, null);
    gl.disable(gl.SCISSOR_TEST);
    if (union) {
      this.stats.unionPixels = (union.right - union.x) * (union.top - union.y);
    }
    gl.bindTexture(gl.TEXTURE_2D, source.texture);
    this.use(p.copy);
    gl.uniform1i(p.copy.uniforms.uScene, 0);
    gl.uniform1f(p.copy.uniforms.uOpacity, this.windowOpacity);
    gl.drawArrays(gl.TRIANGLES, 0, 6);
    this.stats.drawCalls++;
    gl.disable(gl.SCISSOR_TEST);
    this.dirty = false;
    // The 'theme' scene only animates while something is actually happening
    // (pointer, jelly, invalidate window) — idle means zero redraw cost, like
    // Lens' "renders while moving" contract. Palette scenes keep waving.
    // Live glass (streams, pulses) keeps the frame pump running on its own
    // without touching the scene clocks, so 'theme' can still idle at zero.
    if (this.opticsActive && this.settings.motion && !this.reducedMotion) {
      this.animatingUntil = Math.max(this.animatingUntil, now + 260);
    }
    const moving = this.settings.motion && !this.reducedMotion && this.settings.scene !== 'grid' && this.settings.scene !== 'theme';
    if (moving || now < this.animatingUntil || now < this.geometryAnimationUntil) {
      this.frame = requestAnimationFrame(t => this.render(t));
    }
  }

  destroy(): void {
    if (this.destroyed) return;
    this.destroyed = true;
    cancelAnimationFrame(this.frame);
    this.abort.abort();
    this.resizeObserver.disconnect();
    this.mutationObserver.disconnect();
    this.opacityObserver.disconnect();
    this.intersectionObserver.disconnect();
    this.gpuLease?.destroy();
    this.stage.classList.remove('neko-lg-ready', 'neko-lg-fallback');
    this.artwork?.dispose?.();
    const gl = this.gl;
    if (!gl) return;
    this.releaseGLResources();
    gl.getExtension('WEBGL_lose_context')?.loseContext();
  }
}

/**
 * The original Lens palette scene, used when no theme artwork is supplied
 * (kept verbatim so the fallback demo look matches the source material).
 */
export function paintPaletteScene(ctx: CanvasRenderingContext2D, { width: w, height: h, dpr, scene: name }: ScenePaintInfo): void {
  const palettes: Record<string, string[]> = {
    aurora: ['#d3e8e3', '#badde8', '#9db7dc', '#929ee0', '#d3b4d2', '#eccbc1'],
    sunset: ['#f2dfbd', '#f5cdaf', '#e7a59c', '#c387a2', '#9f89b2', '#dcb9c3'],
    ocean: ['#326975', '#286d85', '#225879', '#293e68', '#4a5486', '#7184a3'],
  };
  if (name === 'grid') {
    ctx.fillStyle = '#e8ebef';
    ctx.fillRect(0, 0, w, h);
    ctx.lineWidth = dpr;
    const step = 34 * dpr;
    for (let x = 0; x < w; x += step) {
      ctx.strokeStyle = Math.round(x / step) % 4 === 0 ? '#a1acbb' : '#c4cbd5';
      ctx.beginPath();
      ctx.moveTo(x, 0);
      ctx.lineTo(x, h);
      ctx.stroke();
    }
    for (let y = 0; y < h; y += step) {
      ctx.strokeStyle = Math.round(y / step) % 4 === 0 ? '#a1acbb' : '#c4cbd5';
      ctx.beginPath();
      ctx.moveTo(0, y);
      ctx.lineTo(w, y);
      ctx.stroke();
    }
    return;
  }
  const p = palettes[name] || palettes.aurora;
  const gradient = ctx.createLinearGradient(0, 0, w, h);
  gradient.addColorStop(0, p[0]);
  gradient.addColorStop(0.5, p[1]);
  gradient.addColorStop(1, p[5]);
  ctx.fillStyle = gradient;
  ctx.fillRect(0, 0, w, h);
  // Raised, curved color sheets: directional face gradients, soft inter-layer
  // occlusion and a broad grazing highlight, baked once when a scene changes.
  const ribbon = (offset: number, color1: string, color2: string) => {
    const contour = new Path2D();
    contour.moveTo(-w * 0.1, h * (0.98 + offset));
    contour.bezierCurveTo(w * 0.13, h * (0.39 + offset), w * 0.48, h * (0.86 + offset), w * 1.1, h * (-0.32 + offset));
    const shape = new Path2D(contour);
    shape.lineTo(w * 1.15, h * 1.4);
    shape.lineTo(-w * 0.1, h * 1.4);
    shape.closePath();
    const g = ctx.createLinearGradient(w * 0.05, h * 0.1, w * 0.87, h * 0.92);
    g.addColorStop(0, color1);
    g.addColorStop(0.48, color2);
    g.addColorStop(1, p[5]);
    ctx.save();
    // Scene-level softness is baked decoration, not the per-frame lens blur.
    // The artwork canvas is already in device pixels, so both radii scale
    // with DPR to keep the fallback scene visually stable across quality tiers.
    ctx.shadowColor = name === 'ocean' ? '#0b23484a' : '#38486830';
    ctx.shadowBlur = 27 * dpr;
    ctx.shadowOffsetY = -7 * dpr;
    ctx.fillStyle = g;
    ctx.fill(shape);
    ctx.restore();
    ctx.save();
    ctx.clip(shape);
    ctx.filter = `blur(${15 * dpr}px)`;
    ctx.strokeStyle = name === 'ocean' ? '#bce9ff24' : '#ffffff45';
    ctx.lineWidth = 37 * dpr;
    ctx.stroke(contour);
    ctx.filter = 'none';
    ctx.strokeStyle = '#ffffff25';
    ctx.lineWidth = 1.2 * dpr;
    ctx.stroke(contour);
    const roll = ctx.createLinearGradient(0, h * (0.25 + offset), w * 0.7, h * (1.08 + offset));
    roll.addColorStop(0, '#ffffff00');
    roll.addColorStop(0.45, '#ffffff00');
    roll.addColorStop(0.72, '#324e7e13');
    roll.addColorStop(1, '#ffffff1c');
    ctx.fillStyle = roll;
    ctx.fill(shape);
    ctx.restore();
  };
  ribbon(-0.31, p[1], p[2]);
  ribbon(-0.10, p[2], p[3]);
  ribbon(0.18, p[3], p[4]);
  ribbon(0.44, p[4], p[5]);
  const glow = ctx.createRadialGradient(w * 0.12, h * 0.08, 0, w * 0.12, h * 0.08, w * 0.85);
  glow.addColorStop(0, '#ffffff55');
  glow.addColorStop(1, '#ffffff00');
  ctx.fillStyle = glow;
  ctx.fillRect(0, 0, w, h);
}
