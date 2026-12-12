function renderResearchReview() {
  const databases = (state.databases || []).map(item =>
    `<option value="${esc(item.id)}">${esc(item.name)}</option>`).join('');
  const accounts = (state.runs || []).filter(run => run.status===3 && run.artifacts?.includes(
    run.source==='local' ? 'report.csv' : 'portfolio_analysis/report_normal_1day.pkl')).map(run => {
    const id = run.id.startsWith('local:') ? run.id : `${run.source}:${run.id}`;
    return `<option value="${esc(id)}">${esc(run.label)} · ${esc(run.period)}</option>`;
  }).join('');
  const validations = (state.jobs || []).filter(job => job.kind==='strategy_validation' && job.status==='success')
    .map(job => `<option value="${esc(job.id)}">${esc(job.created || '')}</option>`).join('');
  $('#page').innerHTML = `
    <section class="card">
      <h2>资料与账户</h2>
      <form id="researchReviewForm">
        <label for="researchDatabase">数据目录</label>
        <select id="researchDatabase" name="database_id"><option value="">不指定</option>${databases}</select>
        <label for="researchAccount">原生回测账户</label>
        <select id="researchAccount" name="account_run"><option value="">不指定</option>${accounts}</select>
        <label for="researchValidation">已有稳健性验证任务（可选）</label>
        <input id="researchValidation" name="validation_job" list="researchValidationJobs" placeholder="任务 ID">
        <datalist id="researchValidationJobs">${validations}</datalist>
        <details><summary>因子面板与样本分割</summary>
          ${field('panel','项目内 CSV 或 Parquet 路径','')}
          ${field('features','特征列名（逗号分隔）','')}
          ${field('development_end','开发期截止（带时区）','')}
          ${field('as_of','资料可用性截止（带时区，可选）','')}
        </details>
        <details><summary>组合、前瞻与随机情景</summary>
          <label for="researchOptions">附加参数 JSON</label>
          <textarea id="researchOptions" name="extra" rows="4">{}</textarea>
          <a href="/api/task-schema?kind=research_review" target="_blank" rel="noopener">查看字段合同</a>
        </details>
        <div class="toolbar">
          <button type="button" class="secondary" id="researchPreflight">检查配置</button>
          <button type="submit">运行研究审核</button>
        </div>
        <p id="researchPreflightStatus" role="status"></p>
      </form>
    </section>`;
  const form = $('#researchReviewForm');
  const read = () => {
    const values = Object.fromEntries(new FormData(form));
    const options = JSON.parse(values.extra || '{}');
    if (!options || typeof options!=='object' || Array.isArray(options)) throw Error('附加参数须为 JSON 对象');
    for (const field of ['database_id','account_run','validation_job','panel','development_end','as_of']) {
      if (values[field]?.trim()) options[field]=values[field].trim();
    }
    if (values.features.trim()) options.features=values.features.split(',').map(s=>s.trim()).filter(Boolean);
    return options;
  };
  $('#researchPreflight').onclick = () => safe(async () => {
    const result=await api('/api/research-preflight',read());
    if (tab==='researchReview') {
      const count=Object.keys(result.input_sha256 || {}).length;
      $('#researchPreflightStatus').textContent=`配置已通过。已核对 ${count} 份输入文件指纹，尚未创建任务。`;
    }
    return result;
  });
  form.onsubmit = event => {
    event.preventDefault();
    safe(() => start('research_review',read()));
  };
}

function researchReviewSummary(id, report) {
  const labels={reviewed:'已完成审核',partial:'部分数据证据',blocked:'资料阻断',
    declared_evidence_pass:'申报时点检查通过',incomplete:'资料不完整',mixed_price_basis:'复权口径混用',
    calculated:'已计算',not_requested:'未提交',blocked_by_data_quality:'资料未通过',
    insufficient_observed_labels:'已成熟标签不足'};
  const findings=Object.entries(report.data_quality || {}).map(([name,value])=>({
    '资料':name==='database'?'数据目录':'因子面板',
    '状态':labels[value.status] || value.status,
    '可用行':value.admitted_rows ?? '—'
  }));
  const financial=report.financial_verification || {};
  const account=financial.account;
  const prediction=financial.walk_forward_prediction;
  const percent=value=>Number.isFinite(value)?`${(value*100).toFixed(2)}%`:'—';
  const results = [
    {'证据':'预测能力','状态':labels[financial.prediction_status] || '—',
      '样本':prediction ? `${prediction.evaluation_dates} 个滚动预测日` : '—',
      '结果':Number.isFinite(prediction?.mean_rank_ic?.ridge_rank_ic) ? `Ridge RankIC ${prediction.mean_rank_ic.ridge_rank_ic.toFixed(4)}` : '—'},
    {'证据':'扣费账户收益','状态':labels[financial.account_status] || '—',
      '样本':account ? `${account.days} 个交易日` : '—',
      '结果':account ? `累计净收益 ${percent(account.net_return)} · 最大回撤 ${percent(account.net_drawdown)}` : '—'}
  ];
  const files=(report.artifacts || []).map(file=>
    `<a href="/api/research-artifact?id=${encodeURIComponent(id)}&name=${encodeURIComponent(file)}" download="${esc(file)}">${esc(file)}</a>`).join('');
  return `<p><strong>${esc(labels[report.admission_state] || report.admission_state)}</strong></p>
    ${findings.length?table(findings):''}${table(results)}${files?'<div class="toolbar">'+files+'</div>':''}`;
}
