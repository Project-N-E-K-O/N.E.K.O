/**
 * DOM tagging for the liquid-glass stage. Semantic DOM supplies the lens
 * geometry: every `[data-glass]` descendant of the stage becomes a lens with
 * a kind from the renderer's rank map. React never sets these attributes, so
 * they survive re-renders; we sweep on mutation for streaming bubbles.
 */

export interface GlassSurfaceRule {
  selector: string;
  kind: 'panel' | 'dock' | 'small' | 'free' | 'menu';
  /** Register jelly press physics (interactive-adjacent surfaces only). */
  jelly?: boolean;
}

/**
 * Lens kinds mapped onto the full chat window:
 *  - panel  (rank 2): the message-list panel — composites first
 *  - dock   (rank 3): topbar and composer shell
 *  - small  (rank 4): system chips and topic hints
 *  - free   (rank 7): message bubbles, above the panel (depth-sorted)
 */
export const GLASS_SURFACE_RULES: readonly GlassSurfaceRule[] = [
  { selector: '.window-topbar', kind: 'dock' },
  { selector: '.message-list', kind: 'panel' },
  { selector: '.message-bubble', kind: 'free', jelly: true },
  { selector: '.system-chip', kind: 'small' },
  { selector: '.topic-hint-bubble', kind: 'small' },
  { selector: '.composer-input-shell', kind: 'dock', jelly: true },
];

const TAG_ATTRIBUTE = 'data-neko-lg-tagged';

export interface TagContext {
  /** Called for every newly tagged element whose rule opts into jelly. */
  registerJelly?: (element: HTMLElement) => void;
}

/** Tag every matching surface inside the stage. Returns the number tagged. */
export function tagGlassSurfaces(stage: Element, context: TagContext = {}): number {
  let tagged = 0;
  for (const rule of GLASS_SURFACE_RULES) {
    for (const element of stage.querySelectorAll<HTMLElement>(rule.selector)) {
      if (element.dataset.glass) continue;
      element.dataset.glass = rule.kind;
      element.setAttribute(TAG_ATTRIBUTE, rule.kind);
      tagged++;
      if (rule.jelly) context.registerJelly?.(element);
    }
  }
  return tagged;
}

/** Remove only the attributes this module added (safe against React state). */
export function untagGlassSurfaces(stage: Element): void {
  for (const element of stage.querySelectorAll<HTMLElement>(`[${TAG_ATTRIBUTE}]`)) {
    delete element.dataset.glass;
    element.removeAttribute(TAG_ATTRIBUTE);
    delete element.dataset.nekoJelly;
    element.style.removeProperty('--jelly-matrix');
  }
}

/** Elements we registered for jelly (for unregister on teardown). */
export function jellyElements(stage: Element): HTMLElement[] {
  return [...stage.querySelectorAll<HTMLElement>(`[${TAG_ATTRIBUTE}][data-neko-jelly]`)];
}
