"""One attempt per SDK invocation. Errors are reduced to safe business outcomes."""
from dataclasses import dataclass
import hashlib
import os
import re

STATUS_LABELS = {'NORMAL':'正常', 'NOT_EXIST':'空号', 'SHUTDOWN':'停机', 'POWER_OFF':'关机',
                 'SUSPECTED_POWER_OFF':'疑似关机', 'BUSY':'忙', 'UNKNOWN':'未知', 'MISSING':'未填写',
                 'INCOMPLETE':'号码不完整', 'INVALID':'格式异常', 'UNSUPPORTED':'不支持检测',
                 'PENDING':'待检测', 'RUNNING':'检测中', 'FAILED':'检测失败'}
REMOTE_STATUSES = {'NORMAL','NOT_EXIST','SHUTDOWN','POWER_OFF','SUSPECTED_POWER_OFF','BUSY','UNKNOWN'}


def configured():
    return all(os.getenv(k, '').strip() for k in ('ALIBABA_CLOUD_ACCESS_KEY_ID', 'ALIBABA_CLOUD_ACCESS_KEY_SECRET', 'ALIYUN_PHONE_AUTH_CODE'))


def token(value):
    value = str(value or '')
    return value if re.fullmatch(r'[A-Za-z0-9_.:-]{1,120}', value) else ''


@dataclass
class Outcome:
    status: str = 'FAILED'
    code: str = ''
    request_id: str = ''
    carrier: str = ''
    reason: str = ''
    charge: str = 'uncertain'
    throttle: bool = False
    pause: bool = False


def parse_response(body):
    code = token(body.get('Code'))
    rid = token(body.get('RequestId'))
    if code == 'OK':
        data = body.get('Data')
        if isinstance(data, dict) and data.get('Status') in REMOTE_STATUSES:
            status = data['Status']
            return Outcome(status, code, rid, token(data.get('Carrier')), charge='free' if status == 'UNKNOWN' else 'billed')
        return Outcome(code=code, request_id=rid, reason='返回数据缺失或状态无法识别，可能已计费')
    if code == 'OperatorLimit':
        return Outcome('UNSUPPORTED', code, rid, reason='运营商限制查询', charge='free')
    if code == 'InvalidPhoneNumber.Check':
        return Outcome('INVALID', code, rid, reason='供应商判定号码格式非法', charge='free')
    if code in {'System.LimitControl', 'Throttling', 'Throttling.User'}:
        return Outcome(code=code, request_id=rid, reason='服务限流', charge='free', throttle=True)
    if code == 'RequestFrequencyLimit':
        return Outcome(code=code, request_id=rid, reason='同一号码查询过于频繁，请稍后手动重试', charge='free')
    if code in {'Insufficient.Balance','Product.Unsubscript','Ram.PermissionDeny','Permission.NotAuthorized',
                'AuthCodeIllegal','InvalidAccessKeyId.NotFound','SignatureDoesNotMatch','Forbidden.RAM','Forbidden'}:
        return Outcome(code=code, request_id=rid, reason='余额、服务开通或凭据权限异常，请管理员检查', charge='free', pause=True)
    return Outcome(code=code, request_id=rid, reason='请求失败或结果未确认，可能已计费')


class AliyunProvider:
    def query(self, phone):
        if not configured():
            return Outcome(reason='阿里云配置缺失', charge='free', pause=True)
        try:
            from alibabacloud_dytnsapi20200217.client import Client
            from alibabacloud_dytnsapi20200217.models import PhoneNumberStatusForPublicRequest
            from alibabacloud_tea_openapi.utils_models import Config
            from darabonba.runtime import RuntimeOptions
            from darabonba.policy.retry import RetryOptions
        except ImportError:
            return Outcome(reason='阿里云 SDK 未安装', charge='free', pause=True)
        config = Config(access_key_id=os.environ['ALIBABA_CLOUD_ACCESS_KEY_ID'],
                        access_key_secret=os.environ['ALIBABA_CLOUD_ACCESS_KEY_SECRET'],
                        security_token=os.getenv('ALIBABA_CLOUD_SECURITY_TOKEN') or None,
                        endpoint='dytnsapi.aliyuncs.com', region_id='cn-hangzhou', protocol='HTTPS',
                        retry_options=RetryOptions(retryable=False, maxAttempts=1))
        request = PhoneNumberStatusForPublicRequest(auth_code=os.environ['ALIYUN_PHONE_AUTH_CODE'],
            input_number=hashlib.sha256(phone.encode()).hexdigest(), mask='SHA256')
        runtime = RuntimeOptions(autoretry=False, max_attempts=1, connect_timeout=10000, read_timeout=25000,
                                 retry_options=RetryOptions(retryable=False, maxAttempts=1))
        try:
            response = Client(config).phone_number_status_for_public_with_options(request, runtime)
            return parse_response(response.body.to_map())
        except Exception as exc:
            # Never stringify exceptions: SDK errors can contain URLs, signatures or phone hashes.
            data = getattr(exc, 'data', {})
            data = data if isinstance(data, dict) else {}
            return parse_response({'Code':getattr(exc,'code','') or data.get('Code'),
                                   'RequestId':data.get('RequestId') or data.get('requestId')})
