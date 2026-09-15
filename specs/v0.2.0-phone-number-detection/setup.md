# 号码状态检测接入配置

更新时间：2026-09-11。范围：为单号联调准备配置，不代表批量检测模块已实现或已部署。

## 实际选用服务

- 阿里云号码百科：号码状态通用场景版。
- API：`PhoneNumberStatusForPublic`，版本 `2020-02-17`。
- 请求：`AuthCode`、`InputNumber`、`Mask`，单次查询一个号码。
- 状态：`NORMAL` 正常、`SHUTDOWN` 停机、`POWER_OFF` 关机、`NOT_EXIST` 空号、`SUSPECTED_POWER_OFF` 疑似关机、`BUSY` 忙、`UNKNOWN` 未知。
- 本文件记录用户后续确定的接入选型，优先于早期 requirements.md 中 DescribeEmptyNumber 的假设；原 PRD 尚待整体修订，不能混用两套接口的价格、状态、计费条件和响应结构。当前接口响应 Data 返回 Status、Carrier，不保证返回请求号码，应按请求上下文关联结果。

## 当前配置进度

| 项目 | 当前状态 |
| --- | --- |
| 生产与测试申请 | 用户提供截图显示申请通过 |
| 本地配置键 | 已在示例文件及 .env.development 中准备，值未填入 |
| 最小调用权限策略 | 已生成 aliyun-ram-policy.json，尚未在阿里云绑定 |
| AccessKey 管理 | 当前控制台返回 NoPermission，缺少 ram:ListAccessKeys；不能据此判断账号没有密钥 |
| 凭据与生产 AuthCode | 尚未注入运行环境 |
| 账号余额／实际资费 | 未核验 |
| 真实号码调用 | 未执行，等待配置完成及用户提供测试号码 |
| 线上配置／应用模块 | 未修改线上配置，尚未实现号码查询功能 |

## 管理员需完成的配置

建议在已开通该服务的阿里云账号下准备专用于 Clean 的 RAM 用户，绑定同目录的 `aliyun-ram-policy.json`，再创建并通过安全方式配置其访问凭据。

该策略仅允许 `dytns:PhoneNumberStatusForPublic`，`Resource: *` 是该接口的资源范围要求，不表示允许全部云服务。运行用户不需要 RAM 管理员权限，也不需要号码百科全量管理权限。为该用户创建密钥可由管理员完成，无需将 RAM 管理权限交给应用。

若继续使用当前已有 RAM 用户，管理员应先核对其现有权限范围，再决定提供专用凭据或限定其权限；本次未删除、撤销或修改任何已有用户权限。

## 配置项

| 环境变量 | 内容 |
| --- | --- |
| ALIBABA_CLOUD_ACCESS_KEY_ID | RAM 用户的 AccessKey ID |
| ALIBABA_CLOUD_ACCESS_KEY_SECRET | 配套 AccessKey Secret |
| ALIBABA_CLOUD_SECURITY_TOKEN | 仅使用 STS 临时凭据时必填；永久 AK 留空 |
| ALIYUN_PHONE_AUTH_CODE | 已审批通过的生产授权 ID；由接入代码映射至 API 的 AuthCode |

本地直接运行时，项目现有环境加载器读取 `.env.development`；该文件已被 Git 忽略，权限已设为仅当前用户可读写。用户在本地填写凭据，聊天和文档中不保存真实密钥。

容器部署时仍需通过平台 Secret 或 Compose 显式注入上述变量。仅填写宿主机 `.env.development` 不会自动使当前容器获得配置；此次未修改或重启容器。

在 CloudBase 等部署平台完成密钥注入属于后续部署步骤，不能把本地模板准备完成当作线上生效。

## 下一步验证

1. 管理员准备凭据及最小权限后，将凭据和生产 AuthCode 写入本地环境文件或部署平台 Secret。
2. 使用官方 SDK 创建客户端，先做只输出“是否配置”的检查，不输出真实配置值。
3. 用户提供一个有权测试的号码后，发起一次真实查询，不自动重试；只报告脱敏号码、状态、业务码与 RequestId。
4. 根据响应核对服务权限、AuthCode 适配性和账单用量，再开始批量模块实现。

## 官方依据

- [PhoneNumberStatusForPublic 接口及授权要求](https://help.aliyun.com/zh/cpns/developer-reference/api-dytnsapi-2020-02-17-phonenumberstatusforpublic)
- [号码百科 Python SDK 认证配置](https://help.aliyun.com/zh/cpns/developer-reference/use-alibaba-cloud-sdk)
