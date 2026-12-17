// 线描图标：路径只有一份，在 static/avatar/avatar-ui-icons.js（window.NekoIcons）。
// 首页和桌面端聊天窗都在聊天窗脚本之前加载它；没加载到（测试环境、别的页面）时画一个空的 <svg>，不报错。
type NekoIconsGlobal = {
  path?: (name: string) => string;
};

export type NekoIconName =
  | 'plus'
  | 'minus'
  | 'check'
  | 'info'
  | 'x'
  | 'mic'
  | 'chev-left'
  | 'more'
  | 'screenshot'
  | 'image-add'
  | 'props'
  | 'translate'
  | 'music'
  | 'export'
  | 'choices'
  | 'lollipop'
  | 'paw'
  | 'hammer'
  | 'rps'
  | 'play'
  | 'watch'
  | 'soccer'
  | 'shuttle'
  | 'hoop'
  | 'palette'
  | 'link'
  | 'star'
  | 'gear'
  | 'external'
  | 'bolt'
  | 'puzzle'
  | 'sliders'
  | 'search'
  | 'sticker'
  | 'eye'
  | 'eye-off'
  | 'trash'
  | 'edit'
  | 'arrow-up'
  | 'arrow-down';

function readIconPath(name: NekoIconName): string {
  if (typeof window === 'undefined') return '';
  const icons = (window as unknown as { NekoIcons?: NekoIconsGlobal }).NekoIcons;
  try {
    return typeof icons?.path === 'function' ? icons.path(name) || '' : '';
  } catch (_) {
    return '';
  }
}

export function NekoIcon({ name, className }: { name: NekoIconName; className?: string }) {
  return (
    <svg
      className={`nk-icon${className ? ` ${className}` : ''}`}
      viewBox="0 0 24 24"
      aria-hidden="true"
      focusable="false"
      data-nk-icon={name}
      dangerouslySetInnerHTML={{ __html: readIconPath(name) }}
    />
  );
}
