<p align="center"><img src="assets/cover-light.png" alt="VideoNote-Mcp"/></p>
<h1 align="center">VideoNote-Mcp</h1>
<p align="center"><em>视频链接 → 多格式笔记</em><br/>一条链接 → 一篇笔记 · 端到端或解耦，任意组合</p>
<p align="center"><strong>中文</strong> | <a href="./README_EN.md">English</a></p>
<p align="center">
  <a href="#快速开始">快速开始</a> •
  <a href="#输入数据">输入数据</a> •
  <a href="#文档">文档</a> •
  <a href="#真实案例">真实案例</a> •
  <a href="#流水线地图">流水线地图</a> •
  <a href="#任务管理">任务管理</a> •
  <a href="#最佳实践">最佳实践</a> •
  <a href="#如何贡献">如何贡献</a>
</p>

---

VideoNote-Mcp 把「视频链接 → 多格式笔记」整条流水线打包成 **MCP Server**：给它一个链接，自动完成下载 → 语音转写 → 画面理解 → 弹幕/评论，并生成文字稿或笔记。

仓库：[HuangYincan/VideoNote-MCP](https://github.com/HuangYincan/VideoNote-MCP)。

既可端到端使用（一条链接 → 一篇笔记），也可解耦：生成、素材、任务、媒体处理等工具按需取用。无需启动任何后端服务。

<p align="center">
  <a href="https://github.com/HuangYincan/VideoNote-MCP"><img src="https://img.shields.io/github/stars/HuangYincan/VideoNote-MCP?logo=github" alt="GitHub stars"></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/License-MIT-yellow.svg" alt="License: MIT"></a>
  <a><img src="https://img.shields.io/badge/Python-3.11%2B-3776AB?logo=python&logoColor=white" alt="Python 3.11+"></a>
  <a><img src="https://img.shields.io/badge/MCP-Server-6C5CE7" alt="MCP"></a>
  <a href="https://glama.ai/mcp/servers/HuangYincan/VideoNote-MCP"><img src="https://glama.ai/mcp/servers/HuangYincan/VideoNote-MCP/badges/score.svg" alt="VideoNote-MCP MCP server"></a>
</p>

---

## 快速开始

Windows / Linux / macOS：准备 [uv](https://docs.astral.sh/uv/getting-started/installation/) 和 [FFmpeg](docs/04-使用手册.md#前提)，运行安装向导：

```bash
uvx videonote@latest install
```

按提示选择常用的 Agent 和转写方案，安装后重启 Agent 或重连 MCP，即可提供链接、本地音视频文件路径或已有字幕 / 文字稿，让对话助手整理笔记。默认流程无需 LLM API Key。

运行 `videonote setup`，在首页底栏选择 **语言 / Language**，再选 **简体中文** 或 **English**。界面立即切换，下次打开时沿用。使用数字菜单时，输入 `9` 进入语言设置。

只想临时切换，可运行 `videonote setup --lang en` 或 `videonote setup --lang zh`。尚未保存偏好时，向导默认显示中文，可用 `VIDEONOTE_UI_LANG=en` 指定英文。界面语言不影响笔记或转写。

主区卡片显示当前配置，底部一排按钮提供测试、刷新、返回等操作。用方向键移动，按 Enter 确认，Esc 返回，首页按 Esc 退出。也可以直接点击卡片或按钮。

从最后一排卡片按 ↓ 进入底栏，按 ↑ 回到刚才的卡片。长列表可按 End 直达底栏。多选用空格勾选，表单用 ↑↓ 或 Tab 切换字段，←→ 移动光标。需要数字菜单时运行 `videonote setup --plain`。

打开 **Agent 管理**，每张卡片对应一个 Agent，显示 VideoNote 的接入状态。选择 Codex、Cursor 等卡片即可接入、停用、恢复或查看配置。只发现配置文件的 Agent 会单独标记。找不到常用的 Agent 时，可在底部手动添加或重新检测。

检查更新和测试辅助模型时，进度会在原页变为结果。读完后按 Enter、Esc 或点击「返回」。扫码登录和模型下载也在向导内显示进度。

[完整安装指南](docs/04-使用手册.md#安装) · [配置与平台登录](docs/04-使用手册.md#配置装完必做)

## 输入数据

- **在线链接**：B 站、YouTube、抖音、TikTok、快手、小红书等视频链接，以及小宇宙等播客 / 音频链接。
- **本地视频**：MP4、MKV、MOV、WebM 等文件，可提取音频转写，并按需提取画面。
- **音频 / 录音**：MP3、WAV、M4A、FLAC 等文件，适合播客、讲座和会议录音；多段录音可先合并再转写。
- **字幕 / 文字稿**：SRT、VTT、JSON 转写结果或 TXT 等文本，可提供文件或直接粘贴内容，由对话助手直接整理笔记，无需重新转写。

## 自适应视频理解

**能直接看视频的助手使用原片，只能看图或文字的助手直接调用辅助视频模型。** 宿主助手在首次调用 `inspect_video_segment` 或 `prepare_note_material` 时声明自己的能力。能看视频时打开 MP4。只能看图、抽帧或读文字时传 `agent_can_view_video=False`，需要画面就交给 WeMM、Gemini 或支持 MP4 的服务。拼图和单帧仅用于预览和核对细节。若视频工具打不开文件，可带片段任务 ID 和该参数复用已保存的 MP4。宿主工具和远程模型可能上传素材或产生费用。

整片任务默认用 `auto` 先读字幕，再按任务目的、标题和字幕内容判断是否需要画面。只要文字时用 `media_mode="speed"`，需要完整音视频时用 `media_mode="quality"`。局部问题可直接用 `inspect_video_segment(video_url=url, at=97)` 查看 01:37 前后，或用 `step=2` 定位第二步。需要先核对起止时间时，用 `inspect_video_segment(video_url=url, question="第二题第一小问", locate_only=True)`。字幕不足时会尝试章节、B 站预览图和有限的本地 Whisper 采样。遇到 `needs_time_range` 时，先核对候选时间。分段读取失败时先询问是否允许下载整片。

B 站支持按分 P 定位。小红书、抖音、快手、YouTube 和 TikTok 可利用简介中的时间目录，需链接有效且平台允许读取。各平台都可用 `search_start` 和 `search_end` 限定步骤或小问的搜索区间（秒）。B 站和 YouTube 结果中的 `play_url` 可跳回原片。定位不确定时可查看 `locator.preview_sheet` 中带时间标记的候选画面。

小红书和抖音都可以直接粘贴含单条链接的 App 分享文案。小红书建议保留原始短链。抖音详情接口不可用时，VideoNote 会尝试用本机 Chrome、Edge 或已安装的 Chromium 打开公开作品页。登录受限或链接失效时会提示原因。

运行 `videonote setup`，进入「视频理解 → 辅助模型」，选择仅用当前助手（默认）、WeMM 本地 GGUF 权重、Google Gemini API、本机服务或远程 HTTPS 服务。使用 `videonote wemm list` 查看本地权重与 GPU 计算测试结果。[WeMM 加速说明](docs/04-使用手册.md#wemm-的-gpu-加速)涵盖 Apple Metal、Linux / WSL2 CUDA 和 CPU 模式。[通用中转站](docs/04-使用手册.md#使用中转站或自定义-api)支持用 API 地址和密钥拉取模型列表，或手填任意模型 ID。按协议发送截图与字幕、仅字幕或含可用原声的 MP4。详见[配置与调用示例](docs/04-使用手册.md#视频理解与素材策略)。

## 导出格式

- **字幕**：支持 SRT、VTT 和 JSON，适合保存时间轴或导入其他工具。
- **Markdown 笔记**：可根据转写、画面和评论整理成便于阅读和继续编辑的笔记。
- **LaTeX / Typst**：安装包附带 Math Note、English Article 和 zju-lab 等模板，可在 MCP 客户端中列出、读取或复制到新目录。
- 模板复制不会覆盖已有目录。LaTeX / Typst 的编译器、字体和依赖需要在本机准备；MCP 负责提供素材与模板，不自动编译 PDF。

完整的导出说明见[使用手册](docs/04-使用手册.md)。

## 文档

安装 / 配置 / 使用 / 环境变量 / 更新 / 安全等完整说明已归档到 `docs/`（README 只保留概览）：

- [文档索引](docs/00-文档索引.md)
- [架构设计](docs/02-架构设计.md) · [可编辑架构图](docs/videonote-mcp-architecture.excalidraw)
- [使用手册](docs/04-使用手册.md) —— 自动安装 / 手动注册 · 配置（setup 向导 + CLI）· 环境变量 · 更新 · 安全
- [更新日志](docs/CHANGELOG.md)

---

## 真实案例

两个端到端真实案例：一个由对话助手直接生成 LaTeX mathnote PDF，一个走 **全自动 LLM 生成**产出便携 Markdown。

### 案例一 · agent_direct + LaTeX mathnote（DeepSeek-V4 视频）

> 来源：[【闪客】深入解读 DeepSeek V1~V4！男女老少都听得懂～](https://www.bilibili.com/video/BV1rpovBCEGH/?vd_source=2a93b97e35c51587de18c73fcf753191)

一条视频 + 四类外部资料（论文 / 技术报告 / 公众号官宣 / 开源集合）→ **对话助手直接生成**精修笔记，并输出 **LaTeX mathnote PDF**（中文楷体模板）：

| Page1 | Page2 | Page3 |
| :---: | :---: | :---: |
| <img width="250" src="examples/agent-direct-deepseek-v4-mathnote/deepseek-v4-mathnote-page1.jpg"> | <img width="250" src="examples/agent-direct-deepseek-v4-mathnote/deepseek-v4-mathnote-page2.jpg"> | <img width="250" src="examples/agent-direct-deepseek-v4-mathnote/deepseek-v4-mathnote-page3.jpg"> |

- 无 LLM key：根据转写、帧图和评论整理笔记
- 多源交叉整合：视频 × 论文 × 技术报告 × 开源清单
- 精修保留原稿：`note.md` / `note_original.md` 双份
- LaTeX mathnote PDF：自适应修复字体缺失 / 断行溢出 / 引用去重

完整过程记录见 [`examples/agent-direct-deepseek-v4-mathnote/README.md`](examples/agent-direct-deepseek-v4-mathnote/README.md)。

### 案例二 · 全自动 LLM 生成 + 便携 Markdown（多视频并行）

极简 Prompt（3 个 B 站链接 + 输出目录，一个参数都没说明）→ **全自动**跑完 环境检查 → 链接识别 → 供应商/模型发现 → 参数确认 → 多视频并行 → 生成后基于字幕精修，产出 3 份**精修便携笔记**（`note.md` + `Assets/` 截图 + 「观众观点」章节，并保留 `note_original.md` 供对比）。

- [雅思](https://www.bilibili.com/video/BV1c54y187SH/)：破误区 + 听/读/写/口语四科拆解 + 179 高频考点词 + 15 句逻辑框架
- [法医](https://www.bilibili.com/video/BV1QEgZ6rEGj/)：从业 43 年法医「拉片」对比影视与现实，精修扩为 12 节
- [Transformer](https://www.bilibili.com/video/BV1r8nMz4EAj/)：自注意力机制详解，18 张截图按讲课时间线分布

完整过程记录见 [`examples/note-generation-example/README.md`](examples/note-generation-example/README.md)。

---

## 流水线地图

```mermaid
flowchart TB
    URL(["视频链接"])
    LOCAL(["本地音视频文件"])

    subgraph COLLECT["01 · 素材准备"]
        FETCH["平台识别与下载"]
        TRANSCRIPT["平台字幕 / 语音转写<br/>字幕优先 · 无字幕时 ASR"]
        LOCAL_ASR["本地语音转写<br/>音频提取 / 转码 · ASR"]
        VISION["画面理解<br/>关键帧 / 多模态"]
        COMMENTS["弹幕与评论<br/>B 站 · 按需获取"]

        FETCH --> TRANSCRIPT
        FETCH -.-> VISION
        FETCH -.-> COMMENTS
    end

    subgraph WRITE["02 · 笔记生成"]
        MATERIAL["素材包<br/>转写 · 帧图 · 可选评论"]
        AGENT["当前对话助手<br/>直接整理 · 无需 LLM Key"]
        LLM["配置的 LLM<br/>generate_note · 后备路径"]

        MATERIAL -->|prepare_note_material| AGENT
        MATERIAL -.-> LLM
    end

    subgraph OUTPUT["03 · 成果输出"]
        NOTE["便携笔记<br/>note.md + Assets/ 截图"]
        DOCUMENT["助手按需制作<br/>LaTeX / Typst / 思维导图"]
        SUBTITLE["字幕导出<br/>SRT / VTT / JSON"]

        NOTE -.-> DOCUMENT
    end

    URL --> FETCH
    LOCAL --> LOCAL_ASR
    LOCAL -.->|视频文件| VISION
    TRANSCRIPT --> MATERIAL
    LOCAL_ASR --> MATERIAL
    VISION -.-> MATERIAL
    COMMENTS -.-> MATERIAL
    AGENT --> NOTE
    LLM -.-> NOTE
    TRANSCRIPT -.->|process_media · export| SUBTITLE
    LOCAL_ASR -.->|process_media · export| SUBTITLE

    classDef entry fill:#4f46e5,stroke:#4338ca,color:#fff
    classDef primary fill:#eef2ff,stroke:#818cf8,color:#312e81
    classDef optional fill:#f8fafc,stroke:#94a3b8,color:#334155,stroke-dasharray:5 4
    classDef result fill:#ecfdf5,stroke:#6ee7b7,color:#064e3b
    class URL,LOCAL entry
    class MATERIAL,AGENT primary
    class VISION,COMMENTS,LLM,DOCUMENT,SUBTITLE optional
    class NOTE result
    style COLLECT fill:transparent,stroke:#cbd5e1,rx:12,ry:12
    style WRITE fill:transparent,stroke:#cbd5e1,rx:12,ry:12
    style OUTPUT fill:transparent,stroke:#cbd5e1,rx:12,ry:12
```

视频链接走平台识别与下载，优先获取平台字幕，无字幕时使用 ASR，并可按需获取 B 站弹幕与评论；本地音视频直接提取 / 转换音频并使用 ASR，不经过平台下载、字幕获取或弹幕 / 评论抓取。本地视频也可按需提取画面。

实线为默认流程：`prepare_note_material` 准备素材，由当前对话助手整理笔记。虚线为可选能力或后备路径：对话助手无法看图或用户指定时，使用 `generate_note` 调用配置的 LLM；平台字幕与 ASR 转写均可独立导出，其他格式由助手按需制作。各阶段细节见 [docs/02-架构设计.md](docs/02-架构设计.md)。

## 任务管理

运行 `videonote setup`，在「任务管理」里按名称浏览或清理任务。遇到同名任务，可核对创建时间和底部的来源平台、短 ID。「仅清理素材」会保留笔记、笔记截图和任务记录。

每任务一个文件夹 `note_results/{task_id}/`：`raw/`（下载媒体）+ `gen/`（转写/笔记/帧/导出）+ 控制文件；**全局任务索引**在 SQLite `video_tasks` 表（含语义标题）。`list_tasks` 枚举全部任务（按语义标题识别）、`cleanup(task_id, dry_run=True)` 先查后清、`cleanup` 按任务 / 全局清理（默认保留配置与模型）、`health_check` 检查 FFmpeg / 数据库 / whisper 就绪。

```mermaid
flowchart TB
    DATA["data/ 数据根"] --> R["note_results/ 任务目录"]
    DATA --> DB[("video_note.db<br/>SQLite 全局任务索引")]
    R --> T1["任务 A<br/>note_results/{task_id}/"]
    R --> T2["任务 B<br/>…"]
    R --> T3["任务 C<br/>…"]
    T1 --> RAW["raw/ 原始材料<br/>音视频 · 封面"]
    T1 --> GEN["gen/ 生成材料"]
    T1 --> CTRL["status.json · result.json · manifest.json"]
    GEN --> T1A["transcript.json 转写全文"]
    GEN --> T1B["note.md 成稿笔记"]
    GEN --> T1C["Assets/ 笔记内截图"]
    GEN --> T1D["frames/ 关键帧原图"]
    GEN --> T1E["srt / vtt / json 字幕导出"]
    DB -. 索引 .-> T1
```

| 工具 | 说明 | 类型 |
|------|------|------|
| `list_tasks` | 列出全部任务（全局索引，带语义标题） | MCP 工具 |
| `cleanup` | 按任务清理（传 `task_id`）/ 全局清理（恢复出厂，不传） | MCP 工具 |
| `health_check` | FFmpeg / 数据库 / whisper 就绪状态 | MCP 工具 |

---

## 最佳实践

- **学习备考**：端到端 + 视频理解 + 基于字幕的后续优化，把课程讲透。
- **会议纪要**：`process_media(action="merge")` 合并分段录音 → `process_media(action="diarize")` 说话人分离 → `meeting_minutes` 风格。
- **讲座精读**：端到端生成后，根据完整字幕精修、按章节补齐细节。
- **视频赏析**：开启弹幕 + 评论整合，笔记含「观众观点」章节。
- **默认路径**：一条链接用 `prepare_note_material`，由当前对话助手整理笔记；无法看图或用户要求配置 LLM 时才用 `generate_note`。只做媒体加工用 `process_media`。
- **真实案例**：完整案例过程记录见 [`examples`](examples)。

## 如何贡献

欢迎提交 Issue、改进建议和 Pull Request。开发环境、测试命令、分支策略与代码导航见 [CONTRIBUTING.md](CONTRIBUTING.md)。

## 致谢

* [Glama](https://glama.ai) ：对 MCP server 的收录
* [LINUX DO](https://linux.do/)：新的理想型社区
* 所有开源依赖与上游流水线项目的启发
