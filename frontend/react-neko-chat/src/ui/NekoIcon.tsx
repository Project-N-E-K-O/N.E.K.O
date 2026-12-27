// 图标：数据只有一份，在 static/avatar/avatar-ui-icons.js（window.NekoIcons）。
// 首页和桌面端聊天窗都在聊天窗脚本之前加载它；没加载到（测试环境、别的页面）时画一个空的 <svg>，不报错。
// entry：按入口图标画（22px 以上的入口：工具条圆钮、面板里的大格子）。晴窗显剪纸那一层，星辉显细线，
// 哪一层显出来由样式库定（static/css/neko-ui.css 的「入口图标」）；这个名字没有剪纸层时照旧只出细线。
import { useId, type SVGProps } from 'react';

type NekoIconsGlobal = {
  path?: (name: string) => string;
  cut?: (name: string, maskId?: string) => string;
};

// 登记表里的全部名字（按字母序）。写了这里没有的名字，类型检查会报；
// 这份和登记表对不上（登记表加了、删了名字），NekoIcon.test.tsx 会报。
export const NEKO_ICON_NAMES = [
  'archive',
  'arrow-down', 'arrow-left', 'arrow-right', 'arrow-up', 'bell', 'bolt', 'book', 'box', 'calendar', 'camera',
  'cart', 'cat', 'cat-sleep', 'chart', 'chat', 'check', 'check-circle', 'chev-down', 'chev-left', 'chev-right',
  'chev-up', 'chevs-left', 'chevs-right', 'choices', 'clock', 'cloud', 'cloud-alert', 'cloud-off', 'coin', 'copy',
  'cup', 'cursor', 'danmaku', 'diff', 'dock-corner', 'download', 'draw-arrow', 'drive', 'droplet', 'edit', 'eraser',
  'exclaim', 'expand', 'export', 'external', 'eye', 'eye-off', 'file',
  'file-code', 'file-doc', 'file-pdf', 'file-sheet', 'file-slides', 'file-text', 'filter', 'flag', 'flask', 'folder',
  'folder-plus', 'fullscreen', 'gear', 'gift', 'globe', 'grid', 'grip', 'hammer', 'heart', 'help',
  'highlighter', 'home', 'hoop', 'id-card', 'image', 'image-add', 'import', 'info', 'key', 'keycap',
  'link', 'list', 'lock', 'logs', 'lollipop', 'media-next', 'media-pause', 'media-play', 'media-prev', 'media-stop',
  'mic', 'mic-off', 'minimap', 'minus', 'moon', 'more', 'mosaic', 'motion', 'music', 'news',
  'palette', 'panel', 'paw', 'pen', 'pin', 'planet', 'play', 'plug', 'plus', 'power',
  'props', 'puzzle', 'question', 'redo', 'refresh', 'refresh-all', 'repeat', 'repeat-off', 'repeat-one', 'resize', 'return',
  'rotate', 'route-curve', 'route-elbow', 'rps', 'safe', 'save', 'screen', 'screenshot', 'search', 'send',
  'shape-ellipse', 'shape-rect', 'shield', 'shrink', 'shuffle', 'shuttle', 'signal', 'sliders', 'smile', 'soccer',
  'spinner', 'stack', 'star', 'sticker', 'sun', 'swap', 'tag', 'target', 'template', 'terminal', 'text', 'text-size',
  'theater', 'think', 'ticket', 'touch', 'translate', 'trash', 'undo', 'unlock', 'update', 'upload', 'user',
  'users', 'video', 'volume', 'volume-low', 'volume-off', 'warning', 'watch', 'watermark', 'wave', 'win-max',
  'win-min', 'win-restore', 'window', 'wrench', 'x', 'x-circle', 'zoom-in', 'zoom-out',
] as const;

export type NekoIconName = (typeof NEKO_ICON_NAMES)[number];

function readIconPath(name: NekoIconName): string {
  if (typeof window === 'undefined') return '';
  const icons = (window as unknown as { NekoIcons?: NekoIconsGlobal }).NekoIcons;
  try {
    return typeof icons?.path === 'function' ? icons.path(name) || '' : '';
  } catch (_) {
    return '';
  }
}

function readIconCut(name: NekoIconName, maskId: string): string {
  if (typeof window === 'undefined') return '';
  const icons = (window as unknown as { NekoIcons?: NekoIconsGlobal }).NekoIcons;
  try {
    return typeof icons?.cut === 'function' ? icons.cut(name, maskId) || '' : '';
  } catch (_) {
    return '';
  }
}

// 其余属性（data-*、aria-* 这些）原样落到 <svg> 上：有的调用方要在图标上挂自己的标记
type NekoIconProps = {
  name: NekoIconName;
  className?: string;
  entry?: boolean;
} & Omit<SVGProps<SVGSVGElement>, 'name' | 'className' | 'children' | 'dangerouslySetInnerHTML' | 'viewBox'>;

export function NekoIcon({ name, className, entry, ...rest }: NekoIconProps) {
  const reactId = useId();
  const line = readIconPath(name);
  // 蒙版的 id 一个页面里不能重复：用 React 给的 id，去掉选择器里不能用的字符
  const cut = entry ? readIconCut(name, `nk-i-m-r${reactId.replace(/[^A-Za-z0-9_-]/g, '')}`) : '';
  return (
    <svg
      className={`nk-icon${cut ? ' nk-icon--entry' : ''}${className ? ` ${className}` : ''}`}
      viewBox="0 0 24 24"
      aria-hidden="true"
      focusable="false"
      {...rest}
      data-nk-icon={name}
      dangerouslySetInnerHTML={{ __html: cut ? `<g class="nk-i-line">${line}</g>${cut}` : line }}
    />
  );
}
