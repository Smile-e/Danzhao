import React, { useMemo, useState } from 'react';
import {
  Badge,
  Button,
  Checkbox,
  Dropdown,
  Input,
  Popconfirm,
  Select,
  Space,
  Switch,
  Table,
  Tag,
  Tooltip,
  message,
} from 'antd';
import type { ColumnsType } from 'antd/es/table';
import {
  Copy,
  Download,
  ExternalLink,
  FileSpreadsheet,
  Filter,
  MessageSquare,
  MessageSquareOff,
  Phone,
  RefreshCw,
  RotateCcw,
  Search,
  ShieldAlert,
  Sparkles,
  Trash2,
  TrendingUp,
  UserCheck,
  Users,
} from 'lucide-react';
import {
  ANNOTATION_LABELS,
  SCHOOL_FIT_META,
  STATUS_META,
  adaptXhsUrl,
  api,
  buildFilterParams,
  copyText,
  defaultFilters,
  downloadExportFile,
  fmtDateTime,
  fmtRelative,
} from '../api/client';
import type { LeadFilters, LeadItem, LeadStatusKey, OverviewData } from '../types/radar';
import { AnalyticsDeck } from '../components/AnalyticsDeck';
import { ExportPreviewModal, type ExportPresetMode } from '../components/ExportPreviewModal';
import { LeadDossierDrawer } from '../components/LeadDossierDrawer';
import { BatchIdentityModal, IdentityProgressModal } from '../components/IdentityModals';

interface LeadsViewProps {
  overview: OverviewData | null;
  leads: LeadItem[];
  total: number;
  page: number;
  loading: boolean;
  filters: LeadFilters;
  blindMode: boolean;
  cleanMode: boolean;
  onChangeFilters: (next: Partial<LeadFilters>, resetPage?: boolean) => void;
  onReplaceFilters: (next: LeadFilters) => void;
  onChangePage: (page: number, pageSize?: number) => void;
  onToggleBlindMode: (on: boolean) => void;
  onToggleCleanMode: (on: boolean) => void;
  onReloadAll: (opts?: { refreshEval?: boolean; refreshSample?: boolean }) => void;
  onNavigateView: (view: 'tasks' | 'import') => void;
}

function avatarTone(): string {
  return 'bg-[#f2f2f7] text-[#1d1d1f] border border-black/[0.06]';
}

export const LeadsView: React.FC<LeadsViewProps> = ({
  overview,
  leads,
  total,
  page,
  loading,
  filters,
  blindMode,
  cleanMode,
  onChangeFilters,
  onReplaceFilters,
  onChangePage,
  onToggleBlindMode,
  onToggleCleanMode,
  onReloadAll,
  onNavigateView,
}) => {
  const [showAdv, setShowAdv] = useState(false);
  const [selectedRowKeys, setSelectedRowKeys] = useState<number[]>([]);
  const [bulkStatus, setBulkStatus] = useState<LeadStatusKey>('contacted');
  const [drawerLeadId, setDrawerLeadId] = useState<number | null>(null);
  const [drawerOpen, setDrawerOpen] = useState(false);
  const [progressOpen, setProgressOpen] = useState(false);
  const [batchOpen, setBatchOpen] = useState(false);
  const [batchInitialScope, setBatchInitialScope] = useState<'filtered' | 'selected' | 'grade_a' | 'all_real'>('filtered');
  const [exportModalOpen, setExportModalOpen] = useState(false);
  const [exportModalMode, setExportModalMode] = useState<ExportPresetMode>('priority');

  const kpis = overview?.kpis;
  const targetYear = String(overview?.settings?.target_year || '2027');
  const xhsEdition = String(overview?.settings?.xhs_site_edition || 'cn');
  const inTrash = filters.deleted === '1';

  // Determine active quick tab
  const activeQuick = useMemo(() => {
    if (filters.deleted === '1') return 'trash';
    if (filters.school_fit === 'direct') return 'school_direct';
    if (filters.school_fit === 'recommended') return 'school_recommended';
    if (filters.grade === 'S,A' && filters.status === 'new') return 'priority';
    if (filters.export_status === 'unexported') return 'unexported';
    if (filters.year_tag === `${targetYear}届`) return 'target_year';
    if (filters.has_contact === '1') return 'contact';
    if (filters.due_follow === '1') return 'due_follow';
    return 'all';
  }, [filters, targetYear]);

  const applyQuick = (mode: string) => {
    const base = defaultFilters(cleanMode);
    base.page_size = filters.page_size;
    if (mode === 'all') {
      onReplaceFilters(base);
    } else if (mode === 'school_direct') {
      onReplaceFilters({ ...base, school_fit: 'direct', hide_noise: '1', hide_creator: '1' });
    } else if (mode === 'school_recommended') {
      onReplaceFilters({ ...base, school_fit: 'recommended', hide_noise: '1', hide_creator: '1' });
    } else if (mode === 'priority') {
      onReplaceFilters({ ...base, grade: 'S,A', status: 'new', hide_noise: '1', hide_creator: '1' });
    } else if (mode === 'unexported') {
      onReplaceFilters({ ...base, export_status: 'unexported' });
    } else if (mode === 'target_year') {
      onReplaceFilters({ ...base, year_tag: `${targetYear}届` });
    } else if (mode === 'contact') {
      onReplaceFilters({ ...base, has_contact: '1' });
    } else if (mode === 'due_follow') {
      onReplaceFilters({ ...base, due_follow: '1', sort: 'next_follow' });
    } else if (mode === 'trash') {
      onReplaceFilters({ ...base, hide_noise: '', hide_creator: '', deleted: '1', sort: 'deleted_at' });
    }
    setSelectedRowKeys([]);
  };

  const activeAdvCount = useMemo(() => {
    const keys: Array<keyof LeadFilters> = [
      'matched_major',
      'persona',
      'need_type',
      'year_tag',
      'has_contact',
      'annotation',
      'annotation_label',
      'douyin_id_status',
      'dm_status',
      'active_days',
    ];
    return keys.filter((k) => Boolean(filters[k])).length + (filters.exact_douyin_id ? 1 : 0);
  }, [filters]);

  const openExportModal = (mode: ExportPresetMode) => {
    if (inTrash) {
      message.warning('回收站不支持导出，请先恢复线索后再导出');
      return;
    }
    setExportModalMode(mode);
    setExportModalOpen(true);
  };

  const handleInlineStatus = async (leadId: number, status: LeadStatusKey) => {
    try {
      await api(`/api/leads/${leadId}`, {
        method: 'PATCH',
        body: JSON.stringify({ status }),
      });
      message.success(`已更新状态为「${STATUS_META[status]?.label || status}」`);
      onReloadAll();
    } catch (err: any) {
      message.error(err?.message || '更新状态失败');
    }
  };

  const handleToggleDmRestricted = async (row: LeadItem) => {
    const nextDm = row.dm_status === 'restricted' ? 'open' : 'restricted';
    try {
      await api(`/api/leads/${row.id}`, {
        method: 'PATCH',
        body: JSON.stringify({ dm_status: nextDm }),
      });
      message.success(nextDm === 'restricted' ? '已标记为「关私信/受限」' : '已标记为「可私信」');
      onReloadAll();
    } catch (err: any) {
      message.error(err?.message || '更新私信状态失败');
    }
  };

  const handleQuickTrash = async (leadId: number) => {
    try {
      await api(`/api/leads/${leadId}`, { method: 'DELETE' });
      message.success('已移入回收站');
      setSelectedRowKeys((prev) => prev.filter((id) => id !== leadId));
      onReloadAll();
    } catch (err: any) {
      message.error(err?.message || '操作失败');
    }
  };

  const handleQuickRestore = async (ids: number[]) => {
    try {
      const res = await api<{ affected?: number }>('/api/leads/restore', {
        method: 'POST',
        body: JSON.stringify({ ids }),
      });
      const count = res.affected ?? ids.length;
      message.success(`已恢复 ${count} 条线索`);
      setSelectedRowKeys([]);
      onReloadAll();
    } catch (err: any) {
      message.error(err?.message || '恢复失败');
    }
  };

  const handlePurge = async (ids: number[]) => {
    try {
      const res = inTrash
        ? await api<{ affected?: number }>('/api/leads/trash/purge', {
            method: 'POST',
            body: JSON.stringify({ ids }),
          })
        : await api<{ affected?: number }>('/api/leads/bulk', {
            method: 'POST',
            body: JSON.stringify({ ids, action: 'force_delete' }),
          });
      const count = res.affected ?? 0;
      if (count > 0) {
        message.success(`已彻底删除 ${count} 条线索`);
      } else {
        message.warning('未找到可删除的线索，请刷新后重试');
      }
      setSelectedRowKeys([]);
      onReloadAll();
    } catch (err: any) {
      message.error(err?.message || '彻底删除失败');
    }
  };

  const handleEmptyTrash = async () => {
    try {
      const res = await api<{ affected?: number; purged?: number; deleted?: number }>('/api/leads/trash/empty', { method: 'POST' });
      message.success(`已清空回收站（${res.affected ?? res.purged ?? res.deleted ?? 0} 条）`);
      setSelectedRowKeys([]);
      onReloadAll();
    } catch (err: any) {
      message.error(err?.message || '清空回收站失败');
    }
  };

  const handleBulkAction = async (action: string, value?: any) => {
    if (!selectedRowKeys.length) return;
    try {
      await api('/api/leads/bulk', {
        method: 'POST',
        body: JSON.stringify({ ids: selectedRowKeys, action, value }),
      });
      message.success('批量操作已完成');
      setSelectedRowKeys([]);
      onReloadAll();
    } catch (err: any) {
      message.error(err?.message || '批量操作失败');
    }
  };

  const activeChips = useMemo(() => {
    const chips: Array<{ key: string; label: string; clear: () => void }> = [];
    if (filters.task_id) {
      const found = (overview?.task_batches || []).find((t) => String(t.id) === String(filters.task_id));
      chips.push({
        key: 'task',
        label: `批次：#${filters.task_id}${found ? ` ${found.name}` : ''}（${filters.task_scope === 'all' ? '全部命中' : '仅新增'}）`,
        clear: () => onChangeFilters({ task_id: '', task_scope: 'new' }),
      });
    }
    if (filters.platform) {
      chips.push({
        key: 'platform',
        label: `平台：${filters.platform === 'xiaohongshu' ? '小红书' : '抖音'}`,
        clear: () => onChangeFilters({ platform: '' }),
      });
    }
    if (filters.dm_status) {
      const dmLabels: Record<string, string> = { open: '可私信', restricted: '关私信/受限', unknown: '未检测' };
      chips.push({
        key: 'dm_status',
        label: `私信：${dmLabels[filters.dm_status] || filters.dm_status}`,
        clear: () => onChangeFilters({ dm_status: '' }),
      });
    }
    if (filters.hide_dm_restricted === '1') {
      chips.push({
        key: 'hide_dm_restricted',
        label: '已排除：关私信/受限',
        clear: () => onChangeFilters({ hide_dm_restricted: '' }),
      });
    }
    if (filters.region) {
      chips.push({ key: 'region', label: `地域：${filters.region}`, clear: () => onChangeFilters({ region: '' }) });
    }
    if (filters.keyword) {
      chips.push({ key: 'keyword', label: `关键词：${filters.keyword}`, clear: () => onChangeFilters({ keyword: '' }) });
    }
    if (filters.hide_mismatch === '1') {
      chips.push({
        key: 'hide_mismatch',
        label: '已排除：排斥民办/慎跟',
        clear: () => onChangeFilters({ hide_mismatch: '' }),
      });
    }
    if (filters.persona) {
      chips.push({ key: 'persona', label: `画像：${filters.persona}`, clear: () => onChangeFilters({ persona: '' }) });
    }
    if (filters.need_type) {
      chips.push({ key: 'need', label: `需求：${filters.need_type}`, clear: () => onChangeFilters({ need_type: '' }) });
    }
    if (filters.matched_major) {
      chips.push({
        key: 'major',
        label: `专业群：${filters.matched_major}`,
        clear: () => onChangeFilters({ matched_major: '' }),
      });
    }
    return chips;
  }, [filters, overview?.task_batches]);

  const columns: ColumnsType<LeadItem> = useMemo(() => {
    const cols: ColumnsType<LeadItem> = [
      {
        title: '线索用户',
        key: 'user',
        width: 215,
        render: (_, row) => {
          const initials = Array.from((row.nickname || '抖').trim())[0] || '抖';
          return (
            <div className="flex items-start gap-2.5 min-w-0">
              <div
                onClick={() => { setDrawerLeadId(row.id); setDrawerOpen(true); }}
                className={`w-8 h-8 rounded-full flex items-center justify-center font-medium text-[12px] shrink-0 cursor-pointer mt-0.5 ${avatarTone()}`}
              >
                {initials}
              </div>
              <div className="min-w-0 flex-1">
                <div className="flex items-center gap-1.5">
                  <button
                    type="button"
                    onClick={() => { setDrawerLeadId(row.id); setDrawerOpen(true); }}
                    className="p-0 bg-transparent border-0 text-left font-medium text-[13.5px] text-[#1d1d1f] hover:text-[#0071e3] truncate max-w-[116px] cursor-pointer"
                  >
                    {row.nickname || (row.platform === 'xiaohongshu' ? '小红书用户' : '抖音用户')}
                  </button>
                  <Tag
                    color={row.platform === 'xiaohongshu' ? 'red' : 'default'}
                    className="!m-0 !px-1 !py-0 !text-[10px] !leading-[16px] shrink-0"
                  >
                    {row.platform === 'xiaohongshu' ? '小红书' : '抖音'}
                  </Tag>
                  {row.is_exported && (
                    <Tooltip title={row.last_export_batch || '已导出'}>
                      <span className="text-[10.5px] text-gray-400 shrink-0">· 已导</span>
                    </Tooltip>
                  )}
                </div>
                <div className="flex items-center gap-1.5 mt-0.5 text-[11.5px] text-slate-500">
                  {row.platform === 'xiaohongshu' ? (
                    <span className="text-slate-400">
                      {row.profile_url ? '小红书主页' : '小红书评论'}
                    </span>
                  ) : row.douyin_id ? (
                    <button
                      type="button"
                      onClick={async (e) => {
                        e.stopPropagation();
                        if (await copyText(row.douyin_id!)) message.success(`已复制抖音号：${row.douyin_id}`);
                      }}
                      className="inline-flex items-center gap-1 p-0 bg-transparent border-0 text-slate-500 hover:text-navy-600 font-mono text-[11.5px] cursor-pointer"
                      title="点击复制抖音号"
                    >
                      <span className="truncate max-w-[112px]">{row.douyin_id}</span>
                      <Copy className="w-3 h-3 shrink-0 opacity-65" />
                    </button>
                  ) : (
                    <span className="text-slate-400">未获取抖音号</span>
                  )}
                  {row.profile_url && (
                    <a
                      href={row.platform === 'xiaohongshu' ? adaptXhsUrl(row.profile_url, xhsEdition) : row.profile_url}
                      target="_blank"
                      rel="noreferrer"
                      onClick={(e) => e.stopPropagation()}
                      className="text-slate-400 hover:text-navy-600"
                      title={row.platform === 'xiaohongshu' ? `打开小红书主页（${xhsEdition === 'global' ? '海外版' : '大陆版'}）` : '打开抖音主页'}
                    >
                      <ExternalLink className="w-3 h-3" />
                    </a>
                  )}
                </div>
              </div>
            </div>
          );
        },
      },
      {
        title: '意向评分',
        key: 'score',
        width: 155,
        render: (_, row) => {
          if (blindMode) {
            return <span className="text-[12px] text-slate-400">盲标已隐藏</span>;
          }
          const topSignals = (row.signals || [])
            .filter((s) => s.points > 0)
            .slice(0, 1)
            .map((s) => s.label.replace(/^[^：:]+[：:]/, ''));
          return (
            <div className="space-y-1">
              <div className="flex items-center gap-1.5 tabular-nums">
                <span className={`grade-badge grade-${row.grade || 'C'}`}>{row.grade || 'C'}</span>
                <span className="font-bold text-[14px] text-navy-900">{row.score ?? 0}</span>
                <span className="text-[11px] text-slate-400">分</span>
              </div>
              {topSignals[0] && (
                <div className="text-[11.5px] text-slate-500 truncate max-w-[140px]" title={topSignals[0]}>
                  {topSignals[0]}
                </div>
              )}
            </div>
          );
        },
      },
      {
        title: '人工标注',
        key: 'annotation',
        width: 96,
        render: (_, row) => {
          if (!row.annotation) {
            return (
              <button
                type="button"
                onClick={() => { setDrawerLeadId(row.id); setDrawerOpen(true); }}
                className="text-[12px] text-slate-400 hover:text-navy-600 bg-transparent border-0 p-0 cursor-pointer whitespace-nowrap"
              >
                待标注
              </button>
            );
          }
          const meta = ANNOTATION_LABELS.find((l) => l.key === row.annotation?.label);
          return (
            <Tag color={meta?.color || 'default'} className="!m-0 !text-[11.5px] cursor-pointer whitespace-nowrap" onClick={() => { setDrawerLeadId(row.id); setDrawerOpen(true); }}>
              {row.annotation.label_text || meta?.label || row.annotation.label}
            </Tag>
          );
        },
      },
      {
        title: '本校适配与画像',
        key: 'profile',
        width: 170,
        render: (_, row) => {
          if (blindMode) {
            return <span className="text-[12px] text-gray-400">—</span>;
          }
          const fit = row.school_fit ? SCHOOL_FIT_META[row.school_fit] : null;
          const majorText = (row.matched_majors || [])[0] || '';
          const metaBits = [
            row.persona && row.persona !== '未识别' ? row.persona : '',
            row.need_type && row.need_type !== '其他' ? row.need_type : '',
            row.year_tag && row.year_tag !== '未提及' ? row.year_tag : '',
          ].filter(Boolean);
          return (
            <div className="space-y-0.5 leading-snug">
              <div className="flex items-center gap-1.5 text-[12.5px]">
                {fit && row.school_fit !== 'general' ? (
                  <span
                    className={`font-medium ${
                      row.school_fit === 'direct' || row.school_fit === 'high'
                        ? 'text-blue-700'
                        : row.school_fit === 'mismatch'
                          ? 'text-red-600'
                          : 'text-gray-700'
                    }`}
                  >
                    {fit.label}
                  </span>
                ) : (
                  <span className="text-gray-400">省内单招</span>
                )}
              </div>
              {majorText && (
                <div className="text-[11.5px] text-gray-700 truncate max-w-[155px]" title={majorText}>
                  {majorText}
                </div>
              )}
              {metaBits.length > 0 && (
                <div className="text-[11.5px] text-gray-400 truncate max-w-[155px]">{metaBits.join(' · ')}</div>
              )}
            </div>
          );
        },
      },
      {
        title: '代表评论与来源',
        key: 'comment',
        width: 240,
        render: (_, row) => (
          <div
            className="min-w-0 cursor-pointer group"
            onClick={() => { setDrawerLeadId(row.id); setDrawerOpen(true); }}
          >
            <div className="text-[13px] text-slate-800 group-hover:text-navy-700 line-clamp-2 leading-snug">
              {row.latest_text || '—'}
            </div>
            <div className="mt-1 flex flex-wrap items-center gap-x-2 gap-y-0.5 text-[11.5px] text-slate-400">
              {row.ip_location && <span className="whitespace-nowrap shrink-0">{row.ip_location}</span>}
              {row.source_keyword && <span className="truncate max-w-[150px]">#{row.source_keyword}</span>}
              {(row.evidence_count || 0) > 1 && <span className="whitespace-nowrap shrink-0">共 {row.evidence_count} 条评论</span>}
            </div>
          </div>
        ),
      },
      {
        title: '跟进状态',
        key: 'status',
        width: 112,
        render: (_, row) => {
          const st = STATUS_META[row.status] || STATUS_META.new;
          return (
            <Select
              size="small"
              value={row.status}
              onClick={(e) => e.stopPropagation()}
              onChange={(val) => handleInlineStatus(row.id, val as LeadStatusKey)}
              className="w-[96px]"
              popupMatchSelectWidth={false}
              options={Object.entries(STATUS_META).map(([k, v]) => ({
                value: k,
                label: (
                  <span className="inline-flex items-center gap-1.5 text-[12px]" style={{ color: v.color }}>
                    <span className="w-1.5 h-1.5 rounded-full" style={{ background: v.color }} />
                    {v.label}
                  </span>
                ),
              }))}
              style={{
                borderRadius: 99,
              }}
              variant="filled"
            />
          );
        },
      },
      {
        title: '最近活跃',
        key: 'active',
        width: 112,
        render: (_, row) => {
          const collectedTs = row.last_collected_at || row.last_seen;
          return (
            <div className="text-[12px] text-slate-500 tabular-nums space-y-0.5 whitespace-nowrap">
              {row.last_active_at ? (
                <Tooltip
                  title={`评论时间：${fmtDateTime(row.last_active_at)}${collectedTs ? ` · 最近采集：${fmtDateTime(collectedTs)}` : ''}`}
                >
                  <div>{fmtRelative(row.last_active_at)}</div>
                </Tooltip>
              ) : (
                <Tooltip title={`评论发布时间未知${collectedTs ? ` · 最近采集：${fmtDateTime(collectedTs)}` : ''}`}>
                  <div>
                    <div className="text-slate-400">活跃未知</div>
                    {collectedTs && (
                      <div className="text-[10.5px] text-slate-400">采于 {fmtRelative(collectedTs)}</div>
                    )}
                  </div>
                </Tooltip>
              )}
              {row.has_contact && (
                <span className="inline-flex items-center gap-0.5 text-[11px] text-emerald-700">
                  <Phone className="w-2.5 h-2.5" /> 有联系
                </span>
              )}
              {row.dm_status === 'restricted' && (
                <Tooltip title={row.dm_status_note || '关私信 / 需互关'}>
                  <span className="inline-flex items-center gap-0.5 text-[11px] text-[#d70015] font-medium">
                    <MessageSquareOff className="w-2.5 h-2.5" /> 关私信
                  </span>
                </Tooltip>
              )}
              {row.dm_status === 'open' && (
                <Tooltip title={row.dm_status_note || '可私信'}>
                  <span className="inline-flex items-center gap-0.5 text-[11px] text-[#248a3d]">
                    <MessageSquare className="w-2.5 h-2.5" /> 可私信
                  </span>
                </Tooltip>
              )}
            </div>
          );
        },
      },
      {
        title: '',
        key: 'actions',
        width: 84,
        align: 'right',
        render: (_, row) => (
          <div className="lead-row-actions flex items-center justify-end gap-0.5">
            {inTrash ? (
              <>
                <Tooltip title="恢复线索">
                  <Button
                    type="text"
                    size="small"
                    icon={<RotateCcw className="w-3.5 h-3.5 text-navy-600" />}
                    onClick={() => handleQuickRestore([row.id])}
                  />
                </Tooltip>
                <Popconfirm title="永久删除这条线索？不可恢复" onConfirm={() => handlePurge([row.id])}>
                  <Button type="text" size="small" danger icon={<Trash2 className="w-3.5 h-3.5" />} />
                </Popconfirm>
              </>
            ) : (
              <>
                <Tooltip title={row.dm_status === 'restricted' ? '取消关私信（标为可私信）' : '标为关私信/需互关'}>
                  <Button
                    type="text"
                    size="small"
                    icon={
                      row.dm_status === 'restricted' ? (
                        <MessageSquare className="w-3.5 h-3.5 text-[#248a3d]" />
                      ) : (
                        <MessageSquareOff className="w-3.5 h-3.5 text-[#86868b]" />
                      )
                    }
                    onClick={(e) => {
                      e.stopPropagation();
                      handleToggleDmRestricted(row);
                    }}
                  />
                </Tooltip>
                <Popconfirm
                  title="移入回收站？"
                  description="下次采集同一用户不会复活"
                  onConfirm={() => handleQuickTrash(row.id)}
                >
                  <Tooltip title="移入回收站">
                    <Button type="text" size="small" danger icon={<Trash2 className="w-3.5 h-3.5" />} />
                  </Tooltip>
                </Popconfirm>
              </>
            )}
          </div>
        ),
      },
    ];
    return cols;
  }, [blindMode, inTrash, xhsEdition]);

  const majorOptions = useMemo(
    () =>
      (overview?.school_majors || []).map((m) => ({
        value: m.name,
        label: `${m.name} (${m.count})`,
      })),
    [overview?.school_majors],
  );

  const taskBatchOptions = useMemo(
    () =>
      (overview?.task_batches || []).map((t) => ({
        value: String(t.id),
        label: `#${t.id} ${t.name}（新 ${t.batch_counts?.new_leads ?? 0}）`,
      })),
    [overview?.task_batches],
  );

  return (
    <div id="view-leads" className="space-y-4">
      {blindMode && (
        <div id="blindBanner" className="blind-banner">
          <ShieldAlert className="w-4 h-4 shrink-0" />
          <span>盲标模式已开启：自动评分、分级、画像、排序与误判统计均已隐藏，列表按最近采集时间排列，仅显示人工标注进度。</span>
        </div>
      )}

      {/* Apple Unified Metric Strip */}
      <div className="metric-strip-shell">
        <button
          type="button"
          onClick={() => applyQuick('all')}
          className={`metric-strip-item ${activeQuick === 'all' && !filters.grade ? 'active' : ''}`}
        >
          <div className="text-[12px] font-medium text-[#6e6e73]">在库线索总数</div>
          <div className="mt-2 text-[28px] font-semibold tracking-[-0.025em] text-[#1d1d1f] leading-none tabular-nums">
            {kpis?.total ?? 0}
          </div>
          <div className="mt-2.5 text-[12px] text-[#86868b] tabular-nums">
            有效在库 {kpis?.real ?? kpis?.total ?? 0} 条
            {overview?.ip_scope?.only_target_province && (kpis?.excluded_region || 0) > 0
              ? ` · 已滤外省 ${kpis?.excluded_region}`
              : ''}
          </div>
        </button>

        <button
          type="button"
          disabled={blindMode}
          onClick={() => onReplaceFilters({ ...defaultFilters(cleanMode), grade: 'S,A', page_size: filters.page_size })}
          className={`metric-strip-item disabled:opacity-60 ${filters.grade === 'S,A' ? 'active' : ''}`}
        >
          <div className="text-[12px] font-medium text-[#6e6e73]">S+A 核心高意向</div>
          <div className="mt-2 text-[28px] font-semibold tracking-[-0.025em] text-[#0071e3] leading-none tabular-nums">
            {blindMode ? '—' : kpis?.grade_sa ?? 0}
          </div>
          <div className="mt-2.5 text-[12px] text-[#86868b] tabular-nums">
            {blindMode
              ? '盲标模式已隐藏自动分层'
              : `S 级 ${kpis?.grade_s ?? 0} · A 级 ${kpis?.grade_a ?? 0} · B 类 ${kpis?.grade_b ?? 0}`}
          </div>
        </button>

        <button
          type="button"
          onClick={() => applyQuick('contact')}
          className={`metric-strip-item ${filters.has_contact === '1' ? 'active' : ''}`}
        >
          <div className="text-[12px] font-medium text-[#6e6e73]">留有联系方式</div>
          <div className="mt-2 text-[28px] font-semibold tracking-[-0.025em] text-[#1d1d1f] leading-none tabular-nums">
            {kpis?.has_contact ?? kpis?.contact_count ?? 0}
          </div>
          <div className="mt-2.5 text-[12px] text-[#86868b]">公开提取与人工补录</div>
        </button>

        <button
          type="button"
          onClick={() => onChangeFilters({ sort: 'created_at' })}
          className="metric-strip-item"
        >
          <div className="text-[12px] font-medium text-[#6e6e73]">今日新增线索</div>
          <div className="mt-2 text-[28px] font-semibold tracking-[-0.025em] text-[#1d1d1f] leading-none tabular-nums">
            {kpis?.today_new ?? 0}
          </div>
          <div className="mt-2.5 text-[12px] text-[#86868b] tabular-nums">
            评论证据 {kpis?.evidences ?? 0} · 未导出 {kpis?.unexported_count ?? 0}
          </div>
        </button>
      </div>

      {/* Collapsible ECharts Analytics Deck */}
      <AnalyticsDeck
        overview={overview}
        filters={filters}
        blindMode={blindMode}
        onToggleFilter={(k, v) =>
          onChangeFilters({ [k]: filters[k] === v ? '' : v } as Partial<LeadFilters>)
        }
      />

      {/* Main Lead Workspace Card */}
      <div className="bg-white rounded-[10px] border border-gray-200 overflow-hidden">
        {/* Quick View Tab Bar */}
        <div className="flex flex-wrap items-center justify-between gap-2 px-4 py-2.5 border-b border-black/[0.05]">
          <div className="liquid-pill-rail">
            {[
              { key: 'all', label: '全部', count: null },
              ...(!blindMode
                ? [
                    { key: 'school_direct', label: '本校直询', count: kpis?.school_direct_count ?? 0 },
                    { key: 'school_recommended', label: '本校推荐', count: kpis?.school_recommended_count ?? 0 },
                    { key: 'priority', label: '优先跟进', count: kpis?.priority_new ?? 0 },
                  ]
                : []),
              { key: 'unexported', label: '未导出', count: kpis?.unexported_count ?? 0 },
              ...(!blindMode ? [{ key: 'target_year', label: `${targetYear}届`, count: null }] : []),
              { key: 'contact', label: '有联系', count: kpis?.has_contact ?? 0 },
              { key: 'due_follow', label: '待回访', count: kpis?.due_follow ?? 0 },
              { key: 'trash', label: '回收站', count: kpis?.trash_count ?? 0 },
            ].map((tab) => {
              const active = activeQuick === tab.key;
              return (
                <button
                  key={tab.key}
                  type="button"
                  onClick={() => applyQuick(tab.key)}
                  className={`liquid-pill inline-flex items-center gap-1 px-2.5 py-1 rounded-full text-[12px] whitespace-nowrap cursor-pointer ${
                    active ? 'active' : ''
                  }`}
                >
                  <span>{tab.label}</span>
                  {tab.count !== null && tab.count > 0 && (
                    <span className={`text-[10.5px] tabular-nums ${active ? 'text-[#007aff]' : 'text-[#86868b]'}`}>{tab.count}</span>
                  )}
                </button>
              );
            })}
          </div>

          <div className="flex flex-wrap items-center gap-2 text-[12px] shrink-0">
            <label className="inline-flex items-center gap-1 text-slate-600 cursor-pointer whitespace-nowrap">
              <Switch size="small" checked={blindMode} onChange={onToggleBlindMode} id="toggleBlindMode" />
              <span>盲标</span>
            </label>
            {!blindMode && (
              <label className="inline-flex items-center gap-1 text-slate-600 cursor-pointer whitespace-nowrap" title="过滤人机水评与机构号">
                <Switch size="small" checked={cleanMode} onChange={onToggleCleanMode} />
                <span>
                  去水评
                  {(kpis?.filtered_junk_count || 0) > 0 && (
                    <span className="ml-0.5 text-[11px] text-slate-400 tabular-nums">({kpis?.filtered_junk_count})</span>
                  )}
                </span>
              </label>
            )}
            <label
              className="inline-flex items-center gap-1 text-slate-600 cursor-pointer whitespace-nowrap"
              title="列表与导出时自动排除已标记或检测为关私信/私密号的线索"
            >
              <Switch
                size="small"
                checked={filters.hide_dm_restricted === '1'}
                onChange={(checked) => onChangeFilters({ hide_dm_restricted: checked ? '1' : '' })}
              />
              <span>
                排除关私信
                {(kpis?.dm_restricted_count || 0) > 0 && (
                  <span className="ml-0.5 text-[11px] text-slate-400 tabular-nums">({kpis?.dm_restricted_count})</span>
                )}
              </span>
            </label>
            <Select
              size="small"
              value={blindMode ? 'last_collected' : filters.sort}
              disabled={blindMode}
              onChange={(v) => onChangeFilters({ sort: v })}
              style={{ width: 98 }}
              options={[
                { value: 'score', label: '按意向分' },
                { value: 'last_seen', label: '最近活跃' },
                { value: 'created_at', label: '首次发现' },
                { value: 'next_follow', label: '回访时间' },
                { value: 'last_collected', label: '最近采集' },
              ]}
            />
          </div>
        </div>

        {/* Active Filter Chips */}
        {activeChips.length > 0 && (
          <div className="px-4 py-2 bg-white/35 border-b border-black/[0.06] flex flex-wrap items-center gap-1.5">
            <span className="text-[12px] text-[#4b5565] mr-1">当前筛选：</span>
            {activeChips.map((chip) => (
              <Tag key={chip.key} closable onClose={chip.clear} color="blue" className="!m-0 !rounded-full">
                {chip.label}
              </Tag>
            ))}
          </div>
        )}

        {/* Primary Filter Toolbar */}
        <div className="px-4 py-2.5 flex flex-wrap items-center gap-1.5 border-b border-[#eef2f7]">
          <Input
            allowClear
            prefix={<Search className="w-3.5 h-3.5 text-[#5b667a]" />}
            placeholder="搜索昵称、评论…"
            value={filters.q}
            onChange={(e) => onChangeFilters({ q: e.target.value })}
            style={{ width: 146 }}
          />
          {!blindMode && (
            <>
              <Select
                allowClear
                placeholder="意向等级"
                value={filters.grade || undefined}
                onChange={(v) => onChangeFilters({ grade: v || '' })}
                style={{ width: 98 }}
                popupMatchSelectWidth={false}
                options={[
                  { value: 'S', label: 'S · 极高意向' },
                  { value: 'S,A', label: 'S + A 核心' },
                  { value: 'A', label: 'A · 高意向' },
                  { value: 'B', label: 'B · 可培育' },
                  { value: 'S,A,B', label: 'S+A+B 优先' },
                  { value: 'C', label: 'C · 低意向' },
                ]}
              />
              <Select
                allowClear
                placeholder="本校匹配"
                value={filters.school_fit || undefined}
                onChange={(v) => onChangeFilters({ school_fit: v || '' })}
                style={{ width: 98 }}
                popupMatchSelectWidth={false}
                options={[
                  { value: 'recommended', label: '本校推荐（合并）' },
                  { value: 'direct', label: '本校直询' },
                  { value: 'high', label: '本校高匹配' },
                  { value: 'overflow', label: '竞品溢出可转化' },
                  { value: 'general', label: '普通省内单招' },
                  { value: 'mismatch', label: '排斥民办/慎跟' },
                ]}
              />
            </>
          )}
          <Select
            allowClear
            placeholder="平台"
            value={filters.platform || undefined}
            onChange={(v) => onChangeFilters({ platform: v || '' })}
            style={{ width: 72 }}
            popupMatchSelectWidth={false}
            options={[
              { value: 'douyin', label: '抖音' },
              { value: 'xiaohongshu', label: '小红书' },
            ]}
          />
          <Select
            allowClear
            placeholder="状态"
            value={filters.status || undefined}
            onChange={(v) => onChangeFilters({ status: v || '' })}
            style={{ width: 72 }}
            popupMatchSelectWidth={false}
            options={Object.entries(STATUS_META).map(([k, v]) => ({ value: k, label: v.label }))}
          />
          <Select
            allowClear
            placeholder="采集批次"
            value={filters.task_id || undefined}
            onChange={(v) => onChangeFilters({ task_id: v || '', task_scope: 'new' })}
            style={{ width: 100 }}
            popupMatchSelectWidth={false}
            options={taskBatchOptions}
          />
          {filters.task_id && (
            <Select
              value={filters.task_scope}
              onChange={(v) => onChangeFilters({ task_scope: v })}
              style={{ width: 108 }}
              options={[
                { value: 'new', label: '仅本次新增' },
                { value: 'all', label: '含老线索新评' },
              ]}
            />
          )}
          <Select
            allowClear
            placeholder="导出"
            value={filters.export_status || undefined}
            onChange={(v) => onChangeFilters({ export_status: v || '' })}
            style={{ width: 72 }}
            popupMatchSelectWidth={false}
            options={[
              { value: 'unexported', label: '未导出' },
              { value: 'exported', label: '已导出' },
            ]}
          />

          <Badge count={activeAdvCount} size="small" color="#c59b3b">
            <Button
              icon={<Filter className="w-3.5 h-3.5" />}
              type={showAdv ? 'primary' : 'default'}
              ghost={showAdv}
              onClick={() => setShowAdv((v) => !v)}
            >
              高级
            </Button>
          </Badge>

          <Button type="text" className="!px-2" onClick={() => onReplaceFilters(defaultFilters(cleanMode))}>
            重置
          </Button>

          {!inTrash && (
            <div className="ml-auto flex items-center gap-1.5">
              <Button
                icon={<FileSpreadsheet className="w-3.5 h-3.5" />}
                onClick={() => openExportModal('review_all')}
              >
                全部复核
              </Button>
              <Button
                icon={<Download className="w-3.5 h-3.5" />}
                onClick={() => openExportModal('current')}
              >
                当前筛选
              </Button>
              <Button
                type="primary"
                icon={<Download className="w-3.5 h-3.5" />}
                onClick={() => openExportModal('priority')}
              >
                优先跟进导出
              </Button>
            </div>
          )}
        </div>

        {/* Collapsible Advanced Filters */}
        {showAdv && (
          <div className="px-4 py-3 bg-[#f8fafd] border-b border-[#e6edf7] flex flex-wrap items-center gap-2">
            <Checkbox
              checked={filters.exact_douyin_id}
              onChange={(e) => onChangeFilters({ exact_douyin_id: e.target.checked })}
            >
              精确抖音号
            </Checkbox>
            {!blindMode && (
              <>
                <Select
                  allowClear
                  size="small"
                  placeholder="对口专业群"
                  value={filters.matched_major || undefined}
                  onChange={(v) => onChangeFilters({ matched_major: v || '' })}
                  style={{ width: 150 }}
                  options={majorOptions}
                />
                <Select
                  allowClear
                  size="small"
                  placeholder="人群画像"
                  value={filters.persona || undefined}
                  onChange={(v) => onChangeFilters({ persona: v || '' })}
                  style={{ width: 132 }}
                  options={['中职在校/应届', '中职往届/社会考生', '普高生', '家长', '未识别'].map((x) => ({ value: x, label: x }))}
                />
                <Select
                  allowClear
                  size="small"
                  placeholder="核心需求"
                  value={filters.need_type || undefined}
                  onChange={(v) => onChangeFilters({ need_type: v || '' })}
                  style={{ width: 118 }}
                  options={['培训报班', '备考资料', '报名政策', '考试时间', '费用/分数', '院校选择', '专业选择', '意向表达', '其他'].map((x) => ({ value: x, label: x }))}
                />
                <Select
                  allowClear
                  size="small"
                  placeholder="目标年份"
                  value={filters.year_tag || undefined}
                  onChange={(v) => onChangeFilters({ year_tag: v || '' })}
                  style={{ width: 108 }}
                  options={[`${targetYear}届`, '其他年份', '未提及'].map((x) => ({ value: x, label: x }))}
                />
              </>
            )}
            <Select
              allowClear
              size="small"
              placeholder="联系方式"
              value={filters.has_contact || undefined}
              onChange={(v) => onChangeFilters({ has_contact: v || '' })}
              style={{ width: 112 }}
              options={[
                { value: '1', label: '留有联系方式' },
                { value: '0', label: '暂无联系方式' },
              ]}
            />
            <Select
              allowClear
              size="small"
              placeholder="标注状态"
              value={filters.annotation || undefined}
              onChange={(v) => onChangeFilters({ annotation: v || '' })}
              style={{ width: 108 }}
              options={[
                { value: 'unannotated', label: '未标注' },
                { value: 'annotated', label: '已标注' },
              ]}
            />
            <Select
              allowClear
              size="small"
              placeholder="人工标签"
              value={filters.annotation_label || undefined}
              onChange={(v) => onChangeFilters({ annotation_label: v || '' })}
              style={{ width: 116 }}
              options={ANNOTATION_LABELS.map((x) => ({ value: x.key, label: x.label }))}
            />
            <Select
              allowClear
              size="small"
              placeholder="抖音号状态"
              value={filters.douyin_id_status || undefined}
              onChange={(v) => onChangeFilters({ douyin_id_status: v || '' })}
              style={{ width: 132 }}
              options={[
                { value: 'has_id', label: '已获取抖音号' },
                { value: 'unfetched', label: '未获取（含失败）' },
                { value: 'missing', label: '未获取（未查询）' },
                { value: 'resolved', label: '自动获取' },
                { value: 'manual', label: '人工录入' },
                { value: 'pending', label: '补全中' },
                { value: 'failed', label: '补全失败' },
              ]}
            />
            <Select
              allowClear
              size="small"
              placeholder="私信状态"
              value={filters.dm_status || undefined}
              onChange={(v) => onChangeFilters({ dm_status: v || '' })}
              style={{ width: 118 }}
              options={[
                { value: 'open', label: '可私信' },
                { value: 'restricted', label: '关私信/受限' },
                { value: 'unknown', label: '未检测' },
              ]}
            />
            <Select
              allowClear
              size="small"
              placeholder="评论活跃时间"
              value={filters.active_days || undefined}
              onChange={(v) => onChangeFilters({ active_days: v || '' })}
              style={{ width: 120 }}
              options={[
                { value: '7', label: '近 7 天评论' },
                { value: '14', label: '近 14 天评论' },
                { value: '30', label: '近 30 天评论' },
                { value: '60', label: '近 60 天评论' },
              ]}
            />
            <div className="ml-auto flex items-center gap-1.5">
              <Button size="small" icon={<UserCheck className="w-3.5 h-3.5" />} onClick={() => setProgressOpen(true)}>
                抖音号进度
              </Button>
              <Tooltip
                title={
                  inTrash
                    ? '回收站不支持批量补全，请先恢复到线索池'
                    : filters.platform === 'xiaohongshu'
                      ? '当前筛选仅限小红书线索，无需补全抖音号'
                      : undefined
                }
              >
                <Button
                  size="small"
                  disabled={inTrash || filters.platform === 'xiaohongshu'}
                  icon={<RefreshCw className="w-3.5 h-3.5" />}
                  onClick={() => {
                    setBatchInitialScope('filtered');
                    setBatchOpen(true);
                  }}
                >
                  批量补全抖音号
                </Button>
              </Tooltip>
            </div>
          </div>
        )}

        {/* Trash Banner */}
        {inTrash && (
          <div className="px-4 py-2.5 bg-red-50/70 border-b border-red-200/70 flex items-center justify-between gap-3">
            <div className="text-[12.5px] text-red-900">
              <strong>回收站：</strong>移入回收站的真实线索已隐藏，下次重复采集同一用户自动跳过不复活。
            </div>
            <Popconfirm title="确认永久清空回收站中的全部线索？不可恢复" onConfirm={handleEmptyTrash}>
              <Button size="small" danger icon={<Trash2 className="w-3.5 h-3.5" />}>
                一键清空回收站 ({kpis?.trash_count ?? total})
              </Button>
            </Popconfirm>
          </div>
        )}

        {/* Bulk Action Bar */}
        {selectedRowKeys.length > 0 && (
          <div className="px-4 py-2.5 bg-[#edf4fc] border-b border-[#c9dcf5] flex flex-wrap items-center gap-2">
            <span className="text-[13px] font-medium text-navy-900">
              已选 <strong className="tabular-nums">{selectedRowKeys.length}</strong> 条线索
            </span>
            <Button type="link" size="small" onClick={() => setSelectedRowKeys([])}>
              取消选择
            </Button>
            <div className="ml-auto flex flex-wrap items-center gap-2">
              {!inTrash && (
                <>
                  <Select
                    size="small"
                    value={bulkStatus}
                    onChange={(v) => setBulkStatus(v)}
                    style={{ width: 120 }}
                    options={Object.entries(STATUS_META).map(([k, v]) => ({ value: k, label: `设为${v.label}` }))}
                  />
                  <Button size="small" type="primary" onClick={() => handleBulkAction('status', bulkStatus)}>
                    应用状态
                  </Button>
                  <Button
                    size="small"
                    disabled={filters.platform === 'xiaohongshu'}
                    onClick={() => {
                      setBatchInitialScope('selected');
                      setBatchOpen(true);
                    }}
                  >
                    补全所选抖音号
                  </Button>
                  <Button size="small" onClick={() => handleBulkAction('dm_status', 'restricted')}>
                    标为关私信
                  </Button>
                  <Button size="small" onClick={() => handleBulkAction('dm_status', 'open')}>
                    标为可私信
                  </Button>
                  <Button size="small" onClick={() => handleBulkAction('reset_exported')}>
                    重置未导出
                  </Button>
                  <Popconfirm title={`将所选 ${selectedRowKeys.length} 条移入回收站？`} onConfirm={() => handleBulkAction('delete')}>
                    <Button size="small" danger icon={<Trash2 className="w-3.5 h-3.5" />}>
                      移入回收站
                    </Button>
                  </Popconfirm>
                </>
              )}
              {inTrash && (
                <Button size="small" type="primary" icon={<RotateCcw className="w-3.5 h-3.5" />} onClick={() => handleQuickRestore(selectedRowKeys)}>
                  批量恢复
                </Button>
              )}
              <Popconfirm
                title={`彻底永久删除所选 ${selectedRowKeys.length} 条线索？不可恢复`}
                onConfirm={() => handlePurge(selectedRowKeys)}
              >
                <Button size="small" danger type="primary">
                  彻底删除
                </Button>
              </Popconfirm>
            </div>
          </div>
        )}

        {/* Enterprise Ant Design Data Table */}
        <Table<LeadItem>
          rowKey="id"
          loading={loading}
          columns={columns}
          dataSource={leads}
          size="middle"
          scroll={{ x: 1080 }}
          rowSelection={{
            selectedRowKeys,
            onChange: (keys) => setSelectedRowKeys(keys as number[]),
          }}
          pagination={{
            current: page,
            pageSize: filters.page_size,
            total,
            showSizeChanger: true,
            pageSizeOptions: ['10', '20', '50', '100'],
            showTotal: (t, range) => `共 ${t} 条线索 · 当前 ${range[0]}-${range[1]}`,
            onChange: (p, ps) => onChangePage(p, ps),
            className: '!px-4 !my-3',
          }}
          locale={{
            emptyText: (
              <div className="py-10 text-center space-y-3">
                <div className="text-[15px] font-semibold text-[#1d1d1f]">还没有符合条件的线索</div>
                <div className="text-[13px] text-[#6e6e73]">调整筛选条件，或前往「采集任务」发起一次新的抖音或小红书采集。</div>
                <Space>
                  <Button onClick={() => onReplaceFilters(defaultFilters(cleanMode))}>清空筛选</Button>
                  <Button type="primary" onClick={() => onNavigateView('tasks')}>新建采集</Button>
                  <Button onClick={() => onNavigateView('import')}>导入数据</Button>
                </Space>
              </div>
            ),
          }}
        />
      </div>

      {/* Lead Dossier Drawer */}
      <LeadDossierDrawer
        open={drawerOpen}
        leadId={drawerLeadId}
        leadIds={leads.map((l) => l.id)}
        blindMode={blindMode}
        xhsEdition={xhsEdition}
        onClose={() => setDrawerOpen(false)}
        onSelectLead={(id) => setDrawerLeadId(id)}
        onLeadMutated={(opts) => onReloadAll(opts)}
      />

      {/* Identity Modals */}
      <ExportPreviewModal
        open={exportModalOpen}
        initialMode={exportModalMode}
        filters={filters}
        blindMode={blindMode}
        onClose={() => setExportModalOpen(false)}
        onExported={() => onReloadAll()}
      />

      <IdentityProgressModal
        open={progressOpen}
        blindMode={blindMode}
        onClose={() => setProgressOpen(false)}
        onOpenLead={(id) => {
          setDrawerLeadId(id);
          setDrawerOpen(true);
        }}
        onChanged={() => onReloadAll()}
      />

      <BatchIdentityModal
        open={batchOpen}
        blindMode={blindMode}
        selectedIds={selectedRowKeys}
        filters={filters}
        initialScope={batchInitialScope}
        onClose={() => setBatchOpen(false)}
        onJobChanged={() => onReloadAll()}
      />
    </div>
  );
};
