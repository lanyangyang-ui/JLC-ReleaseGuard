# project1 · RG-02 四通道采集板｜R1 工程审查记录

**仅用于 R1 设计评审，不可直接投产。** 原理图与 PCB 在本机嘉立创 EDA 专业版通过原生 DRC，独立回读未发现所测开短路。严格文件格式检查未通过，实际板厂叠层、采购和台架验证尚未完成。

## 当前状态\n\n本目录是 `project1` 第一代 R1 工程的**工程评审包**，不是量产发布包。当前明确限制：严格 `lceda-pro format validate` 内层共 **146 项格式错误**（P1/P2/P3/P4 为 14/12/20/18，PCB1 为 82），四层 PCB 的客户端规则模板仍为 `JLCPCB Capability(Two Layers Board)`。因此本工程暂不投板，不能写成“格式验证通过”“四层工艺已确认”或“已量产”。\n\n## 如何打开

- 原工程：`../R1-engineering/project1/project1.eprj3`，板 `project1`，原理图 `Schematic1` 下 P1–P4，PCB `PCB1`。请用嘉立创 EDA 专业版客户端打开。
- 迁移：解压 `project1-R1-source.zip` 整个目录，保留 `panel`、`pcb`、`sch` 和工程索引的相对位置。不要仅复制 .eprj3 索引；不要覆盖正在编辑的工程。
- `index.html` 是本地审查页，配套图片在 `views/`，底层按顶视坐标表示。铜层预览从 Gerber 重绘，颜色仅为阅读辅助，不代表阻焊或实际板色。P1–P4 为客户端原始导出图。
- 本次仅绘制 R1 候选基准，未批准或冻结为量产版，未派生 R0、R2 或 M，未执行工单测试或下单。设计为新建工程，器件符号和封装使用客户端库，不宣称全部自建。

## 硬件与接线

| 接口 | 物理脚序与用途 |
|---|---|
| J1 | 1 = 5V_IN，2 = GND。5 V 限流台架电源，F1 自恢复保险 250 mA，D1 串联肖特基，U1 稳压至 3V3。TP1/TP2/TP3/TP4 依次为输入、保护后、3V3、地。 |
| J2 | 1–4 = V1 / GND / V2 / GND。0–10 V，30 kΩ 与 10 kΩ 分压，TLV9002 双缓冲，接 AIN0 / AIN1。 |
| J3 | 1–4 = I1 / GND / I2 / GND。接两路有源 4–20 mA 电流源，不提供回路激励。R31、R41 均为 120 Ω、0.1%、250 mW，取样从各自的 1 脚焊盘单独引出，接 AIN2 / AIN3。 |
| J4 | 1 = A，2 = B，3 = GND；顶视**从下到上**依次 A、B、G，以丝印和脚号为准。U5 接 PA9/PA10，PA8 控制收发，R51 复位时下拉。JP1 默认开路，仅需要终端时用跳帽接入 R52。 |
| J5 | 1–5 = VTref / SWDIO / SWCLK / NRST / GND，VTref 仅检测。SW1 复位，SW2 为 PB0 用户键；PC6、PC7 低电平点亮 RUN、ERR。 |

只适用于共地、短线、非隔离台架。**不得接 24 V，禁止电压源接 J3**；不用于直接带两线制变送器。首板在外部信号断开时限流上电，先确认各电源测试点，退出前撤掉外部激励。固件、ADC 的 0x48 通信与采样时序、RS-485 收发、精度、温升、保护和 ESD 均未实测。理想满量程：10 V 经分压为 2.50 V；20 mA 在 120 Ω 上产生 2.40 V。不是精度承诺。

## 已执行检查

1. 使用 `lceda-pro` 客户端 4.1.148.7025a4ca。`doctor` 返回连接、版本、结果通道正常。按图纸布局修复早期草图中重复网名旁路、悬空回路、ADC 通道次序、上拉及复位等问题。原 PCB 前两次检查为 15、8 条，已保留旧报告，不能作为当前结果。
2. 本版 P1–P4 原生严格检查返回 true，详细项为空；PCB 严格检查 true，`checkDetailed` 为 passed，违规 0、失败规则 0、飞线 0。重开 PCB 标签页后复验。55 个器件、34 个有连接的网络、182 个器件焊盘（148 个连接端点、34 个有意 NC）、232 段走线、49 个过孔、3 个覆铜区。
3. 核对工程文件落盘后关闭工作会话，9 个源文件在关闭前后 SHA-256 一致。第一次副本打开后工程树未就绪，未计成功；第二份完整副本在 OFFLINE 模式下冷重开就绪，原理图和 PCB 严格 DRC 再次通过，182 个焊盘逐一比对了编号、网络与坐标。4 个 CLI 会话都已关闭，用户原有窗口保留。
4. 在独立进程解析实际导出的 Gerber 图形、光圈、区域、弧线、钻孔和 IPC，以钻孔位置关联各层铜，核对器件端点和 49 个过孔；所测网络开路 0、短路 0。未验证完整阻焊桥、回流、阻抗、电流容量、装配公差或板厂 DFM。Protel2 两份网表的 148 个有网端点一致；BOM 的 30 组展开为 55 个位号，CPL 55 项，核对了库编号、封装、参考点、面别及角度。未做库存和实物核验。
5. 板框 90 × 60 mm，四角 Ø3.2 mm NPTH 中心 (5,5)、(85,5)、(85,55)、(5,55)，孔心 4 mm 半径内禁铜和器件。Gerber 压缩包中 PTH 总表 74 项已包含 49 个过孔，分表重复列出这些过孔，不能相加。顶层走线 207 段，L2 GND、L3 3V3 整面配电，底层走线 25 段并含局部地铜。L4 净观察区 (42,10)–(48,14) 实测覆铜面积 24 mm²。

| R1 识别段 | 顶视区域，单位 mm | 三个截面读数，单位 mil |
|---|---|---|
| A1 · L1 3V3 | Y=46，X=45/46/47 | 30 / 30 / 30 |
| A2 · L1 3V3 | Y=46，X=57/58/59 | 16 / 16 / 16 |
| B1 · L4 +5V | Y=55，X=45/46/47 | 12 / 12 / 12 |
| B2 · L4 +5V | Y=55，X=57/58/59 | 30 / 30 / 30 |

## 仍须解决，未签核

- **格式**：`lceda-pro format validate` 进程退出码为 0、外层 `ok=true`，但内层 `value.ok=false`。P1/P2/P3/P4 分别 14/12/20/18 项错误，PCB1 为 82 项，共 146 项。涉及文本 `strikeout`、属性 `bold/italic`、库焊盘 `padLen`、显示参数 `viewMode/transparency` 等；各原理图页另有缺少 CANVAS 警告。不能用 DRC 或冷重开替代格式校验。未直接修改工程文件、未放宽校验。应由负责人在目标客户端复核并确认工具版本兼容性，重新严格验证。
- **工艺**：重开后物理层序为 1/15/16/2，实测导出有 GTL/G1/G2/GBL 四层。设多层规则调用返回 false，当前规则模板名仍是 `JLCPCB Capability(Two Layers Board)`。前期尝试调整叠层没有成功，未采用中间稿。读取到的默认介质约 1.510/0.0118/0.0118 mm，明显不宜作为已确认的对称四层叠层。未指定生产板厚、铜厚和工艺。需在客户端选定真实四层叠层和对应规则，复查间距、过孔、接地回流及散热，重建覆铜、再跑 DRC、在新目录整套重导并回读。
- **采购与装配**：TP1–TP5 沿用库内彩色测试点，C99… 不是已核实的采购编号。复核测试点实物、D1/LED 极性、J1 实际脚距、接插件朝向、线束和安装尺寸，确认 R31/R41 规格及有效电容。原理图使用 ADS1115QDGSRQ1，ADC 通道以 U4 物理脚号为准：4/5/6/7 对应 V1/V2/I1/I2。U2 的 4/5/6 接 3V3、7 接 GND，调试器不反供电。

## 文件索引

- `project1-R1-Gerber.zip`（毫米、4:5、含 PTH/NPTH）、`project1-R1-IPC.ipc`、`project1-R1-BOM.tsv`、`project1-R1-CPL.tsv`（原生 UTF-16LE 制表符分隔）、`project1-SCH.net` 与 `project1-PCB.net`（Protel2）、`project1-P1-P4.zip`。
- `project1-R1-DRC.json`：原生和冷重开检查；`checks/format-validate.json`：严格格式检查原始明细；`checks/independent.json`：制造包回读数据；`checks/pin-map.tsv`：182 个引脚与焊盘映射。
- `checks/engine-logs.json`、`checks/export.json`、`checks/pcb-rule.json`、`checks/board-geometry.json`、`checks/sessions.json`：关键返回、导出配置、规则、几何与关闭状态。`SHA256SUMS.txt` 校验本目录除清单自身外的文件。
- 原厂核对资料：[STM32G030x6/x8 DS12991 Rev 6](https://www.st.com/resource/en/datasheet/stm32g030c8.pdf)、[TLV755P](https://www.ti.com/lit/ds/symlink/tlv755p.pdf)、[TLV9002](https://www.ti.com/lit/ds/symlink/tlv9002.pdf)、[ADS1115-Q1](https://www.ti.com/lit/ds/symlink/ads1115-q1.pdf)、[THVD1410](https://www.ti.com/lit/ds/symlink/thvd1410.pdf)。器件脚号与电气用途核对不代表已实测性能。
