# Wilder RSI 严格信号适配与固定策略子分支

已根据用户提供的 wilder_average、wilder_rsi 及 RSI 信号/active 意图循环完成Qlib适配。独立文件为 strategies/rsi_wilder.py；可交付副本为 output/strategies/qlib_wilder_rsi.py。不依赖FactorLab包。

按用户后续要求，RSI已从经典策略注册及内置策略列表中移除，经典分支默认双均线。RSI仅作为独立代码交付，不自动加入任一分支；需要运行时可自行粘贴至自由代码分支。已保存的历史结果保留。

## 保留的逻辑

- 前window个连续涨跌额作算术均值种子，之后alpha=1/window递推；没有使用pandas默认EWM替代。
- 首个RSI需要window+1个连续收盘价。原RSIConfig需要研究开始前至少window+1个预热交易日，使首个研究收盘能够与前一个RSI比较。
- 平价为50，仅上涨为100，仅下跌为0，NaN缺口重置种子。重新连续获得足够观察后才恢复指标；无前向填充。
- 前RSI<=超卖线且本RSI>超卖线时，若active=False，发出max_weight买入目标；不是低于30就买。
- 前RSI>=退出线且本RSI<退出线时发出0目标。overbought使用70（可配置）；midline使用50。相等时不提前退出。
- 卖出分支优先且不要求active为True，0目标能取消未成交买入。active是信号意图，绝不依成交回报重算它。
- NaN目标保持旧意图；未成交时允许后续开盘重试；一旦有持仓，不每日补仓；部分买入视为意图已执行，不自动追补。
- 预热区间只计算指标，不携带active意图进入研究期。研究首日的收盘信号仅可在下一交易日开盘执行。研究结束日的收盘信号仍可导出，但不在回测窗口外追加交易。
- 单股票、只做多、100股手数（按Qlib因子换算）、目标现金预算包含手续费。

## 初始化起点必须一致

RSI为递归指标。相同14/30/70参数，若bars的第一个日期不同，后续RSI可能不同。严格复现应同时保证：相同交易日历、相同复权收盘输入（包括精度及缺失）、相同历史输入起点、相同研究起止。

在代码构造参数history_start中填原bars的起点。若原bars包括2017全年，则传入2017-01-01，实际首个交易日会记录到summary.signal_history_start。未设置时，默认只取研究前window+1个交易日；默认window=14即15天。已有历史起点时优先使用它，预热天数不再决定输入起点。

代码不会每天截最近15根重新计算。它对一段固定历史一次连续计算，并逐交易日只消费前一交易日信号。信号前缀不受后续价格改变影响的反例测试已通过。

## Qlib直接使用

在local目录运行：

```python
import qlib
from qlib.backtest import backtest
from data_access import init_kwargs
from strategies.rsi_wilder import RSIStrategy

qlib.init(**init_kwargs('data/subdatabases/bigquant'))
strategy = RSIStrategy(
    stock='SH601857',
    window=14, oversold=30.0, overbought=70.0,
    exit_rule='overbought',  # 或 midline
    max_weight=1.0,
    research_start='2018-01-01', research_end='2018-12-31',
    history_start='2017-01-01',  # 替换为原bars的历史起点
)
# 策略对象交给日频执行器；初始资金由backtest(account=100000)设置，
# 不是策略内部生成的资金。完整交割单建议通过本地前端运行。
```

标准Qlib类为RSIStrategy。文件末尾的DualMAStrategy只是现有自由代码工作区的兼容入口，实际继承RSIStrategy；short_window/long_window参数不参与RSI运算。

## 前端入口

打开 http://127.0.0.1:8765/，进入“三来源库回测”或“BigQuant库回测”，各自都包含：

1. 经典策略回测：仅内置双均线；经典代码只读，参数通过表单配置。后端拒绝篡改经典代码，也拒绝以经典RSI模板ID启动任务。
2. 自由代码策略回测：保留可编辑代码、保存、另存、快照、运行日志等。若要使用RSI，自行新建策略并粘贴独立代码；不会自动添加RSI模板。

四个工作区（数据库×策略分支）分别保留草稿、参数、任务和选中结果。共享策略库但每次执行保存独立代码快照。已有分库结果没有改写，默认归到自由代码分支；更早的分库前历史记录仍在原入口。

“同步代码和参数到另一库”保持相同分支。策略编辑器的“下载策略代码”可导出完整文件。独立RSI代码默认window=14、oversold=30、overbought=70、overbought退出、max_weight=1。自由分支已移除策略参数与交易设置面板，后台不再注入均线、股票和仓位参数；修改RSI参数或历史输入起点请修改代码默认值，或声明BACKTEST_CONFIG.strategy_kwargs。交易设置也可在代码中声明，详见 自由代码策略说明.md。

2018年在三来源库使用SH000300等当期有覆盖的基准；该库中证1000参考从2020年开始。BigQuant库可使用2018年的SH000852。

## 结果与口径

每个新summary含strategy_kind、strategy_branch，RSI结果不会被加上MA5/MA20后缀。signals.csv为执行日所使用的前一交易日信号日志，含RSI、当日指令目标和原始意图日期；rsi_signals.csv为完整研究收盘信号表，保留NaN目标。每日交割说明使用RSI语义。

这次承诺的是相同输入下的指标、穿越和意图逻辑。原FactorLab研究价/原价账本与本Qlib库的复权单位、费用和交易限制不同，因此没有承诺跨引擎收益相同，也未改变任何真实数据准入结论。

## 验收

- 独立Wilder数值与意图循环，覆盖两种退出、2/7/14/21窗口、缺失、30/70等号、热身不带意图、未来前缀不变。
- 假执行器验证未成交买入重试、0取消买入、部分入场不补仓、全额卖出与费用预算。
- 两个库的2018年真实Qlib验收各243日、5笔成交，信号表与来源输入逐日一致，前日时序及账务对账通过；中线规则也完成真实执行。
- 移除前的HTTP经典/自由RSI验收相同参数得到完全一致结果，日结和rsi_signals.csv导出通过；此回执为历史验收，当前经典分支不再支持RSI。
- 35项Python回归、1575项图表窗口及指针场景、工作区模板与状态隔离检查通过。
- 已实际打开前端，确认两库均有两个分支，经典textarea只读，自由textarea可编辑，参数与结果分别保留。

验证程序：test_rsi_strategy.py、utilities/verify_rsi_classic.py、utilities/verify_rsi_http.py。回执：audits/rsi_classic_20261110/。
