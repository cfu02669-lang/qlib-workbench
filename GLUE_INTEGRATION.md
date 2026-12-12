# Qlib、Daru 与 RD-Agent 接口

本次变更纳入 Qlib 工作台的 RD 原生账户适配、策略验证接口、研究记录及直接回归测试，另纳入 RD-Agent 与工作台之间的编排、回放和校验脚本。

Qlib 和 Daru 的外部版本及补丁见 README。Daru 适配依赖本机准备的兼容模块，其中部分压力测试依赖定制 Daru 接口。RD-Agent 可从 microsoft/RD-Agent 的 484776c211e4fbbeef03e0ec00d6bbee7362a4f4 准备。桥接代码中的数据和服务路径需按部署机配置，代理凭据由运行环境提供。RD 原生账户仍需自行准备本地行情、标的分组及外部研究脚本，入口见 local/rd_experiment.py。

测试依赖现成的 Qlib Python 环境以及 NumPy、pandas 等工作台依赖。涉及交易的验证应使用离线数据和模拟端。
