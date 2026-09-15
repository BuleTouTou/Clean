# 独立本地部署

当前本地运行镜像为 `housing-cleaner:v0.2.8`，已写入 Git 忽略的 `.env.local-deployment`。最新验收见 [号码检测分表修正](../specs/v0.2.8-phone-export-classification.md)。

当本机已有其他项目占用 5432、9000、9001 时，使用 `compose.local.yaml` 覆盖端口，并通过项目名 `clean-local` 隔离容器、网络和数据卷。需要支持 `!override` 的 Docker Compose 2.24.4 或更高版本。

复制 `.env.development.example` 为 Git 忽略的 `.env.local-deployment`，填写本地数据库、MinIO 和管理员凭据，权限设为 0600。设置 `APP_PORT=8765`、`POSTGRES_PORT=15432`、`MINIO_API_PORT=19000`、`MINIO_CONSOLE_PORT=19001` 和 `SESSION_COOKIE_SECURE=false`。不要复制云端号码接口密钥。

```bash
docker compose -p clean-local --env-file .env.local-deployment -f compose.yaml -f compose.local.yaml up --build -d --wait
docker compose -p clean-local --env-file .env.local-deployment -f compose.yaml -f compose.local.yaml ps --all
```

默认镜像为 `housing-cleaner:local`。若使用已经导入的生产镜像，设置 `CLEAN_LOCAL_IMAGE` 并把 `--build` 改为 `--no-build`。已有镜像需支持本机架构或由 Docker 提供兼容运行。

- 应用：`http://localhost:8765`。
- PostgreSQL：`127.0.0.1:15432`。
- MinIO API / 控制台：`http://localhost:19000` / `http://localhost:19001`。
- 所有端口仅绑定本机回环地址；本地覆盖配置关闭号码检测后台调度。
- 停止时使用同样的项目名和配置参数执行 `down`，不加 `-v`，以保留数据库和对象文件。
- 清洗任务状态保存在进程内存，容器重启后需重新上传；已导出的历史报告保存在 PostgreSQL / MinIO。

## 2026-09-15 验收

- 使用线上相同镜像 `housing-cleaner:ecs-20260915-r2`，镜像 ID `021a8d32901a`。在当前 Apple Silicon 本机通过 Docker 兼容运行 amd64 镜像。
- app、PostgreSQL、MinIO 均 healthy；migrate 和 minio-init 均退出 0。
- 后端 131 passed、2 skipped；前端 6 项测试、类型检查和构建通过。已有弃用警告保留。
- 本地通过真实 HTTP 验证登录、匿名 401、合成 XLSX 异步上传、选表、映射、复核、导出、鉴权下载和历史报告持久化。保留一条名称以 `local-release-smoke-` 开头的虚构验收报告。
- 浏览器确认本地与线上登录页正常显示；登录后业务流程通过 HTTP API 验收。
- 本地管理员沿用原 `.env.development` 配置；独立数据库和 MinIO 使用新本地凭据，均未提交 Git。
- 没有执行付费号码检测。
