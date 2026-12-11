/**
 * The words of the card that asks before NekoPower is switched off (PowerCard.vue). Not in the main
 * packs: they come with the card, when it is first asked for.
 */
import { usePageWords } from '@/i18n/pageWords'

export const POWER_CARD_MESSAGES = {
  'zh-CN': { ask: '要让大家睡觉吗？', sleep: '让大家睡觉', then: '睡下以后，在办的事会停下，插件也会停；聊天照常。' },
  'zh-TW': { ask: '要讓大家睡覺嗎？', sleep: '讓大家睡覺', then: '睡下以後，在辦的事會停下，外掛也會停；聊天照常。' },
  'en-US': { ask: 'Put everyone to sleep?', sleep: 'Put everyone to sleep', then: 'Work under way and plugins will stop. Chat works as usual.' },
  'ja': { ask: 'みんなを眠らせますか？', sleep: 'みんなを眠らせる', then: '眠ると、進行中の用事とプラグインは止まります。おしゃべりはいつもどおりです。' },
  'ko': { ask: '모두 재울까요?', sleep: '모두 재우기', then: '잠들면 하던 일과 플러그인이 멈춰요. 대화는 평소처럼 할 수 있어요.' },
  'ru': { ask: 'Уложить всех спать?', sleep: 'Уложить всех спать', then: 'Начатые дела и плагины остановятся. Общаться можно как обычно.' },
  'es': { ask: '¿Mandar a todos a dormir?', sleep: 'Mandar a todos a dormir', then: 'Las tareas en curso y los plugins se detendrán. La conversación sigue como siempre.' },
  'pt': { ask: 'Colocar todos para dormir?', sleep: 'Colocar todos para dormir', then: 'As tarefas em andamento e os plugins vão parar. A conversa continua normalmente.' },
}

/** `w(key)` for the card's own words; call it in its setup. */
export function usePowerCardWords() {
  return { w: usePageWords(POWER_CARD_MESSAGES) }
}
