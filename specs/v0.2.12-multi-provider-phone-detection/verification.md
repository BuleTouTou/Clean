# v0.2.12 验证记录

## 已完成

- 后端全量测试 `177 passed, 2 skipped`；号码检测专项覆盖秒达云六状态、异常响应 fail-closed、服务商冻结、独立额度/限流、动态导出快照及原阿里云全流程回归。
- 前端 `7 passed`，类型检查和生产构建通过。
- PostgreSQL Alembic 离线 SQL 可生成至 `0004_phone_providers`；另以 v0.2.11 形态的临时 SQLite 表执行在线升级，确认历史阿里云账本原值复制、旧任务/attempt 回填 `ALIYUN`、秒达云禁用且账本为 0。
- OpenAPI 与前端调用代码已按 v0.2.12 重新生成。
- 发布前追加迁移版本号长度回归，迁移与号码专项共 `70 passed`；重新执行前端类型检查和生产构建通过。

## 2026-09-22 生产验收

- 业务提交 `e0d959a` 和迁移兼容修复 `655c6be` 已推送公司 `origin/main`。
- 正式站 `https://dataclean.cfang.com` 的 health 为 200，OpenAPI 版本为 `0.2.12`，应用容器 healthy、镜像为 `housing-cleaner:v0.2.12-oss`（linux/amd64）。
- `clean` schema 备份成功且 `pg_restore --list` 校验通过；PostgreSQL 已升级至 `0004_phone_providers`。迁移前后 5 个旧任务、2534 条 attempt 均保留且归属 `ALIYUN`；阿里云账本已用 12660 分、累计额度 20000 分保持一致。秒达云账本为零且停用。
- 管理员通过正式 HTTPS API 登录成功，Secure/HttpOnly Cookie、匿名 401、登出后 401 均通过。
- 新建合成 XLSX 验收任务 `3780a49772684327bb259fdcb97bbc9e`：阿里云和秒达云本地预检均通过；OSS 上传、导出及鉴权下载通过，导出包含原表、号码异常、号码正常三个工作表。任务已取消并保留验收记录，未启动检测，前后账本金额一致。
- 浏览器确认正式站登录页面及未登录跳转正常；未完成登录后的浏览器点击验收。
- 首次发布校验错误地要求迁移容器也使用 OSS（生产 OSS override 仅覆盖 app），因此自动恢复 v0.2.11。数据库迁移已成功；修正校验作用范围后重新切换成功，实际 app 的 OSS 和秒达云关闭门禁均复核通过。

## 未声称完成

- 已根据用户提供的信息配置生产私有 AppID/AppKey，正式 HTTPS 设置接口确认 `credentialsReady=true`、状态“待验证”；这只证明字段和 HTTPS 地址满足本地校验，不代表凭据已被服务商接受。
- 未发出真实或付费号码请求，未验证对方签名、错误码、账单和限流。
- 未修改秒达云 IP 白名单，未启用秒达云；`MIAODAYUN_PRODUCTION_READY=false`。
- 历史私有报告下载被自动安全审核拦截，未执行；本次只下载合成验收文件。历史数据数量和服务商归属已由数据库只读核对。
- 未完成生产登录后的浏览器业务验收。

这些项目必须按 `deployment.md` 的门禁另行验收，容器 healthy 或 mock 测试不能替代。
