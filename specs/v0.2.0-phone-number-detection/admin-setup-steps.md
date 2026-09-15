# 管理员操作步骤：开通 Clean 号码状态查询

核对日期：2026-09-14。本文用于管理员执行，不表示相关权限或凭据已经配置。

本次采用最小方案：管理员授予一个号码查询权限，并代为创建该 RAM 用户的 AccessKey。业务用户无需申请 RAM 管理权限，前期清单中的扩展查询、费用查看及密钥自主管理权限均可暂不开通。

## 1. 登录并确认目标账号

1. 管理员打开 [RAM 控制台](https://ram.console.aliyun.com/)，使用所属阿里云账号的管理员身份登录。
2. 确认所在阿里云账号与已通过的“号码状态通用场景版”生产申请属于同一账号。
3. 进入“身份管理 → 用户”，找到要给 Clean 使用的 RAM 用户，核对登录名称。
4. 后面授权、创建 AccessKey 必须针对同一个用户。若企业要求应用使用专用用户，可由管理员先创建专用 RAM 用户，再按下述步骤操作；不需要为应用开启控制台登录。

## 2. 创建号码查询策略

1. 左侧进入“权限管理 → 权限策略”。
2. 先搜索 `CleanPhoneStatusQuery`；若已存在且包含下述准确授权内容，可直接进入第 3 步绑定，避免重复创建。
3. 点击“创建权限策略”，选择“脚本编辑”。
4. 用下面完整 JSON 替换编辑器中的示例内容。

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

5. 检查编辑器无语法错误，点击“确定”。若当前界面提供策略优化，可检查其结果，不应增加其他 Action。
6. 在策略名称中填写 `CleanPhoneStatusQuery`；备注填写“用于 Clean 房源业主号码状态查询”。
7. 确认创建，看到策略出现在列表中。

`CleanPhoneStatusQuery` 是自行创建的策略名；`dytns:PhoneNumberStatusForPublic` 是写进 JSON 的操作名，不是在系统策略列表搜索的名称。`Resource: *` 是该号码查询接口支持的资源范围，权限仍只包含列出的一个操作。

[官方创建策略步骤](https://help.aliyun.com/zh/ram/create-a-custom-policy) · [号码状态接口及授权定义](https://help.aliyun.com/zh/cpns/developer-reference/api-dytnsapi-2020-02-17-phonenumberstatusforpublic)

## 3. 将策略绑定给 RAM 用户

1. 返回“身份管理 → 用户”。
2. 找到第 1 步确认的目标用户，点击操作列“添加权限”（部分界面为“新增授权”）。
3. 授权范围选择“账号级别／整个云账号”，不选择某个资源组。
4. 确认授权主体是目标 RAM 用户。
5. 在权限策略筛选中选择“自定义策略”，搜索 `CleanPhoneStatusQuery`。
6. 勾选该策略，点击“确认新增授权”。
7. 打开该用户的权限列表，确认能看到 `CleanPhoneStatusQuery`。已有等价有效权限时无需重复添加。

创建策略并不等于用户已经获得权限，必须完成这一步绑定。如果仍被拒绝，由管理员继续检查显式拒绝、用户组及其他有效权限限制。

[官方用户授权步骤](https://help.aliyun.com/zh/ram/user-guide/grant-permissions-to-the-ram-user)

## 4. 管理员代为创建 AccessKey

1. 保持管理员登录，在“身份管理 → 用户”中点击同一目标用户名称。
2. 进入“凭证管理”页签，找到“AccessKey”区域。
3. 若已有专用于 Clean、仍启用且 Secret 已妥善保管的凭据，可以复用；只看到 AccessKey ID 而没有 Secret 时，无法通过查看列表找回 Secret。
4. 需要新凭据时点击“创建 AccessKey”。不要进入管理员自己的个人 AccessKey 页面创建主账号密钥。
5. 阅读使用场景说明，按实际部署位置选择场景；完成“确认必须创建 AccessKey”等确认和页面要求的身份验证。
6. 创建成功后，立即安全保存配套的 AccessKey ID、AccessKey Secret，核对状态为启用。
7. 如界面提示已达到密钥数量上限，先确认现有密钥用途；不要为腾位置直接删除仍被其他系统使用的密钥。

AccessKey Secret 仅在创建时展示一次。由管理员代办后，业务用户不必获得 `ram:CreateAccessKey`、`ram:ListAccessKeys` 等密钥管理权限；个人 AccessKey 页面是否可打开不作为号码 API 调用的验收标准。

[官方 AccessKey 创建说明](https://help.aliyun.com/zh/ram/user-guide/create-an-accesskey-pair)

## 5. 安全交付和配置

需要配置的三项为：

| 项目 | 来源 | Clean 环境变量 |
| --- | --- | --- |
| AccessKey ID | 第 4 步的 RAM 用户密钥 | `ALIBABA_CLOUD_ACCESS_KEY_ID` |
| AccessKey Secret | 与上述 ID 配套的 Secret | `ALIBABA_CLOUD_ACCESS_KEY_SECRET` |
| 生产授权 ID／AuthCode | 号码百科 → 我的申请 → 已通过的号码状态通用场景版生产申请 | `ALIYUN_PHONE_AUTH_CODE` |

通过企业批准的密码管理工具交付，或直接写入后端运行环境；不把 Secret 发到普通群聊、截图、Git 或需求文档。本地准备好的 `.env.development` 可用于填写；若要部署至容器或云端，还需在相应运行环境注入，不能把本地填写当作线上已生效。

生产授权 ID 与 AccessKey 是不同配置，不能互相替代；本方案使用永久 AK 时无需填写 STS Token。

## 6. 管理员完成后的反馈模板

> 已为目标 RAM 用户确认／绑定 CleanPhoneStatusQuery，允许 dytns:PhoneNumberStatusForPublic。已准备该用户启用状态的 AccessKey，凭据已通过安全渠道交付／写入指定后端环境。已确认生产 AuthCode 与其所属账号一致，号码状态服务及账号费用条件可用。可以进行一次单号试调。

管理员完成后，由用户提供一个有权测试的手机号，再执行一次真实调用，查看业务 Code、号码 Status 和 RequestId。当前文档与权限配置本身不代表已经调用成功。
