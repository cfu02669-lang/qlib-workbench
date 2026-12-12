from __future__ import annotations
import argparse, hashlib, html, json, os, re, subprocess, tempfile
from pathlib import Path
from datetime import datetime, timedelta, timezone
P=Path(__file__).resolve().parent
RUNS=P/'runs'
TZ=timezone(timedelta(hours=8))
MODES={'trend':'趋势跟踪','neutral':'市场中性'}
WD={'full':'2017–2025 全期','development':'2017–2019 开发窗','validation':'2020–2022 验证窗','historical_replay':'2023–2025 历史诊断'}
COST={'base':'基础成本','double_cost':'双倍成本'}
D={'blocked_daru_admission':'Daru 验证未过准入','duplicate_local_candidate':'公式重复，未回放','duplicate_formula':'公式重复，未回放','diagnostic_only_no_fresh_holdout':'仅历史诊断','historical_diagnostic_only':'仅历史诊断','reject_drawdown':'回撤超线','stop':'主动停止','continue':'延续假设','new_hypothesis':'提出新假设'}
def E(s): return html.escape(str(s))
def get(path): return json.loads(path.read_text(encoding='utf-8-sig')) if path.is_file() else {}
def H(path): return hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else '未留档'
def pct(x,n=2): return f'{x:.{n}%}' if isinstance(x,(int,float)) else '未留档'
def num(x,n=2): return f'{x:.{n}f}' if isinstance(x,(int,float)) else '未留档'
def tr(*args): return '<tr>'+''.join('<td>'+E(x)+'</td>' for x in args)+'</tr>'
def table(cols,rows): return '<table><thead><tr>'+''.join('<th>'+E(c)+'</th>' for c in cols)+'</tr></thead><tbody>'+''.join(rows)+'</tbody></table>'
def main():
 a=argparse.ArgumentParser()
 a.add_argument('runs',nargs='*')
 a.add_argument('--from-id'); a.add_argument('--to-id')
 a.add_argument('--output',type=Path,help='staging path for report reconciliation')
 ns=a.parse_args()
 if ns.from_id and ns.to_id:
  ids=sorted(p.name for p in RUNS.glob('astra_guarded_*') if ns.from_id<=p.name<=ns.to_id and (p/'workflow_receipt.json').is_file())
 else: ids=ns.runs
 if not ids or not all(re.fullmatch(r'astra_(?:guarded|iterative|fresh|first)_[0-9a-z_]+',x) for x in ids): a.error('pass verified run ids')
 out=P/'reports';out.mkdir(exist_ok=True)
 stamp=datetime.now(TZ).strftime('%Y%m%d_%H%M%S')
 job=ids[-1]
 pdf=ns.output if ns.output else out/f'RD_Qlib_Report_{job}.pdf'
 receipts=[]; summary=[]; detailed=[]; details=[]; indexes=[]; bars=[]; notes=[]
 dates=[]; worst=[]; replays=set(); daru_n=0
 for idx,rid in enumerate(ids,1):
  p=RUNS/rid; rp=p/'workflow_receipt.json'; j=get(rp)
  if not j: raise ValueError(f'missing receipt: {rid}')
  receipts.append(j); indexes.append(tr(idx,rid,'workflow_receipt.json',H(rp)))
  if j.get('at'): dates.append(datetime.fromisoformat(j['at']).astimezone(TZ))
  history=j.get('rounds',[])
  if history:
   iterable=[(r.get('id',''), j.get('mode',''),r.get('evidence',{}),r) for r in history]
  else: iterable=[(m,m,c,{}) for m,c in j.get('candidates',{}).items()]
  if not iterable: summary.append(tr(idx,'无',j.get('reason',j.get('status')),'—','—','—','—'))
  for tag,mode,c,row in iterable:
   stem=p/tag if history else p
   base='' if history else mode+'_'
   cf=stem/(base+'candidate.json'); rf=stem/('qlib_report.json' if history else base+'report.json'); wf=stem/(base+'weights.csv')
   cand=row.get('candidate') or get(cf)
   rep=get(rf)
   status=c.get('decision') or c.get('status') or row.get('action','')
   met=rep.get('metrics',{})
   default='development' if history else 'historical_replay'
   b=met.get('base',{}).get(default,{}) or c.get('historical_diagnostic',{}).get('base',{})
   d=met.get('double_cost',{}).get(default,{}) or c.get('historical_diagnostic',{}).get('double_cost',{})
   label=f'{idx:02d} {MODES.get(mode,mode)}'+(f' / {tag}' if history else '')
   decision=D.get(status,status)
   if row.get('action') and status!=row['action']: decision=D.get(row['action'],row['action'])+' / '+decision
   summary.append(tr(idx,MODES.get(mode,mode)+(f' {tag}' if history else ''),decision,pct(b.get('ann_return')),pct(b.get('max_drawdown')),pct(d.get('ann_return')),pct(d.get('max_drawdown'),3)))
   if rep:
    bars.append((label,d.get('max_drawdown'),default))
    bh=H(wf)
    if bh!='未留档': indexes.append(tr(idx,rid,str(wf.relative_to(p)),bh))
    indexes.append(tr(idx,rid,str(rf.relative_to(p)),H(rf)))
    for cost,windows in met.items():
     for window,m in windows.items():
      replays.add((rid,tag)); dd=m.get('max_drawdown')
      if isinstance(dd,(int,float)): worst.append((dd,label,COST.get(cost,cost),WD.get(window,window)))
      detailed.append(tr(label,COST.get(cost,cost),WD.get(window,window),m.get('days','—'),pct(m.get('ann_return')),pct(m.get('max_drawdown'),3),pct(m.get('ann_vol')),num(m.get('sharpe_zero_cash')),num(m.get('qqq_realized_beta'),3),num(m.get('annual_turnover'))))
   if cand or row.get('reason'):
    kv=''.join('<p><b>'+E(k)+'</b> '+E(v)+'</p>' for k,v in [('公式',cand.get('expr')),('方向',cand.get('direction')),('假设',cand.get('hypothesis')),('证伪',cand.get('falsifier')),('父版本',row.get('parent')),('模型理由',row.get('reason'))] if v is not None)
    details.append(f'<article><b>{E(label)} · {E(decision)}</b>{kv}</article>')
   dv=c.get('daru_validation') or {}
   if dv:
    daru_n+=1
    ds=stem/(base+'report_daru')/'runner'/'state.json'
    dr=get(ds).get('tasks',{}).get('daru',{}).get('receipt',{}).get('result',{})
    check_names={'paired_stationary':'配对区块自举','cost_scenarios':'成本情景','native_account_parity':'原生账户对账','execution_stress':'执行压力','selection_bias':'选择偏差','point_in_time':'时点数据核验','forward_validation':'未用样本验证'}
    check_status={'completed':'已计算','blocked':'缺证据，未通过','partial':'部分完成'}
    checks=[tr(check_names.get(k,k),check_status.get(v.get('status'),v.get('status')),v.get('reason','—')) for k,v in dv.get('checks',{}).items()]
    pv=[]
    for window,w in dr.get('windows',{}).items():
     for ct in w.get('paired_stationary',{}).get('contrasts',[]):
      if ct.get('status')=='tested':
       low,high=ct.get('interval') or (None,None)
       pv.append(tr(WD.get(window,window),ct.get('candidate','—'),pct(ct.get('mean_daily_difference'),4),pct(low,4)+' 至 '+pct(high,4),num(ct.get('p_value'),4)))
    baseline_name={'exposure_matched_qqq':'敞口匹配的 QQQ','zero_cash':'零收益现金基线','cash_zero':'零收益现金基线'}.get(dr.get('baseline'),dr.get('baseline','回执未注明'))
    txt=f'对照：{baseline_name}。区间为配对平稳区块自举的单项区间。均值差为日频；历史诊断不是独立样本外。' if pv else ''
    details.append(f'<article><b>{E(label)} · Daru 验证回执</b><p>任务 {E(dv.get("job_id","未留档"))}；准入：{E(check_status.get(dv.get("admission_state"),dv.get("admission_state","未留档")))}</p>'+ table(['核验项','状态','证据缺口'],checks) + ('<p>'+E(txt)+'</p>'+table(['窗口','情景','日均收益差','区间','p 值'],pv) if pv else '')+'</article>')
    if ds.is_file(): indexes.append(tr(idx,rid,ds.relative_to(p).as_posix(),H(ds)))
  if j.get('reason'): notes.append(f'{idx:02d} {j["reason"]}')
 start=receipts[0].get('quota_preflight',{}); end=receipts[-1].get('quota_end',{})
 if not end: end=receipts[-1].get('quota_stop',{})
 stop='；'.join(notes) or receipts[-1].get('status','未留档')
 date=' / '.join(dict.fromkeys(x.strftime('%Y-%m-%d %H:%M') for x in ([min(dates),max(dates)] if dates else []))) or '回执未记录起止时间'
 nreplay=len(replays)
 ndupe=sum(1 for j in receipts for c in j.get('candidates',{}).values() if c.get('decision') in ('duplicate_local_candidate','duplicate_formula')) + sum(1 for j in receipts for row in j.get('rounds',[]) if (row.get('evidence') or {}).get('decision') in ('duplicate_local_candidate','duplicate_formula'))
 counts=f'{len(ids)} 个运行回执 · {ndupe} 个记录为重复的候选 · {nreplay} 个有分窗回放记录 · {daru_n} 个 Daru 回执'
 worst_text=''
 if worst:
  top=max(worst,key=lambda v:v[0])[0]
  matches='；'.join(dict.fromkeys(f'{l} / {c} / {w}' for x,l,c,w in worst if abs(x-top)<1e-10))
  worst_text=f'本批所有已报告窗口的最高回撤：{pct(top,3)}（{matches}）。'
 def quota(q): return '5 小时 '+str(q.get('five_hours',{}).get('remaining_pct','未留档'))+'%；周 '+str(q.get('weekly',{}).get('remaining_pct','未留档'))+'%' if q else '本回执未记录'
 def ddchart():
  vals=[v for v in bars if isinstance(v[1],(float,int))]
  if not vals: return '<p>未产生可绘制的回测数据，不绘制虚构图表。</p>'
  lines=''
  for i,(name,v,w) in enumerate(vals):
   y=26+24*i; lines+=f'<text x="0" y="{y+10}">{E(name)}</text><rect x="184" y="{y}" width="{v*540:.1f}" height="12" rx="2" fill="{("#bb5562" if v>.2 else "#217f72")}"/><text x="{190+v*540:.1f}" y="{y+10}">{v:.3%}</text>'
  y=24+24*len(vals)
  return f'<svg viewBox="0 0 560 {y+13}" width="100%" font-size="10"><text x="292" y="13" text-anchor="middle">20%</text><path d="M292,17 V{y}" stroke="#6b7280" stroke-dasharray="3 3"/>{lines}</svg><small>来源：各运行回测 JSON。单位：最大回撤（%）；按回执展示窗：自动批次为 2023–2025 历史诊断，反馈批次为 2017–2019 开发窗。线：用户 20% 风险门槛；颜色不代表策略验收。</small>'
 audit=[
 ('01 策略概况','已记录 / 历史诊断','本机 Qlib；38 名称为回顾性研究池（含参考 ETF）；研究目标为币安美股相关产品，不把底层股票回测当作场所成交。'),
 ('02 原理与流程','部分完成','公式与父子记录按回执列示。Ref(x,n) 为过去 n 个交易日的值，滚动窗口截至当日收盘。趋势使用多头目标，市场中性使用多空及行业/Beta 约束。经济解释只是研究假设。'),
 ('03 数据与引擎审计','部分完成','日线开盘、收盘与成交量；完整 PIT 标的、退市、复权与交易日历逐项证据不足。已知数据止于 2025-12-31；回顾性名单与反复使用历史窗引入幸存者偏差、选池偏差及数据窥探。'),
 ('04 迭代与版本','部分完成','全部本批候选、重复及中止见实验台账；只有回执记录父版本时才建立父子关系，不把自动批次当成反馈闭环。去重命中不等同证伪；不同公式也可能产生相同仓位。'),
 ('05 绩效与交易统计','部分完成','可追溯的年化、回撤、波动、Sharpe、Beta 与换手见明细。逐日净值及逐笔闭合交易并未在本批产物中留存；不从目标权重伪造净值、胜率或交易账本。'),
 ('06–08 对照、消融与 Alpha','尚未验证','QQQ Beta 是诊断，不是独立 Alpha。敞口匹配基准如有留档见 Daru 回执；消融、因子回归、集中度重跑仍待核验；不能将相对收益直接归因于预测力。'),
 ('09–12 信号、显著性、稳健性与市场状态','尚未验证','未见本批 IC/衰减、参数扰动、跨池或分状态结果；区块自举如有留档见 Daru 回执；未见完成 DSR/PBO 与多重检验所需的完整候选族。日线公式筛查不是完整泄漏审计。'),
 ('13 样本外','数据不足','本机 2017–2019 为开发，2020–2022 为验证，2023–2025 已接触，只能称历史诊断。本批无新隔离样本或冻结后实盘。'),
 ('14–16 风险、压力与执行','部分完成','仅有报表所列双倍成本压力与常规风险指标。基础模拟口径：单边 0.15%、融券年化 3%；双倍 0.30% / 6%。不是币安实报费率。未做逐事件资金费、容量、延迟、滑点、跳空或强平压力。'),
 ('17–18 实盘与证伪','尚未验证','无真实交易、无实时影子交易证据。20% 是样本外扣成本准入条件，不是未来最大可能亏损；假设的证伪条件以 RD 原记录为准。'),
 ('19 工程与复现','部分完成','实验 ID、公式、回执及产物哈希见附录。代码：research_replay.py / research_candidate.py；入口 rd_guarded_research.py 或 rd_iterative_research.py。未留存的 Git 提交、数据版本校验、随机种子和逐日账本不补写。'),
 ('20–22 综合评价、后续与交付','未通过验收','按实际证据分级：正收益趋势候选至多 L2（历史回测），无正面结果的中性候选不进入下一阶段。无独立 Alpha、无实盘准入。报告以可回溯证据和缺口为准。')]
 td='<p>日线数据 → 数据及时间对齐检查 → 因子/特征计算 → 横截面筛选 → 目标权重与风控约束 → 收盘信号、下一可执行开盘模拟撮合 → 扣成本和盯市 → 指标回执。独立现金/成交账本、真实交易系统与回测对账未验证。</p>'
 css="""@page{size:A4;margin:16mm 14mm}*{box-sizing:border-box}body{font-family:'Microsoft YaHei','DengXian',sans-serif;font-size:10pt;color:#172638;margin:0;line-height:1.55}h1,h2{color:#103551}h1{font-size:28pt;line-height:1.2;margin:9mm 0 5mm}h2{font-size:17pt;border-bottom:1px solid #aecccc;margin-top:8mm;padding-bottom:2mm;break-after:avoid}h3{break-after:avoid}.cover{break-after:page;padding-top:28mm}.eyebrow{letter-spacing:.18em;color:#217f72;font-weight:bold}.hero{border-left:4px solid #217f72;padding:4mm;background:#eaf4f3;print-color-adjust:exact}.meta{margin-top:14mm}table{border-collapse:collapse;width:100%;font-size:8pt;table-layout:auto}th,td{padding:1.5mm 1.3mm;border-bottom:1px solid #d7e1e6;overflow-wrap:anywhere}th{background:#e6f1f3;text-align:left;print-color-adjust:exact}tr,article{break-inside:avoid}small{color:#526671}article{margin:2mm 0;padding:2mm 3mm;background:#f3f7fa;overflow-wrap:anywhere;print-color-adjust:exact}article p{margin:1mm 0}.page{break-before:page}.index{font-size:8pt;overflow-wrap:anywhere}svg{max-height:150mm}"""
 body=f"""<section class=cover><div class=eyebrow>RD-AGENT / QLIB · 研究复盘</div><h1>美股量化策略研究与有效性报告</h1><p>趋势跟踪 · 统计套利与市场中性</p><div class=hero><b>执行摘要：未达到策略验收条件</b><p>本报告区分回测表现、已验证的结论和待验证假设。历史回撤低于 20% 不是实盘通过。</p><p>{E(counts)}；批次状态：{E(stop)}</p>{("<p>"+E(worst_text)+"</p>") if worst_text else ""}</div><div class=meta>批次结束编号：{E(job)}<br>时间（UTC+8）：{E(date)}<br>生成日期：{stamp[:8]}</div><h2>目录</h2><p>一、实验台账与风险图　 二、方法与分窗绩效<br>三、证据审计与后续路线　 四、策略候选与复现索引</p></section>
 <h2>一、实验台账与风险图</h2><p>启动配额：{E(quota(start))}；收尾配额：{E(quota(end))}。中止原因见上方；配额变化不是投资结果。</p><p>主表采用回执展示窗。仅回顾性研究；实际开平仓次数和日度净值不由汇总反推。</p>{table(['批','方向 / 轮','决策','基础年化','基础回撤','压力年化','压力回撤'],summary)}{ddchart()}
 <section class=page><h2>二、方法与分窗绩效</h2>{td}<p>标的与供应商的逐项清洗、复权和 PIT 证据须另审。回测采用日线、每 5 个交易日检查调仓；持仓可能延续多轮。年化、最大回撤、年化波动、零现金基准 Sharpe、相对 QQQ 的 Beta 与年化换手均直接取存档字段。</p>{table(['候选','成本','样本窗','交易日','年化','回撤','波动','Sharpe','Beta','换手'],detailed) if detailed else '<p>本批无完整分窗指标。</p>'}</section>
 <section class=page><h2>三、证据审计与后续路线</h2>{table(['对应章节','状态','证据与边界'],[tr(*x) for x in audit])}<h3>研究优先级</h3><ol><li><b>P0</b> 核验 PIT 名单、复权、可用时间及账户对账；任何未来信息或撮合差异未排除前，不抬高证据等级。</li><li><b>P1</b> 在同样本池、同敞口和同成本下对照纯价格基线，并按 RD 原证伪条件检验增量；扣成本后匹配收益差非正则不支持假设，无足够样本则维持未验证。</li><li><b>P2</b> 保存逐日序列和全试验清单，再做滚动验证、扰动、稳健标准误和多重比较。</li><li><b>P3</b> 冻结规则后用新数据测试，再做币安执行与资金费回放，后续才考虑实时模拟。</li></ol><p>未引用外部文献作为本批有效性证据；依据为本地实验回执与回测产物。</p></section>
 <section class=page><h2>四、策略候选与复现索引</h2>{''.join(details) or '<p>本批未留存可展示的新候选。</p>'}<p class=index>根目录：RD-Agent_Qlib_研究对接/runs/；每条产物路径相对运行编号目录。SHA-256 用于识别相同文件，不证明策略彼此独立。逐笔账本、完整交易统计与部署验收均未取得。</p>{table(['批','实验编号','产物','SHA-256'],indexes)}</section>"""
 with tempfile.TemporaryDirectory(prefix='rd_pdf_') as temp:
  h=Path(temp)/'report.html'
  h.write_text('<!doctype html><html lang=zh-CN><head><meta charset=utf-8><title>RD Qlib 研究报告</title><style>'+css+'</style></head><body>'+body+'</body></html>',encoding='utf-8')
  edge=Path(os.environ.get('ProgramFiles(x86)',r'C:\Program Files (x86)'))/'Microsoft/Edge/Application/msedge.exe'
  if not edge.is_file(): raise FileNotFoundError('Edge not found')
  tmp_pdf=Path(temp)/'render.pdf'
  r=subprocess.run([str(edge),'--headless=new','--disable-gpu','--disable-background-networking','--disable-component-update','--no-first-run','--no-pdf-header-footer',f'--user-data-dir={temp}/profile',f'--print-to-pdf={tmp_pdf}',h.as_uri()],capture_output=True,timeout=90,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
  if not tmp_pdf.is_file(): raise RuntimeError(r.stderr.decode(errors='replace')[-1000:])
  binary=tmp_pdf.read_bytes()
  pages=len(re.findall(rb'/Type\s*/Page\b',binary))
  if not binary.startswith(b'%PDF-') or pages<4 or len(binary)<10000: raise ValueError('PDF failed validation')
  if ns.output:
   with pdf.open('xb') as file: file.write(binary)
  else: pdf.write_bytes(binary)
 print(json.dumps({'pdf':str(pdf),'pages':pages,'runs':len(ids),'sha256':H(pdf)},ensure_ascii=False))
if __name__=='__main__': main()
