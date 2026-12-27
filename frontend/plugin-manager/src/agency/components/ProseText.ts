import { computed, defineComponent, h } from 'vue'
import { proseNodes } from '../journal/prose'

/** What a familiar wrote (`journal/prose.ts`); its look is in `prose.css`. */
export default defineComponent({
  name: 'ProseText',
  props: { text: { type: String, required: true } },
  setup(props) {
    const nodes = computed(() => props.text)
    return () => h('div', { class: 'prose nk-selectable' }, proseNodes(nodes.value) as never)
  },
})
