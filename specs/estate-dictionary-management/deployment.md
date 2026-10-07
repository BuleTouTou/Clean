# v0.2.16 楼盘字典发布记录

日期：2026-10-07。入口：`https://dataclean.cfang.com/estate-dictionary`。

## 发布与数据

- 发布目录：`/srv/xiaoniu/beijing/clean/releases/v0.2.16-20261007-01`，`current` 已指向此目录。
- 后端镜像：`housing-cleaner:v0.2.16-oss`，镜像 ID `sha256:a765dc0c351b384e109ea745311eaf6cee59ffe1aed9b797729418c10e09ecb7`。基于当前 v0.2.15 OSS 镜像增量构建，配方为 `infra/Dockerfile.dictionary-incremental`。OSS 适配层哈希与旧运行容器一致。
- 后端发布包 SHA256：`aab5f4238597a770bb1335e048fa020a33f2a6cd1731e7d6a34e0dce80562b47`。服务器留存 `release.tar.gz`、`publication.json`、`compose.release.json`、构建日志和网关前后配置。
- 新容器：`clean-dictionary-prod-app-1`，宿主仅监听 `127.0.0.1:18766`，复用 `1panel-network`、既有 PostgreSQL `clean` schema、OSS 和 `clean-prod_work_data` 持久卷。
- 私有环境从当前运行配置读取并保存为权限 0600 的 `.env.production`；Compose 使用 raw env_file 防止二次插值，未将真实值写入仓库。
- Alembic：`0005_miaodayun_count` → `0006_estate_dictionary`，新增七张字典表。用户补充别名、来源修正与不可变来源／有效字典版本独立保存。
- 从生产原始文件初始化 13,312 条楼盘、391,100 条原始栋座单元行。按严格身份关联后有 143,393 个栋座、390,138 个非空单元组合，82 条原始单元资料待核对。原始重复行全部保留，展示去重后保留重复数量。
- 来源文件 SHA 与本地现有资源一致，两份原始 Excel 均归档到私有 OSS，鉴权下载回读 SHA 一致。后续启动检测已存在字典头，不会重新用镜像资源覆盖数据库。

## 保留旧批次与唯一号码 worker

部署前旧服务有 10 个进程内清洗批次，明确发现两条未导出批次：`348910298973` 与 `5d3172b1fa9b`。因此新建服务并切换 dataclean 的网关上游，没有重启旧容器。

`LEGACY_CLEAN_UPSTREAM=http://clean-prod-app-1:8765` 只转发新进程中不存在的 taskId 请求及旧下载；覆盖路径 taskId、JSON taskId、上传头 X-Task-Id，保留旧端会话和任务归属检查。新建批次由新版处理，首次楼盘检查固定已发布字典版本。迁移前已创建的批次继续由旧服务及原来源资料完成。

旧容器 ID `1652969c195781372249195b6c063033520e4b5f4bbb2c2650349ba399669cb4`，启动时间 `2026-09-23T08:03:04.11796007Z` 均未变化。真实转发回读旧人工审核批次的 1,261 个审核组，两条未导出批次的原文件均仍可用。

新版设置 `PHONE_WORKER_ENABLED=false`，号码检测仍由旧容器唯一 worker 处理。秒达云 QPS 20、阿里云 QPS 5、配置版本 11／6、已有 15 条 uncertain attempt 均保留；没有运行中任务或在途请求，没有执行收费调用。不能在旧批次完成前删除旧容器；以后转移号码 worker 时也必须维持单实例。

## 备份与回退

迁移前完整备份 `clean` schema 为 `clean-before-v0216.dump`，大小约 33 MiB，SHA256 `4980d9cdb7166a2903bb946a29bbdd29ac276eed6bc7dca1679e7bc7ad5b719c`。已在独立验证数据库恢复并执行 0006 迁移，旧用户 2、报告 10、attempt 91,043、次数账本 175,718 条均保留。验证库与私有验证配置随后清理，生产备份保留。

网关只将 dataclean 上游 `18765` 改为 `18766`，候选容器与实际容器 `nginx -t` 均通过后热加载。切换前后 12 个域名 HEAD 200；`media.cfang.com` 的原有非 200 HEAD 响应保持原状。

应用回退使用已保存的 `nginx-before.conf`，只恢复 dataclean 上游并验证、热加载；保留新旧容器、0006 字典表和用户别名。不得执行数据库 downgrade、删除字典表、`down -v` 或清空 OSS。网关配置是单文件 bind mount，更新时保留 inode；不能通过替换宿主文件 inode 假定容器已读取新配置。

新清洗批次仍保存在新进程内存。后续前端补修采用静态资源原子切换，保留已打开页面所需的旧哈希资源，不重启任何应用进程。

## 栋座卡片补修

按用户追加需求，主表改为每条楼盘一行，显示栋座、单元和来源数量；点击后在同一表格下方展开栋座卡片，每张卡片显示全部单元，支持按栋座名称筛选。来源核对和 82 条未关联原始资料默认收起。手机端使用顶部导航，卡片宽度跟随可见区域。

卡片包位于本发布目录的 `cards/cards.tar.gz`，SHA256 `355837d4dc2ca9d89db25e633dafe85f70f26c319ef5c0582eaa9044ebe438f3`。用 `infra/Dockerfile.frontend-incremental` 基于本次后端镜像构建 `housing-cleaner:v0.2.16-cards-oss`，镜像 ID `sha256:be6a79261560cbf59be20f978ba0573ba16986efd432576f6b43bf1955ee5193`。

运行容器采用静态补修：先复制新哈希资源，校验全部 24 个文件，再原子替换 `index.html`；旧哈希资源保留。新旧容器 ID、启动时间与运行后端镜像均未变化，没有重启应用。`compose.release.json` 已使用卡片镜像供以后启动；当前运行容器仍显示原后端镜像 ID，其静态资源已更新。`cards/publication.json` 保存发布时间、文件哈希和容器信息，`cards/index-before.html` 保存补修前入口。

仅回退卡片时，将备份入口复制到容器临时文件后原子替换 `frontend/dist/index.html`；保留新旧资源和进程即可，不需要切网关或回退数据库。
