# v0.2.12 验证记录

## 已完成

- 后端全量测试 `177 passed, 2 skipped`；号码检测专项覆盖秒达云六状态、异常响应 fail-closed、服务商冻结、独立额度/限流、动态导出快照及原阿里云全流程回归。
- 前端 `7 passed`，类型检查和生产构建通过。
- PostgreSQL Alembic 离线 SQL 可生成至 `0004_multi_provider_phone_detection`；另以 v0.2.11 形态的临时 SQLite 表执行在线升级，确认历史阿里云账本原值复制、旧任务/attempt 回填 `ALIYUN`、秒达云禁用且账本为 0。
- OpenAPI 与前端调用代码已按 v0.2.12 重新生成。

## 未声称完成

- 未配置或读取真实秒达云 AppID/AppKey。
- 未发出真实或付费号码请求，未验证对方签名、错误码、账单和限流。
- 未修改秒达云 IP 白名单，未执行生产数据库迁移、容器重启或流量切换。
- 未完成生产登录后的浏览器业务验收。

这些项目必须按 `deployment.md` 的门禁另行验收，容器 healthy 或 mock 测试不能替代。
