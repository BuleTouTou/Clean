"""One attempt per provider invocation. Errors are reduced to safe business outcomes."""
from dataclasses import dataclass
import hashlib
import json
import os
import re
import urllib.error
import urllib.request
from urllib.parse import urlparse

STATUS_LABELS = {'NORMAL':'正常', 'NOT_EXIST':'空号', 'SHUTDOWN':'停机', 'POWER_OFF':'关机',
                 'SUSPECTED_POWER_OFF':'疑似关机', 'BUSY':'忙', 'SILENT':'沉默号', 'RISK':'风险号',
                 'SUSPECTED_EMPTY':'疑似空号', 'UNKNOWN':'未知', 'MISSING':'未填写',
                 'INCOMPLETE':'号码不完整', 'INVALID':'格式异常', 'UNSUPPORTED':'不支持检测',
                 'PENDING':'待检测', 'RUNNING':'检测中', 'FAILED':'检测失败'}
ALIYUN_REMOTE_STATUSES = {'NORMAL','NOT_EXIST','SHUTDOWN','POWER_OFF','SUSPECTED_POWER_OFF','BUSY','UNKNOWN'}
MIAODAYUN_STATUSES = {0:'NOT_EXIST', 1:'NORMAL', 2:'SILENT', 3:'RISK', 4:'SUSPECTED_EMPTY', 5:'UNKNOWN'}
PROVIDERS = ('ALIYUN', 'MIAODAYUN')
PROVIDER_NAMES = {'ALIYUN':'阿里云', 'MIAODAYUN':'秒达云'}
PROVIDER_INTERFACES = {'ALIYUN':'PhoneNumberStatusForPublic', 'MIAODAYUN':'POST /api/open/blank/check'}

TRANSPORT_ERRORS = (
    ({'ConnectTimeout', 'ConnectTimeoutError'}, 'CLIENT_CONNECT_TIMEOUT', '连接超时'),
    ({'gaierror', 'NameResolutionError'}, 'CLIENT_DNS_ERROR', '域名解析失败'),
    ({'SSLError', 'SSLCertVerificationError', 'CertificateError'}, 'CLIENT_TLS_ERROR', 'HTTPS 连接失败'),
    ({'ProxyError'}, 'CLIENT_PROXY_ERROR', '代理连接失败'),
    ({'ReadTimeout', 'ReadTimeoutError'}, 'CLIENT_READ_TIMEOUT', '等待响应超时'),
    ({'ConnectionError', 'ConnectError', 'ConnectionRefusedError', 'ConnectionResetError', 'NewConnectionError',
      'ConnectionAbortedError', 'BrokenPipeError', 'RemoteDisconnected', 'ProtocolError', 'IncompleteRead',
      'RemoteProtocolError', 'ReadError', 'WriteError'}, 'CLIENT_CONNECTION_ERROR', '连接失败或中断'),
    ({'TimeoutError', 'Timeout'}, 'CLIENT_TIMEOUT', '请求超时'),
)


def aliyun_configured():
    return all(os.getenv(k, '').strip() for k in ('ALIBABA_CLOUD_ACCESS_KEY_ID', 'ALIBABA_CLOUD_ACCESS_KEY_SECRET', 'ALIYUN_PHONE_AUTH_CODE'))


def miaodayun_configured():
    base_url = os.getenv('MIAODAYUN_BASE_URL', '').strip()
    parsed = urlparse(base_url)
    secure_url = parsed.scheme == 'https' and bool(parsed.hostname) and parsed.username is None and parsed.password is None
    return secure_url and all(os.getenv(k, '').strip() for k in ('MIAODAYUN_APP_ID', 'MIAODAYUN_APP_KEY'))


def configured(provider='ALIYUN'):
    return aliyun_configured() if provider == 'ALIYUN' else miaodayun_configured() if provider == 'MIAODAYUN' else False


def production_ready(provider):
    if provider == 'ALIYUN':
        return configured(provider)
    return configured(provider) and os.getenv('MIAODAYUN_PRODUCTION_READY', '').strip().lower() in {'1','true','yes','on'}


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
    pause: bool = False  # Existing provider-wide service gate.
    pause_task: bool = False


def transport_failure(error, provider):
    """Inspect exception types without copying request data or SDK error text."""
    names, seen, pending = set(), set(), [error]
    while pending and len(seen) < 12:
        current = pending.pop()
        if not isinstance(current, BaseException) or id(current) in seen:
            continue
        seen.add(id(current))
        names.update(kind.__name__ for kind in type(current).__mro__)
        # The Aliyun SDK uses inner_exception and urllib uses reason.
        pending.extend((current.__cause__, current.__context__,
                        getattr(current, 'inner_exception', None), getattr(current, 'reason', None)))
        # requests may also nest urllib3's reason as an exception argument.
        pending.extend(value for value in current.args if isinstance(value, BaseException))
    for types, code, description in TRANSPORT_ERRORS:
        if names & types:
            return Outcome(code=code, reason=f'{PROVIDER_NAMES[provider]}{description}（{code}），结果未确认，可能已计费',
                           pause_task=True)
    return None


def parse_response(body):
    code = token(body.get('Code'))
    rid = token(body.get('RequestId'))
    if code == 'OK':
        data = body.get('Data')
        if isinstance(data, dict) and data.get('Status') in ALIYUN_REMOTE_STATUSES:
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


def parse_miaodayun_response(body, requested_phone):
    """Validate a one-number response without trusting response order or leaking payloads."""
    if not isinstance(body, dict):
        return Outcome(reason='秒达云响应格式异常，结果未确认，可能已计费')
    code_value = body.get('code')
    code = token(code_value)
    request_id = token(body.get('requestId') or body.get('request_id'))
    if code_value != 0 or isinstance(code_value, bool):
        pause_codes = {'401','403','NO_AUTH','INVALID_APP','INVALID_SIGNATURE','IP_NOT_ALLOWED','NO_BALANCE','NOT_OPEN'}
        return Outcome(code=code, request_id=request_id,
                       reason='秒达云鉴权、白名单、余额或服务状态异常，请管理员检查' if code in pause_codes else '秒达云请求失败，结果未确认，可能已计费',
                       pause=code in pause_codes)
    data = body.get('data')
    if not isinstance(data, list) or len(data) != 1 or not isinstance(data[0], dict):
        return Outcome(code=code, request_id=request_id, reason='秒达云返回数量异常，结果未确认，可能已计费')
    item = data[0]
    returned_phone = str(item.get('phone') or item.get('phoneNumber') or '')
    status_value = item.get('status')
    if returned_phone != requested_phone:
        return Outcome(code=code, request_id=request_id, reason='秒达云返回号码不一致，结果未确认，可能已计费')
    if type(status_value) is not int or status_value not in MIAODAYUN_STATUSES:
        return Outcome(code=code, request_id=request_id, reason='秒达云返回状态无法识别，结果未确认，可能已计费', pause=True)
    return Outcome(MIAODAYUN_STATUSES[status_value], code or '0', request_id, charge='billed')


class AliyunProvider:
    def query(self, phone, attempt_id=''):
        if not aliyun_configured():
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
            failure = transport_failure(exc, 'ALIYUN')
            if failure is not None:
                return failure
            data = getattr(exc, 'data', {})
            data = data if isinstance(data, dict) else {}
            return parse_response({'Code':getattr(exc,'code','') or data.get('Code'),
                                   'RequestId':data.get('RequestId') or data.get('requestId')})


class MiaodayunProvider:
    def query(self, phone, attempt_id=''):
        if not miaodayun_configured():
            return Outcome(reason='秒达云配置缺失或正式地址不是 HTTPS', charge='free', pause=True)
        base_url = os.environ['MIAODAYUN_BASE_URL'].strip().rstrip('/')
        path = base_url if base_url.endswith('/api/open/blank/check') else base_url + '/api/open/blank/check'
        payload = json.dumps({'appId': os.environ['MIAODAYUN_APP_ID'],
                              'signature': os.environ['MIAODAYUN_APP_KEY'],
                              'phoneList': [phone]}, separators=(',', ':')).encode()
        request = urllib.request.Request(path, data=payload, method='POST', headers={
            'Content-Type': 'application/json', 'Accept': 'application/json', 'X-Request-ID': attempt_id,
        })
        timeout = max(1.0, min(60.0, float(os.getenv('MIAODAYUN_TIMEOUT_SECONDS', '25'))))
        class NoRedirect(urllib.request.HTTPRedirectHandler):
            def redirect_request(self, req, fp, code, msg, headers, newurl):
                return None
        try:
            with urllib.request.build_opener(NoRedirect).open(request, timeout=timeout) as response:
                if response.status < 200 or response.status >= 300:
                    return Outcome(code=f'HTTP_{response.status}', reason='秒达云 HTTP 请求失败，结果未确认，可能已计费')
                body = json.loads(response.read(1024 * 1024))
                return parse_miaodayun_response(body, phone)
        except urllib.error.HTTPError as exc:
            return Outcome(code=f'HTTP_{exc.code}', reason='秒达云 HTTP 请求失败，结果未确认，可能已计费')
        except (json.JSONDecodeError, UnicodeError):
            return Outcome(reason='秒达云响应无法解析，结果未确认，可能已计费')
        except Exception as exc:
            return transport_failure(exc, 'MIAODAYUN') or Outcome(reason='秒达云连接或响应异常，结果未确认，可能已计费')


def provider_client(provider):
    if provider == 'ALIYUN':
        return AliyunProvider()
    if provider == 'MIAODAYUN':
        return MiaodayunProvider()
    raise ValueError('未知号码检测服务商')
