# v0.2.14 发布准备

用户已要求修复映射连接中断和大文件保存等待。本次尚未执行生产切换。

- 目标：`dataclean.cfang.com`，ECS `i-uf65z25ja1i1ndmiiqgo`（cn-shanghai）。
- 目录：`/srv/xiaoniu/beijing/clean/releases/v0.2.14-20260923-01`。
- 镜像：`housing-cleaner:v0.2.14-oss`，从经过核验的 v0.2.13 OSS 镜像增量构建。
- 最终 linux/amd64 镜像 ID：`sha256:efcad115be36ec9bd325e2e8929fc6098fe607ede009d55321fbba6a5b02c267`。
- 发布包 SHA256：`4f937ef9f3647e2a219de4b470323269eaa78231dad373481c54a55155bde2a2`；解包和镜像内分别复核 25 个业务/前端文件。
- `infra/Dockerfile.oss-incremental` 记录完整 CRC 扩展编译和业务增量构建方式。编译工具仅存在构建阶段；运行镜像必须实际加载扩展且通过 crcmod 官方测试。
- 仅覆盖 `app.py`、`core.py`、新增 `mapping_jobs.py`、`upload_jobs.py`、包版本/锁文件和前端资源；保留生产专有 `storage.py`、`oss_private.py`、OSS SDK 与全部私有环境配置。
- 继续叠加 v0.2.11 基础 compose、OSS override、v0.2.12 release/miaodayun override、v0.2.13 release override；v0.2.14 只改 app 镜像。`config --quiet` 后逐项比较，确认其他配置完全相同。

## 镜像验收

- 禁网、只读文件系统的独立容器验证 C 扩展实际加载；crcmod 官方 12 项测试通过（0.089s）。
- 生产专有 `storage.py` SHA256 保持 `7c50a965d890db1c6f7816b5ccf73ba73670d273bde4aa42d96f2ebbf7165c11`，`oss_private.py` 保持 `9962fd3d991458f676bb70f9826c0f0487d0f9da6a814d1b2d32c68b1c173dec`。
- `STORAGE_BACKEND=disabled` 实际返回 None；合成 HTTP 验收不访问外部存储、生产数据库或号码供应商。SQLite 验收需要额外 `/app/data` tmpfs（现有 SQLite 初始化会创建该目录），不挂载生产卷。
- 最终镜像 HTTP 验收成功：20 行合成数据、完整字典、1 CPU 限额；上传 8ms 返回 202，两次楼盘检查提交分别 7ms/6ms 返回 202；后台含冷加载字典 41.915s 完成，3ms 复用结果。刷新恢复、匿名 401、后续栋座阶段通过；总计 48.134s，测试服务和临时目录已清理。
- `deploy.py prepare` 已成功：新旧 Compose 除 app 镜像外完全相同，实际容器私有环境匹配；`config --quiet` 通过。活动号码任务 0、在途请求 0，schema=`0005_miaodayun_count`、COUNT 账本 1 行、历史请求 2,534 条。仅 SELECT，未执行数据库迁移或号码请求。正式切换前仍须重新检查活动状态。

## 切换影响和回退

切换只重建 Clean app，预计短暂中断约半分钟（实际以执行记录为准）；当前尚未完成的内存清洗批次会失效。现存原文件卷、OSS 文件、历史报告、用户、号码账本保留。无数据库迁移，不开放号码供应商门禁。

切换前再次核对活动号码任务和在途请求均为零。新镜像通过健康及版本检查后才更新 current；失败则用完整旧配置链只重建 v0.2.13 app，不改数据库。生产切换需在告知上述影响后取得确认。
