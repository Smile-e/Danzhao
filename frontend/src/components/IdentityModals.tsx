import React, { useEffect, useMemo, useRef, useState } from 'react';
import {
  Alert,
  Button,
  Modal,
  Progress,
  Radio,
  Select,
  Spin,
  Table,
  Tag,
  message,
} from 'antd';
import { Pause, Play, RefreshCw, RotateCcw, Square } from 'lucide-react';
import { api, buildFilterParams, buildFilterPayload, fmtDateTime } from '../api/client';
import type { LeadFilters } from '../types/radar';

interface IdentityProgressModalProps {
  open: boolean;
  blindMode: boolean;
  onClose: () => void;
  onOpenLead: (id: number) => void;
  onChanged: () => void;
}

export const IdentityProgressModal: React.FC<IdentityProgressModalProps> = ({
  open,
  blindMode,
  onClose,
  onOpenLead,
  onChanged,
}) => {
  const [scope, setScope] = useState<'current' | 'all'>('current');
  const [loading, setLoading] = useState(false);
  const [data, setData] = useState<any>(null);

  const load = async (targetScope = scope) => {
    setLoading(true);
    try {
      const qs = new URLSearchParams({ scope: targetScope, failed_limit: '25' });
      if (blindMode) qs.set('blind', '1');
      const res = await api(`/api/identity/progress?${qs.toString()}`);
      setData(res);
    } catch (err: any) {
      message.error(err?.message || '读取抖音号进度失败');
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    if (open) load(scope);
  }, [open, scope, blindMode]);

  const handleRecover = async () => {
    try {
      const res = await api<{ recovered: number }>('/api/identity/recover', { method: 'POST' });
      message.success(`已恢复 ${res.recovered || 0} 条异常中断的补全记录`);
      load();
      onChanged();
    } catch (err: any) {
      message.error(err?.message || '恢复失败');
    }
  };

  const summary = data?.summary || {};

  return (
    <Modal
      open={open}
      onCancel={onClose}
      title="公开抖音号获取进度与诊断"
      width={720}
      footer={[
        <Button key="refresh" icon={<RefreshCw className="w-3.5 h-3.5" />} onClick={() => load()}>
          刷新
        </Button>,
        <Button key="close" type="primary" onClick={onClose}>
          关闭
        </Button>,
      ]}
    >
      <Spin spinning={loading}>
        <div className="space-y-4">
          <div className="flex items-center justify-between">
            <Radio.Group
              value={scope}
              onChange={(e) => setScope(e.target.value)}
              optionType="button"
              buttonStyle="solid"
              size="small"
              options={[
                { label: data?.scope_label || '当前本省真实线索', value: 'current' },
                { label: '全库全部线索', value: 'all' },
              ]}
            />
            {data?.stale_pending_count > 0 && (
              <Button size="small" danger onClick={handleRecover}>
                恢复 {data.stale_pending_count} 条卡住的补全记录
              </Button>
            )}
          </div>

          <div className="grid grid-cols-5 gap-2.5 text-center tabular-nums">
            {[
              { label: '线索总数', val: summary.total || 0, cls: 'text-navy-900' },
              { label: '已获取', val: summary.completed || 0, cls: 'text-emerald-700' },
              { label: '未查询', val: summary.missing || 0, cls: 'text-slate-600' },
              { label: '查询中', val: summary.pending || 0, cls: 'text-blue-600' },
              { label: '补全失败', val: summary.failed || 0, cls: 'text-red-600' },
            ].map((item) => (
              <div key={item.label} className="bg-slate-50 border border-slate-200/70 rounded-lg py-2.5">
                <div className="text-[11.5px] text-slate-500">{item.label}</div>
                <div className={`text-[20px] font-bold mt-0.5 ${item.cls}`}>{item.val}</div>
              </div>
            ))}
          </div>

          <div>
            <div className="flex justify-between text-[12px] text-slate-500 mb-1">
              <span>已获取率</span>
              <span className="tabular-nums font-semibold text-navy-900">{summary.progress_pct || 0}%</span>
            </div>
            <Progress percent={Number(summary.progress_pct || 0)} strokeColor="#1e4d8c" showInfo={false} />
          </div>

          {(data?.failed_items || []).length > 0 && (
            <div>
              <div className="text-[13px] font-semibold text-navy-900 mb-2">最近补全失败记录</div>
              <Table
                size="small"
                rowKey="id"
                pagination={false}
                dataSource={data.failed_items}
                columns={[
                  {
                    title: '昵称',
                    dataIndex: 'nickname',
                    render: (v, r: any) => (
                      <Button type="link" size="small" className="!p-0" onClick={() => { onClose(); onOpenLead(r.id); }}>
                        {v}
                      </Button>
                    ),
                  },
                  { title: '失败原因', dataIndex: 'douyin_id_error', ellipsis: true },
                  { title: '检查时间', dataIndex: 'douyin_id_checked_at', width: 140, render: (v) => fmtDateTime(v) },
                ]}
              />
            </div>
          )}
        </div>
      </Spin>
    </Modal>
  );
};

interface BatchIdentityModalProps {
  open: boolean;
  blindMode: boolean;
  selectedIds: number[];
  filters: LeadFilters;
  initialScope?: 'filtered' | 'selected' | 'grade_a' | 'all_real';
  onClose: () => void;
  onJobChanged: () => void;
}

export const BatchIdentityModal: React.FC<BatchIdentityModalProps> = ({
  open,
  blindMode,
  selectedIds,
  filters,
  initialScope,
  onClose,
  onJobChanged,
}) => {
  const [scope, setScope] = useState<'filtered' | 'selected' | 'grade_a' | 'all_real'>(initialScope || 'filtered');
  const [preview, setPreview] = useState<any>(null);
  const [job, setJob] = useState<any>(null);
  const [loading, setLoading] = useState(false);
  const [acting, setActing] = useState(false);
  const previewReqIdRef = useRef(0);

  const isFilteredUnsupported = filters.deleted === '1' || filters.platform === 'xiaohongshu';
  const filterKey = useMemo(() => buildFilterParams(filters, blindMode).toString(), [filters, blindMode]);
  const selectedKey = useMemo(() => selectedIds.join(','), [selectedIds]);

  useEffect(() => {
    if (open) {
      const nextScope =
        initialScope === 'filtered' && isFilteredUnsupported
          ? 'all_real'
          : (initialScope || (isFilteredUnsupported ? 'all_real' : 'filtered'));
      setScope(nextScope);
      setPreview(null);
      previewReqIdRef.current += 1;
      loadBatchState();
    } else {
      setPreview(null);
      previewReqIdRef.current += 1;
    }
  }, [open, initialScope, isFilteredUnsupported]);

  useEffect(() => {
    // 切换范围、筛选条件、勾选集合或盲标模式时，立刻清空旧预览、释放按钮加载态并作废在途预览响应
    setPreview(null);
    setActing(false);
    previewReqIdRef.current += 1;
  }, [scope, filterKey, selectedKey, blindMode]);

  const loadBatchState = async () => {
    setLoading(true);
    try {
      const qs = blindMode ? '?blind=1' : '';
      const res = await api(`/api/identity/batch${qs}`);
      setJob(res.job || res.active_job || res.latest_job || null);
    } catch (err: any) {
      message.error(err?.message || '读取批量补全任务失败');
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    if (!open || !job || !['queued', 'running', 'pausing', 'stopping'].includes(job.status)) return;
    const timer = window.setInterval(loadBatchState, 2500);
    return () => window.clearInterval(timer);
  }, [open, job?.status]);

  const buildPayload = (signature?: string) => {
    const scopeTypeMap: Record<typeof scope, string> = {
      filtered: 'filters',
      selected: 'ids',
      grade_a: 'grade',
      all_real: 'all',
    };
    const payload: Record<string, any> = {
      scope_type: scopeTypeMap[scope],
      blind: blindMode,
    };
    if (signature) {
      payload.preview_signature = signature;
    }
    if (scope === 'selected') {
      payload.ids = selectedIds;
    } else if (scope === 'filtered') {
      payload.filters = buildFilterPayload(filters, blindMode);
    } else if (scope === 'grade_a') {
      payload.grade = 'S,A';
    }
    return payload;
  };

  const handlePreview = async () => {
    const reqId = ++previewReqIdRef.current;
    setPreview(null);
    setActing(true);
    try {
      const res = await api('/api/identity/batch/preview', {
        method: 'POST',
        body: JSON.stringify(buildPayload()),
      });
      if (reqId !== previewReqIdRef.current) {
        return null;
      }
      setPreview(res);
      return res;
    } catch (err: any) {
      if (reqId === previewReqIdRef.current) {
        message.error(err?.message || '预览失败');
      }
      return null;
    } finally {
      if (reqId === previewReqIdRef.current) {
        setActing(false);
      }
    }
  };

  const handleStart = async () => {
    const reqId = ++previewReqIdRef.current;
    setActing(true);
    try {
      let sig = preview?.preview_signature;
      if (!sig) {
        const pv = await api<any>('/api/identity/batch/preview', {
          method: 'POST',
          body: JSON.stringify(buildPayload()),
        });
        if (reqId !== previewReqIdRef.current) {
          return;
        }
        setPreview(pv);
        if (!pv?.eligible) {
          message.warning('当前范围内没有可补全的抖音线索（已获取、人工录入、小红书或私密/注销账号会自动跳过）');
          return;
        }
        sig = pv.preview_signature;
      }
      const res = await api<{ job: any }>('/api/identity/batch', {
        method: 'POST',
        body: JSON.stringify(buildPayload(sig)),
      });
      if (reqId !== previewReqIdRef.current) {
        return;
      }
      setJob(res.job);
      setPreview(null);
      message.success(`批量补全任务 #${res.job?.id} 已启动`);
      onJobChanged();
    } catch (err: any) {
      if (reqId === previewReqIdRef.current) {
        message.error(err?.message || '启动批量补全失败');
      }
    } finally {
      if (reqId === previewReqIdRef.current) {
        setActing(false);
      }
    }
  };

  const handleJobAction = async (action: 'pause' | 'resume' | 'stop' | 'retry') => {
    if (!job?.id) return;
    setActing(true);
    try {
      const res = await api<{ job: any }>(`/api/identity/batch/${job.id}/${action}`, { method: 'POST' });
      setJob(res.job);
      message.success('操作已执行');
      onJobChanged();
    } catch (err: any) {
      message.error(err?.message || '操作失败');
    } finally {
      setActing(false);
    }
  };

  const isRunning = job && ['queued', 'running', 'pausing', 'stopping'].includes(job.status);
  const s = job?.summary || {};
  const totalCount = Number(s.eligible ?? s.total ?? 0);
  const doneCount = Number(s.processed ?? 0);
  const failedTotal = Number(s.failed_total ?? s.failed ?? 0);
  const retryableCount = Number(s.retryable ?? failedTotal);
  const pct = typeof s.progress_pct === 'number'
    ? Math.round(s.progress_pct)
    : (totalCount > 0 ? Math.round((doneCount / totalCount) * 100) : 0);

  return (
    <Modal
      open={open}
      onCancel={onClose}
      title="批量补全公开抖音号"
      width={680}
      footer={null}
    >
      <Spin spinning={loading}>
        <div className="space-y-4">
          <Alert
            type="info"
            showIcon
            message="复用单一 Chrome 会话低频查询，遇登录失效或安全验证自动暂停保存断点；与真实采集、登录窗口严格互斥。"
          />

          {job && (
            <div className="bg-[#f8fafd] border border-[#dce6f4] rounded-xl p-4 space-y-3">
              <div className="flex items-center justify-between">
                <div className="flex items-center gap-2">
                  <span className="font-semibold text-navy-900">当前批次 #{job.id}</span>
                  <Tag color={isRunning ? 'processing' : job.status === 'completed' ? 'success' : 'warning'}>
                    {job.status_label || job.status}
                  </Tag>
                </div>
                <div className="flex items-center gap-1.5">
                  {isRunning && (
                    <>
                      <Button size="small" icon={<Pause className="w-3 h-3" />} loading={acting} onClick={() => handleJobAction('pause')}>
                        暂停
                      </Button>
                      <Button size="small" danger icon={<Square className="w-3 h-3" />} loading={acting} onClick={() => handleJobAction('stop')}>
                        停止
                      </Button>
                    </>
                  )}
                  {!isRunning && ['paused', 'interrupted'].includes(job.status) && (
                    <Button size="small" type="primary" icon={<Play className="w-3 h-3" />} loading={acting} onClick={() => handleJobAction('resume')}>
                      继续断点
                    </Button>
                  )}
                  {!isRunning && retryableCount > 0 && (
                    <Button size="small" icon={<RotateCcw className="w-3 h-3" />} loading={acting} onClick={() => handleJobAction('retry')}>
                      重试失败 ({retryableCount})
                    </Button>
                  )}
                </div>
              </div>
              <Progress percent={pct} strokeColor="#1e4d8c" />
              <div className="flex flex-wrap gap-3 text-[12px] text-slate-600 tabular-nums">
                <span>待补全：{totalCount}</span>
                <span>已完成：{doneCount}</span>
                <span className="text-emerald-700">成功：{s.succeeded || 0}</span>
                <span>跳过：{s.skipped || 0}</span>
                <span className="text-red-600">失败：{failedTotal}</span>
                <span>队列中：{s.pending || 0}</span>
              </div>
              {job.message && <div className="text-[12px] text-slate-500">{job.message}</div>}
            </div>
          )}

          {!isRunning && (
            <div className="bg-white border border-slate-200 rounded-xl p-4 space-y-3">
              <div className="font-semibold text-[13.5px] text-navy-900">新建批量补全（仅针对抖音真实线索）</div>
              <div className="grid grid-cols-1 gap-3">
                <div>
                  <div className="text-[12px] text-slate-500 mb-1">补全范围（自动按 S → A → B → C 优先排序）</div>
                  <Select
                    className="w-full"
                    value={scope}
                    onChange={(v) => { setScope(v); setPreview(null); }}
                    options={[
                      {
                        value: 'filtered',
                        label: isFilteredUnsupported
                          ? '当前筛选条件下的抖音线索（当前为小红书或回收站，不可用）'
                          : '当前筛选条件下的抖音线索',
                        disabled: isFilteredUnsupported,
                      },
                      { value: 'selected', label: `当前已勾选的线索（${selectedIds.length} 条）`, disabled: selectedIds.length === 0 },
                      ...(!blindMode ? [{ value: 'grade_a', label: '优先补全 S + A 核心高意向' }] : []),
                      { value: 'all_real', label: '全部未获取的本省真实抖音线索' },
                    ]}
                  />
                </div>
              </div>
              <div className="flex items-center justify-between pt-1">
                <span className="text-[12px] text-slate-500">已获取、人工录入、小红书及已确认私密/注销账号会自动跳过</span>
                <div className="flex items-center gap-2">
                  <Button loading={acting} onClick={handlePreview}>
                    预览待补全数量
                  </Button>
                  <Button type="primary" loading={acting} onClick={handleStart}>
                    开始批量补全
                  </Button>
                </div>
              </div>
              {preview && (
                <div className="text-[12.5px] bg-blue-50/70 border border-blue-200/70 text-navy-800 rounded-lg px-3 py-2 space-y-1">
                  <div>
                    候选共 <strong>{preview.total_candidates ?? 0}</strong> 条 · 可补全{' '}
                    <strong className="text-emerald-700">{preview.eligible ?? 0}</strong> 条
                    {preview.skipped ? ` · 自动跳过 ${preview.skipped} 条` : ''}
                  </div>
                  {preview.skip_reasons && Object.keys(preview.skip_reasons).length > 0 && (
                    <div className="text-[11.5px] text-slate-500">
                      跳过明细：
                      {Object.entries(preview.skip_reasons)
                        .map(([k, v]) => `${k} ${v}`)
                        .join(' · ')}
                    </div>
                  )}
                </div>
              )}
            </div>
          )}
        </div>
      </Spin>
    </Modal>
  );
};
