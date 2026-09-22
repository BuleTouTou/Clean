# v0.2.12 发布与回退

## 发布门禁

1. 确认所有号码检测活动任务为 0，并备份 `clean` schema。
2. 向秒达云确认正式 HTTPS 地址、签名算法、错误码、QPS、计费、号码保存策略和生产出口 IP 白名单；未确认则保持秒达云停用和 `MIAODAYUN_PRODUCTION_READY=false`。
3. 先执行 Alembic `0004_phone_providers`，核对旧任务/attempt 全为 `ALIYUN`，阿里云 `used_cents` 与迁移前一致，秒达云账本为 0。版本号保持在 Alembic 默认 `VARCHAR(32)` 限制内。
4. 发布 API/Web 镜像；预计一次短暂应用重启。保留生产 OSS override、私有环境文件、数据库和历史对象，不用本地默认 Compose 全量覆盖。
5. 验证 health、匿名 401、管理员登录、旧阿里云历史与下载；再用虚构 XLSX 验证两家选择、预检、不可用门禁和动态导出。
6. 只有在用户明确同意后，才从生产 ECS 以合法测试号执行一次关闭自动重试的秒达云 smoke；核对服务商账单后再开启普通用户。

## 回退

- 先暂停号码检测调度，确保没有秒达云在途请求。
- 回退应用镜像时保留 `0004` 表和字段，不降级数据库；旧版不能领取秒达云任务。
- 若必须临时运行旧版，保持秒达云停用，并确认队列中只有阿里云任务。
- 恢复 v0.2.12 后按任务、attempt、账本和导出快照核对服务商归属。

## 2026-09-22 实际发布

- 实例：`i-uf65z25ja1i1ndmiiqgo`（上海）；站点：`https://dataclean.cfang.com`。
- 发布目录及 `current` 指向：`/srv/xiaoniu/beijing/clean/releases/v0.2.12-20260922-01`。
- 代码：`655c6be`；镜像：`housing-cleaner:v0.2.12-oss`，linux/amd64，ID `sha256:4dcb70051737a962a4a0d0e419c959c7d34b3285f823e8a7d0e55f5692f19fdd`。
- 增量包 `payload.tar.gz` SHA-256：`a41892cbaf7986362037a96f55a69cdd0f6a30fefd91b7a9469511e36e2eb840`，本地与 ECS 校验一致。基于生产 v0.2.11 OSS 镜像，仅覆盖核对过基线的 4 个号码模块、新迁移、应用版本和前端资源，不覆盖生产 OSS 适配及凭据。
- 数据库备份：发布目录内 `clean-before-v0212.dump`，权限 0600、2371436 字节；已校验归档目录，不等于执行了恢复演练。
- Compose 基线及私有环境仍位于 `/srv/xiaoniu/beijing/clean/releases/v0.2.11-20260918-01`。继续叠加 `/root/remaining-oss-20260918/beijing/clean/override.json`，最后叠加新发布目录的 `release.override.json`。不可直接使用仓库默认 Compose 覆盖 OSS。
- 已执行 `0004_phone_providers`，旧账本迁移一致；秒达云禁用且生产就绪开关为 false。
- 旧镜像和 v0.2.11 发布目录保留。应用回退使用旧发布目录的 `release.override.json`，只重建 app、不降级数据库；回退前须确认无秒达云活动任务。
- 发布脚本及失败后的续执行脚本保存在发布目录 `deploy.py`、`finish.py`，属于一次性记录，不可重复执行（备份文件采用独占创建，且迁移后队列可能变化）。
