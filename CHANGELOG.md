# 更新记录

## v0.1.1 — 2026-12-09

- 新增 `manage.py configure-token`，支持首次配置和更换 Bark Device Token，在本机终端隐藏输入并二次确认。
- 沿用当前私有 Token 文件及发送锁；不读取旧 Token，不修改通知启用状态、回调或历史去重记录，不自动发送测试通知。
- 拒绝无效输入、不安全文件及输入期间发生的文件或配置冲突；Windows 沿用现有 Win32 私有权限和文件替换流程。
- 更新 Skill 和 README 的配置说明，新增 14 项 POSIX 回归测试和 2 项 Windows 原生测试。
- 在 macOS 上通过 62 项测试；17 项 Windows 原生测试因平台不符跳过。新 Windows Token 配置路径尚未实机验证。
- 本机已安装 Skill 更换 Token 后，自动完成通知的手机到达已由用户确认；该实测不覆盖 Windows 或其他未验收路径。

此版本首次为仓库添加 `VERSION` 文件及版本标签；此前提交未标注版本号。
