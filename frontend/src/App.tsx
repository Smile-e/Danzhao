import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { App as AntApp, Badge, Button, ConfigProvider, Layout, Menu, Space, Tooltip, message } from 'antd';
import zhCN from 'antd/locale/zh_CN';
import {
  Activity,
  PanelLeftClose,
  PanelLeftOpen,
  Plus,
  Settings,
  ShieldCheck,
  SlidersHorizontal,
  Tag as TagIcon,
  Upload,
  Users,
} from 'lucide-react';
import { api, buildFilterParams, defaultFilters } from './api/client';
import { SchoolCrest } from './components/SchoolCrest';
import { campusTheme } from './styles/theme';
import type {
  KeywordItem,
  KeywordSummary,
  LeadFilters,
  LeadItem,
  OverviewData,
  SystemInfo,
  TaskItem,
  ViewKey,
} from './types/radar';
import { LeadsView } from './views/LeadsView';
import { TasksView } from './views/TasksView';
import { KeywordsView } from './views/KeywordsView';
import { ScoringView } from './views/ScoringView';
import { EvaluationView } from './views/EvaluationView';
import { ImportView } from './views/ImportView';
import { SettingsView } from './views/SettingsView';

const { Sider, Header, Content } = Layout;

const BLIND_KEY = 'danzhao_blind_mode';
const CLEAN_KEY = 'danzhao_clean_mode';
const ACTIVE_TASK_STATUSES = new Set(['queued', 'running', 'stopping', 'waiting_verification']);

const VIEW_META: Record<ViewKey, { title: string; subtitle: string }> = {
  leads: {
    title: '线索池',
    subtitle: '抖音公开评论单招意向识别与跟进工作台',
  },
  tasks: {
    title: '采集任务',
    subtitle: '关键词批量扫描、指定视频定向挖评与按批次导出',
  },
  keywords: {
    title: '关键词库',
    subtitle: '省内地域锚点词与本校四层词包治理',
  },
  scoring: {
    title: '评分对比',
    subtitle: '100 分制 7 维规则配置、试算沙盒与新旧对比',
  },
  evaluation: {
    title: '标注评估',
    subtitle: '人工标注准确率检验、盲标复核与分层抽样',
  },
  import: {
    title: '数据导入',
    subtitle: '外部 JSON / CSV 评论数据去重入库与自动评分',
  },
  settings: {
    title: '系统设置',
    subtitle: '目标院校档案、校徽配置、采集参数与本地备份',
  },
};

function readBoolStorage(key: string): boolean {
  try {
    return window.localStorage.getItem(key) === '1';
  } catch {
    return false;
  }
}

export const AppShell: React.FC = () => {
  const [view, setView] = useState<ViewKey>('leads');
  const [collapsed, setCollapsed] = useState(false);

  const [blindMode, setBlindMode] = useState<boolean>(() => readBoolStorage(BLIND_KEY));
  const [cleanMode, setCleanMode] = useState<boolean>(() => readBoolStorage(CLEAN_KEY));

  const [overview, setOverview] = useState<OverviewData | null>(null);
  const [system, setSystem] = useState<SystemInfo | null>(null);
  const [leads, setLeads] = useState<LeadItem[]>([]);
  const [leadsTotal, setLeadsTotal] = useState(0);
  const [leadsPage, setLeadsPage] = useState(1);
  const [leadsLoading, setLeadsLoading] = useState(false);
  const [filters, setFilters] = useState<LeadFilters>(() => defaultFilters(readBoolStorage(CLEAN_KEY)));

  const [keywords, setKeywords] = useState<KeywordItem[]>([]);
  const [keywordSummary, setKeywordSummary] = useState<KeywordSummary | null>(null);
  const [tasks, setTasks] = useState<TaskItem[]>([]);
  const [evalRefreshToken, setEvalRefreshToken] = useState(0);

  const leadsSeqRef = useRef(0);

  const loadOverview = useCallback(async () => {
    try {
      const data = await api<OverviewData>('/api/overview');
      setOverview(data);
    } catch {
      /* ignore transient */
    }
  }, []);

  const loadSystem = useCallback(async () => {
    try {
      const data = await api<SystemInfo>('/api/system');
      setSystem(data);
    } catch {
      /* ignore */
    }
  }, []);

  const loadKeywords = useCallback(async () => {
    try {
      const data = await api<{ items: KeywordItem[]; summary: KeywordSummary }>('/api/keywords');
      setKeywords(data.items || []);
      setKeywordSummary(data.summary || null);
    } catch {
      /* ignore */
    }
  }, []);

  const loadTasks = useCallback(async () => {
    try {
      const data = await api<{ items: TaskItem[] }>('/api/tasks');
      setTasks(data.items || []);
    } catch {
      /* ignore */
    }
  }, []);

  const loadLeads = useCallback(
    async (targetPage = leadsPage, targetFilters = filters, targetBlind = blindMode) => {
      const seq = ++leadsSeqRef.current;
      setLeadsLoading(true);
      try {
        const params = buildFilterParams(targetFilters, targetBlind, {
          sort: targetBlind ? 'last_collected' : targetFilters.sort || 'score',
          page: targetPage,
          page_size: targetFilters.page_size || 20,
        });
        const endpoint = targetFilters.deleted === '1' ? '/api/leads/trash' : '/api/leads';
        const data = await api<{ items: LeadItem[]; total: number; page: number }>(`${endpoint}?${params}`);
        if (seq !== leadsSeqRef.current) return;
        setLeads(data.items || []);
        setLeadsTotal(data.total || 0);
        setLeadsPage(data.page || targetPage);
      } catch (err: any) {
        if (seq === leadsSeqRef.current) {
          message.error(err?.message || '读取线索列表失败');
        }
      } finally {
        if (seq === leadsSeqRef.current) setLeadsLoading(false);
      }
    },
    [leadsPage, filters, blindMode],
  );

  useEffect(() => {
    loadOverview();
    loadSystem();
    loadKeywords();
    loadTasks();
  }, [loadOverview, loadSystem, loadKeywords, loadTasks]);

  useEffect(() => {
    loadLeads(leadsPage, filters, blindMode);
  }, [filters, leadsPage, blindMode]);

  const hasRunningTask = useMemo(() => tasks.some((t) => ACTIVE_TASK_STATUSES.has(t.status)), [tasks]);
  useEffect(() => {
    if (!hasRunningTask) return;
    const timer = window.setInterval(() => {
      loadTasks();
      loadOverview();
    }, 3000);
    return () => window.clearInterval(timer);
  }, [hasRunningTask, loadTasks, loadOverview]);

  const handleToggleBlindMode = (on: boolean) => {
    setBlindMode(on);
    try {
      window.localStorage.setItem(BLIND_KEY, on ? '1' : '0');
    } catch {
      /* ignore */
    }
    setLeadsPage(1);
    message.info(on ? '已开启盲标模式' : '已关闭盲标模式');
  };

  const handleToggleCleanMode = (on: boolean) => {
    setCleanMode(on);
    try {
      window.localStorage.setItem(CLEAN_KEY, on ? '1' : '0');
    } catch {
      /* ignore */
    }
    setFilters((prev) => ({
      ...prev,
      hide_noise: on ? '1' : '',
      hide_creator: on ? '1' : '',
    }));
    setLeadsPage(1);
  };

  const handleReloadAll = (opts?: { refreshEval?: boolean; refreshSample?: boolean }) => {
    loadOverview();
    loadLeads(leadsPage, filters, blindMode);
    loadTasks();
    if (opts?.refreshEval) setEvalRefreshToken((n) => n + 1);
  };

  const handleGoReviewLeads = (grade: string, annotation: string) => {
    const next: LeadFilters = {
      ...defaultFilters(false),
      data_mode: 'real',
      grade: blindMode ? '' : grade,
      annotation,
      page_size: filters.page_size,
    };
    setFilters(next);
    setLeadsPage(1);
    setView('leads');
  };

  const handleViewTaskLeads = (
    taskId: number,
    scope: 'new' | 'all',
    opts: { clean: boolean; hideMismatch: boolean },
  ) => {
    const next: LeadFilters = {
      ...defaultFilters(false),
      task_id: String(taskId),
      task_scope: scope,
      hide_noise: opts.clean ? '1' : '',
      hide_creator: opts.clean ? '1' : '',
      hide_mismatch: opts.hideMismatch ? '1' : '',
      page_size: filters.page_size,
    };
    setFilters(next);
    setLeadsPage(1);
    setView('leads');
  };

  const handleSeedDemo = async () => {
    try {
      await api('/api/demo/seed', { method: 'POST' });
      message.success('演示数据已载入');
      handleReloadAll();
    } catch (err: any) {
      message.error(err?.message || '载入演示数据失败');
    }
  };

  const handleClearDemo = async () => {
    try {
      await api('/api/demo/clear', { method: 'POST' });
      message.success('演示数据已清空');
      handleReloadAll();
    } catch (err: any) {
      message.error(err?.message || '清空演示数据失败');
    }
  };

  const schoolName = overview?.settings?.target_school_name || '株洲科技职业学院';
  const schoolLogo = overview?.settings?.target_school_logo || '';
  const targetYear = String(overview?.settings?.target_year || '2027');
  const province = overview?.settings?.province || '湖南';
  const leadScoringVer = overview?.meta?.lead_scoring_version;
  const kpis = overview?.kpis;

  const menuItems = useMemo(
    () => [
      {
        type: 'group' as const,
        label: collapsed ? '' : '招生工作台',
        children: [
          {
            key: 'leads',
            icon: <Users className="w-4 h-4" />,
            label: (
              <span className="flex items-center justify-between w-full">
                <span>线索池</span>
                {!collapsed && (
                  <span className="text-[11.5px] text-gray-400 tabular-nums font-normal">
                    {kpis?.total ?? 0}
                  </span>
                )}
              </span>
            ),
          },
          {
            key: 'tasks',
            icon: <Activity className="w-4 h-4" />,
            label: (
              <span className="flex items-center justify-between w-full">
                <span>采集任务</span>
                {hasRunningTask && <Badge status="processing" color="#1d4ed8" />}
              </span>
            ),
          },
          {
            key: 'keywords',
            icon: <TagIcon className="w-4 h-4" />,
            label: '关键词库',
          },
        ],
      },
      {
        type: 'group' as const,
        label: collapsed ? '' : '质检与评分',
        children: [
          {
            key: 'scoring',
            icon: <SlidersHorizontal className="w-4 h-4" />,
            label: '评分对比',
          },
          {
            key: 'evaluation',
            icon: <ShieldCheck className="w-4 h-4" />,
            label: '标注评估',
          },
        ],
      },
      {
        type: 'group' as const,
        label: collapsed ? '' : '数据与配置',
        children: [
          {
            key: 'import',
            icon: <Upload className="w-4 h-4" />,
            label: '数据导入',
          },
          {
            key: 'settings',
            icon: <Settings className="w-4 h-4" />,
            label: '系统设置',
          },
        ],
      },
    ],
    [collapsed, kpis?.total, hasRunningTask],
  );

  return (
    <Layout className="min-h-screen">
      {/* Crisp Light Enterprise Sidebar */}
      <Sider
        theme="light"
        width={232}
        collapsedWidth={68}
        collapsed={collapsed}
        className="campus-sider !fixed left-0 top-0 bottom-0 z-50 select-none"
      >
        <div className={`h-14 px-4 flex items-center gap-2.5 border-b border-gray-100 ${collapsed ? 'justify-center px-2' : ''}`}>
          <SchoolCrest logoUrl={schoolLogo} size={32} />
          {!collapsed && (
            <div className="min-w-0 leading-tight">
              <div className="text-[14px] font-semibold text-gray-900 truncate">{schoolName}</div>
              <div className="text-[11px] text-gray-400 mt-0.5">单招招生工作台</div>
            </div>
          )}
        </div>

        <div className="flex-1 overflow-y-auto py-1">
          <Menu
            theme="light"
            mode="inline"
            selectedKeys={[view]}
            items={menuItems}
            onClick={({ key }) => setView(key as ViewKey)}
          />
        </div>

        {/* Minimal Footer */}
        <div className="px-4 py-3 border-t border-gray-100 text-[11.5px] text-gray-400 space-y-1">
          {!collapsed ? (
            <>
              <div className="flex items-center justify-between text-gray-600 font-medium tabular-nums">
                <span>{province} · {targetYear} 届</span>
                {!blindMode && leadScoringVer && (
                  <span className="text-[11px] text-gray-400 font-mono">{leadScoringVer.version_code}</span>
                )}
              </div>
              <div className="flex items-center gap-1.5 text-[11px] text-gray-400">
                <span className="w-1.5 h-1.5 rounded-full bg-emerald-500 shrink-0" />
                <span>本地离线运行</span>
              </div>
            </>
          ) : (
            <div className="flex justify-center">
              <span className="w-2 h-2 rounded-full bg-emerald-500" title="本地离线运行" />
            </div>
          )}
        </div>
      </Sider>

      <Layout
        style={{
          marginLeft: collapsed ? 68 : 232,
          transition: 'margin-left 0.18s cubic-bezier(0.2, 0, 0, 1)',
        }}
      >
        {/* Minimal Official Topbar */}
        <Header className="campus-header !h-14 !px-6 flex items-center justify-between gap-4 !leading-normal">
          <div className="flex items-center gap-3 min-w-0">
            <Tooltip title={collapsed ? '展开导航' : '收起导航'}>
              <Button
                type="text"
                size="small"
                icon={collapsed ? <PanelLeftOpen className="w-4 h-4 text-gray-500" /> : <PanelLeftClose className="w-4 h-4 text-gray-500" />}
                onClick={() => setCollapsed((c) => !c)}
              />
            </Tooltip>
            <div className="flex items-baseline gap-2.5 min-w-0">
              <h1 className="m-0 text-[16px] font-semibold text-gray-900">{VIEW_META[view].title}</h1>
              <span className="hidden md:inline text-[12.5px] text-gray-400 truncate">
                {VIEW_META[view].subtitle}
              </span>
            </div>
          </div>

          <Space size={8} className="shrink-0">
            <Button size="middle" icon={<Upload className="w-3.5 h-3.5" />} onClick={() => setView('import')}>
              导入数据
            </Button>
            <Button size="middle" type="primary" icon={<Plus className="w-3.5 h-3.5" />} onClick={() => setView('tasks')}>
              新建采集
            </Button>
          </Space>
        </Header>

        <Content className="p-5 max-w-[1520px] w-full mx-auto space-y-4">
          {(kpis?.demo || 0) > 0 && (
            <div className="px-4 py-2 rounded-lg bg-amber-50/70 border border-amber-200/70 flex flex-wrap items-center justify-between gap-2 text-[12.5px] text-amber-900">
              <span>当前包含 {kpis?.demo} 条演示线索，仅用于体验流程，不代表真实学生。</span>
              <Space size={8}>
                <Button size="small" type="text" onClick={() => setView('tasks')}>查看任务</Button>
                <Button size="small" danger type="text" onClick={handleClearDemo}>清空演示数据</Button>
              </Space>
            </div>
          )}

          {view === 'leads' && (
            <LeadsView
              overview={overview}
              leads={leads}
              total={leadsTotal}
              page={leadsPage}
              loading={leadsLoading}
              filters={filters}
              blindMode={blindMode}
              cleanMode={cleanMode}
              onChangeFilters={(patch, resetPage = true) => {
                setFilters((prev) => ({ ...prev, ...patch }));
                if (resetPage) setLeadsPage(1);
              }}
              onReplaceFilters={(next) => {
                setFilters(next);
                setLeadsPage(1);
              }}
              onChangePage={(p, ps) => {
                if (ps && ps !== filters.page_size) {
                  setFilters((prev) => ({ ...prev, page_size: ps }));
                  setLeadsPage(1);
                } else {
                  setLeadsPage(p);
                }
              }}
              onToggleBlindMode={handleToggleBlindMode}
              onToggleCleanMode={handleToggleCleanMode}
              onReloadAll={handleReloadAll}
              onNavigateView={(v) => setView(v)}
              onSeedDemo={handleSeedDemo}
            />
          )}

          {view === 'tasks' && (
            <TasksView
              overview={overview}
              system={system}
              keywords={keywords}
              tasks={tasks}
              onReloadTasks={loadTasks}
              onReloadAll={() => handleReloadAll()}
              onViewTaskLeads={handleViewTaskLeads}
            />
          )}

          {view === 'keywords' && (
            <KeywordsView
              keywords={keywords}
              summary={keywordSummary}
              onReloadKeywords={() => {
                loadKeywords();
                loadOverview();
              }}
            />
          )}

          {view === 'scoring' && (
            <ScoringView
              blindMode={blindMode}
              onScoringApplied={() => handleReloadAll({ refreshEval: true })}
            />
          )}

          {view === 'evaluation' && (
            <EvaluationView
              blindMode={blindMode}
              onToggleBlindMode={handleToggleBlindMode}
              onGoReviewLeads={handleGoReviewLeads}
              refreshToken={evalRefreshToken}
            />
          )}

          {view === 'import' && (
            <ImportView
              onImportDone={() => {
                handleReloadAll();
                setView('leads');
              }}
            />
          )}

          {view === 'settings' && (
            <SettingsView
              overview={overview}
              system={system}
              onSettingsSaved={() => {
                loadOverview();
                loadLeads(1, filters, blindMode);
                loadKeywords();
              }}
              onReloadSystem={loadSystem}
            />
          )}
        </Content>
      </Layout>
    </Layout>
  );
};

export default function App() {
  return (
    <ConfigProvider locale={zhCN} theme={campusTheme}>
      <AntApp>
        <AppShell />
      </AntApp>
    </ConfigProvider>
  );
}
