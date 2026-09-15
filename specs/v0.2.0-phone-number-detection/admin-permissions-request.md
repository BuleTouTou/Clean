# Clean 号码检测：管理员权限核对与开通清单

日期：2026-09-11。用途：供用户转交阿里云管理员核对、授权；本文不代表权限已经开通。

## 可直接转发给管理员

请协助核对我的 RAM 账号权限，用于 Clean 房源数据的业主号码状态检测。业务已申请“号码状态通用场景版”，截图显示生产申请通过，计划使用 `PhoneNumberStatusForPublic`。

目前仅确认打开 AccessKey 页面时 `ram:ListAccessKeys` 返回 `NoPermission`，其余下列权限尚未完成有效权限核验，不能认定全部缺失。请核对用户直接授权、用户组授权及显式拒绝等限制，已有有效权限无需重复绑定。

请优先处理 A 类权限；B 类按是否允许我自助管理及查看用量决定；C 类为后续扩展备查，不作为当前功能的前置要求。授权范围限定在号码检测及本人密钥管理。

## A. 当前接入需要核对的权限

| 权限 Action | 用途 | 当前证据 | 授权建议 |
| --- | --- | --- | --- |
| `dytns:PhoneNumberStatusForPublic` | 正常、停机、关机、空号等状态查询 | 尚未核实 | 应授予实际运行凭据所属 RAM 用户；当前核心必需 |
| `ram:ListAccessKeys` | 查看本人 AccessKey 列表 | 本次控制台明确返回 NoPermission | 若由我自助配置，需补齐；仅限本人用户资源 |
| `ram:CreateAccessKey` | 创建本人用于程序调用的 AccessKey | 尚未核实 | 没有现成凭据且由我自助创建时需要；仅限本人用户资源 |

密钥管理权限不是号码查询 API 的运行依赖。管理员也可直接为专用 RAM 用户准备凭据，此时应用只需号码查询权限，不需要持有 RAM 密钥管理权限。

号码查询的 `Resource` 按官方接口设为 `*`；允许的 Action 仍只有明确列出的号码查询操作，不等于授予全云权限。[号码百科授权参考](https://help.aliyun.com/zh/cpns/developer-reference/api-dytnsapi-2020-02-17-ram)

## B. 后续日常维护可能需要，当前均未核实

| 权限／系统策略 | 用途 | 授权范围与建议 |
| --- | --- | --- |
| `ram:UpdateAccessKey` | 启用、禁用本人密钥，配合轮换或泄漏处置 | 仅限本人用户资源；由本人维护密钥时可一并开通 |
| `ram:DeleteAccessKey` | 清理本人已停用的旧密钥 | 仅限本人用户资源；不需要管理其他用户的密钥 |
| `ram:GetAccessKeyLastUsed` | 查看密钥最近使用情况 | 仅限本人用户资源；便于确认旧密钥能否停用 |
| `ram:ListAccessKeysInRecycleBin` | 查看本人密钥回收站，支持 AccessKey 页相关列表 | 仅限本人用户资源；未确认上次页面第二项错误是否为此权限 |
| `AliyunDytnsReadOnlyAccess`（系统策略） | 号码百科 Query/Get/List 类查询，用于用量、授权信息等控制台查看 | 可由管理员按工作职责授予；覆盖账号内对应数据，不局限于某一授权 ID |
| `AliyunBSSReadOnlyAccess`（系统策略） | 查看费用与成本，核对调用账单 | 可选；会涉及账号其他产品的费用数据，若不适合开放，由管理员代查费用即可 |

`AliyunDytnsReadOnlyAccess` 的官方定义仅包含 `dytns:Query*`、`dytns:Get*`、`dytns:List*`，因此不能替代 A 类的 `dytns:PhoneNumberStatusForPublic`。控制台页面可能还调用其他操作，以实际权限提示补充核对，不能承诺一个只读策略使所有管理按钮可用。[策略定义](https://help.aliyun.com/zh/ram/developer-reference/aliyundytnsreadonlyaccess)

费用只读权限的范围是费用与成本服务，不是单独的号码检测账单。它不是程序号码查询的必需权限，也不需要给应用运行凭据配置。[费用只读策略](https://help.aliyun.com/zh/ram/developer-reference/aliyunbssreadonlyaccess)

## C. 未来号码质量功能扩展，当前均未核实

| 权限 Action | 可能用途 | 开通时机 |
| --- | --- | --- |
| `dytns:DescribeEmptyNumber` | 增加算法型空号预测作为另一种检测方式 | 明确启用该产品后；与当前实时状态查询不同 |
| `dytns:DescribePhoneNumberOperatorAttribute` | 补充运营商、归属信息，辅助处理支持范围 | 需要该功能时 |
| `dytns:DescribePhoneTwiceTelVerify` | 识别号码是否发生二次放号 | 业务另行明确用途、必要输入及数据依据后 |
| `dytns:DescribePhoneNumberOnlineTime` | 增加号码在网时长信息 | 业务确有需要时 |

这些是可选的独立服务，授予 RAM 权限不等于对应标签申请通过，也不包含免费额度；使用时仍需匹配相应 AuthCode、用途和资费。当前批量需求由 Clean 排队调用单号接口实现，无需为“批量”额外授予上述扩展权限。[号码百科权限目录](https://help.aliyun.com/zh/cpns/developer-reference/api-dytnsapi-2020-02-17-ram)

## D. 两份可复制的自定义策略

### 1. 应用运行：号码状态查询

建议策略名称：`CleanPhoneStatusQuery`。名称为本项目建议自定义名称，不是阿里云系统策略名。绑定至实际签名调用所用凭据的 RAM 用户。

```json
{
  "Version": "1",
  "Statement": [
    {
      "Effect": "Allow",
      "Action": ["dytns:PhoneNumberStatusForPublic"],
      "Resource": "*"
    }
  ]
}
```

### 2. 人员自助维护：仅限本人 AccessKey

建议策略名称：`CleanSelfAccessKeyManage`。先将 `ACCOUNT_ID` 替换为所属阿里云账号 ID，`USER_NAME` 替换为目标 RAM 用户名（不是姓名，也不是完整登录邮箱）；由管理员核对实际用户 ARN 后应用。该策略只授予需要自助维护密钥的人员用户；专用应用用户通常不需要。

```json
{
  "Version": "1",
  "Statement": [
    {
      "Effect": "Allow",
      "Action": [
        "ram:CreateAccessKey",
        "ram:ListAccessKeys",
        "ram:UpdateAccessKey",
        "ram:DeleteAccessKey",
        "ram:GetAccessKeyLastUsed",
        "ram:ListAccessKeysInRecycleBin"
      ],
      "Resource": "acs:ram:*:ACCOUNT_ID:user/USER_NAME"
    }
  ]
}
```

若只允许我创建及查看密钥，第二份策略仅保留 `ram:CreateAccessKey` 和 `ram:ListAccessKeys` 即可。官方支持将自助权限限定到指定用户，无需为全部 RAM 用户打开全局自主管理。[创建及自主管理 AccessKey](https://help.aliyun.com/zh/ram/user-guide/create-an-accesskey-pair)

## E. 无需为本次接入授予的全量权限

- 不需要 `AdministratorAccess` 或 `AliyunRAMFullAccess`；账号、策略的创建和绑定由管理员操作。
- `AliyunDytnsFullAccess` 是号码百科全量管理策略，实际包含 `dytns:*`。只有明确由该人员负责整个号码百科管理时才评估，不能当作当前单接口查询的必需项。[全量策略定义](https://help.aliyun.com/zh/ram/developer-reference/aliyundytnsfullaccess)
- 不需要短信、外呼、实名核验权限，也不需要购买、充值、退款或费用管理全权限。费用核对可只读或管理员代查。
- Clean 的现有计算、数据库和文件存储权限不属于本次阿里云号码接口授权范围。

## F. 管理员处理完成后请反馈

1. 实际运行 RAM 用户已允许 `dytns:PhoneNumberStatusForPublic`，相关有效权限无显式拒绝阻断。
2. 本人密钥管理权限已开通，或管理员已通过安全方式准备好专用凭据。AccessKey Secret 不发群聊、不进入文档。
3. 生产 AuthCode 与运行凭据所属账号匹配，号码状态服务未停服，账号费用条件可用。
4. B 类哪些已开通、哪些由管理员代管；C 类哪些暂不启用。

权限补齐后再进行一次真实单号联调；申请通过、策略绑定、实际调用成功是三个不同的验证结果。
