function validationDownloads(id, result) {
  const files = ['result.json'];
  if (result.returns) files.push(result.returns);
  if (result.ledger) files.push(result.ledger);
  if (result.baseline_reconciliation) files.push(result.baseline_reconciliation);
  for (const scenario of Object.values(result.scenarios || {})) files.push(scenario.ledger, scenario.summary);
  if (result.optimization_surface) files.push(result.optimization_surface);
  if (result.walk_forward) files.push(result.walk_forward.curves);
  if (result.bar_permutation) files.push(result.bar_permutation.manifest);
  return `<div class="toolbar"><a href="/api/experiment-events?id=${encodeURIComponent(id)}" download="experiment_events.json">实验记录</a>${files.filter(Boolean).map(file =>
    `<a href="/api/strategy-validation-export?id=${encodeURIComponent(id)}&name=${encodeURIComponent(file)}" download="${esc(file.split('/').pop())}">${esc(file)}</a>`).join('')}</div>`;
}

function renderStrategyValidation() {
  const databases = (state.databases || []).map(item =>
    `<option value="${esc(item.id)}">${esc(item.name)}</option>`).join('');
  const records = (state.runs || []).filter(run => run.status === 3).map(run => {
    const id = run.id.startsWith('local:') ? run.id : `${run.source}:${run.id}`;
    return `<option value="${esc(id)}">${esc(run.label)} · ${esc(run.period)} · ${esc(id)}</option>`;
  }).join('');
  $('#page').innerHTML = `
    <section class="card">
      <h2>用本地行情重新回测</h2>
      <p>用 Daru 的 EMA 趋势信号和 OHLC 撮合运行样本内、样本外及 Walk-forward。可选费用、滑点、参数、入场和行情冲击，以及两种交易蒙特卡洛与 K 线置换。</p>
      <form id="validationOHLC">
        <label for="validationDatabase">日线库</label>
        <select id="validationDatabase" name="database_id" required>${databases}</select>
        ${field('symbol','股票代码','SH600000')}
        <div class="two">${field('start','开始日期','2018-01-01','date')}${field('end','结束日期','2022-12-31','date')}</div>
        <div class="two">${field('trade_runs','交易蒙特卡洛次数（每种，0 关闭）',1000,'number')}${field('bar_runs','K 线置换次数（0 关闭）',0,'number')}</div>
        <details><summary>引擎参数 JSON</summary><label for="validationConfig">Daru Config</label>
          <textarea id="validationConfig" name="config" rows="5">{"wfo_window_mode":"rolling"}</textarea></details>
        <div class="toolbar"><button type="submit">${databases ? '运行验证' : '未找到日线库'}</button></div>
      </form>
    </section>
    <section class="card">
      <h2>验证已有 Qlib 回测</h2>
      <p>用原回测的扣费日收益计算 DSR、PSR、最短记录长度和 Sharpe 折减。多个同日历候选可计算 PBO/CSCV。</p>
      <form id="validationPortfolio">
        <label for="validationTarget">待评估回测</label><select id="validationTarget" name="target" required>${records}</select>
        <label for="validationCandidates">其他候选（可多选）</label><select id="validationCandidates" name="candidates" multiple size="5">${records}</select>
        ${field('development_end','开发期最后一天','','date')}
        <label><input type="checkbox" name="paired_bootstrap">同时运行配对 Stationary Bootstrap 与 Holm 校正</label>
        <details><summary>预注册检验族</summary><label for="validationFamily">每行一个对照候选 ID，可包含失败实验</label>
          <textarea id="validationFamily" name="hypothesis_family" rows="4"></textarea></details>
        <div class="toolbar"><button type="submit">验证回测结果</button><button type="button" id="nativeCost">用原 Qlib 账户重跑费用 1× / 2× / 3×</button></div>
      </form>
    </section>`;
  $('#validationOHLC').onsubmit = event => {
    event.preventDefault();
    safe(async () => {
      const form = Object.fromEntries(new FormData(event.currentTarget));
      await start('strategy_validation', {...form, mode:'ohlc', config:JSON.parse(form.config),
        trade_runs:Number(form.trade_runs), bar_runs:Number(form.bar_runs)});
    });
  };
  $('#nativeCost').onclick = () => safe(() => start('strategy_validation', {mode:'native_cost',
    run_id:$('#validationTarget').value}));
  $('#validationPortfolio').onsubmit = event => {
    event.preventDefault();
    safe(async () => {
      const form = new FormData(event.currentTarget);
      const target = form.get('target');
      const family = form.get('hypothesis_family').split(/\r?\n/).map(value => value.trim()).filter(Boolean);
      await start('strategy_validation', {mode:'portfolio', development_end:form.get('development_end'),
        paired_bootstrap:form.has('paired_bootstrap') || family.length>0,
        ...(family.length ? {hypothesis_family:family} : {}), run_ids:[target, ...form.getAll('candidates').filter(id => id !== target)]});
    });
  };
}
