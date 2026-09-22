# v0.2.13 发布与回退

用户于 2026-09-22 明确要求“部署上线”；不包含新一轮真实检测或开放秒达云生产门禁。

## 发布目标与影响

- 站点 `https://dataclean.cfang.com`；上海 ECS `i-uf65z25ja1i1ndmiiqgo`。
- 原应用为 `housing-cleaner:v0.2.12-oss`；发布目标为 `housing-cleaner:v0.2.13-oss`，linux/amd64。
- 只重建 `clean-prod-app-1`，会短暂中断请求，内存中的清洗流程不能跨重启恢复。数据库、历史文件、OSS 和共享基础设施不重置。
- 初检活动号码任务及在途 attempt 均为 0；阿里云 2534 笔 attempt 中 15 笔 uncertain 原样保留，不自动退还。秒达云没有业务 attempt。
- 秒达云迁移为 COUNT、停用、未初始化，不把原 1000 元配置换成次数，也不采用历史 998 次快照。

## 配置与发布门禁

使用现有 v0.2.11 的 `.env.production` 和 `compose.prod.yaml`，依次叠加：

1. `/root/remaining-oss-20260918/beijing/clean/override.json`
2. v0.2.12 的 `release.override.json`
3. v0.2.12 的 `miaodayun.override.json`（保留私有 env_file）
4. v0.2.13 的 `release.override.json`（仅改变镜像）

合并后的运行配置逐项与现网比对，不打印私有值。生产存储必须保持 OSS，`MIAODAYUN_PRODUCTION_READY=false` 保持不变。发布前再次要求活动任务、在途请求、秒达云旧 attempt 为 0。

先备份 `clean` schema，在独立临时 PostgreSQL 数据库恢复实际备份，升级 0005、再次升级 head，并比较历史业务数据摘要。随后只停止 app、执行正式迁移、核验账本，再启动新 app。新版本失败则仅回退应用，不降级数据库。

## 回退限制

- 必须 `PHONE_WORKER_ENABLED=false`、`MIAODAYUN_PRODUCTION_READY=false`，并确认没有在途请求，再仅重建 v0.2.12 app（`--no-deps`）。旧版 worker 的清理路径也不能运行，否则可能删除 COUNT attempt 和汇总。
- 不运行旧版 migrate，不执行 Alembic downgrade；0005 主动拒绝破坏性降级。
- 保留新旧发布目录、备份、COUNT 字段和账本。恢复新版本并核对不变量后，另行决定恢复号码调度。

## 发布结果

- 2026-09-22 17:55（Asia/Shanghai）切换完成；发布命令耗时约 22 秒（含迁移与健康等待，不等于精确用户中断时长）。
- 源码提交 `6fa4fdf`；公司 `origin/main` 推送被安全检查要求单独授权，尚未推送。部署使用该本地提交的明确文件与已通过构建的前端资源，不混入私有配置。
- `current`：`/srv/xiaoniu/beijing/clean/releases/v0.2.13-20260922-01`。
- 镜像 ID：`sha256:75bd36fbb1307998eaaf78f94e5ba37b6fd789cec52af49623770f73f1cb85a9`，amd64；`clean-prod-app-1` 为 healthy。
- 发布包 SHA-256：`56f7064986295a0e98cc45dfe0c932b4dcb4a7dd89ddde927566b388f36a52db`，本地/ECS 一致。增量基于 v0.2.12 OSS 镜像，覆盖前核对 5 个业务模块的现网/仓库基线哈希一致。
- 备份位于该发布目录 `clean-before-v0213.dump`，0600、2377097 字节，SHA-256 `28562bc2adfbc78584201538dac76c65f4e92fb70b045f3452ede1e4c4f0982b`。
- 实际生产备份已恢复到独立数据库 `clean_v0213_verify_20260922`，完成 0004→0005、重复 head 和历史数据摘要比对；演练库随后删除，生产备份保留。未通过恢复生产库做演练。
- 正式 Alembic `0005_miaodayun_count`。迁移前后 6 个历史任务、2534 笔 attempt、两家原金额值、号码/行/关联/文件记录、报告和用户摘要一致。阿里云 `used_cents=12660` 及 15 笔 uncertain 保留；秒达云 attempt 和次数账本均为 0。
- 秒达云 COUNT、`enabled=false`、未初始化、默认上限 100 次、QPS 1、生产门禁 false；OSS 与私有 env_file 覆盖链保留。
- HTTPS health/OpenAPI 0.2.13、匿名 401、安全 Cookie 登录/登出、旧阿里云三表文件下载、两家预检、COUNT 停用启动 409、合成文件 OSS 上传/导出/下载均通过。导出 COUNT 批注明确记次，无虚构金额。
- 本次合成验收任务 `a2c5421354314cae9308ed35a5688459` 已取消，保留正常审计/保存期；未发起真实检测，最终供应商账本与设置不变。
- 浏览器确认正式登录页正常；生产登录后业务流程由真实 HTTPS API 验证，本轮未宣称完成登录后浏览器全流程。
- 一次性发布脚本和新旧镜像 override 保留在发布目录；`deploy.py prepare` 不可重复执行（备份独占创建），`deploy.py deploy` 也不应在任务状态变化后直接重跑。旧 v0.2.12 目录、镜像及安全回退 override 均保留；本次无需执行生产回退。
