# 使魔过渡美术素材

领地内的七个职业共用 `base.png`，职业差异由独立配件组成。素材均为 512×512 透明 PNG，当前版本用于过渡，后续可替换为正式美术稿。

| avatar    | 配件                                   |
| --------- | -------------------------------------- |
| boss      | crown、clipboard-blue                  |
| worker    | hardhat、toolbox                       |
| scout     | binoculars-front                       |
| inspector | collar-whistle、clipboard-green        |
| planner   | scroll                                 |
| general   | laptop                                 |
| messenger | messenger-bag                          |
| shadow    | 复用 boss 组合，叠加分身色调与环绕效果 |

## 替换规范

- 保持完整的 512×512 透明画布，不单独裁边或重新居中配件。
- 当前本体基准：水平中心 x=256，身体宽约 300，底部基线 y=432。
- 本体、光环、眼睛均读取 `base.png`；左右眼中心分别为画布的 (40.75%, 56.6%)、(59.45%, 56.6%)。闭眼使用局部遮罩和弧线。
- 素材映射位于 `components/power/colony/figure/familiarArt.ts`；光环、帽子和道具的对齐以及状态动作位于同目录 `familiarMotion.css`。
- 普通角色的外层画布为 42px，领头为 54px，内部组合缩放为 1.15。替换图片不改变点击区域、拖拽坐标或排位。
- 如果正式稿改变五官、光环或配件位置，需要同步调整裁切坐标与动画基点。
- 原 `components/power/colony/ColonyFigure.vue` 中的 SVG 仍保留，用于未知 avatar 或图片加载失败时回退。

配件是已登记到统一画布的图层，不是单独居中的道具图片。当前信使猫使用已选定的原信包版本；侦察猫使用 `binoculars-front.png`。
