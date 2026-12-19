import type { CompactChatState } from '../message-schema';

export function hasSingleInsertedLineBreak(previousValue: string, currentValue: string): boolean {
  if (currentValue.length !== previousValue.length + 1) return false;

  for (let index = 0; index < currentValue.length; index += 1) {
    if (currentValue[index] !== '\n') continue;
    if (currentValue.slice(0, index) + currentValue.slice(index + 1) === previousValue) {
      return true;
    }
  }

  return false;
}

export function getEffectiveCompactChatState(
  requestedState: CompactChatState,
  hasVisibleChoices: boolean,
  composerHidden: boolean,
): CompactChatState {
  if (composerHidden) {
    return 'default';
  }
  if (requestedState === 'input') {
    return 'input';
  }
  if (hasVisibleChoices) {
    return 'options';
  }
  if (requestedState === 'options') {
    return 'default';
  }
  return requestedState;
}

// 紧凑打字框里字多到在里面滚、光标在最末尾（正在往后打，或者刚粘贴完）：滚到最底。
// 浏览器自己跟光标只滚到「光标那一行刚好露出来」，那样正在打的那一行贴着下沿（被下沿的渐隐吃掉一半），
// 各行也不落在整行的位置上。滚到最底时最后一行落在球和圆钮那一行上，最上面露出来的是一整行。
// 光标在中间（回头改前面的字）时不动，跟浏览器走
// data-scroll-bottom 是滚动渐隐用的标记：上一次滚动时不在最底才有。它在的话说明是人把字翻上去看了
export function pinCompactInputToEnd(input: HTMLTextAreaElement) {
  const end = input.value.length;
  const bottom = input.scrollHeight - input.clientHeight;
  if (bottom > 1 && input.selectionStart === end && input.selectionEnd === end) input.scrollTop = bottom;
}
