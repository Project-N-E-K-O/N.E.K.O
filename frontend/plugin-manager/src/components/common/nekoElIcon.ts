import { defineComponent, h, markRaw, type Component } from 'vue'
import type { NekoIconDef } from 'virtual:neko-icons'
import NekoIcon from './NekoIcon.vue'

const cache = new WeakMap<NekoIconDef, Component>()

/**
 * 把登记表的图标包成一个组件，给要「组件」的地方用：Element Plus 的 `:icon=`、`:prefix-icon=`、`<component :is>`。
 *
 *   import { iconRefresh } from 'virtual:neko-icons'
 *   import { nekoElIcon } from '@/components/common/nekoElIcon'
 *   const RefreshIcon = nekoElIcon(iconRefresh)
 *   <el-button :icon="RefreshIcon">刷新</el-button>
 *
 * 同一个图标对象总是拿到同一个组件（缓存着），写在模板里直接调用也不会每次重画。
 * el-icon 里 svg 是 1em 见方，线宽、颜色照 .nk-icon。只出细线（小图标），按钮里不用剪纸层。
 */
export function nekoElIcon(icon: NekoIconDef): Component {
  let component = cache.get(icon)
  if (!component) {
    component = markRaw(
      defineComponent({
        name: `NekoIcon-${icon.name}`,
        inheritAttrs: true,
        setup() {
          return () => h(NekoIcon, { icon })
        },
      }),
    )
    cache.set(icon, component)
  }
  return component
}
