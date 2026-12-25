import React, { useMemo, useRef, useState } from 'react';
import { Alert, Button, Checkbox, Input, Segmented, Space, Table, Tag, message } from 'antd';
import { AlertTriangle, CheckCircle2, Database, Download, FileSpreadsheet, FileUp, Sparkles } from 'lucide-react';
import { api, parseCSV } from '../api/client';

interface ImportViewProps {
  onImportDone: () => void;
}

const EXAMPLE_JSON = JSON.stringify(
  [
    {
      nickname: '湘潭中专小周',
      author_id: 'demo_import_001',
      author_region: '湖南·湘潭',
      text: '我中专二年级2027单招，平时210分报株洲科技职业学院无人机专业稳吗？',
      keyword: '株洲科技职业学院',
      video_title: '2027湖南单招民办大专推荐',
    },
    {
      nickname: '株洲家长李姐',
      author_id: 'demo_import_002',
      author_region: '湖南·株洲',
      text: '请问株洲科技职业学院新能源和轨道交通学费多少？可以私信发招生简章吗',
      keyword: '株洲单招',
      video_title: '株洲本地高职单招专业介绍',
    },
  ],
  null,
  2,
);

const BACKFILL_TEMPLATE_CSV =
  '\ufeff线索ID,昵称,跟进状态,有效咨询,无效原因,下次回访,报名结果,私信状态,跟进备注,手机号,微信号,QQ\n' +
  '1,示例同学,跟进中,是,,2026-12-30,意向高待家长确认,可私信,已加微信发送简章,13800138000,wx_demo_01,\n';

export const ImportView: React.FC<ImportViewProps> = ({ onImportDone }) => {
  const [mode, setMode] = useState<'backfill' | 'external'>('backfill');

  // --- Tab 1: 按线索 ID 回填跟进结果 ---
  const [backfillFileName, setBackfillFileName] = useState('');
  const [backfillBytes, setBackfillBytes] = useState<ArrayBuffer | null>(null);
  const [skipNicknameMismatch, setSkipNicknameMismatch] = useState(true);
  const [backfillLoading, setBackfillLoading] = useState(false);
  const [backfillApplying, setBackfillApplying] = useState(false);
  const [backfillPreview, setBackfillPreview] = useState<any>(null);
  const [backfillResult, setBackfillResult] = useState<any>(null);
  const backfillInputRef = useRef<HTMLInputElement | null>(null);

  // --- Tab 2: 外部新线索导入 ---
  const [rawText, setRawText] = useState('');
  const [importing, setImporting] = useState(false);
  const [result, setResult] = useState<any>(null);
  const fileRef = useRef<HTMLInputElement | null>(null);

  const parsed = useMemo(() => {
    const t = rawText.trim();
    if (!t) return { records: [], error: '' };
    if (t.startsWith('[') || t.startsWith('{')) {
      try {
        const obj = JSON.parse(t);
        const list = Array.isArray(obj) ? obj : Array.isArray(obj?.records) ? obj.records : [];
        return { records: list, error: list.length ? '' : 'JSON 中未找到记录数组' };
      } catch (e: any) {
        return { records: [], error: `JSON 解析失败：${e?.message || ''}` };
      }
    }
    const csvRows = parseCSV(t);
    return { records: csvRows, error: csvRows.length ? '' : '未识别到有效的 JSON 或 CSV 行' };
  }, [rawText]);

  const runBackfillPreview = async (buf: ArrayBuffer, filename: string, skipMismatch: boolean) => {
    setBackfillLoading(true);
    setBackfillResult(null);
    try {
      const qs = new URLSearchParams({
        filename,
        note_mode: 'append',
        skip_nickname_mismatch: skipMismatch ? '1' : '0',
      });
      const resp = await fetch(`/api/leads/backfill/preview?${qs.toString()}`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/octet-stream' },
        body: buf,
      });
      const data = await resp.json();
      if (!resp.ok || data?.ok === false) {
        throw new Error(data?.error || '预览回填表格失败');
      }
      setBackfillPreview(data);
    } catch (err: any) {
      setBackfillPreview(null);
      message.error(err?.message || '预览失败');
    } finally {
      setBackfillLoading(false);
    }
  };

  const handleBackfillFile = async (file?: File) => {
    if (!file) return;
    const buf = await file.arrayBuffer();
    setBackfillFileName(file.name);
    setBackfillBytes(buf);
    await runBackfillPreview(buf, file.name, skipNicknameMismatch);
    if (backfillInputRef.current) backfillInputRef.current.value = '';
  };

  const handleToggleSkipMismatch = async (checked: boolean) => {
    setSkipNicknameMismatch(checked);
    if (backfillBytes && backfillFileName) {
      await runBackfillPreview(backfillBytes, backfillFileName, checked);
    }
  };

  const handleApplyBackfill = async () => {
    if (!backfillBytes || !backfillFileName) return;
    setBackfillApplying(true);
    try {
      const qs = new URLSearchParams({
        filename: backfillFileName,
        note_mode: 'append',
        skip_nickname_mismatch: skipNicknameMismatch ? '1' : '0',
      });
      const resp = await fetch(`/api/leads/backfill/apply?${qs.toString()}`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/octet-stream' },
        body: backfillBytes,
      });
      const data = await resp.json();
      if (!resp.ok || data?.ok === false) {
        throw new Error(data?.error || '回填执行失败');
      }
      setBackfillResult(data);
      message.success(`跟进结果回填完成：更新 ${data.updated} 条，无变化 ${data.unchanged} 条，跳过 ${data.skipped} 条`);
      onImportDone();
    } catch (err: any) {
      message.error(err?.message || '回填失败');
    } finally {
      setBackfillApplying(false);
    }
  };

  const handleDownloadTemplate = () => {
    const blob = new Blob([BACKFILL_TEMPLATE_CSV], { type: 'text/csv;charset=utf-8' });
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = '单招跟进结果回填模板.csv';
    document.body.appendChild(a);
    a.click();
    a.remove();
    URL.revokeObjectURL(url);
  };

  const handleFileChange = (file?: File) => {
    if (!file) return;
    const reader = new FileReader();
    reader.onload = () => setRawText(String(reader.result || ''));
    reader.readAsText(file, 'utf-8');
  };

  const handleImport = async () => {
    if (!parsed.records.length) {
      message.warning(parsed.error || '请先输入或上传有效数据');
      return;
    }
    setImporting(true);
    try {
      const res = await api('/api/import', {
        method: 'POST',
        body: JSON.stringify({ records: parsed.records, data_mode: 'real' }),
      });
      setResult(res);
      message.success(`导入完成：新增 ${res.new_leads ?? 0} 条，更新 ${res.updated_leads ?? 0} 条`);
      onImportDone();
    } catch (err: any) {
      message.error(err?.message || '导入失败');
    } finally {
      setImporting(false);
    }
  };

  const bfSummary = backfillPreview?.summary;

  return (
    <div id="view-import" className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <Segmented
          value={mode}
          onChange={(v) => setMode(v as 'backfill' | 'external')}
          options={[
            { label: '回填跟进结果（按线索ID）', value: 'backfill' },
            { label: '导入外部新线索（JSON / CSV）', value: 'external' },
          ]}
        />
      </div>

      {mode === 'backfill' ? (
        <div className="grid grid-cols-1 xl:grid-cols-3 gap-5">
          <div className="xl:col-span-2 bg-white rounded-xl border border-[#e4eaf3] shadow-sm p-5 space-y-4">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div>
                <h2 className="m-0 text-[15.5px] font-bold text-navy-900">按稳定线索 ID 回填跟进结果（Excel / CSV）</h2>
                <p className="m-0 mt-0.5 text-[12.5px] text-slate-500">
                  老师直接在本系统导出的 Excel / CSV 中更新状态、回访日期、有效咨询/无效原因/报名结果与备注后回传；系统会先预览冲突，<strong>自动保留原有备注与全部跟进历史</strong>。
                </p>
              </div>
              <Space>
                <Button size="small" icon={<Download className="w-3.5 h-3.5" />} onClick={handleDownloadTemplate}>
                  下载回填模板
                </Button>
                <input
                  ref={backfillInputRef}
                  type="file"
                  accept=".xlsx,.csv,application/vnd.openxmlformats-officedocument.spreadsheetml.sheet,text/csv"
                  className="hidden"
                  onChange={(e) => handleBackfillFile(e.target.files?.[0])}
                />
                <Button
                  type="primary"
                  size="small"
                  icon={<FileSpreadsheet className="w-3.5 h-3.5" />}
                  loading={backfillLoading}
                  onClick={() => backfillInputRef.current?.click()}
                >
                  上传 Excel / CSV 预览冲突
                </Button>
              </Space>
            </div>

            <div className="flex flex-wrap items-center justify-between gap-3 rounded-lg bg-[#f8fafd] border border-[#e4eaf3] px-3.5 py-2.5 text-[12.5px]">
              <div className="flex flex-wrap items-center gap-4">
                <Checkbox checked disabled>
                  保留库内原有备注并追加新回填内容（防误覆盖）
                </Checkbox>
                <Checkbox
                  checked={skipNicknameMismatch}
                  onChange={(e) => handleToggleSkipMismatch(e.target.checked)}
                >
                  表格昵称与库内不一致时自动跳过
                </Checkbox>
              </div>
              {backfillFileName && (
                <Tag color="blue" className="!m-0">当前文件：{backfillFileName}</Tag>
              )}
            </div>

            {bfSummary && (
              <div className="space-y-3">
                <div className="grid grid-cols-2 sm:grid-cols-4 gap-3 text-center">
                  <div className="rounded-lg border border-slate-200 p-2.5">
                    <div className="text-[11.5px] text-slate-500">表格总行数</div>
                    <div className="text-[20px] font-bold text-slate-900 tabular-nums">{bfSummary.total_rows}</div>
                  </div>
                  <div className="rounded-lg border border-emerald-200 bg-emerald-50/50 p-2.5">
                    <div className="text-[11.5px] text-emerald-700">可回填更新</div>
                    <div className="text-[20px] font-bold text-emerald-700 tabular-nums">{bfSummary.updatable}</div>
                  </div>
                  <div className="rounded-lg border border-amber-200 bg-amber-50/50 p-2.5">
                    <div className="text-[11.5px] text-amber-700">含冲突提示行</div>
                    <div className="text-[20px] font-bold text-amber-700 tabular-nums">{bfSummary.conflict_rows}</div>
                  </div>
                  <div className="rounded-lg border border-slate-200 bg-slate-50/60 p-2.5">
                    <div className="text-[11.5px] text-slate-500">无变化 / 错误跳过</div>
                    <div className="text-[20px] font-bold text-slate-700 tabular-nums">
                      {bfSummary.unchanged} / {bfSummary.skipped_errors}
                    </div>
                  </div>
                </div>

                <Table
                  size="small"
                  rowKey={(r: any) => `${r.row}-${r.lead_id ?? 'none'}`}
                  pagination={{ pageSize: 10, hideOnSinglePage: true }}
                  dataSource={backfillPreview.items || []}
                  columns={[
                    { title: '行号', dataIndex: 'row', width: 58, className: 'tabular-nums' },
                    {
                      title: '线索',
                      key: 'lead',
                      width: 150,
                      render: (_, r: any) => (
                        <div className="text-[12px]">
                          <div className="font-medium text-slate-800">{r.nickname || '—'}</div>
                          <div className="text-[11px] text-slate-400 tabular-nums">ID: {r.lead_id ?? '无效'}</div>
                        </div>
                      ),
                    },
                    {
                      title: '判定',
                      dataIndex: 'action',
                      width: 96,
                      render: (v: string) =>
                        v === 'update' ? (
                          <Tag color="green">将更新</Tag>
                        ) : v === 'unchanged' ? (
                          <Tag>无变化</Tag>
                        ) : (
                          <Tag color="red">跳过</Tag>
                        ),
                    },
                    {
                      title: '字段变更与冲突提示',
                      key: 'detail',
                      render: (_, r: any) => (
                        <div className="space-y-1 text-[12px]">
                          {(r.changes || []).map((c: any, idx: number) => (
                            <div key={idx} className="text-slate-700">
                              <strong>{c.field}</strong>：{c.before} → <span className="text-[#0071e3]">{c.after}</span>
                            </div>
                          ))}
                          {(r.conflicts || []).map((cf: any, idx: number) => (
                            <div
                              key={`cf-${idx}`}
                              className={`inline-flex items-center gap-1 text-[11.5px] ${
                                cf.level === 'error' ? 'text-red-600' : 'text-amber-700'
                              }`}
                            >
                              <AlertTriangle className="w-3 h-3 shrink-0" />
                              <span>{cf.message}</span>
                            </div>
                          ))}
                          {!(r.changes || []).length && !(r.conflicts || []).length && (
                            <span className="text-slate-400">与库内一致，无需修改</span>
                          )}
                        </div>
                      ),
                    },
                  ]}
                />

                <div className="flex items-center justify-end gap-2 pt-1">
                  <Button
                    onClick={() => {
                      setBackfillPreview(null);
                      setBackfillBytes(null);
                      setBackfillFileName('');
                      setBackfillResult(null);
                    }}
                  >
                    清空重选
                  </Button>
                  <Button
                    type="primary"
                    icon={<CheckCircle2 className="w-4 h-4" />}
                    loading={backfillApplying}
                    disabled={!bfSummary.updatable}
                    onClick={handleApplyBackfill}
                  >
                    确认回填（更新 {bfSummary.updatable} 条）
                  </Button>
                </div>
              </div>
            )}

            {backfillResult && (
              <Alert
                type="success"
                showIcon
                message={`回填成功：已更新 ${backfillResult.updated} 条线索并追加跟进历史日志，无变化 ${backfillResult.unchanged} 条，跳过 ${backfillResult.skipped} 条。`}
              />
            )}
          </div>

          <div className="space-y-4">
            <div className="bg-white rounded-xl border border-[#e4eaf3] shadow-sm p-4">
              <h3 className="m-0 text-[14px] font-bold text-navy-900 mb-3">支持回填的表格列</h3>
              <Table
                size="small"
                pagination={false}
                rowKey="field"
                dataSource={[
                  { field: '线索ID', desc: '必填，系统导出表格末尾自动携带' },
                  { field: '昵称', desc: '可选，用于核对防错行（不一致会报警）' },
                  { field: '跟进状态', desc: '待跟进 / 已联系 / 跟进中 / 已转化 / 无效' },
                  { field: '有效咨询', desc: '记录是否有效咨询，写入历史与备注' },
                  { field: '无效原因', desc: '记录无效原因，写入历史与备注' },
                  { field: '下次回访', desc: '日期格式 YYYY-MM-DD' },
                  { field: '报名结果', desc: '记录报名/转化结果，写入历史与备注' },
                  { field: '私信状态', desc: '可私信 / 关私信 / 未检测' },
                  { field: '跟进备注', desc: '默认保留原有备注并在末尾追加' },
                  { field: '手机号/微信号/QQ', desc: '增量补录，不删除原有联系方式' },
                ]}
                columns={[
                  { title: '列名', dataIndex: 'field', width: 112, render: (v) => <code className="text-navy-700 font-semibold">{v}</code> },
                  { title: '说明', dataIndex: 'desc' },
                ]}
              />
            </div>
          </div>
        </div>
      ) : (
        <div className="grid grid-cols-1 xl:grid-cols-3 gap-5">
          <div className="xl:col-span-2 bg-white rounded-xl border border-[#e4eaf3] shadow-sm p-5 space-y-4">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div>
                <h2 className="m-0 text-[15.5px] font-bold text-navy-900">导入外部采集结果（JSON / CSV）</h2>
                <p className="m-0 mt-0.5 text-[12.5px] text-slate-500">支持将其他工具导出的评论数据批量去重、过滤并自动执行本校评分入库。</p>
              </div>
              <Space>
                <Button size="small" icon={<Sparkles className="w-3.5 h-3.5" />} onClick={() => setRawText(EXAMPLE_JSON)}>
                  填入示例
                </Button>
                <input
                  ref={fileRef}
                  type="file"
                  accept=".json,.csv,application/json,text/csv"
                  className="hidden"
                  onChange={(e) => handleFileChange(e.target.files?.[0])}
                />
                <Button size="small" icon={<FileUp className="w-3.5 h-3.5" />} onClick={() => fileRef.current?.click()}>
                  读取 JSON / CSV 文件
                </Button>
              </Space>
            </div>

            <Input.TextArea
              rows={13}
              value={rawText}
              onChange={(e) => setRawText(e.target.value)}
              className="font-mono text-[12.5px]"
              placeholder='在此粘贴 JSON 数组或 CSV 文本，例如：[{"nickname":"...","text":"..."}]'
            />

            <div className="flex flex-wrap items-center justify-between gap-3">
              <div className="flex items-center gap-3 text-[12.5px]">
                {parsed.records.length > 0 ? (
                  <Tag color="blue" className="!m-0 tabular-nums">已解析 {parsed.records.length} 条记录</Tag>
                ) : parsed.error ? (
                  <span className="text-red-600">{parsed.error}</span>
                ) : (
                  <span className="text-gray-400">等待输入</span>
                )}
              </div>
              <Button
                type="primary"
                icon={<Database className="w-4 h-4" />}
                loading={importing}
                disabled={!parsed.records.length}
                onClick={handleImport}
              >
                导入并评分
              </Button>
            </div>

            {result && (
              <Alert
                type="success"
                showIcon
                message={`导入完成：新增线索 ${result.new_leads ?? 0} 条 · 更新线索 ${result.updated_leads ?? 0} 条 · 新证据 ${result.new_evidence ?? 0} 条 · 跳过 ${result.skipped ?? 0} 条`}
              />
            )}
          </div>

          <div className="space-y-4">
            <div className="bg-white rounded-xl border border-[#e4eaf3] shadow-sm p-4">
              <h3 className="m-0 text-[14px] font-bold text-navy-900 mb-3">字段规范（仅 text 必填）</h3>
              <Table
                size="small"
                pagination={false}
                rowKey="field"
                dataSource={[
                  { field: 'text', desc: '评论正文（必填）' },
                  { field: 'nickname', desc: '用户昵称，缺省记为“抖音用户”' },
                  { field: 'author_id', desc: '平台用户 ID，用于去重合并' },
                  { field: 'author_region', desc: 'IP 属地，如“湖南·株洲”' },
                  { field: 'keyword', desc: '来源关键词' },
                  { field: 'video_title', desc: '视频标题，辅助判断场景' },
                  { field: 'profile_url', desc: '抖音个人主页链接' },
                  { field: 'is_creator', desc: 'true 表示机构/创作者号' },
                ]}
                columns={[
                  { title: '字段名', dataIndex: 'field', width: 110, render: (v) => <code className="text-navy-700 font-semibold">{v}</code> },
                  { title: '说明', dataIndex: 'desc' },
                ]}
              />
            </div>
            <div className="bg-white rounded-xl border border-[#e4eaf3] shadow-sm p-4 space-y-2 text-[12.5px] text-slate-600">
              <h3 className="m-0 text-[14px] font-bold text-navy-900 mb-1">本地接口直连</h3>
              <p className="m-0 leading-relaxed">
                支持通过本地 HTTP 接口 <code className="px-1.5 py-0.5 rounded bg-slate-100 text-navy-900">POST /api/ingest</code> 直接写入 JSON：
                <code className="ml-1 px-1.5 py-0.5 rounded bg-slate-100 text-navy-900">{`{"records":[...]}`}</code>
              </p>
            </div>
          </div>
        </div>
      )}
    </div>
  );
};
