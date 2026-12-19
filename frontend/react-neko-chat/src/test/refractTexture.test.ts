// @ts-nocheck -- reads the style library from disk with Node's modules, which this package's types leave out
import { existsSync, readFileSync } from 'node:fs';
import { dirname, resolve } from 'node:path';
import { describe, expect, it } from 'vitest';
import chatStyles from '../styles.css?inline';

// 晴窗的折光图：样式库（static/css/neko-ui.css）把它写在变量 --nk-refract 里，地址是相对样式库自己的。
// 没登记的变量只是一串字，谁用到就按谁的位置算地址：聊天窗的样式表在 static/react/neko-chat/ 下，
// 请求落到 /static/react/assets/ui/refract-day.webp（404），聊天条、抽屉、弹层上的折光图一直没显示出来。
// 把变量登记成地址类型后，浏览器在样式库那里就把它算成完整地址。
// （在真页面里核过请求；这里钉住让它成立的写法。实测 Chrome 里登记成 <image> 不会把地址算成完整的，必须是 <url>。）
const LIBRARY = resolve(process.cwd(), '../../static/css/neko-ui.css');
const strip = (css) => css.replace(/\/\*[\s\S]*?\*\//g, '');

describe('the sunlit-window refract texture (--nk-refract)', () => {
  const library = strip(readFileSync(LIBRARY, 'utf8'));

  it('is written in the style library as an address relative to the library itself, and the picture is there', () => {
    const urls = [...library.matchAll(/--nk-refract:\s*url\("([^"]+)"\)/g)].map(match => match[1]);
    expect(urls).toEqual(['../assets/ui/refract-day.webp']);
    expect(existsSync(resolve(dirname(LIBRARY), urls[0]))).toBe(true);
  });

  it('is registered as a URL, so the address is resolved where it is written and not where another stylesheet uses it', () => {
    const registrations = [...library.matchAll(/@property\s+--nk-refract\s*\{([^}]*)\}/g)].map(match => match[1]);
    expect(registrations).toHaveLength(1);
    expect(registrations[0]).toMatch(/syntax:\s*"<url>\s*\|\s*none"\s*;/);
    expect(registrations[0]).toMatch(/inherits:\s*true\s*;/);
    expect(registrations[0]).toMatch(/initial-value:\s*none\s*;/);
    // 每一处给它的值都得是登记的类型认的（一个地址，或者夜间的 none），不然整条声明作废
    const values = [...library.matchAll(/--nk-refract:\s*([^;]+);/g)].map(match => match[1].trim());
    expect(values.length).toBeGreaterThan(1);
    for (const value of values) expect(value).toMatch(/^(?:url\("[^"]+"\)|none)$/);
  });

  it('is what the chat window draws its glass with, without an address of its own', () => {
    const chat = strip(chatStyles);
    expect(chat.match(/var\(--nk-refract(?:,\s*none)?\)/g)).toHaveLength(3);
    expect(chat).not.toContain('refract-day');
  });
});
