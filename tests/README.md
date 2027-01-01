# project1｜R1 可运行测试案例

用同一份 RG-02 审查包回答两个问题：**工单要求哪一版？制造文件与基准差在哪里？** 这里提供 8 个可单独运行的离线测试。`PASS` 只表示实际结果与预期一致，例如错料被正确拦截时会同时出现 `PASS` 和 `BLOCK`。**工程仍处于评审阶段，暂不投板。**

## 安装与首次运行

1. 安装 **Python 3.10 或更高版本**。Windows 可从 [Python 官网](https://www.python.org/downloads/windows/) 下载对应架构的安装程序，按提示安装并重新打开 PowerShell。已安装可跳过。测试只用标准库，不需要 `pip`、EDA 客户端、网络或 API 密钥。
2. 使用仓库或解压独立测试包。在同时含有 `tests/` 和 `project1/` 的目录打开终端。保留 `project1/project1-R1-工程审查包.zip` 原名和内容，**不用解压内层 ZIP**。
3. 运行以下命令。若本机使用 `py -3` 或 `python3`，请用它替换下文的 `python`。

```powershell
python --version
python -X utf8 -B tests/run_cases.py
$LASTEXITCODE
```

预期：输出 8 行 `PASS`，最后包含 `8/8 passed`，PowerShell 退出码为 `0`。本次实测使用 Python 3.15.2，结果见 [样例报告](sample-result.json)。脚本不读取样例报告来判定成功。

## 三张工单，三种不同的处理结果

候选包始终是 R1。按模拟 ECO-02，原批售后返修沿用有效原签核，新制参照 R2 计划，包装标签不决定 PCB 版本。测试输入见 [orders.json](orders.json)。三例均假设已排除取代原规则的专项单。

| 编号与输入 | 独立运行命令 | 预期结果 |
|---|---|---|
| A01：上批售后返修 20 套，附同批 R1 签核 | `python -X utf8 -B tests/run_cases.py A01` | `PASS A01`、`CONTINUE`，目标 `R1`，四段线宽无差异。继续其他检查，不自动放行。 |
| A02：新制 20 套，外包装沿用 R1 标签 | `python -X utf8 -B tests/run_cases.py A02` | `PASS A02`、`BLOCK`，目标 `R2`。A1 目标 16、实读 30 mil；A2 目标 30、实读 16 mil。B1、B2 无差异。 |
| A03：仅说“同款再补 20 套” | `python -X utf8 -B tests/run_cases.py A03` | `PASS A03`、`CLARIFY`，`target` 为 `null`，追问“这批是上批售后返修，还是新制？”。 |

只跑三张工单：

```powershell
python -X utf8 -B tests/run_cases.py A01 A02 A03
```

预期 `3/3 passed`。程序使用事先录入的用途、批次、签核等结构化字段，不从 `text` 自动提取意图。判断函数不接收题号、预期答案或文件名。这里**没有在线模型调用、真实审批或 R2 实板验证**。

## 基准与四项制造文件异常

每项都从原始 R1 数据重新取副本，在内存中改变一个条件，不会改动磁盘上的工程、原包或下一项输入。A15a–d 借用规划中的异常类型，以 **R1** 做回归，不表示已有完整的 R2 验收包。

| 编号与输入 | 独立运行命令 | 预期结果 |
|---|---|---|
| R1：不注入异常 | `python -X utf8 -B tests/run_cases.py R1` | `PASS R1`、`REVIEW_ONLY`。BOM 30 组展开为 55 个位号，与 CPL 55 项的位号、值及封装一致；原样副本差异为空。DRC 记录通过，格式错误仍有 146 项。 |
| A15a：拆开 R31/R41 合并行，只改 R31 阻值 | `python -X utf8 -B tests/run_cases.py A15a` | `PASS A15a`、`BLOCK`。只报 BOM 的 R31：120 Ω → 100 Ω，R41 不误报。 |
| A15b：安装孔 H3 左移 | `python -X utf8 -B tests/run_cases.py A15b` | `PASS A15b`、`BLOCK`。NPTH 孔心 (85, 55) → (84, 55) mm，偏移 (−1, 0) mm。 |
| A15c：BOM 合并行移除 R41，同时将数量改为 1 | `python -X utf8 -B tests/run_cases.py A15c` | `PASS A15c`、`BLOCK`。即使总行数不变，仍定位 `R41`、`missing`。 |
| A15d：仅将 U4 的 CPL `Ref X` 增加 1 mm | `python -X utf8 -B tests/run_cases.py A15d` | `PASS A15d`、`BLOCK`。U4 参考点 (34, 29) → (35, 29) mm，偏移 (+1, 0) mm。 |

单项符合预期时均显示 `1/1 passed`。A15 系列不仅核对 `BLOCK`，还要求数据来源、对象、差异内容与预期完全一致，误报其他对象也算失败。

## 保存结果与排错

```powershell
python -X utf8 -B tests/run_cases.py --report my-r1-result.json
```

报告保存在当前目录，含 Python 版本、输入包 SHA-256、四段线宽、每项 `expected`、`actual` 和 `passed`。指定新文件名即可重新保存；不会覆盖旧报告。

| 退出码 | 含义与处理 |
|---|---|
| `0` | 所选案例与预期一致，包括预期被阻断的异常。 |
| `1` | 至少一项 `FAIL`。比较实际结果与 `expected`，先确认结构化输入是否改动。 |
| `2` | 未能完成运行或输出。检查大小写、文件是否齐全、审查 ZIP 是否为原件、报告文件名是否已存在。 |

## 取证范围

- [测试入口与断言](run_cases.py) 先核对固定审查 ZIP 的 SHA-256；[检查逻辑](r1_checks.py) 再直接读取包内 UTF-16 BOM/CPL、Gerber、钻孔和检查记录。散装目录或外部 EDA 工程不参与这组测试。
- R1 的 A1/A2、B1/B2 来自 GTL、GBL 的水平走线指令及实际选用的圆形光圈，依次为 30/16/12/30 mil。只核对本次导出格式的局部名义线宽，不推断最终蚀刻宽度或整板等价。H3 使用 90 × 60 mm 板框和另外三个固定安装孔定位。
- 原生 DRC 是归档结果回读，未现场重跑。严格格式检查内层的错误数为 P1/P2/P3/P4/PCB1 = 14/12/20/18/82。四个铜层的规则模板仍为 `JLCPCB Capability(Two Layers Board)`。这组测试不证明四层工艺已冻结、R0/R2/M 已完成、实物已装配或可以投产。
