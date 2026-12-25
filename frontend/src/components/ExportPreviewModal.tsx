import React, { useEffect, useMemo, useRef, useState } from 'react';
import { Alert, Button, Checkbox, Modal, Radio, Segmented, Spin, Tag, message } from 'antd';
import { CheckCircle2, Download, FileSpreadsheet, ShieldCheck } from 'lucide-react';
import { api, buildFilterParams, downloadExportFile } from '../api/client';
import type { LeadFilters } from '../types/radar';

export type ExportPresetMode = 'priority' | 'review_all' | 'current';

interface ExportPreviewModalProps {
  open: boolean;
  initialMode: ExportPresetMode;
  filters: LeadFilters;
  blindMode: boolean;
  onClose: () => void;
  onExported: () => void;
}

interface ExportPreviewData {
  total: number;
  blind: boolean;
  will_mark_exported: boolean;
  grade_counts?: Record<string, number>;
  dm_counts: { open: number; unknown: number; restricted: number };
  platform_counts: Record<string, number>;
  exported_counts: { unexported: number; exported: number };
  filter_summary: string[];
  ip_scope: { only_target_province: boolean; province: string };
}

export const ExportPreviewModal: React.FC<ExportPreviewModalProps> = ({
  open,
  initialMode,
  filters,
  blindMode,
  onClose,
  onExported,
}) => {
  const [mode, setMode] = useState<ExportPresetMode>(initialMode);
  const [dmScope, setDmScope] = useState<'exclude_restricted' | 'open_only'>('exclude_restricted');
  const [markExported, setMarkExported] = useState<boolean>(true);
  const [preview, setPreview] = useState<ExportPreviewData | null>(null);
  const [loading, setLoading] = useState(false);
  const [downloading, setDownloading] = useState<'xlsx' | 'csv' | ''>('');
  const reqIdRef = useRef(0);

  useEffect(() => {
    if (open) {
      setMode(initialMode);
      setDmScope('exclude_restricted');
      setMarkExported(initialMode === 'review_all' ? false : !blindMode);
    }
  }, [open, initialMode, blindMode]);

  const handleModeChange = (next: ExportPresetMode) => {
    setMode(next);
    if (next === 'review_all') {
      setMarkExported(false);
    } else {
      setMarkExported(!blindMode);
    }
  };

  const queryString = useMemo(() => {
    if (mode === 'priority') {
      const p = new URLSearchParams();
      if (!blindMode) {
        p.set('grade', 'S,A');
        p.set('hide_noise', '1');
        p.set('hide_creator', '1');
        p.set('hide_mismatch', '1');
      } else {
        p.set('blind', '1');
      }
      p.set('status', 'new');
      p.set('export_status', 'unexported');
      if (dmScope === 'open_only') {
        p.set('dm_status', 'open');
      } else {
        p.set('hide_dm_restricted', '1');
      }
      p.set('mark_exported', markExported ? '1' : '0');
      return p.toString();
    }
    if (mode === 'review_all') {
      const p = new URLSearchParams();
      if (blindMode) p.set('blind', '1');
      p.set('mark_exported', markExported ? '1' : '0');
      return p.toString();
    }
    const p = buildFilterParams(filters, blindMode, {
      mark_exported: markExported ? '1' : '0',
    });
    p.delete('deleted');
    return p.toString();
  }, [mode, dmScope, markExported, filters, blindMode]);

  useEffect(() => {
    if (!open) return;
    const reqId = ++reqIdRef.current;
    setLoading(true);
    api<ExportPreviewData>(`/api/leads/export/preview?${queryString}`)
      .then((res) => {
        if (reqId === reqIdRef.current) {
          setPreview(res);
        }
      })
      .catch((err: any) => {
        if (reqId === reqIdRef.current) {
          setPreview(null);
          message.error(err?.message || '预览导出范围失败');
        }
      })
      .finally(() => {
        if (reqId === reqIdRef.current) {
          setLoading(false);
        }
      });
  }, [open, queryString]);

  const handleDownload = async (fmt: 'xlsx' | 'csv') => {
    if (!preview || preview.total <= 0) {
      message.warning('当前导出范围内暂无线索');
      return;
    }
    setDownloading(fmt);
    try {
      const url = fmt === 'xlsx' ? `/api/leads/export.xlsx?${queryString}` : `/api/leads/export?${queryString}`;
      const prefix = mode === 'priority' ? '优先跟进名单' : mode === 'review_all' ? '全部复核名单' : '当前筛选线索';
      const { filename } = await downloadExportFile(url, `${prefix}.${fmt}`);
      message.success(`已导出 ${preview.total} 条线索：${filename}`);
      onExported();
      onClose();
    } catch (err: any) {
      message.error(err?.message || '导出失败');
    } finally {
      setDownloading('');
    }
  };

  const dm = preview?.dm_counts || { open: 0, unknown: 0, restricted: 0 };
  const gc = preview?.grade_counts || {};

  return (
    <Modal
      open={open}
      onCancel={onClose}
      title="导出招生名单（下载前确认）"
      width={620}
      footer={
        <div className="flex items-center justify-between">
          <Button onClick={onClose}>取消</Button>
          <div className="flex items-center gap-2">
            <Button
              icon={<Download className="w-3.5 h-3.5" />}
              loading={downloading === 'csv'}
              disabled={loading || !preview || preview.total === 0}
              onClick={() => handleDownload('csv')}
            >
              下载 CSV
            </Button>
            <Button
              type="primary"
              icon={<FileSpreadsheet className="w-3.5 h-3.5" />}
              loading={downloading === 'xlsx'}
              disabled={loading || !preview || preview.total === 0}
              onClick={() => handleDownload('xlsx')}
            >
              下载 Excel (.xlsx)
            </Button>
          </div>
        </div>
      }
    >
      <div className="space-y-4">
        <Segmented
          block
          value={mode}
          onChange={(v) => handleModeChange(v as ExportPresetMode)}
          options={[
            { label: '优先跟进导出', value: 'priority' },
            { label: '全部复核导出', value: 'review_all' },
            { label: '按当前筛选导出', value: 'current' },
          ]}
        />

        {mode === 'priority' && (
          <div className="rounded-xl bg-[#f5f8fd] border border-[#dce7f7] p-3.5 space-y-2.5">
            <div className="text-[12.5px] font-semibold text-navy-900 flex items-center gap-1.5">
              <ShieldCheck className="w-4 h-4 text-[#0071e3]" />
              <span>默认口径：S/A 高意向 · 待跟进 · 未导出 · 自动排除水评/机构号/排斥民办与关私信</span>
            </div>
            <div className="flex flex-wrap items-center gap-2 text-[12px] text-slate-600">
              <span>私信范围：</span>
              <Radio.Group
                size="small"
                value={dmScope}
                onChange={(e) => setDmScope(e.target.value)}
                options={[
                  { value: 'exclude_restricted', label: '排除已确认关私信（含「确认可私信」与「未检测」）' },
                  { value: 'open_only', label: '仅导出「确认可私信」' },
                ]}
              />
            </div>
          </div>
        )}

        {mode === 'review_all' && (
          <Alert
            type="info"
            showIcon
            message="全部复核导出包含当前属地范围内全部在库线索（含低意向与水评），默认不改动「已导出/未导出」状态，方便老师人工复核或抽检。"
          />
        )}

        <Spin spinning={loading}>
          {preview && (
            <div className="rounded-xl border border-slate-200 bg-white p-4 space-y-3">
              <div className="flex flex-wrap items-baseline justify-between gap-2 border-b border-slate-100 pb-3">
                <div>
                  <div className="text-[12px] text-slate-500">本次将导出总人数</div>
                  <div className="text-[26px] font-bold text-[#1d1d1f] tabular-nums leading-tight mt-0.5">
                    {preview.total} <span className="text-[13px] font-normal text-slate-500">人</span>
                  </div>
                </div>
                <div className="text-right text-[12px] text-slate-500 space-y-0.5 tabular-nums">
                  <div>
                    抖音 <strong className="text-slate-800">{preview.platform_counts?.douyin || 0}</strong> · 小红书{' '}
                    <strong className="text-slate-800">{preview.platform_counts?.xiaohongshu || 0}</strong>
                  </div>
                  <div>
                    属地范围：
                    {preview.ip_scope?.only_target_province
                      ? `仅${preview.ip_scope.province}`
                      : '不限属地'}
                  </div>
                </div>
              </div>

              {!preview.blind && preview.grade_counts && (
                <div className="flex flex-wrap items-center gap-2 text-[12.5px] tabular-nums">
                  <span className="text-slate-500">各等级人数：</span>
                  {(gc.S || 0) > 0 && <Tag color="purple">S 极高意向 {gc.S}</Tag>}
                  <Tag color="blue">A 高意向 {gc.A || 0}</Tag>
                  <Tag color="default">B 可培育 {gc.B || 0}</Tag>
                  <Tag>C 低意向 {gc.C || 0}</Tag>
                </div>
              )}

              <div className="flex flex-wrap items-center gap-2 text-[12.5px] tabular-nums">
                <span className="text-slate-500">私信状态分布：</span>
                <Tag color="green">确认可私信 {dm.open}</Tag>
                <Tag color="default">未检测 {dm.unknown}</Tag>
                <Tag color={dm.restricted > 0 ? 'red' : 'default'}>关私信/受限 {dm.restricted}</Tag>
              </div>

              {dm.unknown > 0 && (
                <div className="text-[11.5px] text-amber-700 bg-amber-50/80 border border-amber-200/70 rounded-lg px-3 py-1.5">
                  提示：本次名单中有 <strong>{dm.unknown}</strong> 人私信状态为「未检测」（不等于已确认可私信），表格「私信状态」列已单独标注。
                </div>
              )}

              <div className="space-y-1">
                <div className="text-[12px] text-slate-500">当前生效筛选范围：</div>
                <div className="flex flex-wrap gap-1.5">
                  {preview.filter_summary.length > 0 ? (
                    preview.filter_summary.map((tag) => (
                      <Tag key={tag} className="!m-0 !text-[11.5px]">{tag}</Tag>
                    ))
                  ) : (
                    <Tag className="!m-0 !text-[11.5px]">当前属地范围内全部在库线索</Tag>
                  )}
                </div>
              </div>

              <div className="pt-2 border-t border-slate-100 flex items-center justify-between gap-3">
                <Checkbox checked={markExported} onChange={(e) => setMarkExported(e.target.checked)}>
                  <span className="text-[12.5px]">
                    下载后将这些线索标记为「已导出」（未导出 {preview.exported_counts.unexported} · 曾导出 {preview.exported_counts.exported}）
                  </span>
                </Checkbox>
              </div>

              <div className="text-[11.5px] text-slate-500 flex items-center gap-1.5">
                <CheckCircle2 className="w-3.5 h-3.5 text-emerald-600 shrink-0" />
                <span>导出文件末尾包含稳定「线索ID」列，跟进完后可直接在「数据导入 → 回填跟进结果」上传回填。</span>
              </div>
            </div>
          )}
        </Spin>
      </div>
    </Modal>
  );
};
