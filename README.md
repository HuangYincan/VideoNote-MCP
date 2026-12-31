<p align="center"><img src="assets/cover-light.png" alt="VideoNote-MCP"/></p>
<h1 align="center">VideoNote-MCP</h1>
<p align="center">把视频、播客和会议录音整理成带时间戳的笔记。</p>
<p align="center"><strong>中文</strong> | <a href="./README_EN.md">English</a></p>
<p align="center"><a href="#快速开始">快速开始</a> · <a href="#自适应视频理解">视频理解</a> · <a href="#真实案例">真实案例</a> · <a href="#文档">文档</a></p>

<p align="center">
  <a href="https://github.com/HuangYincan/VideoNote-MCP"><img src="https://img.shields.io/github/stars/HuangYincan/VideoNote-MCP?logo=github" alt="GitHub stars"></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/License-MIT-yellow.svg" alt="License: MIT"></a>
  <a><img src="https://img.shields.io/badge/Python-3.11%2B-3776AB?logo=python&logoColor=white" alt="Python 3.11+"></a>
  <a><img src="https://img.shields.io/badge/MCP-Server-6C5CE7" alt="MCP"></a>
  <a href="https://glama.ai/mcp/servers/HuangYincan/VideoNote-MCP"><img src="https://glama.ai/mcp/servers/HuangYincan/VideoNote-MCP/badges/score.svg" alt="VideoNote-MCP MCP server"></a>
</p>

## 快速开始

装好 [uv](https://docs.astral.sh/uv/getting-started/installation/) 和 [FFmpeg](docs/04-使用手册.md#前提) 后，在终端启动安装向导。

```bash
uvx videonote@latest install
```

按提示选择助手和转写方式，然后重启助手或重连 MCP。把视频链接和下面这句话一起发给助手。

> 帮我整理这节课的笔记，给每个知识点标上时间，最后列三道复习题。

默认由当前助手写笔记，无需额外的模型密钥。[安装指南](docs/04-使用手册.md#安装) · [平台登录](docs/04-使用手册.md#平台登录)

## 自适应视频理解

VideoNote 优先读取字幕，缺少字幕时可以转写音频。需要看画面时，由能看视频的助手或已配置的辅助模型分析。

| 想做什么 | 可以这样问 |
| --- | --- |
| 快速了解内容 | 只看现有字幕，列出这次访谈的三个主要观点。 |
| 复现操作 | 结合画面，按顺序写出每一步点了哪个按钮。 |
| 核对一个细节 | 只看 01:37 前后，老师把哪个参数改成了 0.5？ |

远程分析可能上传素材并产生费用。[视频理解与隐私设置](docs/04-使用手册.md#视频理解与素材策略)

## 输入与导出

- **输入**支持 B 站、YouTube、抖音、小红书、小宇宙等链接和本地音视频。已有字幕或文字稿也可以直接交给助手。
- **输出**可以是带截图的 Markdown 笔记、SRT、VTT 或 JSON 字幕。制作讲义时可选用 LaTeX 或 Typst 模板。

## 设置与任务

可以直接告诉助手「以后把笔记写成教程，并自动导出 SRT 字幕」。也可以运行 `uvx videonote@latest setup` 修改偏好、切换语言或管理历史任务。密钥和登录信息只在本机终端或官方页面输入。

[让助手修改设置](docs/04-使用手册.md#让-agent-修改设置) · [查看与清理任务](docs/04-使用手册.md#在设置中查看和清理任务)

## 真实案例

[从一堂 DeepSeek 课程到一份 PDF 讲义](examples/agent-direct-deepseek-v4-mathnote/README.md) · 结合视频、论文和技术报告，用 LaTeX 排版。

| 第 1 页 | 第 2 页 | 第 3 页 |
| :---: | :---: | :---: |
| <img width="250" src="examples/agent-direct-deepseek-v4-mathnote/deepseek-v4-mathnote-page1.jpg"> | <img width="250" src="examples/agent-direct-deepseek-v4-mathnote/deepseek-v4-mathnote-page2.jpg"> | <img width="250" src="examples/agent-direct-deepseek-v4-mathnote/deepseek-v4-mathnote-page3.jpg"> |

[批量整理三个视频](examples/note-generation-example/README.md) · 分别生成可离线阅读的 Markdown 笔记，保留截图和原稿。

## 文档

[使用手册](docs/04-使用手册.md) · [工作流程](docs/02-架构设计.md#总体数据流) · [文档索引](docs/00-文档索引.md) · [更新日志](docs/CHANGELOG.md) · [贡献指南](CONTRIBUTING.md)

感谢 [Glama](https://glama.ai)、[LINUX DO](https://linux.do/) 社区、上游项目和所有贡献者。
