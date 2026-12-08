# PlotProof 中文快速开始

[English](README.md)

## 快速开始与支持状态

### 问题
通过结合保存时绘制意图和受限 PDF 字符框证据，检测 Matplotlib PDF 导出的静默缺陷。

### 安装
```sh
python -m pip install -e ".[dev]"
```

### 成功命令
```sh
python -m plotproof demo --output plotproof-demo
```
预期：干净图通过，故意裁切图失败；演示验证两个对照后退出码 0。

### 故意失败命令
```sh
python -m plotproof check does-not-exist.py --json missing-report.json --html missing-report.html
```
预期：缺失的 figure 模块返回结构化错误，退出码为 2，stdout 输出 JSON，且不声称成功。

### 安全输出与结构化错误

`check` 与 `demo` 默认拒绝覆盖已有报告；确认需要替换时显式添加 `--force`。所有目标会在
执行 figure 模块前预检：拒绝符号链接、非普通文件／父目录、Windows 尾点／空格／保留组件、输入模块别名（含硬链接）、JSON/HTML
互相别名，以及与 `<目标>.plotproof-backup` 冲突的目标。报告文本先完整暂存，再按顺序发布；已有文件先备份。
普通发布失败会回滚两个文件；回滚也失败时只保留并报告仍实际存在的恢复备份。此机制**不是崩溃原子性**：
进程或断电仍可能留下不配套的报告。

输入、工厂、检查、预算和输出失败均返回退出码 2，stdout 只输出如下结构化对象，不包含 traceback、
原始异常内容或私有绝对路径：

```json
{"status":"ERROR","error":{"code":"INPUT_NOT_FOUND","message":"The input module does not exist."}}
```

`--json` 或 `--html` 目的地安全时会尽量以配对方式写入错误 JSON 与最小转义 ERROR 页面；错误写入失败不会遮蔽原始错误。预检／参数失败只写 stdout，避免覆盖被拒绝的别名。用户 figure 模块的 stdout/stderr 会在 Python 与操作系统 fd 层丢弃，子进程继承的输出也会被隔离。`KeyboardInterrupt`
不会被转换。稳定错误码还包括 `FACTORY_NOT_FOUND`、`FACTORY_FAILED`、`IMPORT_FAILED`、
`CHECK_FAILED`、`INVALID_ARGUMENTS`、`INVALID_BUDGET`、`OUTPUT_EXISTS`、`OUTPUT_ALIAS`、`INPUT_ALIAS`、
`OUTPUT_SYMLINK`、`OUTPUT_BACKUP_EXISTS`、`OUTPUT_PUBLISH_FAILED` 和 `OUTPUT_ROLLBACK_FAILED`。

### D3 复杂度预算

`check_figure(..., max_d3_work=N)` 与 `check --max-d3-work N` 接受正整数，默认上限为
1,000,000 个声明操作。对齐后以 O(n + fills) 估算全部受支持单元的两两工作：

```text
pairs = n*(n-1)/2
operand_work = (n-1)*sum(c_i)
intersection_work = (sum(c_i)^2-sum(c_i^2))/2
union_sort_work = (n-1)*sum(sort_work(c_i) + 2*sort_work(2*c_i))
cut_union_work = pairs*(sort_work(max(c_i)^2) + 2*sort_work(2*max(c_i)^2))
fill_work = pairs*(fill_count + sort_work(fill_count))
estimated_work = pairs + operand_work + intersection_work + union_sort_work
                 + cut_union_work + fill_work + 32*pairs
```

`c_i` 为对齐后的字符框数（未对齐时为一个源框）。这是声明的操作预算，不是精确耗时预测。
估算值超过上限时跳过整个 D3 两两循环，绝不静默丢弃部分配对；D1、D2 和 D4
行为保留。D4 在字体来源不可用时给出显式 `UNKNOWN` 证据。D3 转为
`not_assessed`，机器可读的 `complexity_budget` 记录估算分量、配对数、上限、公式和
`skipped: true`；除非已有 `ERROR` 或高置信度 `FAIL` 正确优先，否则状态为 `UNKNOWN`。
估算值等于上限时仍执行 D3。矩形并集采用精确有理数坐标压缩线段树扫描，复杂度 O(m log m)；有理坐标避免混合尺度下溢与中间溢出，真正无法表示为有限非零浮点数的面积会抛错，而不是返回虚假的有限零值。

### 证据与覆盖边界
证据包括完整 pytest 测试，覆盖确定性核心、受限 PDF 读取器、CA1 采集、结构化 CLI、安全发布、复杂度预算、本地字体 cmap 证据、端到端装配，以及保留集封存验证和指标计算。没有有效的保留集结果或准确率数字：v3 TDD worker 测试在封存前运行了 `H01.clean.s1`，依据 B0 §6.6 烧毁了当前清单。运行器会拒绝已烧毁的保留集；需要新的预注册种子／模板集。D4 仅在渲染器选中的字体来源可用时评估，否则明确报告 `UNKNOWN`。PASS 仅表示在已评估类别中且覆盖足够时未发现受支持的缺陷。

### 支持状态
版本 0.1.0a4 是面向 Python 3.12 和 Matplotlib 3.10.8 的 B1 工程预览。PDF worker 路径仅在 Windows 上验证。v3 保留集运行器已实现，但当前清单已烧毁，没有有效准确率声明。维护为尽力而为，不提供 SLA。

### 限制
不支持旋转文字、数学公式、TeX、自动换行/栅格化文字、路径效果、任意/多页/旋转 PDF，也不做语义或美学判断。当图像或集合导致绘制清单不完整时，D2 会被跳过；D3 估算工作量超过预算时整类跳过。输出回滚不具备崩溃原子性。
