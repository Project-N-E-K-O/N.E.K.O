import { useState } from 'react';
import { isBuiltinCatSticker } from './compactToolbarStickers';
import { i18n } from './i18n';
import type { StickerBlock } from './message-schema';

export default function MessageStickerBlock({
  block,
}: {
  block: StickerBlock;
}) {
  const [failed, setFailed] = useState(false);
  const label = (block.label || '').trim();
  const fallbackText = label || i18n('chat.stickerFallbackLabel', 'Sticker');
  const builtinCat = isBuiltinCatSticker(block.stickerId);

  if (failed) {
    return (
      <span
        className="message-block message-block-sticker message-block-sticker--fallback"
        data-sticker-id={block.stickerId}
        title={label || undefined}
      >
        [{fallbackText}]
      </span>
    );
  }

  return (
    <figure
      className="message-block message-block-sticker"
      data-sticker-id={block.stickerId}
      tabIndex={label ? 0 : undefined}
    >
      <span className="message-sticker-frame">
        <img
          className={`message-sticker-img${builtinCat ? ' is-builtin-cat' : ''}`}
          src={block.url}
          alt={fallbackText}
          loading="lazy"
          draggable={false}
          onError={() => setFailed(true)}
        />
      </span>
      {label ? (
        <figcaption className="message-sticker-caption">{label}</figcaption>
      ) : null}
    </figure>
  );
}
