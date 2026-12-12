# 量化研究工作台与集成代码

本仓库保存工作台、数据接入、策略及研究代码、测试，以及 Qlib、Daru 与 RD-Agent 之间的接口。框架源码在各自仓库维护，定制差异存放于 patches。交易凭据、行情、模型和实验记录由部署环境提供。

## 准备运行环境

1. 单独克隆 Microsoft Qlib，检出 \`54355232463878d2eebb91fe0ee5fa7fa1f5976c\`，在该工作副本应用 \`patches/qlib-workbench.patch\`。补丁修改 MLflow 兼容声明与本地文件存储。
2. 将本仓库的 \`local/\` 和 \`start-web.ps1\`、\`start-web.cmd\` 复制到 Qlib 工作副本根目录。
3. 需要 Daru 验证时，单独准备 DaruFinance/quant-research-framework 的 \`9418295328632fbd73759b895cf137eed43f8303\`，应用 \`patches/daru-workbench.patch\`，放到工作副本的 \`local/vendor/daru/\`。该路径是工作台验证接口查找引擎的位置。
4. 在 Qlib 工作副本运行 \`python local/install.py --group research --group validation --group trading\`，再运行 \`./start-web.ps1\`。Windows 安装需要 Python 3.11 和 C++ Build Tools，Daru 的 Rust 验证需要 Cargo。
5. RD-Agent 桥接代码在 \`components/rd-qlib-bridge/\`。按实际环境提供外部研究脚本、数据和代理配置，并核对路径。RD-Agent 参考版本为 \`484776c211e4fbbeef03e0ec00d6bbee7362a4f4\`。详见 \`GLUE_INTEGRATION.md\` 和 \`local/使用说明.md\`。

上述补丁应在独立框架工作副本执行 \`git apply --check\` 后再应用。现有策略与研究结果仍按各自的数据和配置复现。
