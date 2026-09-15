# 2026-09-15 jhj 号码检测失败排查

## 结论

生产容器无法建立公网 HTTPS 连接，已在运行实例内复现。号码检测请求的失败特征与该问题一致；jhj 普通用户身份不是当前故障证据指向的原因。现有异常处理丢失网络异常类型，页面统一显示“请求失败或结果未确认，可能已计费”。

## 任务与数据库证据

- 任务：`bb0101db48aa4886bc55caa287427cac`，所有者 `jhj`，状态 `paused`。
- 36 次尝试均为 `uncertain`，`code` 为空，非空 `request_id` 数量为 0。
- 请求耗时：最短 20.06 秒、平均 20.14 秒、最长 20.93 秒。
- 预算占用 180 分，上限 1305 分。暂停时 225 个去重号码未提交。
- 查询仅汇总状态、错误码、耗时，没有读取业主号码或修改任务数据。

## 生产环境证据

- 服务 `clean-housing-cleaner`，版本 `008`，`normal`，流量 100%。
- 实例 `clean-housing-cleaner-008-674ffdfb-m87lc`，运行中，创建于 2026-09-14 17:26:48。
- 三项阿里云配置字段均存在；未设置 HTTP/HTTPS/ALL_PROXY；本次不打印配置值。
- 服务绑定 VPC `vpc-j5bc2p9g`；该 VPC NAT 网关数量为 0；默认路由表 `rtb-e250mhhl` 的 RouteSet 为空。
- API 返回 `PublicNetConf.PublicNetStatus` 为空，不能仅凭此字段断言显式关闭了平台公网出口。

## 实例内无号码连通性测试

通过平台 Webshell，使用 Python 标准库 `socket.getaddrinfo` 和 `socket.create_connection`，仅解析域名并尝试 TCP 443 连接，没有发送号码、鉴权参数或调用号码查询 Action。每个解析地址的连接超时设为 5 秒。

| 目标 | DNS | 实例内 TCP 443 | 本机 TCP 443 对照 |
| --- | --- | --- | --- |
| dytnsapi.aliyuncs.com | 正常，2 个地址 | TimeoutError，合计 10.08 秒 | 正常，0.02 秒 |
| tcbr.tencentcloudapi.com | 正常，5 个地址 | TimeoutError，合计 25.03 秒 | 正常，0.01 秒 |

两个不同云厂商的公网端口均连接失败，支持故障位于实例公网出站路径的判断。正式号码调用设置每个连接超时 10 秒，阿里云域名解析到两个地址，与约 20 秒的失败耗时一致。这是基于现场探测与历史耗时的归因；历史异常类型未保存，无法逐条还原。

## 应用处理问题

- `backend/phone_provider.py` 捕获 SDK 异常时仅保留 code/request_id，网络异常通常没有这些字段；异常类型未保存。
- `parse_response` 对未分类错误统一返回 FAILED/uncertain，通用提示掩盖了网络故障。
- 对此类连续失败没有暂停保护，因此持续处理到用户暂停时的 36 次。
- ¥1.80 是本模块预算占用，不能据此认定阿里云实际扣费；本次不调整历史计费状态。

## 修复与复验顺序

1. 核对平台默认公网出口的有效配置，恢复服务所需公网出站；若必须经绑定 VPC 出站，则配置合适的 NAT/路由。保留数据库内网连接。不要直接解绑 VPC。
2. 在同一生产实例内先验证 DNS、TCP、TLS，再进行授权范围内的单号业务验证。
3. 改善错误分类，保存脱敏异常类型、错误码和 request_id；对连续网络失败增加自动暂停，避免整批持续失败。
4. 验证通过后才恢复未提交号码；失败项的重试、预算占用及实际账单单独核对。

本次完成排查，没有变更网络、部署代码、恢复任务或新增收费号码查询。

## 官方参考

- [CloudBase 公网出访](https://docs.cloudbase.net/run/deploy/networking/egress)：平台默认公网出口与 VPC/NAT 出站的区别。
- [腾讯云服务访问公网](https://cloud.tencent.com/document/product/1243/77198)：自有 VPC 场景的 NAT 与路由配置。
- [阿里云 PhoneNumberStatusForPublic](https://help.aliyun.com/zh/cpns/developer-reference/api-dytnsapi-2020-02-17-phonenumberstatusforpublic)：返回码与 request_id 定义。
