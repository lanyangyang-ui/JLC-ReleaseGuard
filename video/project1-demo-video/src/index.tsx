import React from "react";
import {
  AbsoluteFill,
  Composition,
  Img,
  interpolate,
  spring,
  staticFile,
  useCurrentFrame,
  useVideoConfig,
} from "remotion";

const COLORS = {
  bg: "#06121f",
  panel: "#0b1c2c",
  panel2: "#10283b",
  line: "#21445d",
  text: "#edf6f7",
  muted: "#8da8b7",
  cyan: "#63d8d0",
  blue: "#70b8ff",
  yellow: "#ffcc58",
  red: "#ff7b78",
  green: "#8ee3a8",
};

const FPS = 30;
const SCENE = {
  intro: [0, 540],
  problem: [540, 1440],
  evidence: [1440, 2340],
  run: [2340, 3900],
  compare: [3900, 4800],
  anomaly: [4800, 6000],
  limits: [6000, 7200],
  close: [7200, 8100],
} as const;

const titleFont = "Microsoft YaHei, Segoe UI, sans-serif";
const monoFont = "Cascadia Code, Consolas, monospace";

const fade = (frame: number, duration: number, start = 0) => {
  return interpolate(frame, [start, start + duration], [0, 1], {
    extrapolateLeft: "clamp",
    extrapolateRight: "clamp",
  });
};

const shellStyle: React.CSSProperties = {
  width: "100%",
  height: "100%",
  background: COLORS.bg,
  color: COLORS.text,
  fontFamily: titleFont,
  overflow: "hidden",
};

const TopBar = ({ label, right = "JLC-RELEASEGUARD / DEMO" }: { label: string; right?: string }) => (
  <div
    style={{
      height: 68,
      borderBottom: `1px solid ${COLORS.line}`,
      display: "flex",
      alignItems: "center",
      justifyContent: "space-between",
      padding: "0 64px",
      color: COLORS.muted,
      fontSize: 22,
      letterSpacing: 1.2,
      textTransform: "uppercase",
    }}
  >
    <span style={{ color: COLORS.cyan }}>{label}</span>
    <span>{right}</span>
  </div>
);

const Pill = ({ children, tone = "cyan" }: { children: React.ReactNode; tone?: "cyan" | "yellow" | "red" | "green" }) => {
  const color = tone === "yellow" ? COLORS.yellow : tone === "red" ? COLORS.red : tone === "green" ? COLORS.green : COLORS.cyan;
  return (
    <span
      style={{
        display: "inline-flex",
        alignItems: "center",
        border: `1px solid ${color}66`,
        color,
        background: `${color}12`,
        padding: "9px 14px",
        fontSize: 18,
        fontFamily: monoFont,
        letterSpacing: 0.4,
      }}
    >
      {children}
    </span>
  );
};

const Caption = ({ children, tone = "muted" }: { children: React.ReactNode; tone?: "muted" | "yellow" | "red" | "green" }) => {
  const color = tone === "yellow" ? COLORS.yellow : tone === "red" ? COLORS.red : tone === "green" ? COLORS.green : COLORS.muted;
  return <div style={{ color, fontSize: 22, lineHeight: 1.5 }}>{children}</div>;
};

const Scene = ({ children, start, end }: { children: React.ReactNode; start: number; end: number }) => {
  const frame = useCurrentFrame();
  const opacity = interpolate(frame, [start, start + 18, end - 18, end], [0, 1, 1, 0], {
    extrapolateLeft: "clamp",
    extrapolateRight: "clamp",
  });
  const y = interpolate(frame, [start, start + 24], [18, 0], {
    extrapolateLeft: "clamp",
    extrapolateRight: "clamp",
  });
  return <div style={{ position: "absolute", inset: 0, opacity, transform: `translateY(${y}px)` }}>{children}</div>;
};

const Intro = () => {
  const frame = useCurrentFrame();
  const progress = spring({ frame, fps: FPS, config: { damping: 200 }, durationInFrames: 40 });
  return (
    <AbsoluteFill style={shellStyle}>
      <div style={{ position: "absolute", inset: 0, background: "radial-gradient(circle at 78% 18%, #14455c 0%, transparent 32%), linear-gradient(120deg, #06121f 0%, #071521 56%, #0b2737 100%)" }} />
      <TopBar label="项目演示视频 / 01" right="AI HARDWARE RELEASE CHECK" />
      <div style={{ position: "relative", height: "calc(100% - 68px)", padding: "100px 116px" }}>
        <div style={{ opacity: progress, transform: `translateY(${(1 - progress) * 30}px)` }}>
          <div style={{ color: COLORS.yellow, fontFamily: monoFont, fontSize: 28, letterSpacing: 4 }}>#嘉立创EDA AI生态热身赛</div>
          <div style={{ fontSize: 86, fontWeight: 700, lineHeight: 1.08, marginTop: 30, maxWidth: 1180 }}>
            三版 PCB 都通过 DRC，<br />为什么还不能直接发给工厂？
          </div>
          <div style={{ width: 780, height: 2, background: COLORS.cyan, margin: "34px 0 28px" }} />
          <div style={{ color: COLORS.muted, fontSize: 30, lineHeight: 1.45, maxWidth: 980 }}>
            JLC-ReleaseGuard：面向 PCB 发包前的版本溯源与交付核验
          </div>
        </div>
        <div style={{ position: "absolute", right: 140, bottom: 126, width: 620, height: 280, border: `1px solid ${COLORS.cyan}66`, background: `${COLORS.panel}dd`, padding: 28 }}>
          <div style={{ color: COLORS.cyan, fontFamily: monoFont, fontSize: 18 }}>RELEASE PACKAGE / TRACEKEY</div>
          <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 14, marginTop: 24 }}>
            {[
              ["A-S", "101 / 3.30k", "yellow"],
              ["A-L", "101 / 15.0k", "cyan"],
              ["B-S", "011 / 3.30k", "blue"],
              ["B-L", "011 / 15.0k", "green"],
            ].map(([name, value, tone]) => (
              <div key={name} style={{ border: `1px solid ${COLORS.line}`, padding: 18, display: "flex", justifyContent: "space-between", fontFamily: monoFont, fontSize: 20 }}>
                <span style={{ color: tone === "yellow" ? COLORS.yellow : tone === "cyan" ? COLORS.cyan : tone === "blue" ? COLORS.blue : COLORS.green }}>{name}</span>
                <span style={{ color: COLORS.muted }}>{value}</span>
              </div>
            ))}
          </div>
          <div style={{ marginTop: 20, color: COLORS.muted, fontSize: 18 }}>工程 / 原理图 / PCB / BOM / CPL / Gerber / 钻孔</div>
        </div>
      </div>
      <div style={{ position: "absolute", bottom: 44, left: 116, color: COLORS.muted, fontFamily: monoFont, fontSize: 17 }}>PROJECT1 / TRACEKEY / EVIDENCE-DRIVEN DEMO</div>
    </AbsoluteFill>
  );
};

const Problem = () => {
  const frame = useCurrentFrame();
  const pulse = 0.5 + 0.5 * Math.sin(frame / 12);
  return (
    <AbsoluteFill style={shellStyle}>
      <TopBar label="01 / 使用场景" right="版本错配是交付风险" />
      <div style={{ display: "grid", gridTemplateColumns: "1.1fr 0.9fr", gap: 50, padding: "62px 84px" }}>
        <div>
          <Pill tone="yellow">工单：补单 / 改版 / 返修并存</Pill>
          <h2 style={{ fontSize: 54, margin: "26px 0 20px", lineHeight: 1.18 }}>工程师看到的是“同款”<br />工厂收到的可能是旧版铜层</h2>
          <Caption>问题不在于文件能不能打开，而在于当前准备发出的整包是否与工单要求的版本一致。</Caption>
          <div style={{ display: "flex", gap: 18, marginTop: 42 }}>
            {["工单目标", "工程快照", "制造资料"].map((label, i) => (
              <div key={label} style={{ flex: 1, border: `1px solid ${COLORS.line}`, background: COLORS.panel, padding: 20 }}>
                <div style={{ color: i === 0 ? COLORS.yellow : COLORS.cyan, fontFamily: monoFont, fontSize: 16 }}>0{i + 1}</div>
                <div style={{ fontSize: 24, marginTop: 32 }}>{label}</div>
                <div style={{ color: COLORS.muted, fontSize: 17, marginTop: 12 }}>{i === 0 ? "目标版本 R2" : i === 1 ? "R1 / R2 / M" : "BOM / CPL / Gerber"}</div>
              </div>
            ))}
          </div>
        </div>
        <div style={{ border: `1px solid ${COLORS.line}`, background: COLORS.panel, padding: 28, minHeight: 470 }}>
          <div style={{ display: "flex", justifyContent: "space-between", color: COLORS.muted, fontFamily: monoFont, fontSize: 17 }}><span>RELEASE DECISION</span><span style={{ color: COLORS.red }}>NEEDS EVIDENCE</span></div>
          <div style={{ marginTop: 28, borderLeft: `4px solid ${COLORS.red}`, paddingLeft: 22, fontSize: 30, lineHeight: 1.3 }}>“BOM 和贴片坐标一致，<br />可以直接发包吗？”</div>
          <div style={{ marginTop: 38, display: "grid", gap: 16 }}>
            {["文件名是否可信？", "铜层是否来自目标快照？", "装配阻值是否被替换？", "导出资料是否互相一致？"].map((text, i) => (
              <div key={text} style={{ display: "flex", alignItems: "center", gap: 14, padding: "14px 16px", background: `${COLORS.bg}aa`, border: `1px solid ${COLORS.line}` }}>
                <span style={{ color: i === 0 ? COLORS.yellow : COLORS.cyan, fontFamily: monoFont, fontSize: 22 }}>?</span>
                <span style={{ fontSize: 20 }}>{text}</span>
              </div>
            ))}
          </div>
          <div style={{ marginTop: 28, color: COLORS.red, opacity: 0.7 + pulse * 0.3, fontFamily: monoFont, fontSize: 17 }}>AUTO-RELEASE BLOCKED UNTIL CROSS-CHECK COMPLETES</div>
        </div>
      </div>
    </AbsoluteFill>
  );
};

const Evidence = () => (
  <AbsoluteFill style={shellStyle}>
    <TopBar label="02 / 真实工程证据" right="不是图片比对" />
    <div style={{ display: "grid", gridTemplateColumns: "1.1fr 0.9fr", gap: 34, padding: "40px 70px 54px" }}>
      <div style={{ border: `1px solid ${COLORS.line}`, background: COLORS.panel, padding: 18 }}>
        <div style={{ display: "flex", justifyContent: "space-between", marginBottom: 16 }}>
          <Pill tone="green">TraceKey-A-S / PCB1.epcb2</Pill>
          <span style={{ color: COLORS.muted, fontFamily: monoFont, fontSize: 17 }}>SOURCE: EDA EXPORT</span>
        </div>
        <Img src={staticFile("tracekey-audit.png")} style={{ width: "100%", height: 690, objectFit: "contain", objectPosition: "top center", background: "#07111d" }} />
      </div>
      <div style={{ display: "flex", flexDirection: "column", gap: 18 }}>
        {["01-嘉立创EDA工程", "02-原生预览与制造资料", "03-验证报告", "04-离线复验"].map((dir, i) => (
          <div key={dir} style={{ border: `1px solid ${COLORS.line}`, background: i === 3 ? `${COLORS.cyan}12` : COLORS.panel, padding: 22, display: "flex", alignItems: "center", gap: 20 }}>
            <div style={{ width: 46, height: 46, border: `1px solid ${i === 3 ? COLORS.cyan : COLORS.line}`, display: "grid", placeItems: "center", color: i === 3 ? COLORS.cyan : COLORS.muted, fontFamily: monoFont, fontSize: 18 }}>0{i + 1}</div>
            <div><div style={{ fontFamily: monoFont, fontSize: 20, color: i === 3 ? COLORS.cyan : COLORS.text }}>{dir}</div><div style={{ color: COLORS.muted, fontSize: 17, marginTop: 6 }}>{["原始工程快照", "BOM / CPL / Gerber / IPC", "JSON / CSV / 几何报告", "可离线复现的检查命令"][i]}</div></div>
          </div>
        ))}
        <div style={{ marginTop: "auto", border: `1px solid ${COLORS.yellow}55`, background: `${COLORS.yellow}0d`, padding: 24 }}>
          <div style={{ color: COLORS.yellow, fontFamily: monoFont, fontSize: 18 }}>EVIDENCE RULE</div>
          <div style={{ fontSize: 24, lineHeight: 1.45, marginTop: 14 }}>名称、时间戳和目录标签不参与判定。结论来自工程内容与跨文件证据。</div>
        </div>
      </div>
    </div>
  </AbsoluteFill>
);

const Terminal = () => {
  const frame = useCurrentFrame();
  const localFrame = Math.max(0, frame - SCENE.run[0]);
  const lines = [
    ["PS> ", "python verify_tracekey.py", COLORS.cyan],
    ["", "A-S PASS | 26 pins / 7 nets | 51 lines / 0 arcs", COLORS.green],
    ["", "clearance 0.5315 mm | board code 101 | R5 3300.0 ohm", COLORS.muted],
    ["", "A-L PASS | 26 pins / 7 nets | 51 lines / 0 arcs", COLORS.green],
    ["", "clearance 0.5315 mm | board code 101 | R5 15000.0 ohm", COLORS.muted],
    ["", "B-S PASS | 26 pins / 7 nets | 51 lines / 0 arcs", COLORS.green],
    ["", "clearance 0.5315 mm | board code 011 | R5 3300.0 ohm", COLORS.muted],
    ["", "B-L PASS | 26 pins / 7 nets | 51 lines / 0 arcs", COLORS.green],
    ["", "clearance 0.5315 mm | board code 011 | R5 15000.0 ohm", COLORS.muted],
    ["", "A-S A-L ASSEMBLY_ONLY_CHANGE", COLORS.yellow],
    ["", "A-S B-S COPPER_ONLY_CHANGE", COLORS.yellow],
    ["", "A-S B-L LAYER_OR_MIXED_CHANGE", COLORS.yellow],
    ["", "4 variants, 6 pair checks passed.", COLORS.cyan],
    ["", "DRC records are read back, not rerun.", COLORS.red],
  ] as const;
  return (
    <AbsoluteFill style={shellStyle}>
      <TopBar label="03 / 真实操作" right="OFFLINE REPRODUCIBLE RUN" />
      <div style={{ padding: "54px 86px" }}>
        <div style={{ display: "flex", gap: 16, marginBottom: 26 }}><Pill tone="green">EXIT CODE 0</Pill><Pill tone="cyan">NO NETWORK REQUIRED</Pill><Pill tone="yellow">SOURCE UNCHANGED</Pill></div>
        <div style={{ border: `1px solid ${COLORS.line}`, background: "#04101a", minHeight: 640, boxShadow: "0 24px 60px #0007" }}>
          <div style={{ height: 48, background: COLORS.panel2, display: "flex", alignItems: "center", padding: "0 22px", gap: 9 }}><i style={{ width: 12, height: 12, borderRadius: "50%", background: COLORS.red }} /><i style={{ width: 12, height: 12, borderRadius: "50%", background: COLORS.yellow }} /><i style={{ width: 12, height: 12, borderRadius: "50%", background: COLORS.green }} /><span style={{ color: COLORS.muted, fontFamily: monoFont, fontSize: 16, marginLeft: 14 }}>project1-demo / PowerShell</span></div>
          <div style={{ padding: "36px 42px", fontFamily: monoFont, fontSize: 23, lineHeight: 1.62 }}>
            {lines.map(([prefix, text, color], index) => {
              const visible = Math.max(0, Math.min(1, (localFrame - index * 16) / 14));
              return <div key={`${index}-${text}`} style={{ opacity: visible, color, whiteSpace: "pre-wrap" }}><span style={{ color: COLORS.muted }}>{prefix}</span>{text}</div>;
            })}
            <div style={{ color: COLORS.cyan, opacity: localFrame > 240 ? 1 : 0, marginTop: 12 }}>PS&gt; _</div>
          </div>
        </div>
        <div style={{ marginTop: 25, color: COLORS.muted, fontSize: 20 }}>完整命令：python "交付\\TraceKey-原创双维版本识别板\\04-离线复验\\verify_tracekey.py"</div>
      </div>
    </AbsoluteFill>
  );
};

const Compare = () => (
  <AbsoluteFill style={shellStyle}>
    <TopBar label="04 / 结果解释" right="DIFFERENCE CLASSIFICATION" />
    <div style={{ padding: "62px 86px" }}>
      <div style={{ display: "grid", gridTemplateColumns: "0.9fr 1.1fr", gap: 48, alignItems: "center" }}>
        <div>
          <Pill tone="cyan">六组两两比较</Pill>
          <h2 style={{ fontSize: 52, lineHeight: 1.15, margin: "24px 0" }}>同样是“不同”，<br />原因必须说清楚</h2>
          <Caption>系统把组件、网络、铜层几何、BOM、CPL 和钻孔的变化分开统计。</Caption>
          <div style={{ marginTop: 36, color: COLORS.yellow, fontFamily: monoFont, fontSize: 20 }}>A-S  ↔  A-L  =  ASSEMBLY_ONLY_CHANGE</div>
          <div style={{ marginTop: 16, color: COLORS.cyan, fontFamily: monoFont, fontSize: 20 }}>A-S  ↔  B-S  =  COPPER_ONLY_CHANGE</div>
          <div style={{ marginTop: 16, color: COLORS.red, fontFamily: monoFont, fontSize: 20 }}>A-S  ↔  B-L  =  LAYER_OR_MIXED_CHANGE</div>
        </div>
        <div style={{ border: `1px solid ${COLORS.line}`, background: COLORS.panel, padding: 18 }}>
          <Img src={staticFile("tracekey-eda.png")} style={{ width: "100%", height: 480, objectFit: "contain", background: "#000" }} />
          <div style={{ display: "grid", gridTemplateColumns: "repeat(4,1fr)", gap: 10, marginTop: 14 }}>
            {["A-S / 101", "A-L / 101", "B-S / 011", "B-L / 011"].map((text, i) => <div key={text} style={{ border: `1px solid ${COLORS.line}`, padding: 14, textAlign: "center", fontFamily: monoFont, fontSize: 16, color: i === 0 ? COLORS.yellow : i === 1 ? COLORS.cyan : i === 2 ? COLORS.blue : COLORS.green }}>{text}</div>)}
          </div>
        </div>
      </div>
    </div>
  </AbsoluteFill>
);

const Anomaly = () => {
  const frame = useCurrentFrame();
  const cursor = interpolate(frame, [SCENE.anomaly[0] + 40, SCENE.anomaly[0] + 210], [0, 1], { extrapolateLeft: "clamp", extrapolateRight: "clamp" });
  return (
    <AbsoluteFill style={shellStyle}>
      <TopBar label="05 / 异常处理" right="FAIL CLOSED / EVIDENCE FIRST" />
      <div style={{ padding: "52px 82px" }}>
        <div style={{ display: "flex", gap: 16, marginBottom: 24 }}><Pill tone="red">DEMO INJECTION</Pill><Pill tone="yellow">NOT A CUSTOMER INCIDENT</Pill></div>
        <div style={{ display: "grid", gridTemplateColumns: "1.05fr 0.95fr", gap: 34 }}>
          <div style={{ border: `1px solid ${COLORS.red}66`, background: "#1a1118", padding: 26, minHeight: 580 }}>
            <div style={{ fontFamily: monoFont, color: COLORS.red, fontSize: 19 }}>AUDIT FINDING / BAD_ANGLE.EPCB2</div>
            <div style={{ marginTop: 28, fontFamily: monoFont, fontSize: 22, lineHeight: 1.7, color: COLORS.text }}>
              <div><span style={{ color: COLORS.muted }}>object:</span> L_BAD_ANG</div>
              <div><span style={{ color: COLORS.muted }}>layer:</span> L1 / TOP COPPER</div>
              <div><span style={{ color: COLORS.muted }}>angle:</span> <span style={{ color: COLORS.red }}>26.565°</span></div>
              <div><span style={{ color: COLORS.muted }}>expected:</span> 0° / 45° / 90° / 135°</div>
              <div><span style={{ color: COLORS.muted }}>verdict:</span> <span style={{ color: COLORS.red }}>FAIL</span></div>
              <div><span style={{ color: COLORS.muted }}>exit_code:</span> <span style={{ color: COLORS.red }}>1</span></div>
            </div>
            <div style={{ marginTop: 36, height: 6, background: `${COLORS.red}22`, position: "relative" }}><div style={{ position: "absolute", left: `${cursor * 75}%`, top: -5, width: 18, height: 18, background: COLORS.red, boxShadow: `0 0 22px ${COLORS.red}` }} /></div>
            <div style={{ marginTop: 30, color: COLORS.muted, fontSize: 20, lineHeight: 1.5 }}>系统给出对象、层和原因，不把异常吞掉，也不把未知对象改写成 PASS。</div>
          </div>
          <div style={{ display: "grid", gap: 18 }}>
            <div style={{ border: `1px solid ${COLORS.line}`, background: COLORS.panel, padding: 24 }}><div style={{ color: COLORS.yellow, fontFamily: monoFont, fontSize: 18 }}>ERROR CLASS</div><div style={{ fontSize: 28, marginTop: 14 }}>FAIL / 退出码 1</div><div style={{ color: COLORS.muted, marginTop: 10, fontSize: 18 }}>铜弧、非 45 度走线、断网、物理短路、间距违规</div></div>
            <div style={{ border: `1px solid ${COLORS.line}`, background: COLORS.panel, padding: 24 }}><div style={{ color: COLORS.cyan, fontFamily: monoFont, fontSize: 18 }}>LIMIT CLASS</div><div style={{ fontSize: 28, marginTop: 14 }}>INCOMPLETE_UNSUPPORTED / 退出码 2</div><div style={{ color: COLORS.muted, marginTop: 10, fontSize: 18 }}>不支持的铜皮、内层铜层、焊盘形状或孔类型</div></div>
            <div style={{ border: `1px solid ${COLORS.green}55`, background: `${COLORS.green}0b`, padding: 24 }}><div style={{ color: COLORS.green, fontFamily: monoFont, fontSize: 18 }}>RECOVERY PATH</div><div style={{ fontSize: 27, marginTop: 14 }}>定位证据 → 修复/重导 → 同命令复核</div><div style={{ color: COLORS.muted, marginTop: 10, fontSize: 18 }}>源工程保持不变，最终结论交由工程师签核。</div></div>
          </div>
        </div>
      </div>
    </AbsoluteFill>
  );
};

const Limits = () => (
  <AbsoluteFill style={shellStyle}>
    <TopBar label="06 / 完成情况与限制" right="HONEST STATUS" />
    <div style={{ padding: "58px 84px" }}>
      <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 30 }}>
        <div style={{ border: `1px solid ${COLORS.green}55`, background: `${COLORS.green}0a`, padding: 30 }}>
          <div style={{ color: COLORS.green, fontFamily: monoFont, fontSize: 20 }}>COMPLETED / CAN DEMO</div>
          <div style={{ marginTop: 22, display: "grid", gap: 15 }}>{["四版本 TraceKey 工程样本", "原理图 / PCB / BOM / CPL / IPC / Gerber / 钻孔交叉核对", "A/B 铜层变化与 S/L 装配变化分类", "几何错误、不支持对象和退出码路径", "纯 Python 标准库离线复验"].map((x) => <div key={x} style={{ display: "flex", gap: 12, fontSize: 22, lineHeight: 1.35 }}><span style={{ color: COLORS.green }}>✓</span><span>{x}</span></div>)}</div>
        </div>
        <div style={{ border: `1px solid ${COLORS.yellow}55`, background: `${COLORS.yellow}08`, padding: 30 }}>
          <div style={{ color: COLORS.yellow, fontFamily: monoFont, fontSize: 20 }}>LIMITS / MUST DISCLOSE</div>
          <div style={{ marginTop: 22, display: "grid", gap: 15 }}>{["原生 DRC 是回读记录，不是本次命令现场重跑", "独立几何核验不是嘉立创 EDA 原生 DRC", "样本和异常是工程验证，不是客户事故统计", "未实际接入的在线大模型能力不宣称已完成", "不覆盖隔离、浪涌、量产签核和实物测试"].map((x) => <div key={x} style={{ display: "flex", gap: 12, fontSize: 22, lineHeight: 1.35 }}><span style={{ color: COLORS.yellow }}>!</span><span>{x}</span></div>)}</div>
        </div>
      </div>
      <div style={{ marginTop: 34, border: `1px solid ${COLORS.line}`, background: COLORS.panel, padding: 26, display: "flex", alignItems: "center", gap: 28 }}>
        <Img src={staticFile("rg02-layout.png")} style={{ width: 310, height: 190, objectFit: "cover" }} />
        <div><div style={{ color: COLORS.cyan, fontFamily: monoFont, fontSize: 18 }}>SEPARATE TRACK</div><div style={{ fontSize: 27, marginTop: 10 }}>RG-02 是设计规划素材，TraceKey 是当前可复验交付样本</div><div style={{ color: COLORS.muted, fontSize: 19, marginTop: 10 }}>视频不混用两条证据链，也不把规划状态说成已完成的 EDA 设计结果。</div></div>
      </div>
    </div>
  </AbsoluteFill>
);

const Close = () => {
  const frame = useCurrentFrame();
  const p = spring({ frame: Math.max(0, frame - SCENE.close[0]), fps: FPS, config: { damping: 200 }, durationInFrames: 45 });
  return (
    <AbsoluteFill style={shellStyle}>
      <TopBar label="07 / 评审复现" right="PROJECT1 / TRACEKEY" />
      <div style={{ padding: "68px 88px" }}>
        <div style={{ opacity: p }}><Pill tone="green">READY TO REPLAY</Pill><h2 style={{ fontSize: 58, lineHeight: 1.15, margin: "24px 0 18px" }}>从命令开始，<br />而不是从结论开始。</h2><Caption>评审可以在交付目录中复现正常结果和异常测试，所有数字都能回到报告、命令输出或文件内容。</Caption></div>
        <div style={{ marginTop: 44, border: `1px solid ${COLORS.line}`, background: "#04101a", padding: 28, opacity: p, transform: `translateY(${(1 - p) * 20}px)` }}>
          <div style={{ color: COLORS.cyan, fontFamily: monoFont, fontSize: 18 }}>REPRODUCTION COMMANDS</div>
          <div style={{ marginTop: 20, fontFamily: monoFont, fontSize: 23, lineHeight: 1.8, color: COLORS.text }}>
            <div><span style={{ color: COLORS.muted }}>PS&gt; </span>python "交付\TraceKey-原创双维版本识别板\04-离线复验\verify_tracekey.py"</div>
            <div><span style={{ color: COLORS.muted }}>PS&gt; </span>python -m unittest -q "work\tracekey\geometry\test_audit.py"</div>
          </div>
        </div>
        <div style={{ display: "flex", gap: 15, marginTop: 30, opacity: p }}><Pill tone="cyan">REAL OPERATION</Pill><Pill tone="yellow">RESULTS</Pill><Pill tone="red">EXCEPTIONS</Pill><Pill tone="green">LIMITS</Pill></div>
      </div>
      <div style={{ position: "absolute", bottom: 44, left: 88, color: COLORS.muted, fontFamily: monoFont, fontSize: 16 }}>JLC-RELEASEGUARD / #嘉立创EDA AI生态热身赛</div>
    </AbsoluteFill>
  );
};

const Project1DemoVideo = () => {
  useVideoConfig();
  return (
    <AbsoluteFill style={shellStyle}>
      <Scene start={SCENE.intro[0]} end={SCENE.intro[1]}><Intro /></Scene>
      <Scene start={SCENE.problem[0]} end={SCENE.problem[1]}><Problem /></Scene>
      <Scene start={SCENE.evidence[0]} end={SCENE.evidence[1]}><Evidence /></Scene>
      <Scene start={SCENE.run[0]} end={SCENE.run[1]}><Terminal /></Scene>
      <Scene start={SCENE.compare[0]} end={SCENE.compare[1]}><Compare /></Scene>
      <Scene start={SCENE.anomaly[0]} end={SCENE.anomaly[1]}><Anomaly /></Scene>
      <Scene start={SCENE.limits[0]} end={SCENE.limits[1]}><Limits /></Scene>
      <Scene start={SCENE.close[0]} end={SCENE.close[1]}><Close /></Scene>
    </AbsoluteFill>
  );
};

export const RemotionRoot = () => (
  <>
    <Composition id="Project1DemoVideo" component={Project1DemoVideo} durationInFrames={8100} fps={FPS} width={1920} height={1080} />
  </>
);

import { registerRoot } from "remotion";
registerRoot(RemotionRoot);
