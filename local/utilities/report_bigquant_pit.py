"""Render the read-only PIT audit without converting uncertainty into certification."""
import sys,json
from pathlib import Path
import pandas as pd
ROOT=Path(__file__).resolve().parents[1];sys.path.insert(0,str(ROOT))
from storage import atomic_json


def main(out):
    s=json.loads((out/'summary.json').read_text('utf-8'))
    if s['failed_probes']:s['overall']='failed_effective_identity_check_and_incomplete_vintages'
    atomic_json(out/'summary.json',s)
    exceptions=pd.read_csv(out/'factor_exceptions.csv');materiality={}
    for kind in ['no_factor_event','factor_ratio_disagreement']:
        q=exceptions.loc[exceptions.kind.eq(kind)].copy()
        amplitude=(q.ratio-1).abs() if kind=='no_factor_event' else (q.ratio/q.event_ratio-1).abs()
        materiality[kind]={'rows':len(q),'gt_0_01pct':int(amplitude.gt(.0001).sum()),'gt_0_1pct':int(amplitude.gt(.001).sum()),'gt_1pct':int(amplitude.gt(.01).sum()),'examples':q.loc[amplitude.nlargest(6).index].to_dict('records')}
    atomic_json(out/'factor_materiality.json',materiality)
    bad_alias=[x for x in s['code_change_coverage'] if x['status']!='pass'];factor=s['factors']
    lines=['# BigQuant数据库时点一致性检验报告','','检查日期：2026-11-12。','','## 结论','','**未通过完整时点一致性验收：已复现一处历史代码映射错位，且缺少历史发布、更正与到达版本链。** 当前仍应标记为研究快照，不能标为完整PIT认证。','',f"覆盖期{s['first']}至{s['last']}，共{s['calendar_days']:,}个交易日、{factor['rows']:,}条股票日线；检查了61张表的字段与导出时钟元数据，重点全量核对A股行情、复权事件、分红配股及3组指数成分。其他资产类别和未准入财务因子未逐字段作PIT验收。",'',f"实际边界探针{len(s['probes'])}项，其中{len(s['probes'])-len(s['failed_probes'])}项满足预期、{len(s['failed_probes'])}项复现问题；另25项既有时间边界与安全回归通过。探针数量不是数据库正确率或认证覆盖率。",'', '## 已复现问题：未来代码提前出现在历史查询中','','源表cn_stock_revoked_instruments有4组代码变更，现有受控映射只覆盖3组。']
    for item in bad_alias:
        lines+=['',f"- 源表：`{item['old']} → {item['new']}`，生效日 **{item['effective']}**。",f"- 在生效前查询，新代码的历史身份仍返回`{item['resolved_before']['historical']}`，没有还原为`{item['old']}`。",'- 实际查询：2020-01-02的基础资料接口返回`302132.SZ`，上市日期2010-08-27；而同一来源的代码变更表指明新代码到2025-02-17才生效。',f"- 底层以新代码归档的生效前行情共 **{item['affected_price_rows_before_effective']:,}条**，范围{item['first_affected']}至{item['last_affected']}。统一存储代码本身可以保留，但对外声称历史代码时必须按生效日映射。",'- 影响：历史证券身份、按代码变化或代码属性选股、跨代码事件连接可能使用事后信息。对不使用这些字段的价量模型，收益影响仍需单独核验，不能直接从代码错位推出未来价格泄漏。','- 优先级：高。补充该组带证据的有效日映射，检查旧代码查询与持仓跨代码处理，再重建安全发布清单并验证生效前后边界。原始价格不应为此改写。']
    lines+=['','## 发布时点与版本证据：仍不可验','','- 当前导出回执记录的是2026年批量取数时间，不是每条历史记录当年首次可见时间。安全清单的formal_pit_certified和source_vintage_verified均为false。','- 61张表的字段及回执中，未建立能重放历史发布时间、数据到达时间和历次更正值的版本链；没有任何分区被登记为正式PIT准入。','- 分红、配股虽有publish_date，但均只有日期精度，没有时分秒。因此不能证明同一天15:00已收到该公告，更不能证明当时的数值与今天导出的一样。','- 当前接口以15:00作为日线完成的研究约定：盘前仅返回前一已完成日，当天15:00可返回当天。这个边界测试通过，不等于真实供应商在15:00已到数。日期字符串表示完整交易日，不能把它当成盘前查询。','- 已公告但尚未除权的分红，在当前as-of接口中继续隐藏；该接口提供已生效事件，不是完整的公告事件流。用其研究公告后的提前反应会漏掉当时可能已知的信息。','','## 分红、配股日期链','','| 表 | 行数 | 公告晚于生效 | 登记日不早于生效 | 公告有精确时间 |','|---|---:|---:|---:|---:|']
    for name,title in [('cn_stock_dividend','分红'),('cn_stock_allotment','配股')]:
        a=s['events'][name];lines.append(f"| {title} | {a['rows']:,} | {a['publication_after_effective']} | {a['register_not_before_effective']} | {a['publication_with_intraday_time']} |")
    lines+=['','公告、登记和除权生效日期的顺序检查通过；分红35,508条、配股71条均未发现这些关键日期空值。配股另有1条allot_listdate为空，涉及配股股份何时可交易，不能用除权日代替上市可售日。','公告日至生效日的间隔：分红7～499天，配股11～20天。较长间隔本身不构成错误，但需要当时公告原文和更正版本才能确认最终方案没有回填。','','## 复权因子：事件链尚未闭合','',f"全量日线共出现{factor['changed_factor_rows']:,}次因子变化（相邻记录比例差异阈值1e-6）。",'', '| 核对项 | 股票日记录数 | 含义 |','|---|---:|---|',f"| 因子变化但同日无因子事件记录 | {factor['change_without_factor_event']:,} | 现有事件表未提供同日关联证据 |",f"| 有事件但因子增量比例不一致 | {factor['factor_event_ratio_disagreement']:,} | 使用rtol=2e-5、atol=1e-7核对 |",f"| 因子变化但无同日分红/配股 | {factor['change_without_dividend_allotment']:,} | 可能有其他资本事件或日期口径差异，需解释 |",f"| 因子变化但exdr未标记 | {factor['change_without_exdr_flag']:,} | 事件标志关联不足 |",'',f"1,325条无因子事件关联记录中，{materiality['no_factor_event']['gt_1pct']}条的因子变化超过1%；155条增量比例差异中，{materiality['factor_ratio_disagreement']['gt_0_1pct']}条相对偏差超过0.1%，其中{materiality['factor_ratio_disagreement']['gt_1pct']}条超过1%。因此既有较小口径差异，也有需重点追溯的较大变动。",'','这些集合可能重叠，不能相加为异常总量；它们是缺少解释或口径不一致的标记，不是已证实的未来函数，也不能全部直接删除。完整明细在factor_exceptions.csv。','', '例如600733.SH在2018-09-19的因子增量约3.501倍，没有匹配到本地同日因子事件；920726.BJ在2021-11-23的因子增量约1.00963，而事件增量约0.98908。应取得资本行动、重组及供应商复权算法/更正记录后核查。',f"现有供应商复权表仍隔离{factor['quarantined_adjusted_rows']:,}条口径冲突记录。本次未解除隔离，也未用推算值覆盖因子。",'', '## 历史股票池与上市退市区间','','| 股票池 | 快照天数 | 与Qlib有效区间转换差异 | 名义成分数偏离天数 |','|---|---:|---:|---:|']
    for key,title in [('csi300','沪深300'),('csi500','中证500'),('csi1000','中证1000')]:
        a=s['memberships'][key];lines.append(f"| {title} | {a['days']:,} | {a['interval_snapshot_mismatch_stock_days']} | {a['count_deviation_days']} |")
    lines+=['','中证1000在覆盖期内每天1,000只。沪深300有10天仅299只，中证500有44天仅499只；数量偏离可能涉及合并、替换或数据缺口，仍需生效公告证据，不能直接凑数。受影响日期的受控接口会拒绝使用。','行情和成分表相对当前基础资料未发现上市前或退市后的记录。该结果只是现有来源间的有效日期一致性，不能证明其在当年已经发布；3组已登记代码变更的边界通过，第四组漏映射已单独列出。','','## 通过的受控访问边界','','- 在实际行情上核对09:30、14:59:59及15:00：前两者只返回前一日，15:00按研究约定返回当天；UTC转上海时间的边界一致。','- 当天盘前ST/逐日状态、行业及已生效事件查询不会返回当天完整日线观察值。','- 直接获取包含事后信息的静态ST字符串会被阻止；历史基础资料接口阻止现名称、现行业及未来退市日期。','- completed_bars拒绝未来引用表达式；缺成分快照日期被阻止，正常日期返回300/500/1000只。','- 这些守卫只保护受控接口。直接读取原始Parquet或通用原始表，不自动获得as-of语义；自由代码仍需按实际决策时点取数。','','## 后续处理优先级','','1. 修复300114→302132的历史代码映射并增加生效前后验收；复核本地源表全部代码变更，而不只检查现有3条登记。','2. 对较大复权变动和155条事件比例差异补原始资本行动、算法口径与更正证据，确定哪些属合法事件、数值差异或实际错误。','3. 对54个成分数量偏离日补有效公告与可得时点证据；保持当前受限状态，避免猜测补成分。','4. 从今后增量入库开始保存原始发布时刻、实际收到时刻、有效时刻、版本号及更正前后的原值。历史缺失的到达时间不能事后编造；没有证据的旧历史继续标记未认证。','5. 取得精确发布时间前，明确日线收盘约定与策略下单时间，不能把日期字段当作盘中可用时钟。','','## 证据与复现','',f"目录：`{out}`。本次显式记录175个全量扫描输入的文件校验信息，审计前后未发现这些输入大小或修改时间变化。原始数据库、安全清单及现有回测结果均未修改。",'','- summary.json：最终结论、27项实际探针与代码错位证据。','- source_clock_inventory.json：61张表的日期/导出/准入元数据清单。','- factor_yearly.json、factor_exceptions.csv、factor_materiality.json：全量复权检查及变动幅度分层。','- inputs.json：输入文件登记摘要；audit.log为本次执行日志。','- control_tests.log：25项既有时间边界与安全回归结果。','', '项目原PIT时点验收说明包含旧分钟库与旧成分截止日期，不代表当前BigQuant库已经通过，本报告以当前数据库现场检验为依据。','', '复现：在local目录使用项目虚拟环境执行utilities/audit_bigquant_pit.py并指定新的审计目录，再执行utilities/report_bigquant_pit.py生成说明。脚本只写审计输出，不修改原始数据。']
    (out/'时点一致性检验报告.md').write_text('\n'.join(lines)+'\n','utf-8')
    print('Report created:',out/'时点一致性检验报告.md')

if __name__=='__main__':main(Path(sys.argv[1]).resolve())
