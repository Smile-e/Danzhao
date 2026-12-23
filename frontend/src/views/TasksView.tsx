import React, { useEffect, useMemo, useState } from 'react';
import {
  Alert,
  Button,
  Checkbox,
  Input,
  InputNumber,
  Modal,
  Popconfirm,
  Progress,
  Select,
  Space,
  Switch,
  Tag,
  Tooltip,
  message,
} from 'antd';
import {
  Activity,
  BookmarkPlus,
  Download,
  ExternalLink,
  Eye,
  Play,
  PlayCircle,
  Radar,
  RefreshCw,
  RotateCcw,
  Square,
  Terminal,
  Trash2,
  Video,
} from 'lucide-react';
import {
  api,
  downloadExportFile,
  fmtDateTime,
  fmtDuration,
  parseTargetVideosPreview,
} from '../api/client';
import type {
  KeywordItem,
  OverviewData,
  SystemInfo,
  TaskItem,
  WatchedVideoItem,
} from '../types/radar';

interface TasksViewProps {
  overview: OverviewData | null;
  system: SystemInfo | null;
  keywords: KeywordItem[];
  tasks: TaskItem[];
  onReloadTasks: () => void;
  onReloadAll: () => void;
  onViewTaskLeads: (taskId: number, scope: 'new' | 'all', opts: { clean: boolean; hideMismatch: boolean }) => void;
}

const ACTIVE_STATUSES = new Set(['queued', 'running', 'stopping', 'waiting_verification']);

export const TasksView: React.FC<TasksViewProps> = ({
  overview,
  system,
  keywords,
  tasks,
  onReloadTasks,
  onReloadAll,
  onViewTaskLeads,
}) => {
  const settings = overview?.settings;
  const province = settings?.province || '湖南';

  const [taskName, setTaskName] = useState('');
  const [mode, setMode] = useState<'demo' | 'real'>('real');
  const [selectedKeywords, setSelectedKeywords] = useState<string[]>([]);
  const [extraInput, setExtraInput] = useState('');
  const [extraKeywords, setExtraKeywords] = useState<string[]>([]);
  const [targetVideosText, setTargetVideosText] = useState('');
  const [targetVideoLabel, setTargetVideoLabel] = useState('');
  const [ipFilter, setIpFilter] = useState(true);
  const [maxVideos, setMaxVideos] = useState<number>(12);
  const [maxComments, setMaxComments] = useState<number>(80);
  const [publishTime, setPublishTime] = useState<string>('180');
  const [commentMaxAgeDays, setCommentMaxAgeDays] = useState<string>('30');
  const [sortType, setSortType] = useState<string>('0');
  const [skipHours, setSkipHours] = useState<number>(24);
  const [includeReplies, setIncludeReplies] = useState<boolean>(true);
  const [submitting, setSubmitting] = useState(false);

  // Watchlist
  const [watchedVideos, setWatchedVideos] = useState<WatchedVideoItem[]>([]);
  const [watchLoading, setWatchLoading] = useState(false);

  // Batch export toggles
  const [cleanExport, setCleanExport] = useState(true);
  const [hideMismatch, setHideMismatch] = useState(true);

  // Log modal
  const [logModalOpen, setLogModalOpen] = useState(false);
  const [logTitle, setLogTitle] = useState('');
  const [logContent, setLogContent] = useState('');
  const [logTaskId, setLogTaskId] = useState<number | null>(null);

  const enabledKeywords = useMemo(() => keywords.filter((k) => k.enabled), [keywords]);
  const parsedTargetVideos = useMemo(() => parseTargetVideosPreview(targetVideosText), [targetVideosText]);

  // Sync defaults from settings
  useEffect(() => {
    if (settings) {
      setMaxVideos(Number(settings.max_videos_per_keyword || 12));
      setMaxComments(Number(settings.max_comments_per_video || 80));
      setIpFilter(Boolean(Number(settings.only_target_province ?? 1)));
    }
  }, [settings?.max_videos_per_keyword, settings?.max_comments_per_video, settings?.only_target_province]);

  // Initialize default selection once keywords load
  useEffect(() => {
    if (selectedKeywords.length === 0 && enabledKeywords.length > 0) {
      const anchored = enabledKeywords.filter((k) => k.province_anchored).slice(0, 6);
      const initial = (anchored.length ? anchored : enabledKeywords.slice(0, 6)).map((k) => k.keyword);
      setSelectedKeywords(initial);
    }
  }, [enabledKeywords.length]);

  const loadWatchedVideos = async () => {
    setWatchLoading(true);
    try {
      const res = await api<{ items: WatchedVideoItem[] }>('/api/watched-videos');
      setWatchedVideos(res.items || []);
    } catch {
      /* ignore */
    } finally {
      setWatchLoading(false);
    }
  };

  useEffect(() => {
    loadWatchedVideos();
  }, []);

  const schoolGroups = useMemo(() => {
    const map = new Map<string, string[]>();
    enabledKeywords.forEach((k) => {
      if (k.is_school_pack && k.school_pack_group) {
        const list = map.get(k.school_pack_group) || [];
        list.push(k.keyword);
        map.set(k.school_pack_group, list);
      }
    });
    return Array.from(map.entries());
  }, [enabledKeywords]);

  const broadSelected = useMemo(() => {
    const map = new Map(keywords.map((k) => [k.keyword, k]));
    return selectedKeywords.filter((kw) => {
      const item = map.get(kw);
      return item && !item.province_anchored;
    });
  }, [selectedKeywords, keywords]);

  const toggleKeyword = (kw: string) => {
    setSelectedKeywords((prev) => (prev.includes(kw) ? prev.filter((x) => x !== kw) : [...prev, kw]));
  };

  const handleAddExtra = () => {
    const parts = extraInput
      .split(/[,，\n]/)
      .map((s) => s.trim())
      .filter(Boolean);
    if (!parts.length) return;
    setExtraKeywords((prev) => Array.from(new Set([...prev, ...parts])));
    setExtraInput('');
  };

  const handleSaveWatchedVideos = async () => {
    if (!parsedTargetVideos.length) {
      message.warning('请先在输入框中粘贴至少一条有效抖音视频链接');
      return;
    }
    try {
      const res = await api<{ added?: number; updated?: number }>('/api/watched-videos', {
        method: 'POST',
        body: JSON.stringify({
          urls: parsedTargetVideos.map((v) => v.normalized),
          label: targetVideoLabel.trim() || '常盯视频',
        }),
      });
      message.success(`已保存至常盯清单（新增 ${res.added ?? 0}，更新 ${res.updated ?? 0}）`);
      loadWatchedVideos();
    } catch (err: any) {
      message.error(err?.message || '保存常盯清单失败');
    }
  };

  const handleScanWatchedNow = async () => {
    try {
      const res = await api<{ task: TaskItem }>('/api/watched-videos/scan', {
        method: 'POST',
        body: JSON.stringify({
          auto_start: true,
          max_comments_per_video: maxComments,
          comment_max_age_days: Number(commentMaxAgeDays || 30),
          include_replies: includeReplies,
          only_target_province: ipFilter,
        }),
      });
      message.success(`常盯视频回扫任务 #${res.task?.id} 已启动`);
      onReloadTasks();
    } catch (err: any) {
      message.error(err?.message || '启动回扫失败');
    }
  };

  const handleToggleWatched = async (item: WatchedVideoItem, enabled: boolean) => {
    try {
      await api(`/api/watched-videos/${item.id}`, {
        method: 'PATCH',
        body: JSON.stringify({ enabled }),
      });
      loadWatchedVideos();
    } catch (err: any) {
      message.error(err?.message || '更新失败');
    }
  };

  const handleDeleteWatched = async (id: number) => {
    try {
      await api(`/api/watched-videos/${id}`, { method: 'DELETE' });
      loadWatchedVideos();
    } catch (err: any) {
      message.error(err?.message || '删除失败');
    }
  };

  const handleSubmitTask = async () => {
    const allKeywords = Array.from(new Set([...selectedKeywords, ...extraKeywords]));
    const targetUrls = parsedTargetVideos.map((v) => v.normalized);
    if (!allKeywords.length && !targetUrls.length) {
      message.warning('请至少选择一个关键词，或粘贴指定抖音视频链接');
      return;
    }
    setSubmitting(true);
    try {
      const payload: Record<string, any> = {
        name: taskName.trim() || undefined,
        mode,
        keywords: allKeywords,
        target_videos: targetUrls,
        target_video_label: targetVideoLabel.trim() || '定向视频',
        only_target_province: ipFilter,
        max_videos_per_keyword: maxVideos,
        max_comments_per_video: maxComments,
        publish_time: Number(publishTime),
        comment_max_age_days: Number(commentMaxAgeDays),
        sort_type: Number(sortType),
        skip_scanned_hours: skipHours,
        include_replies: includeReplies,
      };
      const res = await api<{ task: TaskItem }>('/api/tasks', {
        method: 'POST',
        body: JSON.stringify(payload),
      });
      message.success(`采集任务 #${res.task?.id} 已启动`);
      setTaskName('');
      onReloadTasks();
    } catch (err: any) {
      message.error(err?.message || '启动采集任务失败');
    } finally {
      setSubmitting(false);
    }
  };

  const handleTaskAction = async (taskId: number, action: 'stop' | 'restart' | 'retry-failed' | 'delete') => {
    try {
      if (action === 'delete') {
        await api(`/api/tasks/${taskId}`, { method: 'DELETE' });
        message.success(`任务 #${taskId} 已删除`);
      } else {
        await api(`/api/tasks/${taskId}/${action}`, { method: 'POST', body: JSON.stringify({}) });
        message.success(
          action === 'stop'
            ? `已停止任务 #${taskId}`
            : action === 'restart'
              ? `任务 #${taskId} 已重新启动`
              : `已发起失败项重试任务`,
        );
      }
      onReloadAll();
    } catch (err: any) {
      message.error(err?.message || '操作失败');
    }
  };

  const handleExportTaskBatch = async (taskId: number, scope: 'new' | 'all', fmt: 'xlsx' | 'csv') => {
    const params = new URLSearchParams({ task_id: String(taskId), task_scope: scope });
    if (cleanExport) {
      params.set('hide_noise', '1');
      params.set('hide_creator', '1');
    }
    if (hideMismatch) {
      params.set('hide_mismatch', '1');
    }
    const url = fmt === 'xlsx' ? `/api/leads/export.xlsx?${params}` : `/api/leads/export?${params}`;
    try {
      const { filename } = await downloadExportFile(url, `单招线索_任务${taskId}.${fmt}`);
      message.success(`已导出：${filename}`);
      onReloadAll();
    } catch (err: any) {
      message.error(err?.message || '导出失败');
    }
  };

  const openLogModal = async (taskId: number) => {
    setLogTaskId(taskId);
    setLogModalOpen(true);
    setLogTitle(`任务 #${taskId} 运行日志`);
    setLogContent('正在读取日志…');
    try {
      const res = await api<{ log: string; task: TaskItem }>(`/api/tasks/${taskId}/log`);
      setLogTitle(`任务 #${taskId} · ${res.task?.name || ''} 运行日志`);
      setLogContent(res.log || '暂无日志输出');
    } catch (err: any) {
      setLogContent(`日志读取失败：${err?.message || ''}`);
    }
  };

  const enabledWatchedCount = watchedVideos.filter((v) => v.enabled).length;

  return (
    <div id="view-tasks" className="space-y-5">
      {/* Task Builder Card */}
      <div className="bg-white rounded-xl border border-[#e4eaf3] shadow-sm overflow-hidden">
        <div className="px-5 py-3.5 bg-[#fafcff] border-b border-[#eef2f7] flex items-center justify-between">
          <div>
            <h2 className="m-0 text-[15px] font-bold text-navy-900">发起抖音单招线索采集</h2>
            <p className="m-0 mt-0.5 text-[12.5px] text-slate-500">
              搜索本省关键词或定向视频链接 → 提取公开评论与 IP 属地 → 自动本校评分入库
            </p>
          </div>
          {system && (
            <Tag color={system.chrome_cookies_exists ? 'success' : 'warning'} className="!m-0">
              {system.chrome_cookies_exists ? '抖音登录态已就绪' : '尚未登录抖音（请先在系统设置中扫码）'}
            </Tag>
          )}
        </div>

        <div className="p-5 space-y-5">
          {/* Row 1: Name & Mode */}
          <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
            <div>
              <div className="text-[12.5px] font-medium text-slate-700 mb-1.5">
                任务名称 <span className="text-slate-400 font-normal">（选填，留空自动生成）</span>
              </div>
              <Input
                value={taskName}
                onChange={(e) => setTaskName(e.target.value)}
                maxLength={80}
                placeholder="例如：12 月湖南单招精准线索扫描…"
              />
            </div>
            <div>
              <div className="text-[12.5px] font-medium text-slate-700 mb-1.5">采集模式</div>
              <div className="grid grid-cols-2 gap-2.5">
                {[
                  {
                    key: 'real' as const,
                    title: '真实采集',
                    desc: '调用本机 Chrome 抓取抖音评论',
                    icon: <Radar className="w-4 h-4" />,
                  },
                  {
                    key: 'demo' as const,
                    title: '演示采集',
                    desc: '使用内置合成数据体验流程',
                    icon: <PlayCircle className="w-4 h-4" />,
                  },
                ].map((opt) => {
                  const active = mode === opt.key;
                  return (
                    <button
                      key={opt.key}
                      type="button"
                      onClick={() => setMode(opt.key)}
                      className={`flex items-center gap-2.5 px-3 py-2 rounded-lg border text-left transition cursor-pointer ${
                        active
                          ? 'bg-[#eff5fd] border-navy-600 text-navy-900 shadow-sm'
                          : 'bg-white border-slate-200 text-slate-600 hover:border-slate-300'
                      }`}
                    >
                      <span className={active ? 'text-navy-600' : 'text-slate-400'}>{opt.icon}</span>
                      <div className="min-w-0">
                        <div className="text-[13px] font-semibold leading-tight">{opt.title}</div>
                        <div className="text-[11px] text-slate-500 truncate mt-0.5">{opt.desc}</div>
                      </div>
                    </button>
                  );
                })}
              </div>
            </div>
          </div>

          {/* Row 2: Keyword Picker */}
          <div className="space-y-2.5">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div className="text-[12.5px] font-medium text-slate-700">
                选择采集关键词 <span className="text-navy-600 font-semibold tabular-nums">（已选 {selectedKeywords.length} 个）</span>
              </div>
              <Space size={6} wrap>
                <Button
                  size="small"
                  type="primary"
                  ghost
                  onClick={() =>
                    setSelectedKeywords(enabledKeywords.filter((k) => k.is_school_pack).map((k) => k.keyword))
                  }
                >
                  全部本校词
                </Button>
                <Button
                  size="small"
                  onClick={() =>
                    setSelectedKeywords(enabledKeywords.filter((k) => k.province_anchored).map((k) => k.keyword))
                  }
                >
                  只选本省精准词
                </Button>
                <Button size="small" onClick={() => setSelectedKeywords(enabledKeywords.map((k) => k.keyword))}>
                  全选启用词
                </Button>
                <Button size="small" type="text" onClick={() => setSelectedKeywords([])}>
                  清空
                </Button>
              </Space>
            </div>

            {schoolGroups.length > 0 && (
              <div className="flex flex-wrap items-center gap-1.5 text-[12px]">
                <span className="text-gray-400">快捷词包：</span>
                {schoolGroups.map(([grp, kws]) => (
                  <button
                    key={grp}
                    type="button"
                    onClick={() => setSelectedKeywords((prev) => Array.from(new Set([...prev, ...kws])))}
                    className="px-2 py-0.5 rounded bg-gray-100 hover:bg-gray-200 text-gray-700 border-0 text-[12px] cursor-pointer transition"
                  >
                    + {grp} ({kws.length})
                  </button>
                ))}
              </div>
            )}

            <div className="p-3 rounded-lg bg-[#fafafa] border border-gray-200/80 flex flex-wrap gap-1.5 max-h-[145px] overflow-y-auto">
              {enabledKeywords.length === 0 ? (
                <span className="text-[12.5px] text-gray-400">暂无已启用的关键词，请先前往「关键词库」启用或配置本校词库。</span>
              ) : (
                enabledKeywords.map((item) => {
                  const checked = selectedKeywords.includes(item.keyword);
                  return (
                    <button
                      key={item.id}
                      type="button"
                      onClick={() => toggleKeyword(item.keyword)}
                      className={`px-2.5 py-1 rounded-md text-[12px] border transition cursor-pointer ${
                        checked
                          ? 'bg-gray-900 text-white border-gray-900'
                          : 'bg-white text-gray-700 border-gray-200 hover:border-gray-400'
                      }`}
                    >
                      {item.keyword}
                    </button>
                  );
                })
              )}
            </div>

            {broadSelected.length > 0 && (
              <Alert
                type="warning"
                showIcon
                message={`已选中 ${broadSelected.length} 个未带「${province}」地域/院校锚点的泛全国词（${broadSelected.slice(0, 4).join('、')}），外省视频占比会偏高。`}
              />
            )}

            <div className="flex items-center gap-2">
              <Input
                size="small"
                value={extraInput}
                onChange={(e) => setExtraInput(e.target.value)}
                onPressEnter={handleAddExtra}
                placeholder="临时补充关键词，多个用逗号分隔…"
              />
              <Button size="small" onClick={handleAddExtra}>
                加入本次
              </Button>
            </div>
            {extraKeywords.length > 0 && (
              <div className="flex flex-wrap gap-1.5">
                {extraKeywords.map((kw) => (
                  <Tag
                    key={kw}
                    closable
                    color="blue"
                    onClose={() => setExtraKeywords((prev) => prev.filter((x) => x !== kw))}
                  >
                    临时：{kw}
                  </Tag>
                ))}
              </div>
            )}
          </div>

          {/* Row 3: Targeted Videos & Watchlist */}
          <div className="rounded-xl border border-[#dce6f4] bg-[#f8fbff] p-4 space-y-3">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div className="flex items-center gap-2 text-[13px] font-semibold text-navy-900">
                <Video className="w-4 h-4 text-navy-600" />
                <span>指定抖音视频链接（定向挖评 · 选填）</span>
                <Tag color="blue" className="!m-0 tabular-nums">{parsedTargetVideos.length} 条有效</Tag>
              </div>
              <div className="flex items-center gap-2 flex-wrap">
                <Input
                  size="small"
                  value={targetVideoLabel}
                  onChange={(e) => setTargetVideoLabel(e.target.value)}
                  placeholder="来源标签（如：宿舍实拍）"
                  style={{ width: 170 }}
                />
                <Button size="small" icon={<BookmarkPlus className="w-3.5 h-3.5" />} onClick={handleSaveWatchedVideos}>
                  加入常盯清单
                </Button>
                <Button size="small" type="text" onClick={() => setTargetVideosText('')}>
                  清空
                </Button>
              </div>
            </div>
            <Input.TextArea
              rows={2}
              value={targetVideosText}
              onChange={(e) => setTargetVideosText(e.target.value)}
              placeholder="每行粘贴一条抖音视频/图文链接（/video/ 或 /note/）、v.douyin.com 短链、19位视频ID，或直接粘贴抖音分享口令。粘贴后可不选关键词，直接定向挖评论区。"
            />

            {/* Watchlist Section */}
            <div className="bg-white rounded-lg border border-slate-200/80 p-3 space-y-2">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <span className="text-[12.5px] font-semibold text-navy-900">
                  常盯视频清单 <span className="text-slate-400 font-normal">（共 {watchedVideos.length} 条 · 启用 {enabledWatchedCount} 条）</span>
                </span>
                <Space size={6}>
                  <Button
                    size="small"
                    disabled={enabledWatchedCount === 0}
                    onClick={() => {
                      const urls = watchedVideos.filter((v) => v.enabled).map((v) => v.url);
                      setTargetVideosText((prev) => (prev.trim() ? `${prev.trim()}\n${urls.join('\n')}` : urls.join('\n')));
                    }}
                  >
                    填入输入框
                  </Button>
                  <Button
                    size="small"
                    type="primary"
                    disabled={enabledWatchedCount === 0}
                    loading={watchLoading}
                    icon={<RefreshCw className="w-3 h-3" />}
                    onClick={handleScanWatchedNow}
                  >
                    一键回扫新评论
                  </Button>
                </Space>
              </div>
              {watchedVideos.length === 0 ? (
                <div className="text-[12px] text-slate-400">暂无常盯视频；可粘贴本校官号/宿舍实拍/竞品爆款视频后点击“加入常盯清单”。</div>
              ) : (
                <div className="space-y-1.5 max-h-[140px] overflow-y-auto">
                  {watchedVideos.map((v) => (
                    <div key={v.id} className="flex items-center justify-between gap-2 text-[12px] px-2.5 py-1.5 rounded bg-slate-50 border border-slate-100">
                      <div className="flex items-center gap-2 min-w-0">
                        <Switch size="small" checked={v.enabled} onChange={(val) => handleToggleWatched(v, val)} />
                        <Tag className="!m-0">{v.label || '定向视频'}</Tag>
                        <a href={v.url} target="_blank" rel="noreferrer" className="text-navy-700 truncate hover:underline">
                          {v.url}
                        </a>
                      </div>
                      <div className="flex items-center gap-2 shrink-0 text-slate-400">
                        <span>回扫 {v.scan_count || 0} 次</span>
                        <Popconfirm title="移除这条常盯视频？" onConfirm={() => handleDeleteWatched(v.id)}>
                          <Button type="text" size="small" danger icon={<Trash2 className="w-3 h-3" />} />
                        </Popconfirm>
                      </div>
                    </div>
                  ))}
                </div>
              )}
            </div>
          </div>

          {/* Row 4: Collection Parameters */}
          <div className="grid grid-cols-2 md:grid-cols-3 xl:grid-cols-6 gap-3">
            <div>
              <div className="text-[12px] text-slate-600 mb-1">每词最多视频数</div>
              <InputNumber min={1} max={200} value={maxVideos} onChange={(v) => setMaxVideos(Number(v || 12))} className="w-full" />
            </div>
            <div>
              <div className="text-[12px] text-slate-600 mb-1">每视频评论上限</div>
              <InputNumber min={1} max={500} value={maxComments} onChange={(v) => setMaxComments(Number(v || 80))} className="w-full" />
            </div>
            <div>
              <div className="text-[12px] text-slate-600 mb-1">视频发布时间</div>
              <Select
                className="w-full"
                value={publishTime}
                onChange={setPublishTime}
                options={[
                  { value: '0', label: '不限时间' },
                  { value: '1', label: '最近 1 天' },
                  { value: '7', label: '最近 7 天' },
                  { value: '180', label: '最近半年（推荐）' },
                ]}
              />
            </div>
            <div>
              <div className="text-[12px] text-slate-600 mb-1">评论新鲜度过滤</div>
              <Select
                className="w-full"
                value={commentMaxAgeDays}
                onChange={setCommentMaxAgeDays}
                options={[
                  { value: '7', label: '近 7 天评论' },
                  { value: '14', label: '近 14 天评论' },
                  { value: '30', label: '近 30 天（推荐）' },
                  { value: '60', label: '近 60 天评论' },
                  { value: '90', label: '近 90 天评论' },
                  { value: '0', label: '不限评论时间' },
                ]}
              />
            </div>
            <div>
              <div className="text-[12px] text-slate-600 mb-1">搜索排序方式</div>
              <Select
                className="w-full"
                value={sortType}
                onChange={setSortType}
                options={[
                  { value: '0', label: '综合排序' },
                  { value: '2', label: '最新发布' },
                  { value: '1', label: '最多点赞' },
                ]}
              />
            </div>
            <div>
              <div className="text-[12px] text-slate-600 mb-1">视频冷却（小时）</div>
              <InputNumber min={0} max={720} value={skipHours} onChange={(v) => setSkipHours(Number(v ?? 24))} className="w-full" />
            </div>
          </div>

          <div className="flex flex-wrap items-center justify-between gap-3 pt-2 border-t border-slate-100">
            <div className="flex flex-wrap items-center gap-5 text-[12.5px]">
              <Checkbox checked={ipFilter} onChange={(e) => setIpFilter(e.target.checked)}>
                只保留 IP 属地为 <strong>{province}</strong> 的真实评论
              </Checkbox>
              <Checkbox checked={includeReplies} onChange={(e) => setIncludeReplies(e.target.checked)}>
                自动展开楼中楼二级回复（每视频最多 5 处）
              </Checkbox>
            </div>
            <Button
              type="primary"
              size="large"
              icon={<Play className="w-4 h-4" />}
              loading={submitting}
              onClick={handleSubmitTask}
            >
              开始采集
            </Button>
          </div>
        </div>
      </div>

      {/* Task History Header */}
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="flex items-center gap-2">
          <Activity className="w-4 h-4 text-navy-600" />
          <h2 className="m-0 text-[15px] font-bold text-navy-900">
            采集任务记录 <span className="text-[12.5px] text-slate-500 font-normal ml-1">({tasks.length} 个任务)</span>
          </h2>
        </div>
        <div className="flex flex-wrap items-center gap-4 text-[12.5px]">
          <Checkbox checked={cleanExport} onChange={(e) => setCleanExport(e.target.checked)}>
            本批导出过滤人机与机构
          </Checkbox>
          <Checkbox checked={hideMismatch} onChange={(e) => setHideMismatch(e.target.checked)}>
            排除排斥民办/慎跟
          </Checkbox>
          <Button size="small" icon={<RefreshCw className="w-3.5 h-3.5" />} onClick={onReloadTasks}>
            刷新
          </Button>
        </div>
      </div>

      {/* Task Cards */}
      <div className="space-y-3">
        {tasks.length === 0 ? (
          <div className="bg-white rounded-xl border border-[#e4eaf3] p-10 text-center text-slate-400 text-[13px]">
            暂无采集任务记录，点击上方「开始采集」发起第一次扫描。
          </div>
        ) : (
          tasks.map((task) => {
            const active = ACTIVE_STATUSES.has(task.status);
            const st = task.stats || {};
            const bc = task.batch_counts || {};
            const newLeads = bc.new_leads ?? st.new_leads ?? 0;
            const allLeads = bc.all_leads ?? newLeads + (st.updated_leads || 0);
            const pct = active ? Math.min(99, Number(st.progress || 10)) : 100;
            const statusColor =
              task.status === 'completed'
                ? 'success'
                : task.status === 'partial_success'
                  ? 'warning'
                  : active
                    ? 'processing'
                    : task.status === 'failed'
                      ? 'error'
                      : 'default';

            return (
              <div key={task.id} className="bg-white rounded-xl border border-[#e4eaf3] shadow-sm p-4 space-y-3">
                <div className="flex flex-wrap items-start justify-between gap-2">
                  <div>
                    <div className="flex items-center gap-2 flex-wrap">
                      <span className="text-[14.5px] font-bold text-navy-900">{task.name}</span>
                      <Tag color={statusColor} className="!m-0">
                        {task.status_label || task.status}
                      </Tag>
                      <Tag color={task.mode === 'real' ? 'blue' : 'default'} className="!m-0">
                        {task.mode === 'real' ? '真实采集' : '演示模式'}
                      </Tag>
                    </div>
                    <div className="mt-1 text-[12px] text-slate-500 tabular-nums">
                      #{task.id} · 创建 {fmtDateTime(task.created_at)}
                      {task.keywords?.length ? ` · ${task.keywords.length} 个关键词` : ''}
                      {task.started_at && task.finished_at ? ` · 耗时 ${fmtDuration(task.started_at, task.finished_at)}` : ''}
                    </div>
                  </div>
                  <div className="flex items-center gap-1.5 flex-wrap">
                    <Button size="small" icon={<Terminal className="w-3.5 h-3.5" />} onClick={() => openLogModal(task.id)}>
                      日志
                    </Button>
                    {active ? (
                      <Button size="small" danger icon={<Square className="w-3 h-3" />} onClick={() => handleTaskAction(task.id, 'stop')}>
                        停止
                      </Button>
                    ) : (
                      <>
                        {(task.failed_items?.length || 0) > 0 && (
                          <Button size="small" onClick={() => handleTaskAction(task.id, 'retry-failed')}>
                            重试失败项 ({task.failed_items?.length})
                          </Button>
                        )}
                        <Button size="small" icon={<RotateCcw className="w-3 h-3" />} onClick={() => handleTaskAction(task.id, 'restart')}>
                          重跑
                        </Button>
                        <Popconfirm title={`确认删除任务 #${task.id} 的记录？（不会删除已入库线索）`} onConfirm={() => handleTaskAction(task.id, 'delete')}>
                          <Button size="small" type="text" danger icon={<Trash2 className="w-3.5 h-3.5" />} />
                        </Popconfirm>
                      </>
                    )}
                  </div>
                </div>

                <Progress
                  percent={pct}
                  size="small"
                  status={task.status === 'failed' ? 'exception' : active ? 'active' : 'normal'}
                  strokeColor={task.status === 'failed' ? '#dc2626' : '#1e4d8c'}
                />

                <div className="flex flex-wrap gap-1.5 text-[12px] tabular-nums">
                  <Tag className="!m-0">视频成功 {st.videos_succeeded ?? 0}/{st.videos_attempted ?? st.scanned_videos ?? 0}</Tag>
                  <Tag className="!m-0">评论 {st.comments_seen ?? 0}</Tag>
                  <Tag color="blue" className="!m-0">本次新增 {newLeads}</Tag>
                  <Tag className="!m-0">更新线索 {st.updated_leads ?? 0}</Tag>
                  <Tag className="!m-0">新证据 {st.new_evidence ?? 0}</Tag>
                  {(st.filtered_region || 0) > 0 && <Tag color="orange" className="!m-0">滤外省评论 {st.filtered_region}</Tag>}
                  {(st.skipped_videos_region || 0) > 0 && <Tag className="!m-0">跳外省视频 {st.skipped_videos_region}</Tag>}
                  {(st.skipped_videos_dup || 0) > 0 && <Tag className="!m-0">跳冷却视频 {st.skipped_videos_dup}</Tag>}
                  {(st.filtered_stale_comments || 0) > 0 && <Tag className="!m-0">滤陈旧评论 {st.filtered_stale_comments}</Tag>}
                </div>

                {(task.error || task.failure_reason || st.message) && (
                  <div
                    className={`text-[12px] px-3 py-1.5 rounded-lg ${
                      task.error || task.failure_reason
                        ? 'bg-red-50 text-red-700 border border-red-200/70'
                        : 'bg-slate-50 text-slate-600'
                    }`}
                  >
                    {task.error || task.failure_reason || st.message}
                  </div>
                )}

                {task.keywords?.length > 0 && (
                  <div className="flex flex-wrap gap-1">
                    {task.keywords.map((kw) => (
                      <span key={kw} className="px-2 py-0.5 rounded bg-slate-100 text-slate-600 text-[11.5px]">
                        {kw}
                      </span>
                    ))}
                  </div>
                )}

                {/* Per-task batch viewing & exporting bar */}
                {!active && (newLeads > 0 || allLeads > 0) && (
                  <div className="pt-2.5 border-t border-slate-100 flex flex-wrap items-center justify-between gap-2">
                    <div className="text-[12px] text-slate-500">
                      按批次隔离查看或导出（避免与历史批次重复导出）
                    </div>
                    <Space size={6} wrap>
                      <Button
                        size="small"
                        icon={<Eye className="w-3.5 h-3.5" />}
                        onClick={() => onViewTaskLeads(task.id, 'new', { clean: cleanExport, hideMismatch })}
                      >
                        查看本批新增 ({newLeads})
                      </Button>
                      <Button
                        size="small"
                        type="primary"
                        icon={<Download className="w-3.5 h-3.5" />}
                        onClick={() => handleExportTaskBatch(task.id, 'new', 'xlsx')}
                      >
                        导出本批新增 Excel
                      </Button>
                      <Button size="small" onClick={() => handleExportTaskBatch(task.id, 'new', 'csv')}>
                        CSV
                      </Button>
                      {allLeads > newLeads && (
                        <Tooltip title="包含本次任务为老线索补充的新评论">
                          <Button
                            size="small"
                            type="dashed"
                            onClick={() => handleExportTaskBatch(task.id, 'all', 'xlsx')}
                          >
                            导出全部命中 ({allLeads})
                          </Button>
                        </Tooltip>
                      )}
                    </Space>
                  </div>
                )}
              </div>
            );
          })
        )}
      </div>

      {/* Task Log Modal */}
      <Modal
        open={logModalOpen}
        onCancel={() => setLogModalOpen(false)}
        title={logTitle}
        width={780}
        footer={[
          <Button key="refresh" icon={<RefreshCw className="w-3.5 h-3.5" />} onClick={() => logTaskId && openLogModal(logTaskId)}>
            刷新日志
          </Button>,
          <Button key="close" type="primary" onClick={() => setLogModalOpen(false)}>
            关闭
          </Button>,
        ]}
      >
        <pre className="bg-[#0b1f3a] text-[#e2ecf8] p-4 rounded-lg text-[12px] leading-relaxed max-h-[460px] overflow-auto font-mono whitespace-pre-wrap break-all m-0">
          {logContent}
        </pre>
      </Modal>
    </div>
  );
};
