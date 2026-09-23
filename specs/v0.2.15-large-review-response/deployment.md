# v0.2.15 前端发布记录

2026-09-23 已发布前端补修，保留运行中的后端容器及其内存批次。

- 目录：`/srv/xiaoniu/beijing/clean/releases/v0.2.15-20260923-01`；current 已指向该目录。
- 发布包 SHA256：`21ed1258fb43da75849c025035f2aac7eba6d78a6ab2e4135bd2c4f8788ff71e`。
- 已构建完整 linux/amd64 镜像 `housing-cleaner:v0.2.15-oss`，ID `sha256:5d74e8ca03b02844155771ff1f81d4eb131dfd25b297602789ee1a7e04ff91fd`；基于已验证 v0.2.14 OSS 镜像，只覆盖 dist，配方见 `infra/Dockerfile.frontend-incremental`。
- 本次实际切换采用静态资源发布：验证 19 个文件哈希和旧入口哈希，复制新资源后原子替换 index.html；旧哈希资源全部保留，旧入口备份在容器内 `/app/frontend/index-v0214-backup.html`。
- 后端未重建：运行容器镜像标签仍为 v0.2.14-oss，容器 ID/启动时间均未变化（启动于 `2026-09-23T03:16:22.565162217Z`）。后端 API/OpenAPI 版本仍为 0.2.14，前端包版本为 0.2.15；这是有意保留当前批次的前端发布。
- 新目录保存 `publication.json` 和 `compose.command.json`。后者包含完整基础/OSS/v0.2.12/秒达云/v0.2.13/v0.2.14/v0.2.15 配置链；实际解析和 config --quiet 通过，较 v0.2.14 仅 app 镜像变化。后续获准重建 app 时应使用这条完整命令链与新镜像，不能仅用旧容器标签重建，否则会退回旧前端。
- 本次没有执行 compose up、迁移、号码请求或数据库修改。当前用户批次 `4e67b0b4796a` 保留，不需要重传文件。

## 回退

仅前端回退可将备份入口复制到临时入口后原子替换当前 index.html，并将 current 指回 v0.2.14 发布目录；保留全部资源，不重启应用。旧镜像及完整旧配置链仍可用于后续获准的应用回退。任何需要重建后端的后续操作都应先说明内存批次失效影响。
