import { describe, expect, it } from 'vitest';
import { GLASS_SURFACE_RULES, jellyElements, tagGlassSurfaces, untagGlassSurfaces } from './tagging';

function buildStage() {
  const stage = document.createElement('div');
  stage.innerHTML = [
    '<header class="window-topbar"></header>',
    '<section class="chat-body"><div class="message-list-shell">',
    '<div class="message-list">',
    '<article class="message-row"><div class="message-stack">',
    '<div class="message-bubble message-bubble-assistant"></div>',
    '<div class="message-bubble message-bubble-user"></div>',
    '</div></article>',
    '<div class="system-chip"></div>',
    '</div></div></section>',
    '<footer class="composer-panel"><div class="composer-input-shell"></div></footer>',
  ].join('');
  return stage;
}

describe('tagGlassSurfaces', () => {
  it('tags every rule target with its lens kind', () => {
    const stage = buildStage();
    const tagged = tagGlassSurfaces(stage);
    expect(tagged).toBe(6);
    expect(stage.querySelector<HTMLElement>('.message-list')?.dataset.glass).toBe('panel');
    expect(stage.querySelector<HTMLElement>('.window-topbar')?.dataset.glass).toBe('dock');
    expect(stage.querySelector<HTMLElement>('.composer-input-shell')?.dataset.glass).toBe('dock');
    expect(stage.querySelector<HTMLElement>('.system-chip')?.dataset.glass).toBe('small');
    for (const bubble of stage.querySelectorAll<HTMLElement>('.message-bubble')) {
      expect(bubble.dataset.glass).toBe('free');
    }
  });

  it('registers jelly only for jelly-opted surfaces', () => {
    const stage = buildStage();
    const registered: HTMLElement[] = [];
    tagGlassSurfaces(stage, {
      registerJelly: el => {
        // Mirror JellyPressController.register, which sets this marker.
        el.dataset.nekoJelly = 'press';
        registered.push(el);
      },
    });
    expect(registered).toHaveLength(3); // two bubbles + composer shell
    expect(registered.every(el => el.classList.contains('message-bubble') || el.classList.contains('composer-input-shell'))).toBe(true);
    expect(jellyElements(stage)).toHaveLength(3);
  });

  it('is idempotent for already-tagged elements', () => {
    const stage = buildStage();
    tagGlassSurfaces(stage);
    expect(tagGlassSurfaces(stage)).toBe(0);
  });

  it('retags streaming bubbles added after the initial sweep', () => {
    const stage = buildStage();
    tagGlassSurfaces(stage);
    const list = stage.querySelector('.message-list')!;
    list.insertAdjacentHTML('beforeend', '<div class="message-bubble message-bubble-assistant"></div>');
    expect(tagGlassSurfaces(stage)).toBe(1);
    expect(list.lastElementChild?.getAttribute('data-glass')).toBe('free');
  });
});

describe('untagGlassSurfaces', () => {
  it('removes only attributes this module added', () => {
    const stage = buildStage();
    // React-owned attribute must survive the untag.
    const chip = stage.querySelector<HTMLElement>('.system-chip')!;
    chip.setAttribute('data-react-id', 'keep-me');
    chip.style.setProperty('color', 'red');
    tagGlassSurfaces(stage);
    untagGlassSurfaces(stage);
    expect(stage.querySelector('.message-list')?.getAttribute('data-glass')).toBeNull();
    expect(stage.querySelector('.message-bubble')?.getAttribute('data-glass')).toBeNull();
    expect(stage.querySelector('[data-neko-lg-tagged]')).toBeNull();
    expect(chip.getAttribute('data-react-id')).toBe('keep-me');
    expect(chip.style.color).toBe('red');
  });
});

describe('GLASS_SURFACE_RULES', () => {
  it('covers the full-chat glass hierarchy with Lens kinds', () => {
    expect(GLASS_SURFACE_RULES.map(rule => rule.kind)).toEqual(
      expect.arrayContaining(['dock', 'panel', 'free', 'small', 'dock']),
    );
  });
});
