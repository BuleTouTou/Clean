# ECS 部署

当前后端 API 版本为 **v0.2.23**，业务发布目录为 `/srv/xiaoniu/beijing/clean/releases/v0.2.23-20261016-review-memory`，正式入口为 https://dataclean.cfang.com 。2026-11-04 已发布界面补丁 `module-continuity-20261104`，修复清洗和号码检测在同页切换模块时丢失进度的问题；清洗主服务、旧批次服务和独立号码 worker 均未重启。当前完整重建镜像为 `housing-cleaner:v0.2.23-module-continuity-20261104-oss`，保留上一界面完整镜像及原静态备份，并继续保留正在使用的旧批次代理和 worker 依赖。实际运行、验证和清理记录见 [本次发布验收](../specs/module-continuity-20261104/verification.md)，原 v0.2.23 发布见 [确认记忆验收](../specs/v0.2.23-review-memory/verification.md)。下文为早期部署历史，不可直接覆盖当前运行配置。

本次迁移复用衡拍 ECS 的共享 PostgreSQL / MinIO 和 `1panel-network`，全新初始化，不导入 CloudBase 用户、任务、报告和文件。域名为 `dataclean.cfang.com`。

## 代码范围

以当前业务代码为基础撤出 CloudBase 专用存储适配、COS SDK 和 CloudBase SQL 发布脚本。保留异步大文件上传、账号隔离、楼盘审核、号码检测等功能及 Alembic 迁移。不重置 Git 历史，避免回滚部署时丢失业务功能和未提交改动。历史 CloudBase 验收记录保留为档案。

## 配置与构建

复制 `.env.production.example` 为 `.env.production`，权限设为 `0600`。模板只列空键，真实值不提交 Git。配置 `CLEAN_IMAGE`、`INFRA_NETWORK`、`DATABASE_URL`、MinIO 连接凭据、管理员初始密码。ECS 内地址使用 `postgresql:5432` 和 `http://minio:9000`。

`compose.prod.yaml` 固定 `APP_ENV=production`、`DB_SCHEMA=clean`、`STORAGE_BACKEND=minio`、`MINIO_BUCKET=clean`、安全 Cookie 和单 worker。数据库账号应只拥有 `clean` schema；上传和报告通过应用鉴权后代理下载，bucket 无需公开。

```bash
docker compose -f compose.prod.build.yaml build
docker save housing-cleaner:ecs-20260915 -o clean-image.tar
# 将镜像、compose.prod.yaml 和私有 .env.production 放入服务器独立发布目录
docker load -i clean-image.tar
docker compose --env-file .env.production -f compose.prod.yaml up -d --wait
```

`bootstrap` 在 bucket 不存在时创建，存在则保留。`migrate` 创建缺失 schema 并执行 Alembic 至 head，版本表也在 `clean`。首次为受限数据库账号预先创建归其所有的 schema 后，只需授予 schema 内建表权限，无需共享库管理权限。迁移不读取 public 下同名表。应用需等初始化与迁移成功后才启动。

应用仅监听宿主 `127.0.0.1:18765`，HTTPS 网关转发至此端口；上传上限和超时需适配大 Excel。临时文件使用项目独立持久卷；清洗任务的内存状态仍不能跨进程重启恢复。

## 验收和回退

核对初始化退出码、Alembic head、容器健康、HTTPS 登录、业务状态接口、合成 XLSX 上传及 MinIO 回读。验证其他项目原有入口未受影响。号码接口不做付费调用。

如部署失败，保留 CloudBase 原服务和数据，在排查完成前不切换入口。不运行 `down -v`、不删除共享基础设施、也不清空已存在的 clean schema/bucket。全新初始化不等于覆盖同名现有数据；若发现非空同名资源先停下核对。

## 2026-09-15 实际部署记录

- 地址：`https://dataclean.cfang.com`；原 CloudBase 服务按用户要求保持现状。
- 发布目录：`/srv/xiaoniu/beijing/clean/releases/ecs-20260915-01`。
- 镜像：`housing-cleaner:ecs-20260915-r2`（linux/amd64）。归档 SHA-256：`588ef02b7c677eae35c5a67ce01cb71853e5fe63b147bcc9319daa725480608c`，本机与 ECS 一致。
- 数据库：共享实例的 `postgres` 数据库，独立 `clean` schema；新建受限 `clean_app`，无超级用户、建库、建角色权限。Alembic head 为 `0003_phone_detection`，含版本表共 12 张表，运行 `search_path=clean`。
- 对象存储：新建私有 `clean` bucket，独立 `clean-ecs-app` 账号只授权该 bucket。
- 首次迁移暴露 PostgreSQL 对 `CREATE SCHEMA IF NOT EXISTS` 仍校验数据库 CREATE 权限的问题；已修复为先检查 schema 是否存在，复验通过，没有扩大运行账号权限。
- bootstrap/migrate 均退出 0，app 为 healthy。真实 HTTPS 管理员登录、安全 Cookie、匿名 401、异步 XLSX 上传、工作表选择、字段映射、人工复核、导出、鉴权下载及 MinIO 文件逐字节回读均通过。合成报告及对象已清理，未导入历史业务数据。
- HTTPS 网关完整候选配置测试后热加载；既有 9 个域名变更前后均返回 200。备份为发布目录内 `nginx-before-clean.conf`。
- 浏览器确认 HTTPS 登录页和表单正常；登录后的业务流程由真实 HTTP API 验收。
- 后端 131 passed / 2 skipped；前端类型检查、6 项测试和构建通过。现有弃用警告未在本次部署改造中处理。
- 新管理员信息保存于本地 `outputs/clean-ecs-admin-access.txt`，权限 0600、Git 忽略。新环境未复制阿里云号码检测凭据或配置付费额度，未执行付费检测。
- 构建保留开始任务时已有的业务改动；部署改造提交与这些未提交业务改动分开。完整部署源文件快照保存在 Git 忽略目录 `outputs/clean-ecs-source-20260915.tar.gz`，用于复现本次镜像。

## 2026-09-15 工作区归档复核

- 业务代码已补交为 `v0.2.5` 业务版本归档，包含规则 1.3.0 的候选扩展与全字典搜索。前后端及 OpenAPI 版本仍为 0.2.5。
- 运行容器 `clean-prod-app-1` 为 healthy，镜像 ID `021a8d32901a`。容器后端与资源文件哈希匹配当前工作区；部署源归档中的 79 个后端、前端和资源文件全部一致。本机重建的前端资源哈希因构建环境不同而有差异，源文件一致。
- 真实 HTTPS 登录、安全 Cookie、匿名 401、状态和报告接口、候选搜索路由、11 个号码检测路由及前端直接访问均通过；Alembic 为 `0003_phone_detection`，`search_path=clean`。
- 本次未重新发布或重启线上服务；当前镜像已包含待归档的业务改动。线上未配置阿里云号码检测密钥，未执行付费检测。
- 本地部署和验收见 [独立本地部署](local-deployment.md)。
