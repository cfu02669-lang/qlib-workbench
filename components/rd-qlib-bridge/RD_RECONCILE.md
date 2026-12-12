# 本地研究续接（借鉴 DotInfra）

借鉴 Agent Dispatch 的稳定任务身份、先核验旧产物再恢复和不自动重发，以及 Desktop Wake 区分证据阶段的做法。没有复制私有仓库代码、注册 Windows 任务、搬迁账本或更换模型入口。

在本项目目录用已有 Qlib Python 运行：
```powershell
& 'F:\量化git项目\qlib\.venv\Scripts\python.exe' -B .\rd_reconcile.py inspect <原批次编号>
& 'F:\量化git项目\qlib\.venv\Scripts\python.exe' -B .\rd_reconcile.py repair-report <原批次编号>
```

- 批次编号不变；缺回执、未终结、仍有研究锁都不会重跑或清锁。
- 已终结、有原回执但缺 PDF，才使用现有报表入口补报告。先渲染到暂存，再核对原回执哈希，且不覆盖已有 PDF。
- 已有 PDF 只核验基础格式、页数和哈希；不会把本机文件存在当作已发、策略验收或待启动研究。已损 PDF 保留供人工核对。
- 仍沿用既有配额监督和定时任务。本工具不调用 Astra，不发消息，不进行交易，也不负责从系统重启后恢复推理上下文。
- 上游设计参考：https://github.com/Wind-Maker1001/DotInfra/blob/main/docs/BASELINE.md

运行离线测试：`python -B -m unittest -v test_rd_reconcile`。
