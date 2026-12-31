<p align="center"><img src="assets/cover-light.png" alt="VideoNote-MCP"/></p>
<h1 align="center">VideoNote-MCP</h1>
<p align="center">Turn videos, podcasts and meeting recordings into timestamped notes.</p>
<p align="center"><a href="./README.md">中文</a> | <strong>English</strong></p>
<p align="center"><a href="#quick-start">Quick start</a> · <a href="#adaptive-video-analysis">Video analysis</a> · <a href="#examples">Examples</a> · <a href="#docs">Docs</a></p>

<p align="center">
  <a href="https://github.com/HuangYincan/VideoNote-MCP"><img src="https://img.shields.io/github/stars/HuangYincan/VideoNote-MCP?logo=github" alt="GitHub stars"></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/License-MIT-yellow.svg" alt="License: MIT"></a>
  <a><img src="https://img.shields.io/badge/Python-3.11%2B-3776AB?logo=python&logoColor=white" alt="Python 3.11+"></a>
  <a><img src="https://img.shields.io/badge/MCP-Server-6C5CE7" alt="MCP"></a>
  <a href="https://glama.ai/mcp/servers/HuangYincan/VideoNote-MCP"><img src="https://glama.ai/mcp/servers/HuangYincan/VideoNote-MCP/badges/score.svg" alt="VideoNote-MCP MCP server"></a>
</p>

## Quick start

Install [uv](https://docs.astral.sh/uv/getting-started/installation/) and [FFmpeg](docs/04-使用手册.md#前提), then start the installer in a terminal.

```bash
uvx videonote@latest install
```

Choose your assistant and transcription method, then restart the assistant or reconnect MCP. Send a video link with a request like this one.

> Turn this lecture into notes. Timestamp each concept and finish with three review questions.

Your assistant writes the notes by default, so you don't need a separate model key. [Installation guide](docs/04-使用手册.md#安装) · [Platform sign-in](docs/04-使用手册.md#平台登录)

## Adaptive video analysis

VideoNote looks for captions first and can transcribe audio when captions are missing. When visuals matter, your video-capable assistant or a configured video model reviews the footage.

| Goal | Try asking |
| --- | --- |
| Get the gist | Use only the existing captions to summarize the interview in three points. |
| Follow a tutorial | Watch the demo and list the buttons to click in order. |
| Check a detail | Look around 01:37. Which parameter did the instructor change to 0.5? |

Remote analysis may upload media and incur charges. [Video settings and privacy](docs/04-使用手册.md#视频理解与素材策略)

## Inputs and exports

- **Inputs** include links from YouTube, Bilibili, Douyin, Xiaohongshu and Xiaoyuzhou, plus local audio and video files. You can also give existing captions or transcripts directly to your assistant.
- **Outputs** include Markdown notes with screenshots and SRT, VTT or JSON transcripts. LaTeX and Typst templates are available for handouts.

## Settings and tasks

Ask your assistant to “use a tutorial style and export SRT captions by default.” For an English dashboard, run `uvx videonote@latest setup --lang en` to change preferences or manage tasks. Enter credentials only in your terminal or on the provider's sign-in page.

[Change settings with your assistant](docs/04-使用手册.md#让-agent-修改设置) · [Manage tasks](docs/04-使用手册.md#在设置中查看和清理任务)

## Examples

[From a DeepSeek lecture to a PDF handout](examples/agent-direct-deepseek-v4-mathnote/README.md) combines a video, research papers and technical reports in a LaTeX document.

| Page 1 | Page 2 | Page 3 |
| :---: | :---: | :---: |
| <img width="250" src="examples/agent-direct-deepseek-v4-mathnote/deepseek-v4-mathnote-page1.jpg"> | <img width="250" src="examples/agent-direct-deepseek-v4-mathnote/deepseek-v4-mathnote-page2.jpg"> | <img width="250" src="examples/agent-direct-deepseek-v4-mathnote/deepseek-v4-mathnote-page3.jpg"> |

[Three videos in one batch](examples/note-generation-example/README.md) shows how to create portable Markdown notes with screenshots and keep the original drafts.

## Docs

[User manual](docs/04-使用手册.md) · [How it works](docs/02-架构设计.md#总体数据流) · [Documentation index](docs/00-文档索引.md) · [Changelog](docs/CHANGELOG.md) · [Contributing](CONTRIBUTING.md)

Thanks to [Glama](https://glama.ai), the [LINUX DO](https://linux.do/) community, upstream projects and all contributors.
