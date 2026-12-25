import React, { useMemo, useState } from 'react';
import { Button, Segmented, Table, Tag } from 'antd';
import { ChevronDown, ChevronUp, Trophy } from 'lucide-react';
import type { EChartsCoreOption } from 'echarts/core';
import { EChartBox } from './EChartBox';
import type { LeadFilters, OverviewData } from '../types/radar';

interface AnalyticsDeckProps {
  overview: OverviewData | null;
  filters: LeadFilters;
  blindMode: boolean;
  onToggleFilter: (key: keyof LeadFilters, value: string) => void;
}

function fmtRatio(num: number, den: number, pct?: number | null): string {
  if (den <= 0) return '0/0 (—)';
  const p = pct !== undefined && pct !== null ? pct : Math.round((num / den) * 1000) / 10;
  return `${num}/${den} (${p}%)`;
}

function buildHBarOption(
  items: Array<{ label: string; count: number }>,
  activeValue: string,
  emptyText: string,
): EChartsCoreOption {
  const sliced = items.slice(0, 6);
  if (!sliced.length) {
    return {
      title: {
        text: emptyText,
        left: 'center',
        top: 'middle',
        textStyle: { color: '#9ca3af', fontSize: 12, fontWeight: 400 },
      },
    };
  }
  const reversed = [...sliced].reverse();
  return {
    tooltip: {
      trigger: 'axis',
      axisPointer: { type: 'shadow' },
      backgroundColor: 'rgba(29, 29, 31, 0.92)',
      borderWidth: 0,
      textStyle: { color: '#fff', fontSize: 12 },
      formatter: (params: any) => {
        const p = Array.isArray(params) ? params[0] : params;
        return `${p.name}：<b>${p.value}</b> 条`;
      },
    },
    grid: { left: 4, right: 28, top: 6, bottom: 4, containLabel: true },
    xAxis: { type: 'value', show: false },
    yAxis: {
      type: 'category',
      data: reversed.map((i) => i.label),
      axisLine: { show: false },
      axisTick: { show: false },
      axisLabel: { color: '#6e6e73', fontSize: 12, width: 88, overflow: 'truncate' },
    },
    series: [
      {
        type: 'bar',
        barWidth: 9,
        cursor: 'pointer',
        showBackground: true,
        backgroundStyle: { color: '#f2f2f7', borderRadius: 99 },
        label: { show: true, position: 'right', color: '#6e6e73', fontSize: 11.5, fontWeight: 500 },
        data: reversed.map((i) => ({
          value: i.count,
          name: i.label,
          itemStyle: {
            borderRadius: 99,
            color: activeValue === i.label ? '#0071e3' : '#1d1d1f',
          },
        })),
      },
    ],
  };
}

export const AnalyticsDeck: React.FC<AnalyticsDeckProps> = ({
  overview,
  filters,
  blindMode,
  onToggleFilter,
}) => {
  const [expanded, setExpanded] = useState(false);
  const [tab, setTab] = useState<'conversion' | 'profile' | 'source'>('conversion');

  const kpis = overview?.kpis;
  const conv = overview?.conversion;
  const funnel = conv?.funnel;
  const total = kpis?.total || 0;
  const saCount = (kpis?.grade_s || 0) + (kpis?.grade_a || 0);
  const saPct = total > 0 ? Math.round((saCount / total) * 100) : 0;

  const personaOption = useMemo(
    () => buildHBarOption((overview?.personas || []).map((x) => ({ label: x.name, count: x.count })), filters.persona, '暂无画像数据'),
    [overview?.personas, filters.persona],
  );
  const needOption = useMemo(
    () => buildHBarOption((overview?.needs || []).map((x) => ({ label: x.name, count: x.count })), filters.need_type, '暂无需求分类'),
    [overview?.needs, filters.need_type],
  );
  const yearOption = useMemo(
    () => buildHBarOption((overview?.years || []).map((x) => ({ label: x.name, count: x.count })), filters.year_tag, '暂无年份数据'),
    [overview?.years, filters.year_tag],
  );
  const regionOption = useMemo(
    () => buildHBarOption((overview?.regions || []).map((x) => ({ label: x.region, count: x.count })), filters.region, '暂无地域数据'),
    [overview?.regions, filters.region],
  );
  const keywordOption = useMemo(
    () => buildHBarOption((overview?.keywords || []).map((x) => ({ label: x.keyword, count: x.count })), filters.keyword, '暂无来源数据'),
    [overview?.keywords, filters.keyword],
  );

  const donutOption = useMemo<EChartsCoreOption>(() => {
    const s = kpis?.grade_s || 0;
    const a = kpis?.grade_a || 0;
    const b = kpis?.grade_b || 0;
    const c = kpis?.grade_c || 0;
    const data = [
      ...(s > 0 ? [{ value: s, name: 'S 极高意向', grade: 'S', itemStyle: { color: '#1d1d1f' } }] : []),
      { value: a, name: 'A 高意向', grade: 'A', itemStyle: { color: '#0071e3' } },
      { value: b, name: 'B 可培育', grade: 'B', itemStyle: { color: '#8e8e93' } },
      { value: c, name: 'C 低意向', grade: 'C', itemStyle: { color: '#e5e5ea' } },
    ];
    return {
      tooltip: {
        trigger: 'item',
        backgroundColor: 'rgba(29, 29, 31, 0.92)',
        borderWidth: 0,
        textStyle: { color: '#fff', fontSize: 12 },
        formatter: '{b}：<b>{c}</b> 条 ({d}%)',
      },
      legend: {
        orient: 'vertical',
        right: 6,
        top: 'middle',
        itemWidth: 8,
        itemHeight: 8,
        icon: 'circle',
        textStyle: { color: '#6e6e73', fontSize: 12 },
      },
      series: [
        {
          type: 'pie',
          radius: ['60%', '80%'],
          center: ['33%', '50%'],
          itemStyle: { borderRadius: 4, borderColor: '#fff', borderWidth: 2 },
          label: {
            show: true,
            position: 'center',
            formatter: `{num|${saPct}%}\n{sub|S+A 占比}`,
            rich: {
              num: { fontSize: 17, fontWeight: 600, color: '#1d1d1f', lineHeight: 22 },
              sub: { fontSize: 11, color: '#86868b', lineHeight: 16 },
            },
          },
          data,
        },
      ],
    };
  }, [kpis, saPct]);

  if (blindMode) return null;

  return (
    <div className="bg-white rounded-[10px] border border-gray-200 overflow-hidden">
      <div className="flex flex-wrap items-center justify-between gap-3 px-4 py-2.5 border-b border-gray-100">
        <div className="flex items-center gap-3">
          <span className="text-[13px] font-medium text-gray-800">生源结构与转化排行</span>
          {expanded && (
            <Segmented
              size="small"
              value={tab}
              onChange={(v) => setTab(v as 'conversion' | 'profile' | 'source')}
              options={[
                { label: '转化排行', value: 'conversion' },
                { label: '画像与需求', value: 'profile' },
                { label: '意向与来源', value: 'source' },
              ]}
            />
          )}
        </div>
        <div className="flex items-center gap-3.5 text-[12.5px] text-gray-500 tabular-nums">
          <span>高意向占比 <strong className="text-gray-900 font-semibold">{saPct}%</strong></span>
          <span className="text-gray-200">|</span>
          <span>
            已跟进 <strong className="text-gray-900 font-semibold">{funnel?.followed ?? 0}/{total}</strong>
          </span>
          <span className="text-gray-200">|</span>
          <span>
            已转化 <strong className="text-emerald-700 font-semibold">{kpis?.converted || 0}</strong>
          </span>
          <span className="text-gray-200">|</span>
          <Button
            type="text"
            size="small"
            className="!px-2 !h-6 text-[12px] text-[#0071e3] hover:!text-[#005bb5] font-medium"
            icon={<Trophy className="w-3.5 h-3.5" />}
            onClick={() => {
              if (!expanded) {
                setTab('conversion');
                setExpanded(true);
              } else if (tab !== 'conversion') {
                setTab('conversion');
              } else {
                setExpanded(false);
              }
            }}
          >
            {expanded && tab === 'conversion' ? '收起排行' : '转化排行'}
          </Button>
          <Button
            type="text"
            size="small"
            className="!px-1.5 !h-6 text-[12px] text-gray-500 hover:!text-gray-900"
            onClick={() => setExpanded((e) => !e)}
          >
            <span className="inline-flex items-center gap-1">
              {expanded ? '收起' : '展开图表'}
              {expanded ? <ChevronUp className="w-3.5 h-3.5" /> : <ChevronDown className="w-3.5 h-3.5" />}
            </span>
          </Button>
        </div>
      </div>

      {expanded && tab === 'conversion' && (
        <div className="p-4 space-y-4">
          {/* Funnel Strip with numerator/denominator */}
          <div className="grid grid-cols-2 sm:grid-cols-5 gap-2.5 text-center">
            {[
              { label: '在库线索', val: `${funnel?.total ?? total}`, sub: `已导出 ${funnel?.exported ?? 0}` },
              { label: '已跟进', val: `${funnel?.followed ?? 0}/${funnel?.total ?? total}`, sub: `跟进率 ${funnel?.followed_rate ?? 0}%` },
              { label: '有效推进', val: `${funnel?.effective ?? 0}/${funnel?.total ?? total}`, sub: `占比 ${funnel?.effective_rate ?? 0}%` },
              { label: '已转化报名', val: `${funnel?.converted ?? 0}/${funnel?.total ?? total}`, sub: `转化率 ${funnel?.conversion_rate ?? 0}%`, accent: true },
              { label: '已标无效', val: `${funnel?.invalid ?? 0}/${funnel?.total ?? total}`, sub: '已跟进中淘汰' },
            ].map((item) => (
              <div
                key={item.label}
                className={`rounded-lg border px-3 py-2 ${
                  item.accent ? 'border-emerald-200 bg-emerald-50/50' : 'border-slate-200/80 bg-[#fafbfd]'
                }`}
              >
                <div className="text-[11.5px] text-slate-500">{item.label}</div>
                <div className={`text-[18px] font-bold tabular-nums mt-0.5 ${item.accent ? 'text-emerald-700' : 'text-slate-900'}`}>
                  {item.val}
                </div>
                <div className="text-[11px] text-slate-400 tabular-nums">{item.sub}</div>
              </div>
            ))}
          </div>

          <div className="grid grid-cols-1 lg:grid-cols-2 gap-4">
            {/* 关键词转化排行 */}
            <div className="rounded-lg border border-slate-200/80 p-3">
              <div className="flex items-center justify-between mb-2">
                <span className="text-[13px] font-semibold text-slate-800">关键词转化排行（Top 15）</span>
                <span className="text-[11px] text-slate-400">点击关键词可筛选</span>
              </div>
              <Table
                size="small"
                pagination={false}
                scroll={{ y: 220 }}
                rowKey="keyword"
                dataSource={conv?.by_keyword || []}
                locale={{ emptyText: '暂无关键词数据' }}
                columns={[
                  {
                    title: '来源关键词',
                    dataIndex: 'keyword',
                    ellipsis: true,
                    render: (kw: string) => (
                      <button
                        type="button"
                        onClick={() => onToggleFilter('keyword', kw)}
                        className={`text-left text-[12px] bg-transparent border-0 p-0 cursor-pointer hover:underline ${
                          filters.keyword === kw ? 'text-[#0071e3] font-semibold' : 'text-slate-800'
                        }`}
                      >
                        {kw}
                      </button>
                    ),
                  },
                  {
                    title: '高意向',
                    key: 'hi',
                    width: 82,
                    align: 'right',
                    className: 'tabular-nums text-[12px]',
                    render: (_, r: any) => `${r.high_intent ?? 0}/${r.total}`,
                  },
                  {
                    title: '已跟进',
                    key: 'fol',
                    width: 78,
                    align: 'right',
                    className: 'tabular-nums text-[12px]',
                    render: (_, r: any) => `${r.followed}/${r.total}`,
                  },
                  {
                    title: '已转化',
                    key: 'conv',
                    width: 108,
                    align: 'right',
                    className: 'tabular-nums text-[12px]',
                    render: (_, r: any) => (
                      <span className={r.converted > 0 ? 'text-emerald-700 font-semibold' : 'text-slate-500'}>
                        {fmtRatio(r.converted, r.total, r.conversion_rate)}
                      </span>
                    ),
                  },
                ]}
              />
            </div>

            <div className="space-y-4">
              {/* 渠道转化对比 */}
              <div className="rounded-lg border border-slate-200/80 p-3">
                <div className="flex items-center justify-between mb-2">
                  <span className="text-[13px] font-semibold text-slate-800">平台渠道转化对比</span>
                  <span className="text-[11px] text-slate-400">小样本同时展示分子/分母</span>
                </div>
                <Table
                  size="small"
                  pagination={false}
                  rowKey="platform"
                  dataSource={conv?.by_platform || []}
                  columns={[
                    {
                      title: '渠道',
                      dataIndex: 'label',
                      render: (lbl: string, r: any) => (
                        <button
                          type="button"
                          onClick={() => onToggleFilter('platform', r.platform)}
                          className={`text-[12px] bg-transparent border-0 p-0 cursor-pointer hover:underline ${
                            filters.platform === r.platform ? 'text-[#0071e3] font-semibold' : 'text-slate-800'
                          }`}
                        >
                          {lbl}
                        </button>
                      ),
                    },
                    {
                      title: 'S+A 占比',
                      key: 'hi',
                      align: 'right',
                      className: 'tabular-nums text-[12px]',
                      render: (_, r: any) => fmtRatio(r.high_intent ?? 0, r.total, r.high_intent_rate),
                    },
                    {
                      title: '已跟进',
                      key: 'fol',
                      align: 'right',
                      className: 'tabular-nums text-[12px]',
                      render: (_, r: any) => `${r.followed}/${r.total}`,
                    },
                    {
                      title: '已转化',
                      key: 'conv',
                      align: 'right',
                      className: 'tabular-nums text-[12px]',
                      render: (_, r: any) => (
                        <span className={r.converted > 0 ? 'text-emerald-700 font-semibold' : 'text-slate-500'}>
                          {fmtRatio(r.converted, r.total, r.conversion_rate)}
                        </span>
                      ),
                    },
                  ]}
                />
              </div>

              {/* 意向等级转化验证 + 专业群排行 */}
              <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
                <div className="rounded-lg border border-slate-200/80 p-3">
                  <div className="text-[12.5px] font-semibold text-slate-800 mb-2">意向等级转化验证</div>
                  <Table
                    size="small"
                    pagination={false}
                    rowKey="grade"
                    dataSource={conv?.by_grade || []}
                    columns={[
                      {
                        title: '等级',
                        dataIndex: 'grade',
                        width: 56,
                        render: (g: string) => (
                          <Tag
                            color={g === 'S' ? 'purple' : g === 'A' ? 'blue' : 'default'}
                            className="!m-0 cursor-pointer"
                            onClick={() => onToggleFilter('grade', g)}
                          >
                            {g}
                          </Tag>
                        ),
                      },
                      {
                        title: '跟进',
                        key: 'fol',
                        align: 'right',
                        className: 'tabular-nums text-[12px]',
                        render: (_, r: any) => `${r.followed}/${r.total}`,
                      },
                      {
                        title: '转化',
                        key: 'conv',
                        align: 'right',
                        className: 'tabular-nums text-[12px]',
                        render: (_, r: any) => fmtRatio(r.converted, r.total, r.conversion_rate),
                      },
                    ]}
                  />
                </div>

                <div className="rounded-lg border border-slate-200/80 p-3">
                  <div className="text-[12.5px] font-semibold text-slate-800 mb-2">专业群转化排行</div>
                  <Table
                    size="small"
                    pagination={false}
                    rowKey="major"
                    dataSource={conv?.by_major || []}
                    locale={{ emptyText: '暂无专业群命中' }}
                    columns={[
                      {
                        title: '专业群',
                        dataIndex: 'major',
                        ellipsis: true,
                        render: (m: string) => (
                          <button
                            type="button"
                            onClick={() => onToggleFilter('matched_major', m)}
                            className={`text-left text-[12px] bg-transparent border-0 p-0 cursor-pointer hover:underline ${
                              filters.matched_major === m ? 'text-[#0071e3] font-semibold' : 'text-slate-800'
                            }`}
                          >
                            {m}
                          </button>
                        ),
                      },
                      {
                        title: '转化',
                        key: 'conv',
                        width: 92,
                        align: 'right',
                        className: 'tabular-nums text-[12px]',
                        render: (_, r: any) => fmtRatio(r.converted, r.total, r.conversion_rate),
                      },
                    ]}
                  />
                </div>
              </div>
            </div>
          </div>
        </div>
      )}

      {expanded && tab !== 'conversion' && (
        <div className="p-4 grid grid-cols-1 md:grid-cols-3 gap-6">
          {tab === 'profile' ? (
            <>
              <div>
                <div className="flex items-center justify-between mb-1">
                  <span className="text-[12.5px] font-medium text-gray-700">人群画像</span>
                  <span className="text-[11px] text-gray-400">点击筛选</span>
                </div>
                <EChartBox option={personaOption} height={160} onItemClick={(p) => p?.name && onToggleFilter('persona', p.name)} />
              </div>
              <div>
                <div className="flex items-center justify-between mb-1">
                  <span className="text-[12.5px] font-medium text-gray-700">核心需求</span>
                  <span className="text-[11px] text-gray-400">点击筛选</span>
                </div>
                <EChartBox option={needOption} height={160} onItemClick={(p) => p?.name && onToggleFilter('need_type', p.name)} />
              </div>
              <div>
                <div className="flex items-center justify-between mb-1">
                  <span className="text-[12.5px] font-medium text-gray-700">目标年份</span>
                  <span className="text-[11px] text-gray-400">点击筛选</span>
                </div>
                <EChartBox option={yearOption} height={160} onItemClick={(p) => p?.name && onToggleFilter('year_tag', p.name)} />
              </div>
            </>
          ) : (
            <>
              <div>
                <div className="flex items-center justify-between mb-1">
                  <span className="text-[12.5px] font-medium text-gray-700">意向等级</span>
                  <span className="text-[11px] text-gray-400">点击筛选</span>
                </div>
                <EChartBox option={donutOption} height={160} onItemClick={(p) => p?.data?.grade && onToggleFilter('grade', p.data.grade)} />
              </div>
              <div>
                <div className="flex items-center justify-between mb-1">
                  <span className="text-[12.5px] font-medium text-gray-700">地域分布</span>
                  <span className="text-[11px] text-gray-400">Top 6</span>
                </div>
                <EChartBox option={regionOption} height={160} onItemClick={(p) => p?.name && onToggleFilter('region', p.name)} />
              </div>
              <div>
                <div className="flex items-center justify-between mb-1">
                  <span className="text-[12.5px] font-medium text-gray-700">关键词来源</span>
                  <span className="text-[11px] text-gray-400">Top 6</span>
                </div>
                <EChartBox option={keywordOption} height={160} onItemClick={(p) => p?.name && onToggleFilter('keyword', p.name)} />
              </div>
            </>
          )}
        </div>
      )}
    </div>
  );
};
