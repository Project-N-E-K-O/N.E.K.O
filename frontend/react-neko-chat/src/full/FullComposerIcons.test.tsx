import { render } from '@testing-library/react';
import App from '../App';

// full 形态只换样子：工具钮各带自己的类、图标是共享的线描（NekoIcons），发送钮的肉垫是样式库的 mask。
const TOOL_BUTTONS: Array<[string, string]> = [
  ['image', 'image-add'],
  ['screenshot', 'screenshot'],
  ['choices', 'choices'],
  ['translate', 'translate'],
  ['music', 'music'],
  ['props', 'props'],
];

type IconWindow = Window & { NekoIcons?: { path: (name: string) => string } };

describe('full composer icons', () => {
  afterEach(() => {
    delete (window as IconWindow).NekoIcons;
  });

  it('draws every full tool button with the shared line icon instead of an image', () => {
    (window as IconWindow).NekoIcons = {
      path: (name: string) => `<path d="M0 0h1" data-icon-path="${name}"/>`,
    };
    const { container } = render(
      <App chatSurfaceMode="full" audioMessageTarget="YUI" onComposerAudioMessage={vi.fn()} />,
    );

    for (const [suffix, icon] of TOOL_BUTTONS) {
      const button = container.querySelector(`footer.chat-surface-mode-full .composer-tool-btn--${suffix}`);
      expect(button, suffix).not.toBeNull();
      expect(button?.querySelector('img'), suffix).toBeNull();
      const svg = button?.querySelector(`svg.nk-icon.composer-tool-icon[data-nk-icon="${icon}"]`);
      expect(svg, suffix).not.toBeNull();
      expect(svg?.querySelector(`[data-icon-path="${icon}"]`), suffix).not.toBeNull();
    }
    expect(container.querySelector('.composer-galgame-btn-glyph')).toBeNull();

    const send = container.querySelector('footer.chat-surface-mode-full .send-button-circle[type="submit"]');
    expect(send?.querySelector('img')).toBeNull();
    expect(send?.querySelector('.send-button-paw')).not.toBeNull();

    const mic = container.querySelector('footer.chat-surface-mode-full .audio-message-mic');
    expect(mic?.querySelector('svg.audio-message-mic-icon[data-nk-icon="mic"] [data-icon-path="mic"]')).not.toBeNull();
  });

  it('still renders when the shared icon script is missing', () => {
    const { container } = render(<App chatSurfaceMode="full" />);
    const svg = container.querySelector('.composer-tool-btn--screenshot svg[data-nk-icon="screenshot"]');
    expect(svg).not.toBeNull();
    expect(svg?.childElementCount).toBe(0);
  });
});
