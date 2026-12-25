import React, { useEffect, useRef, useState } from 'react';
import {
  Button,
  Checkbox,
  Divider,
  Input,
  InputNumber,
  Modal,
  Popconfirm,
  Select,
  Space,
  Switch,
  Table,
  Tag,
  message,
} from 'antd';
import {
  Check,
  Copy,
  Database,
  Download,
  ExternalLink,
  RefreshCw,
  RotateCcw,
  ShieldCheck,
  Sparkles,
  Terminal,
  Trash2,
  Upload,
} from 'lucide-react';
import {
  api,
  copyText,
  downloadExportFile,
  fmtDateTime,
  resizeLogoFileToDataUrl,
} from '../api/client';
import { SchoolCrest } from '../components/SchoolCrest';
import type { OverviewData, SettingsData, SystemInfo } from '../types/radar';

interface SettingsViewProps {
  overview: OverviewData | null;
  system: SystemInfo | null;
  onSettingsSaved: () => void;
  onReloadSystem: () => void;
}

export const SettingsView: React.FC<SettingsViewProps> = ({
  overview,
  system,
  onSettingsSaved,
  onReloadSystem,
}) => {
  const [form, setForm] = useState<Partial<SettingsData>>({});
  const [dirty, setDirty] = useState(false);
  const [saving, setSaving] = useState(false);
  const [includeUnknownCleanup, setIncludeUnknownCleanup] = useState(false);
  const [busyAction, setBusyAction] = useState('');
  const [restorePreview, setRestorePreview] = useState<any>(null);
  const [restoreFileBytes, setRestoreFileBytes] = useState<ArrayBuffer | null>(null);
  const [restoreFileName, setRestoreFileName] = useState('');
  const [restoreModalOpen, setRestoreModalOpen] = useState(false);
  const logoInputRef = useRef<HTMLInputElement | null>(null);
  const restoreInputRef = useRef<HTMLInputElement | null>(null);

  useEffect(() => {
    if (overview?.settings && !dirty) {
      setForm({ ...overview.settings });
    }
  }, [overview?.settings, dirty]);

  const setField = (k: keyof SettingsData, v: any) => {
    setDirty(true);
    setForm((prev) => ({ ...prev, [k]: v }));
  };

  const handleSaveSettings = async () => {
    setSaving(true);
    try {
      await api('/api/settings', {
        method: 'PATCH',
        body: JSON.stringify({
          target_year: Number(form.target_year || 2027),
          province: form.province || '湖南',
          only_target_province: Boolean(Number(form.only_target_province ?? 1)),
          auto_complete_douyin_id: Boolean(Number(form.auto_complete_douyin_id ?? 0)),
          xhs_site_edition: form.xhs_site_edition === 'global' ? 'global' : 'cn',
          xhs_allow_text_region_fallback: Boolean(Number(form.xhs_allow_text_region_fallback ?? 1)),
          grade_a: Number(form.grade_a ?? 50),
          grade_b: Number(form.grade_b ?? 25),
          max_videos_per_keyword: Number(form.max_videos_per_keyword ?? 12),
          max_comments_per_video: Number(form.max_comments_per_video ?? 80),
          delay_min: Number(form.delay_min ?? 2),
          delay_max: Number(form.delay_max ?? 4),
          keep_days: Number(form.keep_days ?? 90),
          target_school_name: form.target_school_name || '',
          target_school_city: form.target_school_city || '',
          target_school_aliases: form.target_school_aliases || '',
          target_school_core_cities: form.target_school_core_cities || '',
          target_school_majors: form.target_school_majors || '',
          target_school_competitors: form.target_school_competitors || '',
          target_school_excluded_majors: form.target_school_excluded_majors || '',
        }),
      });
      setDirty(false);
      message.success('设置已保存，并已同步重算全库线索适配度');
      onSettingsSaved();
      onReloadSystem();
    } catch (err: any) {
      message.error(err?.message || '保存设置失败');
    } finally {
      setSaving(false);
    }
  };

  const handleUploadLogo = async (file?: File) => {
    if (!file) return;
    try {
      const dataUrl = await resizeLogoFileToDataUrl(file);
      await api('/api/settings', {
        method: 'PATCH',
        body: JSON.stringify({ target_school_logo: dataUrl }),
      });
      setForm((prev) => ({ ...prev, target_school_logo: dataUrl }));
      message.success('校徽已上传并同步更新至侧边栏');
      onSettingsSaved();
    } catch (err: any) {
      message.error(err?.message || '上传校徽失败');
    }
  };

  const handleResetLogo = async () => {
    try {
      await api('/api/settings', {
        method: 'PATCH',
        body: JSON.stringify({ target_school_logo: '' }),
      });
      setForm((prev) => ({ ...prev, target_school_logo: '' }));
      message.success('已恢复内置学院徽标');
      onSettingsSaved();
    } catch (err: any) {
      message.error(err?.message || '恢复默认徽标失败');
    }
  };

  const handleSqliteFullBackup = async () => {
    setBusyAction('sqlite_backup');
    try {
      const { filename } = await downloadExportFile('/api/system/backup', '单招线索雷达_全库备份.db');
      message.success(`全库 SQLite 完整备份已下载：${filename}`);
    } catch (err: any) {
      message.error(err?.message || '全库备份失败');
    } finally {
      setBusyAction('');
    }
  };

  const handleSelectRestoreFile = async (file?: File) => {
    if (!file) return;
    setBusyAction('sqlite_restore_preview');
    try {
      const buf = await file.arrayBuffer();
      const resp = await fetch('/api/system/restore?preview=1', {
        method: 'POST',
        headers: { 'Content-Type': 'application/octet-stream' },
        body: buf,
      });
      const data = await resp.json();
      if (!resp.ok || data?.ok === false) {
        throw new Error(data?.error || '备份文件校验失败');
      }
      setRestoreFileBytes(buf);
      setRestoreFileName(file.name);
      setRestorePreview(data);
      setRestoreModalOpen(true);
    } catch (err: any) {
      message.error(err?.message || '读取备份文件失败');
    } finally {
      setBusyAction('');
      if (restoreInputRef.current) restoreInputRef.current.value = '';
    }
  };

  const handleConfirmRestore = async () => {
    if (!restoreFileBytes) return;
    setBusyAction('sqlite_restore_apply');
    try {
      const resp = await fetch('/api/system/restore', {
        method: 'POST',
        headers: { 'Content-Type': 'application/octet-stream' },
        body: restoreFileBytes,
      });
      const data = await resp.json();
      if (!resp.ok || data?.ok === false) {
        throw new Error(data?.error || '恢复全库失败');
      }
      message.success(
        `全库恢复完成（完整性 ${data.integrity}，当前库已自动留存回滚快照：${data.safety_backup_name}）`,
        6,
      );
      setRestoreModalOpen(false);
      setRestorePreview(null);
      setRestoreFileBytes(null);
      setDirty(false);
      onSettingsSaved();
      onReloadSystem();
    } catch (err: any) {
      message.error(err?.message || '恢复全库失败');
    } finally {
      setBusyAction('');
    }
  };

  const handleScopeLeadsExport = async (fmt: 'xlsx' | 'csv') => {
    setBusyAction(`export_${fmt}`);
    try {
      const url = fmt === 'xlsx' ? '/api/leads/export.xlsx?mark_exported=0' : '/api/leads/export?mark_exported=0';
      const { filename } = await downloadExportFile(url, `单招线索_当前范围.${fmt}`);
      message.success(`当前范围线索已导出（不改变批次导出状态）：${filename}`);
    } catch (err: any) {
      message.error(err?.message || '导出失败');
    } finally {
      setBusyAction('');
    }
  };

  const handleRescoreAll = async () => {
    setBusyAction('rescore');
    try {
      const res = await api<{ rescored?: number }>('/api/leads/rescore', { method: 'POST' });
      message.success(`已重算 ${res.rescored ?? 0} 条线索评分与分类`);
      onSettingsSaved();
    } catch (err: any) {
      message.error(err?.message || '重算失败');
    } finally {
      setBusyAction('');
    }
  };

  const handleCleanupExpired = async () => {
    setBusyAction('cleanup');
    try {
      const preview = await api<any>('/api/leads/cleanup-preview', {
        method: 'POST',
        body: JSON.stringify({ include_unknown_active: includeUnknownCleanup }),
      });
      const count = preview.deleted ?? preview.would_delete ?? preview.count ?? 0;
      const protectedCnt = preview.annotated_protected_count ?? 0;
      Modal.confirm({
        title: '确认清理过期低意向线索？',
        content: `预计清理 ${count} 条超期 C 类无备注线索（另有 ${protectedCnt} 条已人工标注线索受保护，绝不删除）。`,
        okText: '确认清理',
        okButtonProps: { danger: true },
        onOk: async () => {
          const res = await api<any>('/api/leads/cleanup', {
            method: 'POST',
            body: JSON.stringify({ include_unknown_active: includeUnknownCleanup }),
          });
          message.success(`已清理 ${res.deleted ?? 0} 条过期线索`);
          onSettingsSaved();
        },
      });
    } catch (err: any) {
      message.error(err?.message || '预检清理失败');
    } finally {
      setBusyAction('');
    }
  };

  const handleSimplePost = async (path: string, okMsg: string, key: string) => {
    setBusyAction(key);
    try {
      await api(path, { method: 'POST' });
      message.success(okMsg);
      onSettingsSaved();
      onReloadSystem();
    } catch (err: any) {
      message.error(err?.message || '操作失败');
    } finally {
      setBusyAction('');
    }
  };

  const provinces = overview?.meta?.provinces || ['湖南', '湖北', '广东', '江西', '广西', '四川', '河南', '江苏', '浙江', '山东'];

  return (
    <div id="view-settings" className="grid grid-cols-1 xl:grid-cols-3 gap-5">
      {/* Left 2 cols: Scoring Rules + Target School Profile + Logo Upload */}
      <div className="xl:col-span-2 bg-white rounded-xl border border-[#e4eaf3] shadow-sm p-5 space-y-5">
        <div>
          <h2 className="m-0 text-[15.5px] font-bold text-navy-900">目标院校档案与校徽设置</h2>
          <p className="m-0 mt-0.5 text-[12.5px] text-slate-500">
            用于自动识别「本校直询」「对口专业群/低分保底高匹配」「同城竞品溢出」与「排斥民办慎跟」；保存后自动重算全库适配度。
          </p>
        </div>

        {/* School Logo Uploader */}
        <div className="p-4 rounded-xl bg-[#f8fafd] border border-[#dce6f4] flex flex-wrap items-center gap-4">
          <SchoolCrest logoUrl={form.target_school_logo} size={56} />
          <div className="flex-1 min-w-[200px]">
            <div className="text-[13.5px] font-semibold text-navy-900">学校官方校徽</div>
            <div className="text-[12px] text-slate-500 mt-0.5">
              支持 PNG / JPG / WebP / SVG，上传后自动缩放本地保存，并立即显示在左侧导航校徽位。
            </div>
            <div className="mt-2.5 flex flex-wrap items-center gap-2">
              <input
                ref={logoInputRef}
                type="file"
                accept=".png,.jpg,.jpeg,.webp,.svg,image/png,image/jpeg,image/webp,image/svg+xml"
                className="hidden"
                onChange={(e) => handleUploadLogo(e.target.files?.[0])}
              />
              <Button size="small" type="primary" ghost icon={<Upload className="w-3.5 h-3.5" />} onClick={() => logoInputRef.current?.click()}>
                上传真实校徽
              </Button>
              {form.target_school_logo && (
                <Button size="small" onClick={handleResetLogo}>
                  恢复默认徽标
                </Button>
              )}
            </div>
          </div>
        </div>

        <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
          <div>
            <div className="text-[12.5px] font-medium text-slate-700 mb-1">目标院校全称</div>
            <Input value={form.target_school_name || ''} onChange={(e) => setField('target_school_name', e.target.value)} />
          </div>
          <div>
            <div className="text-[12.5px] font-medium text-slate-700 mb-1">所在城市</div>
            <Input value={form.target_school_city || ''} onChange={(e) => setField('target_school_city', e.target.value)} />
          </div>
          <div className="md:col-span-2">
            <div className="text-[12.5px] font-medium text-slate-700 mb-1">校名简称与校区别名（逗号分隔）</div>
            <Input value={form.target_school_aliases || ''} onChange={(e) => setField('target_school_aliases', e.target.value)} />
          </div>
          <div className="md:col-span-2">
            <div className="text-[12.5px] font-medium text-slate-700 mb-1">核心招生城市圈（逗号分隔）</div>
            <Input value={form.target_school_core_cities || ''} onChange={(e) => setField('target_school_core_cities', e.target.value)} />
          </div>
          <div className="md:col-span-2">
            <div className="text-[12.5px] font-medium text-slate-700 mb-1">主推专业群 / 对口专业（逗号分隔）</div>
            <Input.TextArea rows={2} value={form.target_school_majors || ''} onChange={(e) => setField('target_school_majors', e.target.value)} />
          </div>
          <div className="md:col-span-2">
            <div className="text-[12.5px] font-medium text-slate-700 mb-1">同城/同专业竞品溢出校（逗号分隔）</div>
            <Input.TextArea rows={2} value={form.target_school_competitors || ''} onChange={(e) => setField('target_school_competitors', e.target.value)} />
          </div>
          <div className="md:col-span-2">
            <div className="text-[12.5px] font-medium text-slate-700 mb-1">本校未设 / 慎跟专业（逗号分隔）</div>
            <Input value={form.target_school_excluded_majors || ''} onChange={(e) => setField('target_school_excluded_majors', e.target.value)} />
          </div>
        </div>

        <Divider className="!my-2" />

        <div>
          <h3 className="m-0 text-[15px] font-bold text-navy-900">采集与线索识别参数</h3>
        </div>

        <div className="grid grid-cols-2 md:grid-cols-4 gap-3.5">
          <div>
            <div className="text-[12px] text-slate-600 mb-1">目标升学年份</div>
            <InputNumber min={2020} max={2100} className="w-full" value={Number(form.target_year || 2027)} onChange={(v) => setField('target_year', v)} />
          </div>
          <div>
            <div className="text-[12px] text-slate-600 mb-1">重点省份</div>
            <Select className="w-full" value={form.province || '湖南'} onChange={(v) => setField('province', v)} options={provinces.map((p) => ({ value: p, label: p }))} />
          </div>
          <div>
            <div className="text-[12px] text-slate-600 mb-1">每词默认视频数</div>
            <InputNumber min={1} max={200} className="w-full" value={Number(form.max_videos_per_keyword || 12)} onChange={(v) => setField('max_videos_per_keyword', v)} />
          </div>
          <div>
            <div className="text-[12px] text-slate-600 mb-1">每视频评论上限</div>
            <InputNumber min={1} max={500} className="w-full" value={Number(form.max_comments_per_video || 80)} onChange={(v) => setField('max_comments_per_video', v)} />
          </div>
          <div>
            <div className="text-[12px] text-slate-600 mb-1">v3 A类阈值</div>
            <InputNumber min={0} max={100} className="w-full" value={Number(form.grade_a ?? 50)} onChange={(v) => setField('grade_a', v)} />
          </div>
          <div>
            <div className="text-[12px] text-slate-600 mb-1">v3 B类阈值</div>
            <InputNumber min={0} max={100} className="w-full" value={Number(form.grade_b ?? 25)} onChange={(v) => setField('grade_b', v)} />
          </div>
          <div>
            <div className="text-[12px] text-slate-600 mb-1">最小间隔 (秒)</div>
            <InputNumber min={0.5} max={30} step={0.1} className="w-full" value={Number(form.delay_min ?? 2)} onChange={(v) => setField('delay_min', v)} />
          </div>
          <div>
            <div className="text-[12px] text-slate-600 mb-1">数据保留天数</div>
            <InputNumber min={1} max={3650} className="w-full" value={Number(form.keep_days ?? 90)} onChange={(v) => setField('keep_days', v)} />
          </div>
        </div>

        <div className="space-y-2.5 pt-1">
          <div className="flex items-center justify-between p-3 rounded-lg bg-[#f8fafd] border border-slate-100">
            <div>
              <div className="text-[13px] font-semibold text-navy-900">只保留 IP 属地为「{form.province || '湖南'}」的真实评论（不做跨省）</div>
              <div className="text-[12px] text-slate-500">开启后为全局强制限制（单次采集任务不可关闭）：外省或无属地真实评论不入库，列表、统计与导出也仅展示本省线索（历史外省线索隐藏不删除）。</div>
            </div>
            <Switch checked={Boolean(Number(form.only_target_province ?? 1))} onChange={(v) => setField('only_target_province', v ? 1 : 0)} />
          </div>

          <div className="flex items-center justify-between p-3 rounded-lg bg-[#f8fafd] border border-slate-100">
            <div>
              <div className="text-[13px] font-semibold text-navy-900">采集结束后自动补全缺失的公开抖音号</div>
              <div className="text-[12px] text-slate-500">仅对未获取的本省线索低频查询（优先高意向），遇验证码或登录失效自动暂停。</div>
            </div>
            <Switch checked={Boolean(Number(form.auto_complete_douyin_id ?? 0))} onChange={(v) => setField('auto_complete_douyin_id', v ? 1 : 0)} />
          </div>

          <div className="flex flex-wrap items-center justify-between gap-3 p-3 rounded-lg bg-[#f8fafd] border border-slate-100">
            <div>
              <div className="text-[13px] font-semibold text-navy-900">小红书默认站点版本</div>
              <div className="text-[12px] text-slate-500">国内同事使用默认「大陆版 xiaohongshu.com」；海外环境或 rednote 账号切换为「海外版 rednote.com」。</div>
            </div>
            <Select
              value={form.xhs_site_edition === 'global' ? 'global' : 'cn'}
              onChange={(v) => setField('xhs_site_edition', v)}
              style={{ width: 210 }}
              options={[
                { value: 'cn', label: '大陆版 (xiaohongshu.com)' },
                { value: 'global', label: '海外版 (rednote.com)' },
              ]}
            />
          </div>

          <div className="flex items-center justify-between p-3 rounded-lg bg-[#f8fafd] border border-slate-100">
            <div>
              <div className="text-[13px] font-semibold text-navy-900">小红书海外版缺 IP 属地时按湖南文本兜底</div>
              <div className="text-[12px] text-slate-500">海外版 rednote.com 会隐藏评论 IP 属地；开启后若笔记或评论明确提及「{form.province || '湖南'}」且非外省，仍可入池（大陆版与抖音始终严格校 IP）。</div>
            </div>
            <Switch checked={Boolean(Number(form.xhs_allow_text_region_fallback ?? 1))} onChange={(v) => setField('xhs_allow_text_region_fallback', v ? 1 : 0)} />
          </div>
        </div>

        <div className="flex justify-end pt-2">
          <Button type="primary" size="large" icon={<Check className="w-4 h-4" />} loading={saving} onClick={handleSaveSettings}>
            保存全部设置
          </Button>
        </div>
      </div>

      {/* Right Column: Data Management & Environment */}
      <div className="space-y-4">
        <div className="bg-white rounded-xl border border-[#e4eaf3] shadow-sm p-5 space-y-3">
          <div className="flex items-center gap-2">
            <Database className="w-4 h-4 text-[#0071e3]" />
            <h3 className="m-0 text-[15px] font-bold text-navy-900">全库完整备份与恢复（SQLite .db）</h3>
          </div>
          <p className="m-0 text-[12px] text-gray-500 leading-relaxed">
            使用 SQLite 在线备份导出完整数据库，包含<strong>线索、回收站、评论证据、跟进历史、人工标注、采集任务、关键词、评分版本与系统配置</strong>；恢复前会校验完整性并自动为当前库留存回滚快照。
          </p>
          <div className="space-y-2 pt-1">
            <Button
              block
              type="primary"
              icon={<Download className="w-4 h-4" />}
              loading={busyAction === 'sqlite_backup'}
              onClick={handleSqliteFullBackup}
            >
              下载全库完整备份 (.db)
            </Button>
            <input
              ref={restoreInputRef}
              type="file"
              accept=".db,.sqlite,.sqlite3,.bak"
              className="hidden"
              onChange={(e) => handleSelectRestoreFile(e.target.files?.[0])}
            />
            <Button
              block
              icon={<Upload className="w-4 h-4" />}
              loading={busyAction === 'sqlite_restore_preview'}
              onClick={() => restoreInputRef.current?.click()}
            >
              从 .db 备份恢复全库（先预览校验）
            </Button>
          </div>
        </div>

        <div className="bg-white rounded-xl border border-[#e4eaf3] shadow-sm p-5 space-y-3">
          <h3 className="m-0 text-[15px] font-bold text-navy-900">数据维护与当前范围线索导出</h3>
          <p className="m-0 text-[12px] text-gray-500">
            当前在库 {overview?.kpis?.total ?? 0} 条线索（回收站 {overview?.kpis?.trash_count ?? 0} 条）。下方表格导出仅含当前属地范围在库线索（不含评论证据/跟进历史/任务/配置），不改动导出状态。
          </p>
          <div className="space-y-2 pt-1">
            <Button block icon={<Download className="w-4 h-4" />} loading={busyAction === 'export_xlsx'} onClick={() => handleScopeLeadsExport('xlsx')}>
              导出当前范围线索 Excel (.xlsx)
            </Button>
            <Button block icon={<Download className="w-4 h-4" />} loading={busyAction === 'export_csv'} onClick={() => handleScopeLeadsExport('csv')}>
              导出当前范围线索 CSV
            </Button>
            <Button block icon={<Sparkles className="w-4 h-4" />} loading={busyAction === 'rescore'} onClick={handleRescoreAll}>
              重新计算全部评分与分类
            </Button>
            <Button block icon={<Trash2 className="w-4 h-4" />} loading={busyAction === 'cleanup'} onClick={handleCleanupExpired}>
              清理过期低意向线索
            </Button>
            <Checkbox checked={includeUnknownCleanup} onChange={(e) => setIncludeUnknownCleanup(e.target.checked)} className="text-[12px] text-gray-500">
              包含“活跃时间未知”的线索（按采集时间）
            </Checkbox>
            <Divider className="!my-2" />
            <Popconfirm title="确认永久清空回收站？" onConfirm={() => handleSimplePost('/api/leads/trash/empty', '已清空回收站', 'empty_trash')}>
              <Button block danger icon={<Trash2 className="w-4 h-4" />} loading={busyAction === 'empty_trash'}>
                清空回收站中的线索
              </Button>
            </Popconfirm>
            {(overview?.kpis?.demo || 0) > 0 && (
              <Popconfirm title="确认清空历史演示数据？真实线索不受影响" onConfirm={() => handleSimplePost('/api/demo/clear', '已清空历史演示数据', 'clear_demo')}>
                <Button block danger icon={<RotateCcw className="w-4 h-4" />} loading={busyAction === 'clear_demo'}>
                  清空历史演示数据 ({overview?.kpis?.demo})
                </Button>
              </Popconfirm>
            )}
          </div>
        </div>

        <Modal
          open={restoreModalOpen}
          onCancel={() => setRestoreModalOpen(false)}
          title="确认从 SQLite 备份恢复全库"
          width={560}
          okText="确认覆盖恢复"
          okButtonProps={{ danger: true, loading: busyAction === 'sqlite_restore_apply' }}
          onOk={handleConfirmRestore}
        >
          {restorePreview && (
            <div className="space-y-3">
              <div className="flex flex-wrap items-center justify-between gap-2 rounded-lg bg-emerald-50/70 border border-emerald-200 px-3 py-2 text-[12.5px] text-emerald-900">
                <span className="inline-flex items-center gap-1.5 font-medium">
                  <ShieldCheck className="w-4 h-4 text-emerald-600" />
                  备份文件：{restoreFileName}
                </span>
                <Tag color="success" className="!m-0">
                  完整性校验：{restorePreview.integrity} · {(Number(restorePreview.size_bytes || 0) / 1024).toFixed(1)} KB
                </Tag>
              </div>
              <p className="m-0 text-[12px] text-slate-600">
                恢复前系统会自动把当前数据库另存一份 <code>.pre-restore-*.bak</code> 安全快照到数据目录。请核对以下各表记录数：
              </p>
              <Table
                size="small"
                pagination={false}
                rowKey="table"
                dataSource={restorePreview.tables || []}
                columns={[
                  { title: '数据表', dataIndex: 'label' },
                  {
                    title: '备份文件条数',
                    dataIndex: 'backup_count',
                    align: 'right',
                    render: (v) => <strong className="tabular-nums text-[#0071e3]">{v}</strong>,
                  },
                  {
                    title: '当前库条数',
                    dataIndex: 'current_count',
                    align: 'right',
                    render: (v) => <span className="tabular-nums text-slate-500">{v}</span>,
                  },
                ]}
              />
            </div>
          )}
        </Modal>

        <div className="bg-white rounded-xl border border-[#e4eaf3] shadow-sm p-5 space-y-3">
          <h3 className="m-0 text-[15px] font-bold text-navy-900">本机采集环境</h3>
          <div className="space-y-2 text-[12.5px]">
            {[
              { k: '系统版本', v: system ? `v${system.version}` : '—' },
              { k: '运行环境', v: system ? `${system.platform} · Python ${system.python}` : '—' },
              {
                k: 'Playwright',
                v: system?.playwright_installed ? <Tag color="success" className="!m-0">已就绪</Tag> : <Tag color="error" className="!m-0">未安装</Tag>,
              },
              {
                k: '本机浏览器',
                v: system?.browser_found ? system.browser_name || 'Chrome' : <Tag color="warning" className="!m-0">未检测到</Tag>,
              },
              {
                k: '抖音登录态',
                v: system?.login_window_open ? (
                  <Tag color="processing" className="!m-0">登录窗口打开中…</Tag>
                ) : system?.chrome_cookies_exists ? (
                  <Tag color="success" className="!m-0">已登录 · {fmtDateTime(system.chrome_profile_updated_at)}</Tag>
                ) : (
                  <Tag color="warning" className="!m-0">未登录</Tag>
                ),
              },
              {
                k: '小红书登录态',
                v: system?.xhs_login_window_open ? (
                  <Tag color="processing" className="!m-0">登录窗口打开中…</Tag>
                ) : system?.xhs_cookies_exists ? (
                  <Tag color="success" className="!m-0">
                    已登录 ({system.xhs_site_edition === 'global' ? '海外版' : '大陆版'}) · {fmtDateTime(system.xhs_profile_updated_at)}
                  </Tag>
                ) : (
                  <Tag color="warning" className="!m-0">
                    未登录 ({system?.xhs_site_edition === 'global' ? '海外版' : '大陆版'})
                  </Tag>
                ),
              },
            ].map((row) => (
              <div key={row.k} className="flex items-center justify-between py-1.5 border-b border-slate-100 last:border-0">
                <span className="text-slate-500">{row.k}</span>
                <span className="font-medium text-navy-900">{row.v}</span>
              </div>
            ))}
          </div>
          <Button
            block
            type="primary"
            ghost
            icon={<ExternalLink className="w-4 h-4" />}
            loading={busyAction === 'login'}
            disabled={Boolean(system?.login_window_open)}
            onClick={() => handleSimplePost('/api/system/login', '已打开 Chrome 登录窗口，扫码后关闭窗口即自动保存', 'login')}
          >
            {system?.login_window_open ? '抖音登录窗口已打开…' : '一键打开 Chrome 登录抖音'}
          </Button>
          <Button
            block
            icon={<ExternalLink className="w-4 h-4" />}
            loading={busyAction === 'login_xhs'}
            disabled={Boolean(system?.xhs_login_window_open)}
            onClick={async () => {
              setBusyAction('login_xhs');
              try {
                const ed = form.xhs_site_edition === 'global' ? 'global' : 'cn';
                const res = await api<{ message?: string }>('/api/system/login', {
                  method: 'POST',
                  body: JSON.stringify({ platform: 'xiaohongshu', edition: ed }),
                });
                message.success(res.message || '已打开小红书 Chrome 登录窗口');
                onReloadSystem();
              } catch (err: any) {
                message.error(err?.message || '无法打开小红书登录窗口');
              } finally {
                setBusyAction('');
              }
            }}
          >
            {system?.xhs_login_window_open
              ? '小红书登录窗口已打开…'
              : `一键打开 Chrome 登录小红书（${form.xhs_site_edition === 'global' ? '海外版' : '大陆版'}）`}
          </Button>
          <div className="p-2.5 rounded-[10px] bg-[#1d1d1f] text-[#f5f5f7] text-[12px] flex items-center justify-between">
            <span className="inline-flex items-center gap-1.5 font-mono">
              <Terminal className="w-3.5 h-3.5 text-[#86868b]" />
              ./start.sh login / login-xhs
            </span>
            <Button
              size="small"
              type="text"
              className="!text-[#d2d2d7] hover:!text-white"
              icon={<Copy className="w-3 h-3" />}
              onClick={() => copyText('./start.sh login-xhs').then(() => message.success('已复制小红书登录命令'))}
            >
              复制
            </Button>
          </div>
        </div>
      </div>
    </div>
  );
};
