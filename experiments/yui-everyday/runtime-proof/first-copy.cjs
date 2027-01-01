'use strict';
// The shipped day-one prompt supplies the choice labels. These captions
// describe the two visible movements, not the character's spoken replies.
module.exports = {
  'zh-CN': {
    title: '首日破冰 · 沙发选项演示',
    choose: ['点 A', '点 B'],
    reaction: ['她会轻轻靠过来。', '她坐着轻弹两下，试试沙发有多软。'],
    note: '自己打字时，系统要先认出你选的是 A 还是 B，才会触发对应动作。'
  },
  'zh-TW': {
    title: '首日破冰 · 沙發選項示範',
    choose: ['點 A', '點 B'],
    reaction: ['她會輕輕靠過來。', '她坐著輕輕彈了兩下，試試沙發有多軟。'],
    note: '自己打字時，系統要先辨認出你選的是 A 還是 B，才會觸發對應動作。'
  },
  en: {
    title: 'Day 1 · The sofa choice',
    choose: ['Tap A', 'Tap B'],
    reaction: ['She leans in.', 'She bounces twice to see how soft the sofa is.'],
    note: 'If you type a reply, she only reacts once the system matches it to A or B.'
  },
  ja: {
    title: '1日目 · ソファの選択肢',
    choose: ['A を選ぶ', 'B を選ぶ'],
    reaction: ['そっと寄り添ってくれます。', '座ってぽんぽん。ソファの弾み具合を確かめます。'],
    note: '自分で入力した場合は、システムが返事を A か B と判定したときだけ反応します。'
  },
  ko: {
    title: '첫날 · 소파 선택지',
    choose: ['A 선택', 'B 선택'],
    reaction: ['살며시 다가와요.', '앉아서 두 번 통통, 소파가 얼마나 푹신한지 살펴봐요.'],
    note: '직접 입력한 답변은 시스템이 A나 B로 인식해야 해당 동작이 나와요.'
  },
  ru: {
    title: 'День 1 · Выбор ответа про диван',
    choose: ['Нажмите A', 'Нажмите B'],
    reaction: ['Она придвинется поближе.', 'Она дважды подпрыгнет сидя, чтобы проверить, как пружинит диван.'],
    note: 'Если написать ответ вручную, она отреагирует, только когда система распознает в нём вариант A или B.'
  },
  es: {
    title: 'Día 1 · Opciones sobre el sofá',
    choose: ['Pulsa A', 'Pulsa B'],
    reaction: ['Se acerca a ti.', 'Se sienta y rebota dos veces para ver si el sofá es blandito.'],
    note: 'Si escribes tu respuesta, solo reaccionará cuando el sistema la identifique como A o B.'
  },
  pt: {
    title: 'Dia 1 · Opções sobre o sofá',
    choose: ['Toque em A', 'Toque em B'],
    reaction: ['Ela chega mais perto.', 'Sentada, ela dá dois pulinhos pra testar a maciez do sofá.'],
    note: 'Se você digitar a resposta, ela só vai reagir quando o sistema reconhecer a opção A ou B.'
  }
};
