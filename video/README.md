# 项目演示视频与源码

## 产物

- `项目演示视频-v1.mp4`：本地生成的视频文件，约 11.3 MB；这是当前演示产物的原始副本，仓库不覆盖它。
- `项目演示视频脚本-v1.md`：分镜、现场命令、限制说明和旁白稿。
- `project1-demo-video/`：Remotion 源码工程、预览图和配置。依赖目录 `node_modules/` 未提交。

视频脚本明确区分：嘉立创 EDA 原生 DRC 结论是对已有记录的回读，不是本次命令现场重新运行；独立几何核验也不是原生 DRC。视频没有实际接入在线大模型的部分，不宣称为已完成的在线模型推理功能。

## 复现

在 `video/project1-demo-video` 目录运行：

```powershell
npm ci
npm run build
```

预期生成：`video/project1-demo-video/output/project1-demo-video.mp4`。本机已保留预览帧，完整 MP4 产物位于 `video/项目演示视频-v1.mp4`。

注意：仓库提交 MP4 适合版本归档，但不等同于稳定的视频分发。建议正式提交时同时把 MP4 附到 GitHub Release，或在 README / Release 说明中补充公开视频平台链接。当前仓库没有声称视频已发布到第三方平台。

## 内容边界

视频展示的是工程验证样本、离线复验和主动注入异常路径，不是客户事故统计，也不代表实物打样、通电、量产签核或在线 AI Agent 已完成。
