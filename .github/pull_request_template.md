<!--
下面两节是项目硬性规范，CI 会校验（scripts/check_pr_report.py）：
  · 改动了 app/ | main_logic/ | main_routers/ | memory/ 任一 *.py → 必须填「回归报告」
  · 单个 PR 改动计入上限的文件 > 20 个 → 必须填「不拆分理由」
    （新增文件、i18n locale 文件、测试文件不计入）
不触发的那一节，写「不适用」或直接删除即可。
维护者可对纯重命名/批量格式化/生成代码等打 `report-exempt` 标签豁免。

改了界面设计总纲 docs/design/ui-overhaul/00-design-language.md（scripts/check_design_language_guard.py）：
  · 在「改动概述」里写明改了哪几节、为什么改
  · 项目负责人看过后打 `design-language-approved` 标签，检查才变绿；提交者和 AI 代理不要自己打

另请注意前后端多语言边界（CI 启发式防线: scripts/check_prompt_hygiene.py）：
  · 前端 UI 文案（按钮/表单/卡片/Toast/面向用户的 API 报错）一律放前端 8 语 locale，
    后端返回稳定 key/error_code + params（及可选单语英文 fallback），勿塞进后端业务代码或 config/prompts/。
-->

## 改动概述 / Summary

<!-- 这个 PR 做了什么。若有对应 Issue 可关联（如 Closes #123），非必须。 -->

## 回归报告 / Regression Report

<!--
仅当本 PR 触碰 app/、main_logic/、main_routers/、memory/ 时必填。请逐项说明：
  - 改动了什么
  - 理由 / 必要性
  - 改动前后的表现对比
  - 潜在回归点（影响哪些链路、怎么验证的）
未触碰这几个模块：写「不适用」或删除本节。
-->

## 不拆分理由 / Why Not Split

<!--
仅当本 PR 改动计入上限的文件 > 20 个时必填：为什么不拆成多个更小的 PR。
计入上限的文件数 ≤ 20：写「不适用」或删除本节。（新增文件、i18n locale 文件、测试文件不计入这个上限）
-->

## 测试 / Testing

<!-- 怎么验证的：跑了哪些测试、手动验证了哪些场景。 -->
