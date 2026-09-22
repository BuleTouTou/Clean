import * as generated from './generated/services/phoneDetection';
import type { ActionRequest, CalibrationCompleteRequest, CalibrationRequest, ManualSettlementRequest, SelectRequest, Settings, TaskView, VerificationRequest } from './generated/components';
export type { TaskView, RowView, SettingsView, ProviderSettingsView, ProviderSettings, SheetPreview, ActionRequest, LedgerEntry } from './generated/components';
export const labels: Record<string, string> = {
  NORMAL: '正常', NOT_EXIST: '空号', SHUTDOWN: '停机', POWER_OFF: '关机', SUSPECTED_POWER_OFF: '疑似关机',
  BUSY: '忙', SILENT: '沉默号', RISK: '风险号', SUSPECTED_EMPTY: '疑似空号', UNKNOWN: '未知', MISSING: '未填写', INCOMPLETE: '号码不完整', INVALID: '格式异常',
  UNSUPPORTED: '不支持检测', PENDING: '待检测', RUNNING: '检测中', FAILED: '检测失败',
};
export const states: Record<string, string> = { draft: '草稿', ready: '预检完成', queued: '排队中', running: '检测中',
  pausing: '暂停中', paused: '已暂停', cancelling: '取消中', cancelled: '已取消', completed: '已完成', partial: '部分完成', failed: '失败', expired: '已过期' };
export const money = (cents: number) => `¥${(cents / 100).toFixed(2)}`;
export const dateTime = (stamp: number) => new Date(stamp * 1000).toLocaleString('zh-CN', { timeZone: 'Asia/Shanghai' });
export function columnLetter(index: number): string {
  let value = '';
  while (index > 0) { index--; value = String.fromCharCode(65 + index % 26) + value; index = Math.floor(index / 26); }
  return value;
}
export function suggestedColumns(headers: string[]) {
  return headers.flatMap((name, i) => /业主.*(电话|手机|联系)|房东.*(电话|手机|联系)/.test(name) && !/经纪|维护|录入/.test(name) ? [i + 1] : []);
}
export const phoneApi = {
  settings: () => Promise.resolve(generated.phoneSettings({ cacheFor: 0 })),
  saveSettings: (data: Settings) => Promise.resolve(generated.phoneSaveSettings({ data })),
  recordVerification: (provider: 'ALIYUN' | 'MIAODAYUN', data: VerificationRequest) => Promise.resolve(generated.phoneRecordVerification({ pathParams: { provider }, data })),
  startCalibration: (provider: 'ALIYUN' | 'MIAODAYUN', data: CalibrationRequest) => Promise.resolve(generated.phoneStartCalibration({ pathParams: { provider }, data })),
  completeCalibration: (provider: 'ALIYUN' | 'MIAODAYUN', data: CalibrationCompleteRequest) => Promise.resolve(generated.phoneCompleteCalibration({ pathParams: { provider }, data })),
  cancelCalibration: (provider: 'ALIYUN' | 'MIAODAYUN', data: CalibrationRequest) => Promise.resolve(generated.phoneCancelCalibration({ pathParams: { provider }, data })),
  ledger: (provider: 'ALIYUN' | 'MIAODAYUN', page = 1) => Promise.resolve(generated.phoneCountLedger({ pathParams: { provider }, params: { page, pageSize: 50 }, cacheFor: 0 })),
  settleCountAttempt: (attemptId: string, data: ManualSettlementRequest) => Promise.resolve(generated.phoneSettleCountAttempt({ pathParams: { attempt_id: attemptId }, data })),
  history: (page: number, ownerId?: number, provider?: 'ALIYUN' | 'MIAODAYUN') => Promise.resolve(generated.phoneHistory({ params: { page, pageSize: 20, ownerId, provider }, cacheFor: 0 })),
  task: (id: string) => Promise.resolve(generated.phoneTask({ pathParams: { task_id: id }, cacheFor: 0 })),
  source: (id: string, sheet: string, headerRow: number) => Promise.resolve(generated.phoneSourcePreview({ pathParams: { task_id: id }, params: { sheet, headerRow }, cacheFor: 0 })),
  select: (id: string, data: SelectRequest) => Promise.resolve(generated.phonePrecheck({ pathParams: { task_id: id }, data })),
  action: (id: string, data: ActionRequest) => Promise.resolve(generated.phoneAction({ pathParams: { task_id: id }, data })),
  rows: (id: string, page: number, status: string) => Promise.resolve(generated.phoneRows({ pathParams: { task_id: id }, params: { page, pageSize: 50, status }, cacheFor: 0 })),
  export: (id: string) => Promise.resolve(generated.phoneExport({ pathParams: { task_id: id }, data: {} })),
  fromReport: (reportId: number, clientKey: string) => Promise.resolve(generated.phoneFromReport({ data: { reportId, clientKey } })),
  clone: (id: string, clientKey: string) => Promise.resolve(generated.phoneClone({ pathParams: { task_id: id }, data: { clientKey } })),
  async upload(file: File, clientKey: string): Promise<TaskView> {
    const data = new FormData(); data.append('file', file); data.append('clientKey', clientKey);
    const response = await fetch('/api/phone-detection', { method: 'POST', credentials: 'same-origin', body: data });
    const result = await response.json();
    if (!response.ok) throw new Error(result.error || '上传失败，请重试');
    return result as TaskView;
  },
};
