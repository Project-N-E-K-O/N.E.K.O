# 使魔美术资源

正式分层素材位于 [formal](formal/README.md)，由领地绘图组件统一组合。
七职业、本体与分身、表情和状态提示均使用256×256透明PNG。

资源映射：`components/power/colony/figure/familiarArt.ts`。
配准计算：`components/power/colony/figure/familiarRig.ts`。
动作样式：`components/power/colony/figure/familiarMotion.css`。

旧临时PNG和SVG绘图已移除。异步加载与图片错误使用正式素材的独立回退图，
未知职业使用正式打工猫，角色自身的业务身份与行为不变。
