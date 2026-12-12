# RD-Agent 与现有 Qlib 的离线研究

初版篮子实验及其四支验收材料已归档。需要恢复时，按归档中的清单和旧版 README 放回原路径。
[初版桥接归档](../output/RD初版桥接归档_20261212/README.legacy.md) · [原生研究流程](../qlib/local/RD完整研究流程说明.md)

## Astra 按验证回执自主迭代

从本目录运行。可以连续传入最多四个已完成的同类历史轮次，按时间从旧到新给出。省略种子时从新假设开始。

```powershell
& ..\qlib\.venv\Scripts\python.exe -B .\rd_iterative_research.py `
  --mode trend `
  --seed-run study:b25e5e39cab0:volume_trend `
  --question "控制历史价格后，放量是否在相同换手预算下有增量预测价值？" `
  --max-rounds 3
```

`--mode` 可选 `trend` 或 `neutral`。每次决策可选择 `continue`、`new_hypothesis` 或 `stop`。新候选默认进入统一 `strategy_validation / rd_study` 任务，调用原生 Qlib 账户和 Daru 执行冻结的行业内五日匹配实验。模型必须声明支持的 `experiment` 模板。反馈包含开发期配对增量、置信区间、候选族校正后的 p 值与阶段状态。模板覆盖范围及数据证据缺口见 `../qlib/local/RD完整研究流程说明.md`。

每次运行在 `runs/astra_iterative_*/workflow_receipt.json` 保存动作、理由、假设族、证伪条件及结果。每轮独立保存候选、权重和 Qlib 回放，ExperimentTracker 记录决策、工件及证据。常规 `rd_guarded_research.py --run` 默认转入完整闭环，最近完成的原生研究可作为默认种子。`--seed-run study:任务ID:候选ID` 可指定原生研究。旧独立提案流程通过 `--legacy-independent` 保留。

