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

待实际切换和验收后补充，不以本地测试或构建冒充已上线。
