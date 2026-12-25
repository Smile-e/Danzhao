import React, { useEffect, useRef, useState } from 'react';
import {
  Button,
  DatePicker,
  Drawer,
  Input,
  message,
  Popconfirm,
  Segmented,
  Select,
  Spin,
  Tabs,
  Tag,
  Tooltip,
} from 'antd';
import {
  CheckCircle2,
  ChevronLeft,
  ChevronRight,
  Copy,
  ExternalLink,
  MessageSquare,
  Phone,
  RefreshCw,
  RotateCcw,
  Save,
  ShieldCheck,
  Sparkles,
  Trash2,
  UserCheck,
  X,
} from 'lucide-react';
import {
  ANNOTATION_LABELS,
  SCHOOL_FIT_META,
  STATUS_META,
  adaptXhsUrl,
  addDaysStr,
  api,
  copyText,
  fmtDateTime,
  fmtRelative,
} from '../api/client';
import type {
  AnnotationLabelKey,
  LeadAnnotation,
  LeadItem,
  LeadStatusKey,
} from '../types/radar';

interface LeadDossierDrawerProps {
  open: boolean;
  leadId: number | null;
  leadIds: number[];
  blindMode: boolean;
  xhsEdition?: string;
  onClose: () => void;
  onSelectLead: (id: number) => void;
  onLeadMutated: (opts?: { refreshList?: boolean; refreshOverview?: boolean; refreshEval?: boolean; refreshSample?: boolean }) => void;
}

export const LeadDossierDrawer: React.FC<LeadDossierDrawerProps> = ({
  open,
  leadId,
  leadIds,
  blindMode,
  xhsEdition = 'cn',
  onClose,
  onSelectLead,
  onLeadMutated,
}) => {
  const [loading, setLoading] = useState(false);
  const [lead, setLead] = useState<LeadItem | null>(null);
  const [activeTab, setActiveTab] = useState('profile');

  // Follow form
  const [followStatus, setFollowStatus] = useState<LeadStatusKey>('new');
  const [followNextDate, setFollowNextDate] = useState('');
  const [followNote, setFollowNote] = useState('');
  const [savingFollow, setSavingFollow] = useState(false);

  // Manual contact form
  const [mcPhone, setMcPhone] = useState('');
  const [mcWechat, setMcWechat] = useState('');
  const [mcQq, setMcQq] = useState('');
  const [mcNote, setMcNote] = useState('');
  const [savingContact, setSavingContact] = useState(false);

  // Manual Douyin ID edit
  const [editingDouyinId, setEditingDouyinId] = useState(false);
  const [manualDouyinId, setManualDouyinId] = useState('');
  const [savingIdentity, setSavingIdentity] = useState(false);
  const [lookingUp, setLookingUp] = useState(false);

  // Annotation form with per-lead sequence & dirty draft race-condition guards
  const [annLabel, setAnnLabel] = useState<AnnotationLabelKey | ''>('');
  const [annNote, setAnnNote] = useState('');
  const [annAnnotator, setAnnAnnotator] = useState(() => {
    try {
      return window.localStorage.getItem('danzhao_annotator') || '';
    } catch {
      return '';
    }
  });
  const [savingAnn, setSavingAnn] = useState(false);

  const openLeadSeqRef = useRef(0);
  const annotationSeqByLeadRef = useRef<Record<string, number>>({});
  const annotationCommittedSeqByLeadRef = useRef<Record<string, number>>({});
  const annotationDraftSeqByLeadRef = useRef<Record<string, number>>({});
  const annotationLatestByLeadRef = useRef<Record<string, LeadAnnotation | null>>({});
  const currentLeadIdRef = useRef<number | null>(null);
  currentLeadIdRef.current = leadId;

  const nextAnnotationSeq = (id: number) => {
    const key = String(id);
    const next = (annotationSeqByLeadRef.current[key] || 0) + 1;
    annotationSeqByLeadRef.current[key] = next;
    return next;
  };
  const isLatestAnnotationSeq = (id: number, seq: number) =>
    seq === (annotationSeqByLeadRef.current[String(id)] || 0);
  const getAnnotationDraftSeq = (id: number) => annotationDraftSeqByLeadRef.current[String(id)] || 0;
  const bumpAnnotationDraftSeq = (id: number) => {
    const key = String(id);
    annotationDraftSeqByLeadRef.current[key] = (annotationDraftSeqByLeadRef.current[key] || 0) + 1;
  };

  const hydrateForms = (data: LeadItem) => {
    setFollowStatus(data.status || 'new');
    setFollowNextDate(data.next_follow_at || '');
    setFollowNote('');
    setMcPhone(data.manual_contact?.phone || '');
    setMcWechat(data.manual_contact?.wechat || '');
    setMcQq(data.manual_contact?.qq || '');
    setMcNote(data.manual_contact?.note || '');
    setManualDouyinId(data.douyin_id || '');
    setEditingDouyinId(false);
    setAnnLabel((data.annotation?.label as AnnotationLabelKey) || '');
    setAnnNote(data.annotation?.note || '');
    if (data.annotation?.annotator) {
      setAnnAnnotator(data.annotation.annotator);
    }
  };

  const fetchLead = async (id: number) => {
    const seq = ++openLeadSeqRef.current;
    const key = String(id);
    const committedBefore = annotationCommittedSeqByLeadRef.current[key] || 0;
    setLoading(true);
    try {
      const qs = blindMode ? '?blind=1' : '';
      const res = await api<{ lead: LeadItem }>(`/api/leads/${id}${qs}`);
      if (seq !== openLeadSeqRef.current) return;
      const loaded = res.lead;
      const committedAfter = annotationCommittedSeqByLeadRef.current[key] || 0;
      if (committedAfter > committedBefore && key in annotationLatestByLeadRef.current) {
        loaded.annotation = annotationLatestByLeadRef.current[key];
      }
      setLead(loaded);
      hydrateForms(loaded);
    } catch (err: any) {
      message.error(err?.message || '读取线索详情失败');
    } finally {
      if (seq === openLeadSeqRef.current) setLoading(false);
    }
  };

  useEffect(() => {
    if (open && leadId) {
      fetchLead(leadId);
    }
  }, [open, leadId, blindMode]);

  const currentIndex = leadId ? leadIds.indexOf(leadId) : -1;
  const canPrev = currentIndex > 0;
  const canNext = currentIndex >= 0 && currentIndex < leadIds.length - 1;

  const handleSaveFollow = async () => {
    if (!lead) return;
    setSavingFollow(true);
    try {
      const qs = blindMode ? '?blind=1' : '';
      const res = await api<{ lead: LeadItem }>(`/api/leads/${lead.id}${qs}`, {
        method: 'PATCH',
        body: JSON.stringify({
          status: followStatus,
          note: followNote.trim(),
          next_follow_at: followNextDate.trim(),
        }),
      });
      setLead(res.lead);
      setFollowNote('');
      message.success('跟进记录已保存');
      onLeadMutated({ refreshList: true, refreshOverview: true });
    } catch (err: any) {
      message.error(err?.message || '保存跟进失败');
    } finally {
      setSavingFollow(false);
    }
  };

  const handleSaveManualContact = async () => {
    if (!lead) return;
    setSavingContact(true);
    try {
      const qs = blindMode ? '?blind=1' : '';
      const res = await api<{ lead: LeadItem }>(`/api/leads/${lead.id}${qs}`, {
        method: 'PATCH',
        body: JSON.stringify({
          manual_contact: {
            phone: mcPhone.trim(),
            wechat: mcWechat.trim(),
            qq: mcQq.trim(),
            note: mcNote.trim(),
          },
        }),
      });
      setLead(res.lead);
      message.success('联系方式已更新');
      onLeadMutated({ refreshList: true, refreshOverview: true });
    } catch (err: any) {
      message.error(err?.message || '保存联系方式失败');
    } finally {
      setSavingContact(false);
    }
  };

  const handleSaveManualIdentity = async () => {
    if (!lead) return;
    setSavingIdentity(true);
    try {
      const qs = blindMode ? '?blind=1' : '';
      const res = await api<{ lead: LeadItem }>(`/api/leads/${lead.id}/identity${qs}`, {
        method: 'PATCH',
        body: JSON.stringify({ douyin_id: manualDouyinId.trim() }),
      });
      if (res.lead) {
        setLead(res.lead);
        setManualDouyinId(res.lead.douyin_id || '');
      }
      setEditingDouyinId(false);
      message.success(manualDouyinId.trim() ? '人工抖音号已保存' : '已清除抖音号');
      onLeadMutated({ refreshList: true });
    } catch (err: any) {
      message.error(err?.message || '保存抖音号失败');
    } finally {
      setSavingIdentity(false);
    }
  };

  const handleTriggerLookup = async () => {
    if (!lead) return;
    setLookingUp(true);
    try {
      const qs = blindMode ? '?blind=1' : '';
      const res = await api<{ lead?: LeadItem }>(`/api/leads/${lead.id}/identity/lookup${qs}`, {
        method: 'POST',
      });
      if (res.lead) setLead(res.lead);
      message.info('已发起单条公开抖音号补全，后台正在打开主页查询…');
      onLeadMutated({ refreshList: true });
      // Poll briefly to catch completion
      let attempts = 0;
      const targetId = lead.id;
      const poll = async () => {
        attempts += 1;
        if (attempts > 20 || currentLeadIdRef.current !== targetId) return;
        try {
          const detail = await api<{ lead: LeadItem }>(`/api/leads/${targetId}${qs}`);
          if (currentLeadIdRef.current !== targetId) return;
          setLead(detail.lead);
          if (detail.lead.douyin_id_status !== 'pending') {
            onLeadMutated({ refreshList: true });
            return;
          }
        } catch {
          return;
        }
        window.setTimeout(poll, 2000);
      };
      window.setTimeout(poll, 2500);
    } catch (err: any) {
      message.error(err?.message || '发起补全失败');
    } finally {
      setLookingUp(false);
    }
  };

  const handleCreatorOverride = async (val: number | null) => {
    if (!lead) return;
    try {
      const qs = blindMode ? '?blind=1' : '';
      const res = await api<{ lead: LeadItem }>(`/api/leads/${lead.id}${qs}`, {
        method: 'PATCH',
        body: JSON.stringify({ manual_creator: val }),
      });
      setLead(res.lead);
      message.success('创作者/机构身份覆盖已更新');
      onLeadMutated({ refreshList: true, refreshOverview: true });
    } catch (err: any) {
      message.error(err?.message || '更新失败');
    }
  };

  const handleDmStatusChange = async (val: 'unknown' | 'open' | 'restricted') => {
    if (!lead) return;
    try {
      const qs = blindMode ? '?blind=1' : '';
      const res = await api<{ lead: LeadItem }>(`/api/leads/${lead.id}${qs}`, {
        method: 'PATCH',
        body: JSON.stringify({ dm_status: val }),
      });
      setLead(res.lead);
      const labelMap = { unknown: '未检测', open: '可私信', restricted: '关私信/需互关' };
      message.success(`私信可达状态已更新为「${labelMap[val]}」`);
      onLeadMutated({ refreshList: true, refreshOverview: true });
    } catch (err: any) {
      message.error(err?.message || '更新私信状态失败');
    }
  };

  const handleResetExport = async () => {
    if (!lead) return;
    try {
      await api('/api/leads/bulk', {
        method: 'POST',
        body: JSON.stringify({ ids: [lead.id], action: 'reset_exported' }),
      });
      message.success('已重置为未导出');
      fetchLead(lead.id);
      onLeadMutated({ refreshList: true, refreshOverview: true });
    } catch (err: any) {
      message.error(err?.message || '重置失败');
    }
  };

  const handleTrashLead = async () => {
    if (!lead) return;
    try {
      await api(`/api/leads/${lead.id}`, { method: 'DELETE' });
      message.success('已移入回收站');
      onLeadMutated({ refreshList: true, refreshOverview: true });
      onClose();
    } catch (err: any) {
      message.error(err?.message || '移入回收站失败');
    }
  };

  const handleRestoreLead = async () => {
    if (!lead) return;
    try {
      await api(`/api/leads/${lead.id}/restore`, { method: 'POST' });
      message.success('已从回收站恢复');
      onLeadMutated({ refreshList: true, refreshOverview: true });
      fetchLead(lead.id);
    } catch (err: any) {
      message.error(err?.message || '恢复失败');
    }
  };

  const handleSaveAnnotation = async () => {
    if (!lead) return;
    if (!annLabel) {
      message.warning('请先选择一个人工标注标签');
      return;
    }
    const targetId = lead.id;
    const seq = nextAnnotationSeq(targetId);
    const draftBefore = getAnnotationDraftSeq(targetId);
    const annotatorClean = annAnnotator.trim();
    try {
      if (annotatorClean) window.localStorage.setItem('danzhao_annotator', annotatorClean);
    } catch {
      /* ignore */
    }
    setSavingAnn(true);
    try {
      const res = await api<{ annotation: LeadAnnotation }>(`/api/leads/${targetId}/annotation`, {
        method: 'PUT',
        body: JSON.stringify({
          label: annLabel,
          note: annNote.trim(),
          annotator: annotatorClean,
        }),
      });
      if (!isLatestAnnotationSeq(targetId, seq)) return;
      annotationCommittedSeqByLeadRef.current[String(targetId)] = seq;
      annotationLatestByLeadRef.current[String(targetId)] = res.annotation;
      const draftChanged = getAnnotationDraftSeq(targetId) !== draftBefore;
      setLead((prev) => (prev && prev.id === targetId ? { ...prev, annotation: res.annotation } : prev));
      if (!draftChanged && currentLeadIdRef.current === targetId) {
        setAnnLabel(res.annotation.label);
        setAnnNote(res.annotation.note || '');
      }
      message.success(`人工标注已保存（v${res.annotation.revision}）`);
      onLeadMutated({ refreshList: true, refreshEval: true, refreshSample: true });
    } catch (err: any) {
      if (isLatestAnnotationSeq(targetId, seq)) {
        message.error(err?.message || '保存标注失败');
      }
    } finally {
      if (isLatestAnnotationSeq(targetId, seq)) setSavingAnn(false);
    }
  };

  const handleClearAnnotation = async () => {
    if (!lead) return;
    const targetId = lead.id;
    const seq = nextAnnotationSeq(targetId);
    const draftBefore = getAnnotationDraftSeq(targetId);
    setSavingAnn(true);
    try {
      await api(`/api/leads/${targetId}/annotation`, { method: 'DELETE' });
      if (!isLatestAnnotationSeq(targetId, seq)) return;
      annotationCommittedSeqByLeadRef.current[String(targetId)] = seq;
      annotationLatestByLeadRef.current[String(targetId)] = null;
      const draftChanged = getAnnotationDraftSeq(targetId) !== draftBefore;
      setLead((prev) => (prev && prev.id === targetId ? { ...prev, annotation: null } : prev));
      if (!draftChanged && currentLeadIdRef.current === targetId) {
        setAnnLabel('');
        setAnnNote('');
      }
      message.success('已清除人工标注');
      onLeadMutated({ refreshList: true, refreshEval: true, refreshSample: true });
    } catch (err: any) {
      if (isLatestAnnotationSeq(targetId, seq)) {
        message.error(err?.message || '清除标注失败');
      }
    } finally {
      if (isLatestAnnotationSeq(targetId, seq)) setSavingAnn(false);
    }
  };

  const fitInfo = lead?.school_fit ? SCHOOL_FIT_META[lead.school_fit] : null;
  const publicPhones = lead?.contact?.phones || [];
  const publicWechat = lead?.contact?.wechat || [];
  const publicQq = lead?.contact?.qq || [];

  return (
    <Drawer
      open={open}
      onClose={onClose}
      width={680}
      destroyOnClose={false}
      rootClassName="dossier-drawer"
      styles={{ body: { padding: 0 } }}
    >
      <Spin spinning={loading && !lead}>
        {/* Clean Pure-White Institutional Dossier Header */}
        <div className="dossier-header">
          <div className="flex items-start justify-between gap-3">
            <div className="min-w-0">
              <div className="flex items-center gap-2 flex-wrap">
                <h2 className="m-0 text-[17px] font-semibold text-gray-900 truncate max-w-[340px]">
                  {lead?.nickname || '加载线索档案…'}
                </h2>
                {lead && (
                  <Tag color={lead.platform === 'xiaohongshu' ? 'red' : 'default'} className="!m-0">
                    {lead.platform === 'xiaohongshu' ? '小红书' : '抖音'}
                  </Tag>
                )}
                {!blindMode && lead?.grade && (
                  <span className={`grade-badge grade-${lead.grade}`}>
                    {lead.grade} 类 · {lead.score ?? 0} 分
                  </span>
                )}
                {lead?.data_mode === 'demo' && (
                  <Tag className="!m-0">演示数据</Tag>
                )}
                {lead?.is_deleted && (
                  <Tag color="red" className="!m-0">回收站中</Tag>
                )}
              </div>

              {lead && (
                <div className="mt-2 flex flex-wrap items-center gap-2.5 text-[12.5px] text-gray-500">
                  {lead.platform === 'xiaohongshu' ? (
                    <span className="text-gray-500">
                      {lead.platform_user_id ? `小红书ID：${lead.platform_user_id}` : '小红书评论用户'}
                    </span>
                  ) : lead.douyin_id ? (
                    <button
                      type="button"
                      onClick={async () => {
                        if (await copyText(lead.douyin_id!)) message.success(`已复制抖音号：${lead.douyin_id}`);
                      }}
                      className="inline-flex items-center gap-1 px-2 py-0.5 rounded bg-gray-100 hover:bg-gray-200 text-gray-800 border-0 transition cursor-pointer font-mono text-[12px]"
                    >
                      <span>{lead.douyin_id}</span>
                      <Copy className="w-3 h-3 text-gray-400" />
                    </button>
                  ) : (
                    <span className="text-gray-400">{lead.douyin_id_status_label || '抖音号未获取'}</span>
                  )}
                  {lead.profile_url && (
                    <a
                      href={lead.platform === 'xiaohongshu' ? adaptXhsUrl(lead.profile_url, xhsEdition) : lead.profile_url}
                      target="_blank"
                      rel="noreferrer"
                      className="inline-flex items-center gap-1 text-blue-700 hover:underline no-underline text-[12px]"
                    >
                      <span>{lead.platform === 'xiaohongshu' ? '小红书主页' : '抖音主页'}</span>
                      <ExternalLink className="w-3 h-3" />
                    </a>
                  )}
                  <span>属地：{lead.ip_location || lead.region || (lead.mentioned_region ? `文本:${lead.mentioned_region}` : '未知')}</span>
                  <span className="tabular-nums">
                    活跃：{lead.last_active_at ? fmtRelative(lead.last_active_at) : '活跃未知'}
                  </span>
                  {(lead.last_collected_at || lead.last_seen) && (
                    <span className="tabular-nums text-slate-400">
                      采集：{fmtRelative(lead.last_collected_at || lead.last_seen)}
                    </span>
                  )}
                </div>
              )}

              {!blindMode && lead && (fitInfo || (lead.matched_majors && lead.matched_majors.length > 0)) && (
                <div className="mt-2 flex flex-wrap items-center gap-1.5 text-[12px] text-gray-600">
                  {fitInfo && (
                    <span className="font-medium text-blue-700">{lead.school_fit_label || fitInfo.label}</span>
                  )}
                  {(lead.matched_majors || []).map((m) => (
                    <span key={m} className="text-gray-500">· {m}</span>
                  ))}
                </div>
              )}
            </div>

            <div className="flex items-center gap-1 shrink-0">
              <Tooltip title="上一条">
                <Button
                  size="small"
                  type="text"
                  disabled={!canPrev}
                  icon={<ChevronLeft className="w-4 h-4" />}
                  onClick={() => canPrev && onSelectLead(leadIds[currentIndex - 1])}
                />
              </Tooltip>
              <Tooltip title="下一条">
                <Button
                  size="small"
                  type="text"
                  disabled={!canNext}
                  icon={<ChevronRight className="w-4 h-4" />}
                  onClick={() => canNext && onSelectLead(leadIds[currentIndex + 1])}
                />
              </Tooltip>
              <Button
                size="small"
                type="text"
                aria-label="关闭抽屉"
                icon={<X className="w-4 h-4" />}
                onClick={onClose}
              />
            </div>
          </div>
        </div>

        {/* Drawer Body Tabs */}
        {lead && (
          <div className="px-5 py-3">
            <Tabs
              activeKey={activeTab}
              onChange={setActiveTab}
              items={[
                {
                  key: 'profile',
                  label: (
                    <span className="inline-flex items-center gap-1.5">
                      <UserCheck className="w-3.5 h-3.5" />
                      档案与跟进
                    </span>
                  ),
                  children: (
                    <div className="space-y-4 pb-6">
                      {/* Platform Identity Card */}
                      {lead.platform === 'xiaohongshu' ? (
                        <div className="bg-white rounded-xl border border-slate-200/80 p-3.5">
                          <div className="flex items-center justify-between gap-2 mb-2">
                            <span className="text-[13px] font-semibold text-navy-900">小红书账号与导出状态</span>
                            {lead.profile_url && (
                              <a
                                href={adaptXhsUrl(lead.profile_url, xhsEdition)}
                                target="_blank"
                                rel="noreferrer"
                                className="inline-flex items-center gap-1 text-[12px] text-[#007aff] hover:underline no-underline"
                              >
                                <span>打开小红书主页</span>
                                <ExternalLink className="w-3 h-3" />
                              </a>
                            )}
                          </div>
                          <div className="flex flex-wrap items-center gap-x-4 gap-y-1 text-[12.5px] text-slate-600">
                            <span>
                              用户 ID：<strong className="font-mono text-navy-900">{lead.platform_user_id || '未获取'}</strong>
                            </span>
                            {lead.export_count ? (
                              <span className="text-emerald-700">
                                已导出 {lead.export_count} 次（{lead.last_export_batch || fmtDateTime(lead.exported_at)}）
                              </span>
                            ) : (
                              <span className="text-slate-400">尚未导出</span>
                            )}
                          </div>
                        </div>
                      ) : (
                      <div className="bg-white rounded-xl border border-slate-200/80 p-3.5">
                        <div className="flex items-center justify-between gap-2 mb-2">
                          <span className="text-[13px] font-semibold text-navy-900">公开抖音号与身份</span>
                          <div className="flex items-center gap-1.5">
                            <Button
                              size="small"
                              icon={<RefreshCw className="w-3 h-3" />}
                              loading={lookingUp || lead.douyin_id_status === 'pending'}
                              onClick={handleTriggerLookup}
                            >
                              按需查询主页
                            </Button>
                            <Button size="small" onClick={() => setEditingDouyinId((v) => !v)}>
                              {editingDouyinId ? '取消编辑' : '人工录入'}
                            </Button>
                          </div>
                        </div>
                        <div className="flex flex-wrap items-center gap-x-4 gap-y-1 text-[12.5px] text-slate-600">
                          <span>
                            抖音号：<strong className="font-mono text-navy-900">{lead.douyin_id || '未获取'}</strong>
                          </span>
                          <span>来源：{lead.douyin_id_source_label || '—'}</span>
                          <span>状态：{lead.douyin_id_status_label || '—'}</span>
                          {lead.export_count ? (
                            <span className="text-emerald-700">
                              已导出 {lead.export_count} 次（{lead.last_export_batch || fmtDateTime(lead.exported_at)}）
                            </span>
                          ) : (
                            <span className="text-slate-400">尚未导出</span>
                          )}
                        </div>
                        {lead.douyin_id_error && (
                          <div className="mt-1.5 text-[12px] text-red-600 bg-red-50 px-2.5 py-1 rounded">
                            最近补全异常：{lead.douyin_id_error}
                          </div>
                        )}
                        {editingDouyinId && (
                          <div className="mt-2.5 flex items-center gap-2">
                            <Input
                              size="small"
                              value={manualDouyinId}
                              onChange={(e) => setManualDouyinId(e.target.value)}
                              placeholder="输入公开抖音号（留空保存可清除）"
                            />
                            <Button
                              type="primary"
                              size="small"
                              loading={savingIdentity}
                              onClick={handleSaveManualIdentity}
                            >
                              保存
                            </Button>
                          </div>
                        )}
                      </div>
                      )}

                      {/* DM Reachability Card */}
                      <div className="bg-white rounded-xl border border-slate-200/80 p-3.5">
                        <div className="flex flex-wrap items-center justify-between gap-2">
                          <div>
                            <div className="text-[13px] font-semibold text-navy-900">私信可达状态</div>
                            <div className="text-[11.5px] text-slate-500 mt-0.5">
                              {lead.dm_status_note
                                ? `${lead.dm_status_source === 'profile_check' ? '主页检测' : '人工标记'}：${lead.dm_status_note}`
                                : lead.platform === 'douyin'
                                  ? '补全抖音号时会自动顺路检测私密号与主页私信入口，也可手动标记'
                                  : '小红书网页端不暴露私信开关，联系后可一键标记避免同事重复跟进'}
                            </div>
                          </div>
                          <Segmented
                            size="small"
                            value={lead.dm_status || 'unknown'}
                            onChange={(v) => handleDmStatusChange(v as 'unknown' | 'open' | 'restricted')}
                            options={[
                              { label: '未检测', value: 'unknown' },
                              { label: '可私信', value: 'open' },
                              { label: '关私信/受限', value: 'restricted' },
                            ]}
                          />
                        </div>
                      </div>

                      {/* Score breakdown & School fit reasons (hidden in blind mode) */}
                      {!blindMode && (
                        <div className="bg-white rounded-xl border border-slate-200/80 p-3.5">
                          <div className="flex items-center justify-between mb-2">
                            <span className="text-[13px] font-semibold text-gray-900">
                              评分依据与招生建议
                            </span>
                            <div className="flex items-center gap-1.5 text-[12px] text-gray-500">
                              {lead.persona && lead.persona !== '未识别' && <Tag className="!m-0">{lead.persona}</Tag>}
                              {lead.need_type && lead.need_type !== '其他' && <Tag className="!m-0">{lead.need_type}</Tag>}
                              {lead.year_tag && lead.year_tag !== '未提及' && <Tag className="!m-0">{lead.year_tag}</Tag>}
                            </div>
                          </div>
                          {lead.advice && (
                            <div className="mb-2.5 px-3 py-2 rounded-lg bg-gray-50 border border-gray-200/80 text-[12.5px] text-gray-700">
                              <strong className="text-gray-900">跟进建议：</strong>
                              {lead.advice}
                            </div>
                          )}
                          {(lead.school_fit_reasons || []).length > 0 && (
                            <div className="mb-2.5 flex flex-wrap gap-1.5">
                              {lead.school_fit_reasons!.map((r, idx) => (
                                <Tag key={idx} color={lead.school_fit === 'mismatch' ? 'red' : undefined} className="!m-0">
                                  {r}
                                </Tag>
                              ))}
                            </div>
                          )}
                          {(lead.signals || []).length > 0 ? (
                            <div className="space-y-1.5">
                              {lead.signals!.map((s, idx) => (
                                <div
                                  key={idx}
                                  className="flex items-center justify-between text-[12.5px] py-1 border-b border-slate-100 last:border-0"
                                >
                                  <span className="text-slate-700">{s.label}</span>
                                  <span
                                    className={`font-semibold tabular-nums ${
                                      s.points > 0
                                        ? 'text-emerald-700'
                                        : s.points < 0
                                          ? 'text-red-600'
                                          : 'text-slate-400'
                                    }`}
                                  >
                                    {s.points > 0 ? `+${s.points}` : s.points}
                                  </span>
                                </div>
                              ))}
                            </div>
                          ) : (
                            <div className="text-[12.5px] text-slate-400">暂无命中评分信号</div>
                          )}
                        </div>
                      )}

                      {/* Follow-up Action Form */}
                      <div className="bg-white rounded-xl border border-slate-200/80 p-3.5">
                        <div className="text-[13px] font-semibold text-navy-900 mb-3">招生跟进记录</div>
                        <div className="grid grid-cols-2 gap-3 mb-2.5">
                          <div>
                            <div className="text-[12px] text-slate-500 mb-1">跟进状态</div>
                            <Select
                              className="w-full"
                              value={followStatus}
                              onChange={(v) => setFollowStatus(v)}
                              options={Object.entries(STATUS_META).map(([k, v]) => ({
                                value: k,
                                label: v.label,
                              }))}
                            />
                          </div>
                          <div>
                            <div className="text-[12px] text-slate-500 mb-1">下次回访日期</div>
                            <div className="flex items-center gap-1.5">
                              <Input
                                type="date"
                                value={followNextDate}
                                onChange={(e) => setFollowNextDate(e.target.value)}
                              />
                              <Tooltip title="3 天后回访">
                                <Button size="small" onClick={() => setFollowNextDate(addDaysStr(3))}>
                                  +3天
                                </Button>
                              </Tooltip>
                            </div>
                          </div>
                        </div>
                        <Input.TextArea
                          rows={2}
                          value={followNote}
                          onChange={(e) => setFollowNote(e.target.value)}
                          placeholder="记录沟通要点、意向专业、是否已加微信或约访校园…"
                        />
                        <div className="mt-2.5 flex justify-end">
                          <Button
                            type="primary"
                            icon={<Save className="w-3.5 h-3.5" />}
                            loading={savingFollow}
                            onClick={handleSaveFollow}
                          >
                            保存跟进
                          </Button>
                        </div>

                        {(lead.follow_logs || []).length > 0 && (
                          <div className="mt-3 pt-3 border-t border-slate-100 space-y-2">
                            <div className="text-[12px] font-medium text-slate-500">历史跟进记录</div>
                            {lead.follow_logs!.map((log) => (
                              <div
                                key={log.id}
                                className="text-[12.5px] bg-slate-50 rounded-lg px-3 py-2 border border-slate-100"
                              >
                                <div className="flex items-center justify-between text-[11.5px] text-slate-500 mb-1">
                                  <span className="font-semibold text-navy-700">
                                    {STATUS_META[log.status]?.label || log.status}
                                  </span>
                                  <span className="tabular-nums">{fmtDateTime(log.created_at)}</span>
                                </div>
                                <div className="text-slate-700">{log.note || '状态变更'}</div>
                              </div>
                            ))}
                          </div>
                        )}
                      </div>

                      {/* Contact Box */}
                      <div className="bg-white rounded-xl border border-slate-200/80 p-3.5">
                        <div className="flex items-center gap-1.5 text-[13px] font-semibold text-navy-900 mb-2">
                          <Phone className="w-3.5 h-3.5 text-navy-600" />
                          <span>联系方式（公开提取 + 人工补录）</span>
                        </div>
                        {(publicPhones.length > 0 || publicWechat.length > 0 || publicQq.length > 0) && (
                          <div className="mb-3 flex flex-wrap gap-1.5 text-[12px]">
                            {publicPhones.map((p) => (
                              <Tag key={p} color="green" className="cursor-pointer" onClick={() => copyText(p).then(() => message.success('已复制手机号'))}>
                                手机：{p}
                              </Tag>
                            ))}
                            {publicWechat.map((w) => (
                              <Tag key={w} color="blue" className="cursor-pointer" onClick={() => copyText(w).then(() => message.success('已复制微信'))}>
                                微信：{w}
                              </Tag>
                            ))}
                            {publicQq.map((q) => (
                              <Tag key={q} color="purple" className="cursor-pointer" onClick={() => copyText(q).then(() => message.success('已复制 QQ'))}>
                                QQ：{q}
                              </Tag>
                            ))}
                          </div>
                        )}
                        <div className="grid grid-cols-3 gap-2 mb-2">
                          <Input size="small" placeholder="补录手机号" value={mcPhone} onChange={(e) => setMcPhone(e.target.value)} />
                          <Input size="small" placeholder="补录微信号" value={mcWechat} onChange={(e) => setMcWechat(e.target.value)} />
                          <Input size="small" placeholder="补录 QQ" value={mcQq} onChange={(e) => setMcQq(e.target.value)} />
                        </div>
                        <div className="flex items-center gap-2">
                          <Input size="small" placeholder="联系备注（如家长电话 / 晚上方便接听）" value={mcNote} onChange={(e) => setMcNote(e.target.value)} />
                          <Button size="small" loading={savingContact} onClick={handleSaveManualContact}>
                            保存联系
                          </Button>
                        </div>
                      </div>

                      {/* Identity / Export / Trash Utilities */}
                      <div className="bg-white rounded-xl border border-slate-200/80 p-3.5 flex flex-wrap items-center justify-between gap-2">
                        <div className="flex items-center gap-1.5 flex-wrap">
                          <span className="text-[12px] text-slate-500">身份修正：</span>
                          <Button
                            size="small"
                            type={lead.manual_creator === 0 ? 'primary' : 'default'}
                            onClick={() => handleCreatorOverride(lead.manual_creator === 0 ? null : 0)}
                          >
                            标为真人考生
                          </Button>
                          <Button
                            size="small"
                            danger={lead.manual_creator === 1}
                            onClick={() => handleCreatorOverride(lead.manual_creator === 1 ? null : 1)}
                          >
                            标为机构/创作者
                          </Button>
                          {lead.is_exported && (
                            <Button size="small" onClick={handleResetExport}>
                              重置未导出
                            </Button>
                          )}
                        </div>
                        {lead.is_deleted ? (
                          <Button size="small" type="primary" icon={<RotateCcw className="w-3.5 h-3.5" />} onClick={handleRestoreLead}>
                            从回收站恢复
                          </Button>
                        ) : (
                          <Popconfirm
                            title="移入回收站？"
                            description="移入后将从列表隐藏，且下次重复采集到同一个人不会复活。"
                            onConfirm={handleTrashLead}
                          >
                            <Button size="small" danger icon={<Trash2 className="w-3.5 h-3.5" />}>
                              移入回收站
                            </Button>
                          </Popconfirm>
                        )}
                      </div>
                    </div>
                  ),
                },
                {
                  key: 'evidences',
                  label: (
                    <span className="inline-flex items-center gap-1.5">
                      <MessageSquare className="w-3.5 h-3.5" />
                      评论证据 ({lead.evidences?.length || lead.evidence_count || 0})
                    </span>
                  ),
                  children: (
                    <div className="space-y-3 pb-6">
                      {(lead.evidences || []).length === 0 ? (
                        <div className="text-center py-10 text-slate-400 text-[13px]">暂无评论证据</div>
                      ) : (
                        lead.evidences!.map((ev) => (
                          <div key={ev.id} className="bg-white rounded-xl border border-slate-200/80 p-3.5">
                            <div className="text-[14px] text-navy-900 font-medium leading-relaxed mb-2">
                              “{ev.text}”
                            </div>
                            <div className="flex flex-wrap items-center gap-2 text-[12px] text-slate-500">
                              {ev.keyword && <Tag color="blue">{ev.keyword}</Tag>}
                              {ev.author_region && <span>IP：{ev.author_region}</span>}
                              {ev.comment_published_at && (
                                <span className="tabular-nums">评论时间：{fmtDateTime(ev.comment_published_at)}</span>
                              )}
                              <span className="tabular-nums">采集：{fmtDateTime(ev.captured_at)}</span>
                            </div>
                            {(ev.video_title || ev.video_url) && (
                              <div className="mt-2 pt-2 border-t border-slate-100 flex items-center justify-between gap-2 text-[12px] text-slate-500">
                                <span className="truncate">{ev.video_title || ev.video_url}</span>
                                {ev.video_url && (
                                  <a
                                    href={lead.platform === 'xiaohongshu' ? adaptXhsUrl(ev.video_url, xhsEdition) : ev.video_url}
                                    target="_blank"
                                    rel="noreferrer"
                                    className="inline-flex items-center gap-1 text-navy-600 shrink-0 hover:underline"
                                  >
                                    {lead.platform === 'xiaohongshu' ? '原笔记' : '原视频'} <ExternalLink className="w-3 h-3" />
                                  </a>
                                )}
                              </div>
                            )}
                          </div>
                        ))
                      )}
                    </div>
                  ),
                },
                {
                  key: 'annotation',
                  label: (
                    <span className="inline-flex items-center gap-1.5">
                      <ShieldCheck className="w-3.5 h-3.5" />
                      人工标注
                      {lead.annotation && (
                        <span className="w-2 h-2 rounded-full bg-emerald-500 inline-block" />
                      )}
                    </span>
                  ),
                  children: (
                    <div className="bg-white rounded-xl border border-slate-200/80 p-4 space-y-4">
                      <div className="flex items-center justify-between">
                        <div>
                          <div className="text-[14px] font-semibold text-navy-900">人工质检标注</div>
                          <div className="text-[12px] text-slate-500">
                            {lead.annotation
                              ? `当前已标注：${lead.annotation.label_text || lead.annotation.label}（v${lead.annotation.revision} · ${fmtDateTime(lead.annotation.updated_at)}）`
                              : '尚未标注；人工标注受保护，重算评分或清理过期数据时绝不覆盖。'}
                          </div>
                        </div>
                        {lead.annotation && (
                          <Popconfirm title="确认清除该条人工标注？" onConfirm={handleClearAnnotation}>
                            <Button size="small" danger loading={savingAnn}>
                              清除标注
                            </Button>
                          </Popconfirm>
                        )}
                      </div>

                      <div className="grid grid-cols-2 gap-2.5">
                        {ANNOTATION_LABELS.map((opt) => {
                          const selected = annLabel === opt.key;
                          return (
                            <div
                              key={opt.key}
                              role="button"
                              tabIndex={0}
                              onClick={() => {
                                setAnnLabel(opt.key as AnnotationLabelKey);
                                bumpAnnotationDraftSeq(lead.id);
                              }}
                              onKeyDown={(e) => {
                                if (e.key === 'Enter' || e.key === ' ') {
                                  setAnnLabel(opt.key as AnnotationLabelKey);
                                  bumpAnnotationDraftSeq(lead.id);
                                }
                              }}
                              className={`annotation-option ${selected ? 'selected' : ''}`}
                            >
                              <div className="flex items-center justify-between mb-1">
                                <span className="font-semibold text-[13px] text-navy-900">{opt.label}</span>
                                {selected && <CheckCircle2 className="w-4 h-4 text-navy-600" />}
                              </div>
                              <div className="text-[11.5px] text-slate-500 leading-snug">{opt.desc}</div>
                            </div>
                          );
                        })}
                      </div>

                      <div className="grid grid-cols-3 gap-3">
                        <div className="col-span-1">
                          <div className="text-[12px] text-slate-500 mb-1">标注人</div>
                          <Input
                            id="annotationAnnotator"
                            placeholder="例如：张老师"
                            value={annAnnotator}
                            onChange={(e) => {
                              setAnnAnnotator(e.target.value);
                              bumpAnnotationDraftSeq(lead.id);
                            }}
                          />
                        </div>
                        <div className="col-span-2">
                          <div className="text-[12px] text-slate-500 mb-1">标注说明（选填）</div>
                          <Input
                            id="annotationNote"
                            placeholder="补充判断依据，便于后续校准规则…"
                            value={annNote}
                            onChange={(e) => {
                              setAnnNote(e.target.value);
                              bumpAnnotationDraftSeq(lead.id);
                            }}
                          />
                        </div>
                      </div>

                      <div className="flex justify-end gap-2 pt-1">
                        <Button
                          type="primary"
                          icon={<Save className="w-3.5 h-3.5" />}
                          loading={savingAnn}
                          onClick={handleSaveAnnotation}
                        >
                          保存人工标注
                        </Button>
                      </div>
                    </div>
                  ),
                },
              ]}
            />
          </div>
        )}
      </Spin>
    </Drawer>
  );
};
