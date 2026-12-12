# 用 Agent 调用 Qlib Workbench

GUI、无头 CLI 和 Python API 调用同一个任务服务。运行、查询、回执和取消共用本机 JobManager 与 ExperimentTracker。维护批次使用已存在的模型、策略和数据源。

研究审核的配置、PIT 面板字段和前瞻观测格式见[研究审核使用说明](研究审核使用说明.md)。

## CLI

用项目虚拟环境的 Python，从 Qlib 根目录运行下列命令。

```powershell
python local/research_cli.py capabilities
python local/research_cli.py health
python local/research_cli.py run query request.json --receipt --key request-001
python local/research_cli.py run query request.json --detach --key request-002
python local/research_cli.py status <job-id>
python local/research_cli.py receipt <job-id>
python local/research_cli.py cancel <job-id>
```

`--receipt` 输出一个 JSON 文档，包含任务状态、结果、工件相对路径、字节数和 SHA-256。`receipt` 还包含实验事件。同一个幂等键和请求返回同一个任务；键相同但请求不同时拒绝。退出码 0 表示成功或已接收，1 表示任务失败，2 表示请求无效，75 表示执行槽暂不可用，124 表示等待超时。等待超时后可以继续查询原任务。

## Python API

把 Qlib 的 `local` 目录加到 Python 模块路径，使用项目虚拟环境。

```python
from workbench_api import Workbench, capabilities

api = Workbench()
job = api.submit("query", {
    "database_id": "legacy_three",
    "symbols": "SH600000",
    "start": "2020-01-01",
    "end": "2020-01-15",
    "fields": ["$close"],
}, key="price-slice-001", cpu_threads=1)
receipt = api.wait(job["id"], timeout=60)
```

## 无人值守批次

研究审核节点可设置 `"require_admission": "reviewed"`。资料状态不达标时，Runner 保留回执并阻断下游，其他独立节点照常推进。八项能力及证据范围见[科研能力专项审计](科研能力专项审计.md)。

```powershell
python local/research_cli.py batch local/agent-plan.example.json local/audits/my-batch --once
python local/research_cli.py resume local/audits/my-batch
```

批次按 `after` 排序，依赖成功结果可用 `{"$result":"task-id:run_id"}` 引用。任务失败会阻断依赖它的任务，其他任务继续。用 `retries` 指定 0 至 2 次重试，用 `timeout_seconds` 设单任务运行上限。恢复已完成的任务会复用原回执。最终留出期验收采用单次运行。批次可指定带时区的 `not_before`，外部调度器可反复调用 `resume … --once` 推进持久队列。

每台机器有两个只读行情查询槽。训练、回测、导入和在线任务占用独占槽。批次可按预计可用内存延后提交，用 `cpu_threads` 限制常用数值库线程环境及已声明的模型线程参数。并行设计保留未隔离账户及数据写入的单写者规则。

`maintenance` 检查现有模型最新实验、工件缺失和结果时效，输出人工复核清单。可把它排进定期批次。参数 `stale_days` 默认 30 天。报告供研究决策使用。

## 跨设备复现

用 `portable <计划.json> <封存计划.json>` 生成可传输计划，记录 PyQLib 版本、Git 基线、执行源码哈希和数据目录标识。目标设备先安装同一份源码和对应数据，再调用 `batch`。复制后的内置数据库采用逻辑 ID 重新定位，目标端仍校验目录标识。离线计划与回执由使用者选择传输，回执的工件路径相对其任务目录。需要读取上一项任务的回测记录时，通过批次依赖传递结果 ID。
