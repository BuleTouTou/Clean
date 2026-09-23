# v0.2.14 生产发布记录

用户要求修复映射连接中断和大文件保存等待，并在说明短暂中断、未完成批次失效和回退后确认“可以”。2026-09-23 已完成生产切换。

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

## 上线结果

- 已执行预先审查的 `deploy.py deploy`，只重建 `clean-prod-app-1`；容器启动于北京时间 2026-09-23 11:16:22，健康检查通过，实际镜像与上述 ID 一致，current 已更新。未执行迁移，未触发回退。
- 公网 HTTPS `/healthz` 正常，OpenAPI 版本 0.2.14，新映射状态接口存在。用户浏览器已刷新并显示已登录的“创建清洗批次”首页。
- 使用 20 行合成 XLSX 登录后验收：上传到真实 OSS 并完成校验 1.335s，映射包含冷加载字典共 33.773s；重复提交、同步复用、进度恢复、进入栋座阶段及匿名 401 全部通过。未导出报告，未持久化合成匹配规则，未调用号码供应商。验收任务 `fb9c335bc13a`。
- 原上传批次 `738530d3852d`、`2c3c37e42579` 各保留 1 个 63,264,085 字节文件；原文件未删除，但重启前的内存批次无法继续，用户需新建批次。
- 切换后活动号码任务和在途请求仍为 0，schema、COUNT 账本行数和历史请求数与切换前完全相同；供应商设置前后一致。上述合成验证不能替代用户原始 63 MB 文件的端到端耗时验收。
- 修复代码提交 `15e99e8` 已推送公司 `origin/main`；本记录随发布验收结果更新。
