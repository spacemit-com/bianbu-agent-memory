# 公开仓源码同步规则

[English](PUBLIC_SYNC.md) | [简体中文](PUBLIC_SYNC_CN.md)

GitLab 开发仓是功能实现的来源；GitHub 保留独立的公开源码快照历史。不要将内部仓历史强制推送到公开仓。

每次同步时：

1. 记录内部源码提交号、发布 tag 和公开仓的基线提交号。
2. 对比实现改动，将其应用到干净的公开仓工作副本。保留公开仓专用文档和测试适配。目前未提供 GitHub Actions 自动验证。
3. 排除内部 CI 配置、凭据、私密日志、数据库、导出文件、签名私钥和设备现场资料。将内部设备地址及用户主目录路径替换为文档中说明的占位符。
4. 保留可执行文件的权限标记。不要对二进制文件进行全局文本替换。
5. 审核完整差异，并在全新检出的公开源码上执行测试，不能用内部仓测试结果代替。
6. 检查相对链接和中英文文档，再以普通提交发布，并记录其源码基线。

目前公开仓的适配包括设备示例脱敏，以及问候测试中采用最新记录的预期结果。配套的公开插件仓测试 manifest 与 package 的版本是否一致，不依赖内部 Debian 打包文件。这些检查应与发行版软件包版本号保持独立。

行为或共用回归测试的修改，也应向 GitLab 提交。每次后续同步时，都应明确列出公开仓专用适配，避免被覆盖。

## 同步记录

| 公开仓提交 | 内部源码范围 | 发布 tag | 公开仓基线 | 说明 |
| --- | --- | --- | --- | --- |
| `f434e9e` | `2852274..df462c7` | `bianbu/0.1.40` | `d2c146e` | Gateway 模型绑定上报、摘要移出写路径、旧客户端设置兼容、Q8 就绪探测与定时器、原生构建指南。已排除仅内部使用的 `.agent-delivery.toml`、`docs/plans/`、`docs/verification/pending/`、`docs/solutions/`。 |

每次同步都必须保留的公开仓专用适配：

- `README.md` / `README_CN.md`：apt 软件源前置说明、rustup 与 `git clone` 指引、公开仓克隆地址、Contributing/VERSIONING 页脚。
- `.github/` 模板、`CONTRIBUTING*`、`VERSIONING*`、`docs/PUBLIC_SYNC*`、`docs/PUBLIC_BUILD_VERIFICATION_*`：内部仓没有这些文件。
- 脱敏占位符：设备地址 `192.0.2.10`，主目录路径 `/home/example`。
- `tests/test_release_note_guard.py`：测试用 changelog 的署名使用示例身份，不使用真实身份。
