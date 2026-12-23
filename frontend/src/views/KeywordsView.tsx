import React, { useEffect, useState } from 'react';
import {
  Alert,
  Button,
  Input,
  Popconfirm,
  Select,
  Space,
  Switch,
  Table,
  Tag,
  message,
} from 'antd';
import type { ColumnsType } from 'antd/es/table';
import { Plus, ShieldCheck, Sparkles, Trash2 } from 'lucide-react';
import { api } from '../api/client';
import type { KeywordItem, KeywordSuggestion, KeywordSummary } from '../types/radar';

interface KeywordsViewProps {
  keywords: KeywordItem[];
  summary: KeywordSummary | null;
  onReloadKeywords: () => void;
}

export const KeywordsView: React.FC<KeywordsViewProps> = ({
  keywords,
  summary,
  onReloadKeywords,
}) => {
  const [kwInput, setKwInput] = useState('');
  const [priority, setPriority] = useState(2);
  const [notes, setNotes] = useState('');
  const [suggestions, setSuggestions] = useState<KeywordSuggestion[]>([]);
  const [submitting, setSubmitting] = useState(false);

  const loadSuggestions = async () => {
    try {
      const res = await api<{ items: KeywordSuggestion[] }>('/api/keywords/suggestions');
      setSuggestions(res.items || []);
    } catch {
      /* ignore */
    }
  };

  useEffect(() => {
    loadSuggestions();
  }, [keywords.length]);

  const handleAdd = async (kw = kwInput, prio = priority, noteText = notes) => {
    const clean = kw.trim();
    if (!clean) return;
    setSubmitting(true);
    try {
      await api('/api/keywords', {
        method: 'POST',
        body: JSON.stringify({ keyword: clean, priority: prio, notes: noteText.trim() }),
      });
      if (kw === kwInput) {
        setKwInput('');
        setNotes('');
      }
      message.success(`已添加关键词「${clean}」`);
      onReloadKeywords();
      loadSuggestions();
    } catch (err: any) {
      message.error(err?.message || '添加关键词失败');
    } finally {
      setSubmitting(false);
    }
  };

  const handleApplySchoolPack = async () => {
    try {
      const res = await api<{ added?: number; enabled?: number; disabled_broad?: number }>(
        '/api/keywords/apply-school-pack',
        { method: 'POST', body: JSON.stringify({ disable_broad: true }) },
      );
      message.success(
        `本校词库已配置：新增 ${res.added ?? 0}，启用 ${res.enabled ?? 0}，停用泛全国词 ${res.disabled_broad ?? 0}`,
      );
      onReloadKeywords();
      loadSuggestions();
    } catch (err: any) {
      message.error(err?.message || '配置失败');
    }
  };

  const handleDisableBroad = async () => {
    try {
      const res = await api<{ disabled?: number }>('/api/keywords/disable-broad', { method: 'POST' });
      message.success(`已停用 ${res.disabled ?? 0} 个泛全国词`);
      onReloadKeywords();
    } catch (err: any) {
      message.error(err?.message || '操作失败');
    }
  };

  const handlePatch = async (id: number, patch: Record<string, any>) => {
    try {
      await api(`/api/keywords/${id}`, { method: 'PATCH', body: JSON.stringify(patch) });
      onReloadKeywords();
    } catch (err: any) {
      message.error(err?.message || '更新失败');
    }
  };

  const handleDelete = async (id: number) => {
    try {
      await api(`/api/keywords/${id}`, { method: 'DELETE' });
      message.success('已删除关键词');
      onReloadKeywords();
      loadSuggestions();
    } catch (err: any) {
      message.error(err?.message || '删除失败');
    }
  };

  const handleAddAllSuggestions = async () => {
    const missing = suggestions.filter((s) => !s.exists);
    if (!missing.length) {
      message.info('建议词已全部在词库中');
      return;
    }
    for (const s of missing) {
      try {
        await api('/api/keywords', {
          method: 'POST',
          body: JSON.stringify({ keyword: s.keyword, priority: s.priority || 2, notes: s.notes || '' }),
        });
      } catch {
        /* ignore duplicates */
      }
    }
    message.success(`已批量加入 ${missing.length} 个建议词`);
    onReloadKeywords();
    loadSuggestions();
  };

  const columns: ColumnsType<KeywordItem> = [
    {
      title: '启用',
      dataIndex: 'enabled',
      width: 66,
      render: (v, r) => <Switch size="small" checked={Boolean(v)} onChange={(checked) => handlePatch(r.id, { enabled: checked })} />,
    },
    {
      title: '关键词与定位',
      key: 'keyword',
      render: (_, r) => (
        <div className="space-y-0.5">
          <div className="flex items-center gap-2 flex-wrap">
            <span className={`font-medium text-[13.5px] ${r.enabled ? 'text-gray-900' : 'text-gray-400 line-through'}`}>
              {r.keyword}
            </span>
            {r.is_school_pack && (
              <span className="text-[11px] px-1.5 py-0 rounded bg-gray-100 text-gray-600">
                {r.school_pack_group || '本校词包'}
              </span>
            )}
            {!r.province_anchored && (
              <span className="text-[11px] px-1.5 py-0 rounded bg-amber-50 text-amber-700 border border-amber-200/70">
                泛全国词
              </span>
            )}
          </div>
          {r.notes && <div className="text-[11.5px] text-gray-400">{r.notes}</div>}
        </div>
      ),
    },
    {
      title: '优先级',
      dataIndex: 'priority',
      width: 108,
      render: (v, r) => (
        <Select
          size="small"
          value={v}
          onChange={(val) => handlePatch(r.id, { priority: val })}
          style={{ width: 92 }}
          options={[
            { value: 1, label: 'P1 核心' },
            { value: 2, label: 'P2 拓展' },
            { value: 3, label: 'P3 观察' },
          ]}
        />
      ),
    },
    {
      title: '产出统计',
      key: 'yield',
      width: 175,
      render: (_, r) => (
        <div className="text-[12px] text-slate-600 tabular-nums space-y-0.5">
          <div>
            真实净线索 <strong className="text-navy-900">{r.real_clean_lead_count}</strong> · 高意向{' '}
            <strong className="text-emerald-700">{r.qualified_count}</strong>
          </div>
          <div className="text-[11px] text-slate-400">
            运行 {r.real_task_runs} 次 · 证据 {r.evidence_count}
          </div>
        </div>
      ),
    },
    {
      title: '',
      key: 'actions',
      width: 50,
      align: 'right',
      render: (_, r) => (
        <Popconfirm title={`确认删除关键词「${r.keyword}」？`} onConfirm={() => handleDelete(r.id)}>
          <Button type="text" size="small" danger icon={<Trash2 className="w-3.5 h-3.5" />} />
        </Popconfirm>
      ),
    },
  ];

  return (
    <div id="view-keywords" className="grid grid-cols-1 xl:grid-cols-3 gap-5">
      {/* Main Keyword Governance Table */}
      <div className="xl:col-span-2 bg-white rounded-xl border border-[#e4eaf3] shadow-sm overflow-hidden">
        <div className="p-4 border-b border-[#eef2f7] bg-[#fafcff] flex flex-wrap items-center gap-2">
          <Input
            value={kwInput}
            onChange={(e) => setKwInput(e.target.value)}
            onPressEnter={() => handleAdd()}
            maxLength={40}
            placeholder="输入新关键词，例如：株洲科技职业学院无人机…"
            style={{ width: 250 }}
          />
          <Select
            value={priority}
            onChange={setPriority}
            style={{ width: 108 }}
            options={[
              { value: 1, label: 'P1 · 核心' },
              { value: 2, label: 'P2 · 拓展' },
              { value: 3, label: 'P3 · 观察' },
            ]}
          />
          <Input
            value={notes}
            onChange={(e) => setNotes(e.target.value)}
            maxLength={120}
            placeholder="备注（选填）"
            style={{ width: 170 }}
          />
          <Button type="primary" icon={<Plus className="w-4 h-4" />} loading={submitting} onClick={() => handleAdd()}>
            添加
          </Button>
        </div>

        <div className="px-4 py-3 border-b border-[#eef2f7] flex flex-wrap items-center justify-between gap-2">
          <div className="text-[14px] font-bold text-navy-900">
            关键词列表{' '}
            <span className="text-[12.5px] font-normal text-slate-500 tabular-nums">
              （启用 {summary?.enabled ?? 0} / 共 {summary?.total ?? keywords.length} · 本省锚点 {summary?.anchored_enabled ?? 0}）
            </span>
          </div>
          <Space size={8}>
            <Button type="primary" size="small" icon={<Sparkles className="w-3.5 h-3.5" />} onClick={handleApplySchoolPack}>
              一键配置本校词库
            </Button>
            {(summary?.broad_enabled || 0) > 0 && (
              <Button size="small" onClick={handleDisableBroad}>
                一键停用泛全国词 ({summary?.broad_enabled})
              </Button>
            )}
          </Space>
        </div>

        {(summary?.broad_enabled || 0) > 0 && (
          <div className="px-4 pt-3">
            <Alert
              type="warning"
              showIcon
              message={`当前仍有 ${summary?.broad_enabled} 个未带「${summary?.province || '湖南'}」地域锚点的泛全国词处于启用状态，建议一键停用以减少外省噪音视频。`}
            />
          </div>
        )}

        <Table<KeywordItem>
          rowKey="id"
          columns={columns}
          dataSource={keywords}
          size="middle"
          pagination={{ pageSize: 15, showSizeChanger: false, className: '!px-4 !my-3' }}
        />
      </div>

      {/* Right Sidebar: Suggestions & Strategy */}
      <div className="space-y-4">
        <div className="bg-white rounded-xl border border-[#e4eaf3] shadow-sm p-4 space-y-3">
          <div className="flex items-center justify-between">
            <h3 className="m-0 text-[14px] font-semibold text-gray-900">本校专属 & 省内建议词</h3>
            <span className="text-[11.5px] text-gray-400">4 组漏斗</span>
          </div>
          <div className="space-y-2 max-h-[380px] overflow-y-auto pr-1">
            {suggestions.map((s) => (
              <div
                key={s.keyword}
                className="flex items-center justify-between gap-2 px-3 py-2 rounded-lg bg-[#f8fafd] border border-slate-100"
              >
                <div className="min-w-0">
                  <div className="text-[13px] font-semibold text-navy-900 truncate">{s.keyword}</div>
                  <div className="text-[11.5px] text-slate-400 truncate">
                    {s.group || s.category || '精准词'} {s.notes ? `· ${s.notes}` : ''}
                  </div>
                </div>
                {s.exists ? (
                  <Tag color="success" className="!m-0 shrink-0">已在库</Tag>
                ) : (
                  <Button size="small" type="link" onClick={() => handleAdd(s.keyword, s.priority, s.notes || '')}>
                    + 加入
                  </Button>
                )}
              </div>
            ))}
          </div>
          <Button block type="primary" ghost onClick={handleAddAllSuggestions}>
            全部加入关键词库
          </Button>
        </div>

        <div className="bg-white rounded-xl border border-[#e4eaf3] shadow-sm p-4 space-y-2.5">
          <div className="flex items-center gap-1.5 text-[14px] font-bold text-navy-900">
            <ShieldCheck className="w-4 h-4 text-gold-500" />
            <span>本校四层选词策略</span>
          </div>
          <ul className="m-0 pl-4 space-y-2 text-[12.5px] text-slate-600 leading-relaxed">
            <li><strong className="text-navy-900">本校直搜词</strong>：如“株洲科技职业学院”“株洲科技职业学院宿舍/学费”，直接抓高意向直询学生。</li>
            <li><strong className="text-navy-900">本地与保底词</strong>：如“株洲单招”“湖南民办单招”“湖南单招低分保底”，承接最易转化兜底生源。</li>
            <li><strong className="text-navy-900">本校优势专业词</strong>：围绕轨道交通、无人机、人工智能、新能源汽车、中医康复抓对口生源。</li>
            <li><strong className="text-navy-900">同城竞品溢出词</strong>：如“湖南铁道单招”“湖南汽车工程单招”，承接公办怕滑档求保底考生。</li>
          </ul>
        </div>
      </div>
    </div>
  );
};
