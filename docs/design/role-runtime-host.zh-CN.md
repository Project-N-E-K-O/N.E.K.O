# 角色运行时 · 首次接入

本阶段将 PR01 的会话内核绑定到常驻角色管理器。环境变量 `NEKO_ROLE_RUNTIME` 缺省关闭。启动前设置为 `1`、`on`、`yes` 或 `true` 后启用，忽略大小写和首尾空格。关闭时保留原有聊天入口。去掉该变量并重启即可回到原有路径，无需迁移角色资料。

## 生命周期

- 每个 `LLMSessionManager` 以自己的 `lanlan_name` 在内存角色表中读取 `_reserved.character_uid`。缺失、格式无效或重复时不创建内核，不按默认角色代替，不补写文件。
- 角色对象由 `get_runtime(manager)` 获取。普通重新连接和底层会话更换复用其 `kernel`、`root` 和已挂接组件。不同角色分别持有根会话。替换管理器后，同一 UID 也创建新的内核。
- 真实非空文字在本轮附加上下文启动前通知一次 `interrupt(manager)`。只递增本角色的 `input_revision` 并通知本角色组件，无等待、无推理。语音与其他业务入口由对应工作包按相同接口接入。
- 管理器退役时先同步使旧对象失效，逆序调用组件的 `revoke()` 并销毁根分支。异步 `aclose()` 只调度一次。应用退出复用原有有时限的退出步骤，同步撤销优先于等待。

## 功能接入

`composition.install(owner)` 是显式装配入口，基础版本为空。组件可用 `owner.attach(key, component)` 注册并通过 `owner.component(key)` 获取。注册期间 `owner.current()` 已可用。键和对象不可重复。业务组件按需实现同步的 `interrupt()`、`revoke()` 和异步的 `aclose()`。安装出错会撤销已注册组件并向上报告异常。

`NEKO_DELIBERATION=1` 与 `NEKO_DELIBERATION_PROPOSALS=1` 依次受父开关约束。独立判断通过 `settings.configure_reasoner_factory` 按需提供工厂。此层不设置模型、不创建外部连接。默认只做进程内角色隔离和退出清理。

合成验证见 [角色运行时测试](../../tests/unit/test_character_role_runtime.py)，覆盖开关、角色编号、两角色独立输入、重开、装配失败回退、逆序释放与管理器退役。

## 浏览器中的独立角色

开启后从角色卡片或列表选择“在新窗口打开”，该页将固定选择这个角色，原来的默认角色保持不变。也可把 `?lanlan_name=A&pin_role=1` 附到 `/`、`/chat` 或 `/chat_full`。重开同一地址继续固定 A。去掉 `pin_role=1` 后重新打开，窗口会跟随默认角色切换。

只传角色名时沿用原预览方式。运行时关闭后不显示新按钮，固定参数不起作用。
