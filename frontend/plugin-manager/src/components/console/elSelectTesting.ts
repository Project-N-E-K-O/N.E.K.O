/** For tests: Element Plus's select, read and driven without opening its list. */
interface SelectInstance {
  props: { modelValue: unknown; disabled: boolean }
  setupState: { states: { options: Map<unknown, { value: unknown; currentLabel: string }> } }
  emit: (event: string, value: unknown) => void
}

export function elSelect(selector: string, root: ParentNode = document) {
  const node = root.querySelector(selector) as (HTMLElement & { __vueParentComponent?: SelectInstance }) | null
  const instance = node?.__vueParentComponent
  if (!instance?.setupState?.states) throw new Error(`no select at ${selector}`)
  return {
    get value() { return instance.props.modelValue },
    get disabled() { return instance.props.disabled },
    /** What it offers, in order: [value, label]. */
    get options() { return [...instance.setupState.states.options.values()].map((option) => [option.value, option.currentLabel]) },
    choose(value: unknown) {
      instance.emit('update:modelValue', value)
      instance.emit('change', value)
    },
  }
}
