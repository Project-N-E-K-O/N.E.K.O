/**
 * @vitest-environment jsdom
 *
 * The yarn (day) and the star chart (night) between the ball and the message bubble.
 * jsdom neither lays out nor animates, so sizes are given and element.animate() is a recorder.
 */
import { afterEach, beforeEach, describe, expect, it } from 'vitest';

import { createYarnThread, strandPaths, THREAD_FEEL, type YarnThreadLayout } from './minimized-yarn-thread';

interface FakeAnimation {
  target: Element;
  frames: Keyframe[];
  options: KeyframeAnimationOptions;
  rates: number[];
  cancelled: boolean;
  currentTime: number | null;
  playbackRate: number;
  onfinish: (() => void) | null;
}

let animations: FakeAnimation[] = [];
const originalAnimate = Element.prototype.animate;

beforeEach(() => {
  animations = [];
  Element.prototype.animate = function animate(this: Element, frames: unknown, options: unknown) {
    const animation: FakeAnimation = {
      target: this, frames: frames as Keyframe[], options: options as KeyframeAnimationOptions,
      rates: [], cancelled: false, currentTime: 0, playbackRate: 1, onfinish: null,
    };
    animations.push(animation);
    return Object.assign(animation, {
      cancel: () => { animation.cancelled = true; },
      updatePlaybackRate: (rate: number) => { animation.rates.push(rate); },
    }) as unknown as Animation;
  };
});

afterEach(() => {
  Element.prototype.animate = originalAnimate;
  document.body.textContent = '';
});

function box(element: HTMLElement, left: number, top: number, width: number, height: number, parent: HTMLElement) {
  Object.defineProperties(element, {
    offsetLeft: { value: left }, offsetTop: { value: top }, offsetWidth: { value: width }, offsetHeight: { value: height },
    offsetParent: { value: parent },
  });
}

function scene({ night = false, cards = 1 } = {}) {
  const host = document.createElement('section');
  if (night) host.style.setProperty('--nk-hang-yarn', 'none');
  const pack = document.createElement('div');
  host.append(pack);
  document.body.append(host);
  const made = Array.from({ length: cards }, (_, i) => {
    const card = document.createElement('div');
    const content = document.createElement('div');
    card.append(content);
    pack.append(card);
    // The nearest card first, its lower edge at 300; the next one 13 above it.
    box(card, 0, 200 - i * 93, 280, i ? 80 : 100, host);
    return { card, content };
  });
  const layout: YarnThreadLayout = { side: 'above', ball: { x: 140, y: 348.7 }, ballRadius: 18.7, cards: made };
  const thread = createYarnThread(host, pack);
  thread.layout(layout);
  return { host, pack, thread, layout, cards: made };
}

const finish = () => animations[0].onfinish?.();

describe('the thread between the ball and the bubble', () => {
  it('spreads the same number of strands over a short and a long yarn', () => {
    const count = (d: string) => (d.match(/M/g) || []).length;
    for (const length of [12, 80]) {
      const { light, pink } = strandPaths([[0, 0], [0, length / 2], [0, length]], 12);
      expect(count(light) + count(pink)).toBe(12);
    }
  });

  it('draws a still yarn from inside the ball to the edge of the nearest card', () => {
    const { host, pack } = scene({ cards: 2 });
    const points = host.querySelector('.neko-minimized-thread-core')!.getAttribute('d')!.slice(1).split('L')
      .map(p => p.split(' ').map(Number));
    expect(points.at(-1)).toEqual([128, 300]);
    expect(Math.hypot(points[0][0] - 140, points[0][1] - 348.7)).toBeLessThan(18.7);
    expect(pack.style.transformOrigin).toBe('128.00px 300.00px');
    // Two cards hang together on two cords.
    expect(pack.querySelectorAll('.neko-minimized-thread-cord')).toHaveLength(2);
    expect(animations).toHaveLength(0);
  });

  it('keeps the yarn under a card that is narrower than the place it would hang from', () => {
    const { host, pack, thread, layout } = scene();
    const card = document.createElement('div');
    pack.append(card);
    box(card, 110, 260, 40, 40, host);
    thread.layout({ ...layout, ball: { x: 20, y: 348.7 }, cards: [{ card, content: card }] });
    expect(pack.style.transformOrigin).toBe('130.00px 300.00px');
  });

  it('ends every motion on the still drawing', async () => {
    const { host, thread, layout } = scene({ cards: 2 });
    const still = host.querySelector('.neko-minimized-thread-core')!.getAttribute('d');
    const picture = document.createElement('img');
    const opened = thread.play('open', { ball: picture, fromStar: true });
    expect(host.getAttribute('data-thread-motion')).toBe('open');
    expect(animations.every(a => a.options.duration === THREAD_FEEL.yarn.open && a.options.fill === 'both')).toBe(true);
    const last = (selector: string) => animations.find(a => a.target.matches(selector))!.frames.at(-1) as Record<string, string | number>;
    const ends = (last('.neko-minimized-thread-core').d as string).slice('path("M'.length, -2).split('L').map(p => p.split(' ').map(Number));
    const rest = still!.slice(1).split('L').map(p => p.split(' ').map(Number));
    ends.forEach((p, i) => p.forEach((v, k) => expect(v).toBeCloseTo(rest[i][k], 1)));
    expect(last('img').rotate).toBe('360.00deg');
    expect(animations.filter(a => layout.cards.some(c => c.content === a.target)).every(a => a.frames.at(-1)!.opacity === 1)).toBe(true);
    finish();
    await expect(opened).resolves.toBe(true);
    expect(animations.every(a => a.cancelled)).toBe(true);
    expect(host.hasAttribute('data-thread-motion')).toBe(false);
    expect(thread.moving()).toBe(false);
  });

  it('turns around half way instead of starting over', async () => {
    const { thread } = scene();
    const opened = thread.play('open');
    const started = animations.length;
    const closed = thread.play('close');
    await expect(opened).resolves.toBe(false);
    expect(animations).toHaveLength(started);
    expect(animations[0].rates).toEqual([-1.7]);
    const reopened = thread.play('open');
    await expect(closed).resolves.toBe(false);
    expect(animations[0].rates).toEqual([-1.7, 1]);
    finish();
    await expect(reopened).resolves.toBe(true);
  });

  it('does not mistake the end of the way out for the end of the way back', async () => {
    const { thread } = scene();
    const opened = thread.play('open');
    const lead = animations[0] as FakeAnimation & { playState?: string };
    const closed = thread.play('close');
    await expect(opened).resolves.toBe(false);
    // The event for having arrived was already queued when it turned around.
    lead.playState = 'running';
    lead.onfinish?.();
    expect(thread.moving()).toBe(true);
    lead.playState = 'finished';
    lead.onfinish?.();
    await expect(closed).resolves.toBe(true);
  });

  it('plays the gold rim on the same track as the glass, so it runs backwards with it', () => {
    const { thread, cards } = scene({ night: true });
    void thread.play('open');
    const rim = animations.find(a => a.target === cards[0].card)!.frames.map(f => Number((f as Record<string, unknown>)['--thread-rim']));
    expect(rim[0]).toBe(1);
    expect(rim.at(-1)).toBe(0);
    expect(rim.every((v, i) => i === 0 || v <= rim[i - 1])).toBe(true);
  });

  it('goes on from where it was when the bubble is laid out again while it moves', async () => {
    for (const back of [false, true]) {
      animations = [];
      const { thread, layout, host } = scene();
      let arriving = thread.play('open');
      if (back) arriving = thread.play('close');
      animations.forEach(a => { a.currentTime = 300; });
      const before = animations.splice(0);
      thread.layout({ ...layout });
      expect(before.every(a => a.cancelled)).toBe(true);
      expect(animations).toHaveLength(before.length);
      expect(animations.every(a => a.currentTime === 300 && a.playbackRate === (back ? -1.7 : 1))).toBe(true);
      expect(host.getAttribute('data-thread-motion')).toBe('open');
      finish();
      await expect(arriving).resolves.toBe(true);
      expect(thread.moving()).toBe(false);
    }
  });

  it('holds still for a measurement and then goes on', () => {
    const { thread } = scene();
    void thread.play('open');
    animations.forEach(a => { a.currentTime = 300; });
    let during: (number | null)[] = [];
    thread.atRest(() => { during = animations.map(a => a.currentTime); });
    expect(during.every(t => t! >= THREAD_FEEL.yarn.open)).toBe(true);
    expect(animations.every(a => a.currentTime === 300 && !a.cancelled)).toBe(true);
  });

  it('moves the star chart at night, not the yarn or the ball', () => {
    const { thread } = scene({ night: true, cards: 2 });
    const picture = document.createElement('img');
    for (const name of ['open', 'close'] as const) {
      thread.stop();
      animations = [];
      void thread.play(name, { ball: picture });
      expect(animations.length).toBeGreaterThan(0);
      expect(animations.every(a => a.options.duration === THREAD_FEEL.chart[name])).toBe(true);
      expect(animations.some(a => a.target === picture || a.target.matches('.neko-minimized-thread-core, .neko-minimized-thread-pin'))).toBe(false);
    }
  });

  it('says it cannot play where elements cannot be animated', () => {
    const { thread } = scene();
    expect(thread.canPlay()).toBe(true);
    // @ts-expect-error older engines and jsdom have no Web Animations
    delete Element.prototype.animate;
    expect(thread.canPlay()).toBe(false);
  });
});
