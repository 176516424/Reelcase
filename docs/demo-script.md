# Reelcase 60 秒实机演示分镜脚本

目标：用 **45–60 秒** 无废话演示 Reelcase 与普通“只吐草稿”的 AI 测试插件的核心差异，适合录制成 `docs/demo.gif` 嵌入 `README.md` 与产品落地页。

## 录制前准备
- 分辨率：`1280×720`（16:9），字体 14px，关闭多余侧边栏通知。
- 准备一个含 FastAPI/Pydantic 风格服务文件（如 `benchmarks/targets/fastapi_service.py`）的空工作区（无 `workbench.json`）。
- 提前打开 `Blackbox Workbench` 侧边栏与 `fastapi_service.py`（在 `calculate_discount` 第 46 行 `if is_vip and amount >= 100` 处打好一个断点）。

## 分镜时间轴

| 时间 | 镜头动作 | 画面核心看点 |
|---|---|---|
| **00:00 – 00:12** | 点击左侧欢迎页主按钮 **「⚡ 30 秒体检当前项目（无需 AI）」** | 不手写任何 JSON，状态栏与通知立即显示扫描 5 个函数、5/5 首跑绿灯，并自动弹出 **Reelcase 总览仪表盘** |
| **00:12 – 00:28** | 打开 `fastapi_service.py`，将 `calculate_discount` 的 `>= 100` 临时改弱，触发 **「🧬 内存 AST 变异自检」** | 源码行尾出现 **`⚡ 存活变异`** 幽灵提示；鼠标悬停点击 **「AI 精修击杀此变异体」**，自动补齐边界变体并全绿通过 |
| **00:28 – 00:45** | 故意改错期望值触发失败红波浪线，光标放失败行点 **灯泡 Quick Fix →「单点调试此失败 Case」** | 直接拉起 `debugpy` 并停在目标函数前/断点处，变量面板清晰可见入参 |
| **00:45 – 00:60** | 切回 **Reelcase 总览仪表盘** 与终端运行 `workbench run --changed-since HEAD~1 --pr-summary pr.md` | 展示 SVG 趋势图、Git Diff 缺口待办与可直接贴入 GitHub PR 的 Markdown 门禁摘要 |

## 导出建议
- 推荐工具：ScreenToGif（Windows）/ Kap（macOS）/ Peek（Linux）。
- 帧率：`12–15 fps`，宽度 `960px`，体积控制在 `3–5 MB` 以内以便 GitHub README 秒开。
