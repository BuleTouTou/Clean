# 仅前端发布与回退

`deploy_ui.py` 只编写供本次授权发布使用，不会在导入模块时执行操作。目标界面标识为 `module-continuity-20261104`；后端 API 版本继续为 `0.2.23`。

## 包与预检

独立补丁目录放在当前 release 之外，例如：

```text
/srv/xiaoniu/beijing/clean/ui-patches/20261104-module-continuity/
  deploy_ui.py
  manifest.json
  frontend/dist/index.html
  frontend/dist/release.json
  frontend/dist/assets/<带哈希的文件名>
```

`manifest.json` 由 `package_ui.py` 产生，包含 `uiRelease`、`apiVersion`、完整 40 位 `commit` 和以 `frontend/dist/` 为前缀的逐文件 SHA256。`release.json` 包含 `uiRelease`、`apiVersion`、`sourceCommit`。包不得含后端文件、凭据或符号链接。

本地检查包，不访问 Docker 或生产：

```bash
python3 deploy_ui.py /absolute/path/to/ui-patch --check-package
```

服务器发布前预检：

```bash
python3 deploy_ui.py /srv/xiaoniu/beijing/clean/ui-patches/20261104-module-continuity --preflight-only
```

预检核对当前 release、compose 镜像、主进程的预期启动时间和镜像、旧批次代理链、worker、磁盘、静态文件及哈希冲突，再用从当前容器内存中读取的管理员凭据创建独立会话，检查公网登录、status、字典、确认记忆和报告。随后只退出本次验证会话。凭据、会话值、报告内容不进入标准输出或证据文件；不会改密码、创建清洗批次或调用收费检测。

预检只有读取和创建/注销验证会话，不构建镜像，不改 compose 或前端文件。基线变化时停止，让操作者核对原因；不要绕过断言继续。

## 发布与证据

```bash
python3 deploy_ui.py /srv/xiaoniu/beijing/clean/ui-patches/20261104-module-continuity
```

发布依次：

1. 完成同样的前置检查和登录后业务检查。
2. 在补丁目录的独立 `deployment-<UTC时间>/` 内备份旧 compose、旧入口、旧 release.json（若存在），并完整打包、逐文件校验原静态目录。
3. 从原 compose 配置的本地镜像构建 `housing-cleaner:v0.2.23-module-continuity-20261104-oss`。构建上下文仅含静态文件与 Dockerfile，不含备份或配置。保留原镜像。
4. 先添加带哈希的新资源，保留全部旧资源，原子替换 release.json 和 index.html，再原子更新 compose 的镜像引用。全程不运行 compose up、restart、stop、rm 或迁移。
5. 回读公网全部清单文件和 `/` 的 SHA256，检查登录后业务接口，并比较主服务、完整旧批次代理链和 worker 的容器 ID、启动时间、镜像、运行态、重启次数、健康状态完全不变。

标准输出为一条 JSON；完整无敏感信息的证据在补丁目录的 `deployment-*/deployment-result.json`。镜像 tag 已存在或构建上下文已存在时拒绝覆盖，重试前先审查上次结果和资源用途。

旧页面仍可使用原哈希资源和原后台进程；需要重新加载页面才会使用新界面。不要要求正在处理中的用户为验收而刷新未保存页面。新界面的模块切换行为还需另用独立验证页面实际验收；资源和 API 通过不等于交互已经验收。

## 失败回退

发布阶段失败时，脚本恢复原入口、原 release.json（原先不存在则移除本次新增标识）和原 compose，回读原静态文件、公网入口及保留进程；结果通过 `rollbackVerified` 表示是否回退核验通过。新增哈希资源和候选镜像保留以便排查，不自动删历史文件。

若输出 `rollbackVerified:false`，先按结果中的备份目录检查原因，保留所有实例和镜像，不重启承载任务的服务。完整静态备份为 `static-before.tar.gz`，其 SHA256 在结果中；回退所需的原镜像 tag/ID、入口和 compose 均保留。脚本正常结束时同时报告验证会话是否已经退出。

## 发布后的清理盘点

```bash
python3 deploy_ui.py --inventory-only
```

该模式只输出本项目镜像及全部容器引用、release 目录、保留进程和磁盘空间，不删除资源。必须保留：

- 当前运行主服务及当前界面的可重建镜像。
- 上一个完整且可恢复的界面、镜像、compose 和静态备份。
- 所有仍被 `LEGACY_CLEAN_UPSTREAM` 链引用的旧批次实例及其依赖镜像。
- 号码检测 worker 的实例、镜像和配置。
- 当前和旧页面使用的静态资源、业务数据、上传、配置、审计、备份。

旧实例承担活跃任务时，不能仅因版本较早而删除。清理仅由操作者在逐一核实引用和恢复条件后执行，完成后再次核对进程、业务接口、回退资源和磁盘。此脚本不做全机 prune，也不改变长期保留规则。
