# RD 完整研究任务

统一入口为 strategy_validation 的 rd_study 模式。Research Runner、Workbench Python API 和研究 CLI 使用同一实现。RD 的 rd_iterative_research.py 默认调用该任务，rd_guarded_research.py --run 也转入闭环入口。

## 直接执行

在 F:/量化git项目 中执行：

~~~powershell
& qlib/.venv/Scripts/python.exe -B qlib/local/research_cli.py batch output/RD_完整流程验收_20261207/plan_04.json output/RD_完整流程验收_20261207/new_runner
~~~

每个新实验使用新的 Runner 目录。恢复中断实验使用 research_cli.py resume 原 Runner 目录。相同目录会复用已完成任务及其回执。

Agent 入口示例：

~~~powershell
& qlib/.venv/Scripts/python.exe -B RD-Agent_Qlib_研究对接/rd_guarded_research.py --run --mode trend --max-rounds 2 --ignore-local-quota-threshold
~~~

该参数只在当前进程把本地 70% 提前停止线放到账号实际耗尽处。省略时沿用原门槛。
未显式指定种子时，按完成时间接续最近一份成功执行的原生研究回执。按时间接续与收益选优分别记录。
也可通过 rd_iterative_research.py --seed-run study:任务ID:候选ID 指定原生种子。
旧的独立提案入口通过 rd_guarded_research.py --run --legacy-independent 显式保留。

## 可执行协议

当前可执行模板为 sector_matched_five_session。模型通过 experiment 字段选择模板。

同一静态行业内，保留十五日价格收益为正、价格与成交量有效的股票。取候选分数的最高和最低各 20%，最少各一只。
用收益、价格效率、波动率和平均成交额的横截面百分位作为四个协变量，采用确定性、不放回的最近邻匹配，欧氏距离不超过 0.75。
收盘生成目标，下一交易日开盘执行，每五个交易日再平衡。高低分账户均为多头账户，配对差用于检验增量。每只股票最多 8%，每侧总目标敞口最多 75%，两侧按相同配对预算配置。
该实验通过两个多头账户比较选股差异。做空的借券、保证金和资金费需要专门的可执行协议。

支持判据为候选族 Holm 校正 p 小于 0.05，同时配对净增量的 95% 区间下限大于零。
其他结果保留为开发期阴性或证据不足。当前固定评价范围限制在已经曝光的 2017–2019 年。
自然语言中的其他实验要求需要新增、校验相应模板后执行。

## 八个环节

1. 协议与版本冻结。执行前封存候选族、数据指纹、种子、费用和代码快照，保存到 ExperimentTracker 及 frozen_protocol.json。
2. 数据准入。data_panel 与 panel_features 可调用既有 PIT 面板审核。缺少历史成分、企业行动、复权与可用时点时明确阻断。供应商历史发布认证仍需独立证据。
3. 因子与模型。复用因子相关性聚类、增量 IC、分段稳定性、同分敏感性、成熟标签约束、训练期中心化、滚动 Ridge 与固定等权融合。保存模型合同和评价工件，生命周期保持 research_only。
4. 原生账户。采用 Qlib WeightStrategyBase 和真实执行器。保存全部委托、成交、持仓、现金、净值与逐日资金和费用对账。重复运行同一基准并核对逐日误差。
5. 稳健性。候选与对照均跑双倍费用、延迟一天、每侧不利滑点 10bp、1% 成交参与率、十倍资金及参与率约束、极端参与率触发部分成交、四日和六日参数扰动。市场状态只使用滞后基准收益。滑点参数为压力假设，盘口标定需日内报价。收缩协方差与 PCA 风险模型复用现有实现，输出配置建议，当前匹配实验的持仓预算由冻结协议固定。
6. Daru 推断。复用配对 Stationary Bootstrap、声明候选族的 Holm 校正。所有声明候选有可比账本且至少两个时补算 DSR、CSCV/PBO 和 Reality Check。有失败候选时保留它们的检验族位置，阻断不满足输入条件的选择偏差统计。跨历史所有试验的完整性单列为未认证。
7. 前瞻。冻结协议先登记到 rd_frozen_protocol。有新行情形成真实信号后，使用现有 freeze-forward 入口登记信号，在 source snapshot 中填写 protocol_id。结果发生且可用后，把 observation_id、outcomes 和同一 source_snapshot 放入任务的 forward 参数，复用现有不可重复计数的前瞻归集。过去行情不能生成独立前瞻证据。
8. 统一结项。每阶段都有完成、失败、阻断或等待状态。RD 收到开发期匹配检验的均值、置信区间、p 值和阶段状态。原始错误路径留在本机。Windows 临时目录占用记录为清理警告，研究停止回执得以保留。

## 计算与归档

特征按数据内容与表达式封存进共享 Parquet 缓存。一次批量查询多个候选和控制变量，候选族在同一任务内比较，独立任务的资源、恢复和并行预算复用 Research Runner。
每个原生账户与场景都有 ExperimentTracker 记录。有效重复检查使用逐日账户净收益指纹，保留其与公式、目标权重指纹的区别。
当前数据源采用本机既有 38 标的研究库，供应商 PIT 和历史候选全集缺口会使总体研究准入保持 blocked。


## 2026-12-07 优先级改进

本次更新按可执行协议、状态一致性、时序隔离、分层研究、知识复用、候选统计、恢复、执行压力、资源调度和成果输出十个方向接入现有实现。

### P0

- RD 候选保存原始证伪描述和 implemented_falsifier，后者明确绑定当前可执行的行业内五日协议。研究结果仍以实际冻结协议为准。
- 结果增加 execution_status 和 scientific_state。模块异常或账户失败会保存工件，并使 worker、任务与 CLI 以失败状态结束。PIT 或前瞻证据不足会单独保留 admission_state=blocked。需要阻断依赖任务时，在 Runner 的 rd_study 任务声明 require_admission=reviewed。
- 训练使用成熟标签，并在研究窗口末端屏蔽结束后才能观察的标签。探索范围继续限定在已曝光的开发区间。验证层在缺少可核验 PIT 来源证据时停止，已使用的历史区间继续保留独立性标记为 false。

### P1

- phase 可取 explore 或 validate。默认 explore 使用 64 次重抽样，执行原生基线、双倍费用和基线逐日对账。validate 至少需要 2,000 次重抽样，数据准入通过后执行完整压力场景。两个层级的结果键不同。
- research_cli.py research-history --limit 20 可查询历史研究。数据、协议、参数、Qlib 与 Daru 实现、数值库版本完全一致时，reuse_results=true 可复用历史结果，保留阴性结论并记录 reused_from，独立观察增量为零。修改协议、数据、费用、种子或实现会使结果键变化。
- 声明候选族保留失败项。Holm 校正保留完整检验族位置。DSR、PBO 和 Reality Check 使用有完整可比账本的不同执行结果，等价结果记录在 outcome_aliases。旧实验全集的完整性仍需独立重建。
- 每个账户完成后写入 account_checkpoint.json，对账本、订单、成交、持仓及摘要逐一封存。resume_from 可指定原任务 ID。已完成账户通过内容校验后复用，未完成账户进入新的 attempt 目录，原失败工件保留。恢复要求数据、协议、阶段及实现身份一致。

### P2

- 验证层复用原生账户的费用、滑点、延迟、容量及部分成交场景。探索层保留最小必要的费用与对账场景。
- 查询与独立 rd_study 任务共用现有两个资源槽，每个研究任务默认一个 CPU 线程。经典回测、导入等独占任务继续等待共享槽释放。共享特征缓存使用按内容键的文件锁。
- 每个任务输出 research_result.json、research_report.md 和 artifact_manifest.json。统一 API 回执提供这些文件的路径及哈希。失败任务也保留对应研究结果。

### 配置示例

~~~json
{
  "mode": "rd_study",
  "phase": "explore",
  "reuse_results": true,
  "start": "2017-01-03",
  "end": "2017-12-29",
  "candidates": [
    {"id": "candidate", "expr": "Mean($close / Ref($close, 1) - 1, 15)", "direction": 1}
  ]
}
~~~

已有中断任务的恢复配置在相同请求中加入 resume_from，并将 reuse_results 设为 false，以实际检查各账户检查点。历史精确复用与账户恢复都会在 ExperimentTracker 中保留来源，不能按新的独立试验计数。

