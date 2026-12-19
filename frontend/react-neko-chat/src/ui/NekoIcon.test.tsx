import { render } from '@testing-library/react';
import registrySource from '../../../../static/avatar/avatar-ui-icons.js?raw';
import { NEKO_ICON_NAMES, NekoIcon } from './NekoIcon';

type IconsApi = { has: (name: string) => boolean; path: (name: string) => string };

// 在一个空的 window 上跑一遍登记表脚本，拿到它的 NekoIcons
function loadRegistry(): IconsApi {
  const sandbox = { NekoIcons: undefined as IconsApi | undefined };
  new Function('window', 'document', registrySource)(sandbox, undefined);
  if (!sandbox.NekoIcons) throw new Error('avatar-ui-icons.js 没有挂上 window.NekoIcons');
  return sandbox.NekoIcons;
}

// 登记表里每个名字那一行是 `名字: '<…'`（带连字符的加引号）
function registryNames(): string[] {
  return [...registrySource.matchAll(/^\s{8}(?:'([a-z0-9-]+)'|([a-z0-9]+)):\s*'</gm)].map((m) => m[1] || m[2]);
}

describe('NekoIcon names', () => {
  it('lists exactly the names in the shared icon registry', () => {
    const icons = loadRegistry();
    const fromFile = registryNames();
    expect(fromFile.length).toBeGreaterThan(100);
    for (const name of fromFile) expect(icons.has(name), name).toBe(true);
    expect([...NEKO_ICON_NAMES].sort()).toEqual([...fromFile].sort());
    expect(new Set(NEKO_ICON_NAMES).size).toBe(NEKO_ICON_NAMES.length);
  });

  it('rejects a name the registry does not have at type level', () => {
    // @ts-expect-error -- 登记表里没有这个名字，类型检查要报
    const { container } = render(<NekoIcon name="not-a-registered-icon" />);
    expect(container.querySelector('svg.nk-icon')).not.toBeNull();
  });
});
