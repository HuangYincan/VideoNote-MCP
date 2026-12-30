<p align="center"><img src="assets/cover-light.png" alt="VideoNote-Mcp"/></p>
<h1 align="center">VideoNote-Mcp</h1>
<p align="center"><em>Video link → multi-format notes</em><br/>One link → one note · end-to-end or decoupled, any combination</p>
<p align="center"><a href="./README.md">中文</a> | <strong>English</strong></p>
<p align="center">
  <a href="#quick-start">Quick Start</a> •
  <a href="#input-data">Input Data</a> •
  <a href="#docs">Docs</a> •
  <a href="#real-world-examples">Real-world Examples</a> •
  <a href="#pipeline-map">Pipeline Map</a> •
  <a href="#task-management">Task Management</a> •
  <a href="#best-practices">Best Practices</a> •
  <a href="#how-to-contribute">Contribute</a>
</p>

---

VideoNote-Mcp packages the whole "video link → multi-format notes" pipeline into an **MCP Server**: give it a link and it automatically runs download → transcription → frame understanding → danmaku/comments, then produces a transcript or note.

Repository: [HuangYincan/VideoNote-MCP](https://github.com/HuangYincan/VideoNote-MCP).

It works **end-to-end (one link → one note)** and is **also decoupled**: pick and choose among generation, material, task and media-processing tools. No backend required.

<p align="center">
  <a href="https://github.com/HuangYincan/VideoNote-MCP"><img src="https://img.shields.io/github/stars/HuangYincan/VideoNote-MCP?logo=github" alt="GitHub stars"></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/License-MIT-yellow.svg" alt="License: MIT"></a>
  <a><img src="https://img.shields.io/badge/Python-3.11%2B-3776AB?logo=python&logoColor=white" alt="Python 3.11+"></a>
  <a><img src="https://img.shields.io/badge/MCP-Server-6C5CE7" alt="MCP"></a>
  <a href="https://glama.ai/mcp/servers/HuangYincan/VideoNote-MCP"><img src="https://glama.ai/mcp/servers/HuangYincan/VideoNote-MCP/badges/score.svg" alt="VideoNote-MCP MCP server"></a>
</p>

---

## Quick Start

Windows / Linux / macOS: install [uv](https://docs.astral.sh/uv/getting-started/installation/) and [FFmpeg](docs/04-使用手册.md#前提), then run the installer:

```bash
uvx videonote@latest install
```

Choose your agent and transcription setup, then restart the agent or reconnect MCP. Provide a link, a local audio/video file path, or existing subtitles / transcripts for the conversation assistant to organize into notes. The default workflow needs no LLM API key.

Run `videonote setup` and choose **语言 / Language → English** at the bottom of the home screen. The interface switches immediately and remembers your choice. In the numbered menu (`videonote setup --plain`), enter `9`, then `2` for English or `1` for Simplified Chinese.

For one session, use `videonote setup --lang en` or `videonote setup --lang zh`. Until you save a preference, setup defaults to Chinese unless you set `VIDEONOTE_UI_LANG=en`. The interface language does not affect notes or transcripts.

[Full installation guide (Chinese)](docs/04-使用手册.md#安装) · [Configuration and platform login (Chinese)](docs/04-使用手册.md#配置装完必做)

## Input Data

- **Online links:** video links from Bilibili, YouTube, Douyin, TikTok, Kuaishou, Xiaohongshu and other sites, plus podcast / audio links such as Xiaoyuzhou.
- **Local video:** MP4, MKV, MOV, WebM and other files, with audio extraction for transcription and optional frame extraction.
- **Audio / recordings:** MP3, WAV, M4A, FLAC and other files for podcasts, lectures and meetings; multiple recordings can be merged before transcription.
- **Subtitles / transcripts:** SRT, VTT, JSON transcript results or text such as TXT. Provide a file or paste the content for the conversation assistant to organize directly into notes, without transcribing again.

## Adaptive video analysis

**Agents that can review video open the MP4 directly.** Image-only and text-only agents pass `agent_can_view_video=False` on their first call to `inspect_video_segment` or `prepare_note_material`. When visual analysis is needed, VideoNote calls WeMM, Gemini or a configured MP4 endpoint directly. If the video tool cannot open a prepared clip, pass the same flag with its task ID to reuse it. Contact sheets and stills are available on demand for previews and detail checks. Host tools and remote models may upload media or incur charges.

For full videos, the default `auto` mode checks captions, intent and visual cues before fetching video. Use `media_mode="speed"` for available text only or `media_mode="quality"` for full video processing. Use `inspect_video_segment(video_url=url, at=97)` to review the seconds around 01:37, or pass `step=2` to locate a numbered step. Add `locate_only=True` to inspect timing evidence before visual analysis. When captions are insufficient, the tool can check chapters, Bilibili preview images and bounded samples with local Whisper. Review the candidates if `needs_time_range` is set. If partial reads fail, ask the user before downloading the full video. Poll the new task ID for results.

Xiaohongshu, Douyin, Kuaishou, TikTok and YouTube can use timestamped descriptions when accessible. For Bilibili, use a link with `?p=N` for the intended part. Pass `search_start` and `search_end` in seconds to narrow the search for a step or subquestion. On Bilibili and YouTube, use `play_url` to review the result. If the evidence is insufficient, check `locator.preview_sheet` for timestamped previews when available.

For Xiaohongshu and Douyin, you can paste the app's share text with a single link. Keep the original Xiaohongshu short URL. If Douyin's metadata endpoint is unavailable, VideoNote can read the public post in a temporary Chrome, Edge or Chromium session. Login requirements and expired links can still prevent access.

## Settings

Cards show current settings. Buttons along the bottom let you test a model, refresh a list, or go back. Click a card or button, or use the arrow keys to move and Enter to confirm. Esc goes back or exits from the home screen.

Press Down from the last row of cards to reach the buttons, or press End to jump there from a long list. Press Up to return to the same card. Space toggles a checkbox. In forms, Up, Down, or Tab switches fields and Left or Right moves the cursor. Run `videonote setup --lang en --plain` for numbered menus.

Open **Agents** to see one card per detected agent and its VideoNote status. Choose an agent to connect, update, disable, restore, remove, or inspect its registration. The dashboard labels entries found only through configuration files. Use the toolbar to add a missing agent, manage several at once, or rescan.

Update checks and auxiliary model tests show their result on the same page until you press Enter, press Esc, or click Back. QR sign-in and model downloads also show progress inside the wizard.

Open **Video → Auxiliary model** and select the current agent alone (default), native WeMM GGUF weights, the Google Gemini API, a loopback server, or a remote HTTPS server. Run `videonote wemm list` to check model files and test GPU compute. See the [WeMM build guide](docs/04-使用手册.md#wemm-的-gpu-加速) for Apple Metal, Linux / WSL2 CUDA, and CPU builds. For a compatible gateway, enter its API base URL and key, then select a model or type a custom ID. Chat Completions and Responses support sampled images with captions or text only. Native MP4 upload requires an explicit video protocol. [Configuration guide (Chinese)](docs/04-使用手册.md#视频理解与素材策略).

## Export Formats

- **Subtitles:** SRT, VTT and JSON for preserving timestamps or importing into other tools.
- **Markdown notes:** organize the transcript, frames and comments into notes that are easy to read and edit.
- **LaTeX / Typst:** the package includes Math Note, English Article and zju-lab templates. An MCP client can list, read and copy them to a new directory.
- Template copies never overwrite an existing directory. Install the required LaTeX / Typst compiler, fonts and packages locally; MCP provides the materials and templates but does not compile PDFs automatically.

See the [user manual](docs/04-使用手册.md) for the complete export guide.

## Docs

Full installation / configuration / usage / env vars / updating / security docs now live in `docs/` (this README keeps just the overview):

- [Document Index](docs/00-文档索引.md)
- [Architecture](docs/02-架构设计.md)
- [User Manual](docs/04-使用手册.md) — install (4 methods) · config (setup wizard + CLI) · env vars · updating · security
- [Changelog](docs/CHANGELOG.md)
- [Editable architecture diagram](docs/videonote-mcp-architecture.excalidraw)

---

## Real-world Examples

Two end-to-end examples: one uses direct conversation-assisted generation to produce a **LaTeX mathnote PDF**; the other runs **fully automatic LLM generation** and produces portable Markdown.

### Example 1 · agent_direct + LaTeX mathnote (DeepSeek-V4 video)

> Source: [【闪客】深入解读 DeepSeek V1~V4！男女老少都听得懂～](https://www.bilibili.com/video/BV1rpovBCEGH/?vd_source=2a93b97e35c51587de18c73fcf753191)

One video + four kinds of external sources (paper / tech report / WeChat announcement / open-source collections) → **conversation-assisted generation** of a refined note, output as a **LaTeX mathnote PDF** (Chinese KaiTi template):

| Page1 | Page2 | Page3 |
| :---: | :---: | :---: |
| <img width="250" src="examples/agent-direct-deepseek-v4-mathnote/deepseek-v4-mathnote-page1.jpg"> | <img width="250" src="examples/agent-direct-deepseek-v4-mathnote/deepseek-v4-mathnote-page2.jpg"> | <img width="250" src="examples/agent-direct-deepseek-v4-mathnote/deepseek-v4-mathnote-page3.jpg"> |

- No LLM key: the note is organized from the transcript, frames and comments
- Multi-source cross-integration: video × paper × tech report × open-source list
- Refined copy keeps the original: `note.md` / `note_original.md` pair
- LaTeX mathnote PDF: auto-fixes missing fonts / line-overflow / citation dedup

Full run record: [`examples/agent-direct-deepseek-v4-mathnote/README.md`](examples/agent-direct-deepseek-v4-mathnote/README.md).

### Example 2 · Fully automatic LLM generation + portable Markdown (multi-video parallel)

A minimal prompt (3 Bilibili links + an output dir, not a single parameter given) → **fully automatic** run of env check → link detection → provider/model discovery → parameter confirmation → multi-video parallel → post-generation refinement from the transcript, producing 3 **portable refined notes** (`note.md` + `Assets/` screenshots + a "Viewer Opinions" section, keeping `note_original.md` for comparison).

- [**IELTS**](https://www.bilibili.com/video/BV1c54y187SH/): myth-busting + listening/reading/writing/speaking breakdown + 179 high-frequency exam words + 15-sentence logic framework
- [**Forensics**](https://www.bilibili.com/video/BV1QEgZ6rEGj/): a 43-year forensic pathologist "reacts" to film vs. reality; refined into 12 sections
- [**Transformer**](https://www.bilibili.com/video/BV1r8nMz4EAj/): self-attention deep dive, 18 screenshots distributed along the lecture timeline

Full run record: [`examples/note-generation-example/README.md`](examples/note-generation-example/README.md).

---

## Pipeline Map

```mermaid
flowchart TB
    URL(["Video link"])
    LOCAL(["Local audio/video file"])

    subgraph COLLECT["01 · Material preparation"]
        FETCH["Platform detection & download"]
        TRANSCRIPT["Platform subtitles / transcription<br/>Subtitles first; ASR otherwise"]
        LOCAL_ASR["Local transcription<br/>Audio extraction / conversion · ASR"]
        VISION["Visual understanding<br/>Keyframes / multimodal analysis"]
        COMMENTS["Danmaku & comments<br/>Bilibili · on demand"]

        FETCH --> TRANSCRIPT
        FETCH -.-> VISION
        FETCH -.-> COMMENTS
    end

    subgraph WRITE["02 · Note generation"]
        MATERIAL["Material pack<br/>Transcript · frames · optional comments"]
        AGENT["Conversation assistant<br/>Direct writing · no LLM key"]
        LLM["Configured LLM<br/>generate_note · fallback"]

        MATERIAL -->|prepare_note_material| AGENT
        MATERIAL -.-> LLM
    end

    subgraph OUTPUT["03 · Outputs"]
        NOTE["Portable note<br/>note.md + Assets/ screenshots"]
        DOCUMENT["Assistant-created formats<br/>LaTeX / Typst / mind map"]
        SUBTITLE["Subtitle export<br/>SRT / VTT / JSON"]

        NOTE -.-> DOCUMENT
    end

    URL --> FETCH
    LOCAL --> LOCAL_ASR
    LOCAL -.->|Video files| VISION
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

Video links go through platform detection and download, using platform subtitles first and ASR otherwise, with optional Bilibili danmaku and comments. Local audio/video files go directly through audio extraction / conversion and ASR, skipping platform download, subtitle fetching, and danmaku / comment collection. Local video files also support optional visual understanding.

Solid lines show the default flow: `prepare_note_material` prepares the pack, and the conversation assistant organizes the note. Dashed lines show optional capabilities or fallback paths: use `generate_note` with the configured LLM when the assistant cannot view images or the user requests it. Both platform subtitles and ASR transcripts can be exported independently; the assistant creates other formats on demand. Stage details live in [docs/02-架构设计.md](docs/02-架构设计.md).

## Task Management

Run `videonote setup --lang en` and open **Tasks** to browse or clean up tasks by name. For matching titles, check the creation time, source platform and short ID. The default cleanup option keeps the note, its screenshots and the task record.

One folder per task `note_results/{task_id}/`: `raw/` (downloaded media) + `gen/` (transcript/note/frames/exports) + control files; a **global task index** lives in the SQLite `video_tasks` table (with semantic titles). `list_tasks` enumerates all tasks (identify by semantic title), `cleanup(task_id, dry_run=True)` inspects a task before cleanup, `cleanup` does per-task / global cleanup (config & models kept by default), and `health_check` verifies FFmpeg / database / whisper readiness.

```mermaid
flowchart TB
    DATA["data/ root"] --> R["note_results/ tasks"]
    DATA --> DB[("video_note.db<br/>SQLite global task index")]
    R --> T1["Task A<br/>note_results/{task_id}/"]
    R --> T2["Task B<br/>…"]
    R --> T3["Task C<br/>…"]
    T1 --> RAW["raw/ original material<br/>audio/video · cover"]
    T1 --> GEN["gen/ generated material"]
    T1 --> CTRL["status.json · result.json · manifest.json"]
    GEN --> T1A["transcript.json full transcript"]
    GEN --> T1B["note.md finished note"]
    GEN --> T1C["Assets/ screenshots in the note"]
    GEN --> T1D["frames/ keyframe originals"]
    GEN --> T1E["srt / vtt / json subtitle exports"]
    DB -. index .-> T1
```

| Tool | Description | Type |
|------|------|------|
| `list_tasks` | List all tasks (global index, with semantic titles) | MCP tool |
| `cleanup` | Per-task cleanup (with `task_id`) / global cleanup (factory reset, without) | MCP tool |
| `health_check` | FFmpeg / database / whisper readiness | MCP tool |

---

## Best Practices

- **Study & exam prep**: end-to-end + video understanding + transcript-based follow-up refinement.
- **Meeting minutes**: `process_media(action="merge")` to join recorded segments → `process_media(action="diarize")` for speakers → `meeting_minutes` style.
- **Deep-reading a lecture**: after end-to-end generation, refine from the full transcript, filling in section by section.
- **Video appreciation**: enable danmaku + comment integration for an "Audience viewpoints" section.
- **Default path**: one link uses `prepare_note_material`, and the conversation assistant organizes the note; use `generate_note` when image understanding requires the configured LLM or the user asks for it. Use `process_media` for media operations (merge / diarize / export).
- **Real example**: full run records for both cases live in [`examples`](examples).

## How to Contribute

Issues, improvement ideas and pull requests are welcome. See [CONTRIBUTING.md](CONTRIBUTING.md) for the development environment, tests, branch policy and code navigation.

## Acknowledgements

Thanks to the community and all contributors, to [Glama](https://glama.ai) for listing this MCP server, and to all open-source dependencies and the upstream pipeline project that inspired this work.
