# VENDOR.md — 上游代码来源与移植说明

本仓库的 `app/` 目录是从上游 BiliNote 仓库**复制**而来（而非 pip 依赖），目的是让 MCP 完全自包含、可独立安装运行，不依赖 FastAPI 后端。

## 上游来源

- 上游仓库：https://github.com/JefferyHcool/BiliNote
- 移植来源 commit：`bebf2e8c6142e195a2b8a01525c4c7ba3cf993f8`
- 移植日期：2026-07-31
- 来源路径：`BiliNote/backend/app/`

## 复制了哪些模块

| 子包 | 内容 |
|------|------|
| `app/downloaders/` | base, common, bilibili_downloader, bilibili_dm_patch, bilibili_subtitle, **bilibili_comment**, youtube_downloader, youtube_subtitle, douyin_downloader, **douyin_auth**, **douyin_browser**, kuaishou_downloader, local_downloader, **generic_downloader**, **xiaoyuzhou_downloader**, **xiaoyuzhou_subtitle**, **xiaohongshu_downloader**, **xiaohongshu_auth**, **xiaohongshu_sign**, **xiaohongshu_browser** + 子包 `douyin_helper/`、`kuaishou_helper/`（旧 stub `xiaoyuzhoufm_download` 已删除 2026-08-17；2026-08-30 重新接入为一等平台 + 官方文稿；2026-08-31 小红书一等平台 + 扫码登录；同日扫码改为本机 Chrome 跑官网 JS，因 edith 拒旧 x-s 406；2026-09-09 抖音扫码登录；2026-09-10 抖音扫码改本机 Chrome，因 SSO get_qrcode 被风控成 HTML） |
| `app/transcriber/` | base, transcriber_provider, whisper, groq, bcut, kuaishou, mlx_whisper_transcriber, **funasr_transcriber**, **audio_preprocess**, model_download_state, whisper_models |
| `app/gpt/` | base, gpt_factory, universal_gpt, prompt, prompt_builder, request_chunker + `app/gpt/provider/OpenAI_compatible_provider.py`（gpt_factory 依赖）（openai_gpt / deepseek_gpt / qwen_gpt / utils / tools **已删除** 2026-08-17：全仓零引用——gpt_factory 走 OpenAICompatibleProvider 直连，上游直连类死代码） |
| `app/db/` | engine, init_db, provider_dao, model_dao, video_task_dao + `app/db/models/`（models, providers, video_tasks）（sqlite_client **已删除** 2026-08-17：全仓零引用 + CWD 相对 DB 路径死引信） |
| `app/models/` | audio_model, gpt_model, model_config, notes_model, transcriber_model（provide_model / video_record **已删除** 2026-08-17 #132 C10：全库零引用死模块） |
| `app/enmus/` | exception, note_enums, task_status_enums |
| `app/exceptions/` | note, provider, **task**（biz_exception **已删除** 2026-08-18 #134：全仓零引用死类；**不含** exception_handlers —— 仅 FastAPI 用） |
| `app/decorators/` | timeit |
| `app/validators/` | **整个子包已删除**（2026-08-18 #134：video_url_validator 全仓零引用死模块，上游同步时勿重引入） |
| `app/services/` | note, constant, provider, cookie_manager, transcriber_config_manager, proxy_config_manager, **pipeline**, **inspect**, **merge**, **diarization**, **note_cache**（**不含** chat_service / chat_tools / vector_store —— 本仓库不做 RAG；**不含** model / model_fallback —— 仅 routers 使用；**task_serial_executor 已删** —— 2026-08-17 全仓零引用死模块，MCP 用自己的线程池） |
| `app/utils/` | note_helper, video_helper, video_reader, screenshot_marker, logger, path_helper, url_parser, openai_client, env_checker, **task_manifest**, **json_store**, **url_safety**, **local_paths**, **media_source** + **本仓库新增** `model_status.py`（见下）（status_code **已删除** 2026-08-17 #132 C10：全库零引用死模块；**不含** response / export / ppt_generator / minio_client） |
| `videonote_mcp/export/` | SRT/VTT/JSON 确定性导出（不在上游 `utils/export.py`） |
| `events/` | **整个子包已删除**（2026-08-17，#130 B2）：signals（blinker `transcription_finished`）+ handlers（转写完成后临时文件清理）是死链——4 个转写器 `on_finish` 调用全部注释、`transcription_finished` 永不触发，server 的 register_handler 纯空转。整链（server 注册点 + events 包 + 4 个 on_finish 方法）已删；若上游恢复该机制需重新引入 |

## 外科手术改动（相对上游）

为了剥离 FastAPI/Web 层，做了以下最小改动：

1. **`app/__init__.py`** — 删除 `from fastapi import FastAPI` 及 app 实例创建，改为空包标记。
2. **`app/services/provider.py`** — 用标准库 `import uuid` + `created_at.isoformat()` 替换 `from fastapi.encoders import jsonable_encoder` 和 `from kombu import uuid`（去掉了 celery/kombu 依赖）。
3. **`app/services/note.py`** — 删除未使用的 `from fastapi import HTTPException` 导入。
4. **`app/services/transcriber_config_manager.py`** — 把对 `app.routers.config` 的延迟 import 改为 `app.utils.model_status`；新增 **`app/utils/model_status.py`**（从 `routers/config.py` 抽取 `_check_whisper_model_exists` / `_check_mlx_whisper_model_exists` 两个纯函数，并补上「是否下载中」的查询）。
5. **`app/downloaders/local_downloader.py`** — 封面提取改为**非致命**（try/except 跳过）：上游对纯音频文件（mp3/wav）会因无法抽帧直接使任务失败，本仓库允许跳过封面继续生成笔记。
6. **`app/services/cookie_manager.py` / `app/services/transcriber_config_manager.py`** — 配置文件默认路径改为 `VIDEONOTE_CONFIG_DIR`（见 `videonote_mcp/config.py`），避免依赖 CWD。
7. **未移植** 的模块：`routers/`、`main.py`、`utils/response.py`、`utils/export.py`、`utils/ppt_generator.py`、`utils/minio_client.py`、`services/chat_*`、`services/vector_store.py`、`services/model.py`、`services/model_fallback.py`、`exceptions/exception_handlers.py` —— 均确认仅 Web 层（routers/main）使用，核心流水线不依赖。

## 已分叉、不要当「4 处补丁」重打的文件

本仓库在 `app/` 上已经长出独立能力。**不要**再按「diff -r 后手打 4 处补丁」同步——必冲突。上游更新只 cherry-pick 下载器/转写器的无分叉文件，或先把分叉抽回 `videonote_mcp/`。

冻结清单（本仓库已改语义，覆盖上游同名文件时必须人工合并）：

- `app/video_providers/`、`app/services/media_plan.py`、`app/services/video_analysis.py` 为本仓库新增，分别负责本地与远程适配、取材决策和分段分析。同步时保留 `app/models/notes_model.py` 的决策与分析字段、`audio_model.py` 的可空音频路径，以及 `pipeline.py` 将画面信息与转写分离的约定。
- `app/services/note.py`（自适应取材、音视频缓存独立校验、任务文件夹、`IMAGE_OUTPUT_DIR`、material_only、便携笔记）
- `app/services/provider.py` / `app/db/video_task_dao.py` / `app/db/models/video_tasks.py`
- `app/services/transcriber_config_manager.py` / `app/utils/model_status.py` / `app/utils/path_helper.py` / `app/utils/logger.py`
- `app/db/engine.py`（2026-08-25 #140 复扫 A3：SQLite 数据文件在 connect 事件 chmod 0600——上游无此安全收紧，同步时需人工合并）
- `app/services/cookie_manager.py` / `proxy_config_manager.py` / **`app/utils/json_store.py`**（2026-08-17 #106：三个配置管理器改 `json_store` 安全读写——损坏不静默当空（warning + `.corrupt` 备份）、`_write` 原子化（tmp+replace+0600）；上游若带原生读写逻辑需人工合并）
- `app/downloaders/bilibili_downloader.py` / `generic_downloader.py` / `local_downloader.py`（2026-09-01 #147：local ffmpeg 转 mp3/封面改为可取消 Popen）
- `app/downloaders/common.py` / `app/utils/url_parser.py` / `app/downloaders/douyin_downloader.py` / `app/downloaders/kuaishou_helper/kuaishou.py` / `app/downloaders/bilibili_subtitle.py`（2026-08-25 #140：出站请求逐跳 SSRF 校验——stream_download 入口校验 + 短链解析/视频页跟随/API 资源 URL 改走 `url_safety.public_get/public_head`；2026-09-01 #147：`pin_public_host` 钉死校验 IP，堵住 DNS rebinding TOCTOU；2026-09-10：抖音 aweme_id 归一 `/video/{id}`、`modal_id` 精选页、`v.douyin.com` 短链，下载器与转写缓存共用 `extract_douyin_aweme_id`；上游若带原生 requests 调用逻辑需人工合并）
- `app/transcriber/transcriber_provider.py`（funasr / mlx；2026-10-14 安装器设备选择：`get_transcriber` 显式 device 优先，否则读取 `VIDEONOTE_TRANSCRIBER_DEVICE=cpu|cuda`，缺省仍为 cuda 并沿用原 CPU 回退。同步上游时保留该环境选择）
- `app/transcriber/whisper.py` / `mlx_whisper_transcriber.py` / `app/utils/model_status.py`（2026-08-25 #142 A2：内置模型 revision 固定——whisper 经 `WhisperModel(revision=…)`、mlx 经 `snapshot_download(revision=…)`，映射/散列单一来源在 model_status；上游若带原生下载逻辑需人工合并）
- `app/downloaders/youtube_downloader.py`（2026-08-25 #142 A4：`VIDEONOTE_YTDLP_EJS` 开关控制 `remote_components`——上游默认无此 env 门禁，同步需人工合并）
- `app/gpt/universal_gpt.py`（checkpoint 损坏弃用时打 warning 留痕，#106）
- `app/downloaders/xiaohongshu_downloader.py` / `xiaohongshu_auth.py` / `xiaohongshu_browser.py` / `xiaoyuzhou_subtitle.py`（2026-09-01 #144：笔记页 host 钉死、cookie 域精确后缀、Playwright 响应/二维码官方域、官方文稿失败不回退 ASR；2026-09-01 #145：下载器 close 自建 Auth/Session；上游同步需人工合并）
- `app/downloaders/douyin_downloader.py` / `kuaishou_helper/kuaishou.py` / `app/transcriber/bcut.py` / `app/downloaders/youtube_subtitle.py`（2026-09-01 #145：裸 requests 改 PublicOnlySession/public_get/post；必剪上传 URL 入口校验；YouTube 字幕 Session 默认超时）
- `app/downloaders/douyin_browser.py`（扫码时序修复，待发布）：复用实际 POST/GET 轮询请求，在网页 JS 上下文关闭 frontier 后备轮询；二维码 token 绑定、服务端有效期、异步回调 Cookie 等待及主站 Cookie 作用域不可被旧版 URL 改写 / APIRequestContext 实现覆盖。
  - 同日身份验证修复（待发布）：`douyin_auth.py` / `douyin_browser.py` 必须保留 2046 → `verification_required` 映射、可见浏览器、验证期间停止后备轮询并等待真实 Cookie 的语义；不能将其泛化为网络错误或回退到隐藏窗口。CLI 对人工验证单独限时 5 分钟，不受原二维码过期影响。
- `app/downloaders/douyin_auth.py`（2026-09-10，待发布）：独立登录校验必须区分明确拒绝认证（401）与无法确认（非 JSON、403/429、非零错误码或未知响应）；错误优先于 message/账号字段，不得把「未确认」恢复成「无效，请重扫」，也不得把普通 success 包装当成认证成功。诊断只输出 HTTP 状态或短数字错误码，网络异常只记录类型。
- `app/services/inspect.py`（2026-09-10，待发布）：抖音预检复用 `DouyinDownloader.fetch_video_info`，与下载共用 Cookie/msToken/ABogus；不得回退到 yt-dlp 未签名接口后把缺失详情误报为 Cookie 过期。单条元信息归一官方视频长链，缺详情/无效 ID/非视频仍失败，时长从毫秒转秒；预检成功不等于媒体下载成功。
- `app/downloaders/douyin_downloader.py`（2026-09-10，待发布）：msToken 初始化的预期失败不再阻断详情请求，保留原 Cookie 与 ABogus，以空 msToken 尝试原生接口并以详情结果为准；成功取得的 token 仍照常使用。取消必须透传并在后备请求前复查；日志不得回显初始化异常中的 token。不可恢复为「初始化失败即要求重扫」，也不可把后备尝试当成下载成功。
- 整文件为本仓库新增：`pipeline.py`、`merge.py`、`diarization.py`、`inspect.py`、`note_cache.py`、`audio_preprocess.py`、`funasr_transcriber.py`、`generic_downloader.py`、`bilibili_comment.py`、`xiaoyuzhou_downloader.py`、`xiaoyuzhou_subtitle.py`、`xiaohongshu_downloader.py`、`xiaohongshu_auth.py`、`xiaohongshu_sign.py`、`xiaohongshu_browser.py`、`douyin_auth.py`、`douyin_browser.py`、`task_manifest.py`、`json_store.py`、`url_safety.py`（2026-09-01 #147：`pin_public_host` / 连接期 DNS 钉死；2026-09-09 抖音 SSO 扫码；2026-09-10 抖音扫码改本机 Chrome）

## 本轮审查新增语义分叉（2026-09-01 #148）

以下文件相对移植来源已增加任务编排、持久化一致性或安全语义；上游同步时必须人工合并，不能直接覆盖：

- `app/services/note.py`：取消事件贯穿字幕获取、下载和转写；`TaskCancelledError` 不被 fallback 吞掉；ffmpeg 使用同目录临时文件并在成功后原子替换；`publish_success` 只在结果与 manifest 持久化完成后发布成功；metadata 索引写入失败向上抛出。
- `app/db/engine.py` / `app/db/init_db.py` / `app/db/models/models.py`：每连接开启 SQLite 外键；旧 `models.provider_id` schema 迁移为字符串外键；为历史孤儿 provider 建立 disabled 占位记录；模型插入要求 provider 存在；补充任务索引。
- `app/db/model_dao.py` / `app/db/provider_dao.py` / `app/db/video_task_dao.py`：写失败 rollback 后重新抛出；provider 删除显式清理关联 model；provider/model 一致性和任务索引错误不再静默吞掉。
- `app/db/video_task_dao.py`：按 task_id 查询 / 更新语义任务名；更新只修改已存在索引行的 title，不新建任务或改变状态、来源及产物。供 Agent 完成笔记后的 `task(action="rename")` 使用。
- `app/utils/task_manifest.py`：strict manifest 写入后回读校验；当前清理仍以 `resolve()` 做数据根边界检查，仅适用于受信任的本机数据目录。
- `app/utils/video_reader.py`：ffprobe 增加 120 秒超时，并拒绝 NaN、Inf 和负数时长。
- `videonote_mcp/server.py`：自有任务 admission、Future/Event 登记、状态发布和提交失败回滚语义；普通任务受 worker admission 限制，batch 单次最多 50 条并由线程池排队。成功顺序固定为 `result.json → manifest → SUCCESS`。
- `videonote_mcp/crypto.py`：新增 `EncryptionError`；Fernet key 读取、创建和加密失败均 fail-closed，不回退明文；`encrypt_status()` 暴露 `fernet` 或 `encryption-error`。

## #149 新增语义分叉（2026-09-03）

#149 将协作式取消、任务生命周期和 SQLite 迁移边界固化为本仓库语义；上游同步时不得覆盖这些改动：

- `app/downloaders/base.py`、各平台 downloader/subtitle 与 `app/downloaders/common.py`：下载、字幕和流式/yt-dlp 调用接收 `cancel_event`；可控 ffmpeg/下载子进程可尽快退出，但第三方阻塞调用无法被线程外硬中断。
- `app/services/note.py`、`app/services/pipeline.py`、`app/services/diarization.py`、`app/transcriber/base.py`、各转写器、`app/transcriber/audio_preprocess.py`、`app/utils/video_reader.py`：取消事件贯穿 ASR、预处理、ffmpeg、抽帧、说话人分离和后处理边界。B 站弹幕/评论 helper 的 `cancel_event` 由 #150 补齐，同步时不要覆盖。
- `app/db/init_db.py` 在 `create_all` 之前注册全部 ORM 表，确保单独启动配置向导时也能创建任务索引。兼容迁移仅限 SQLite，迁移函数遇到缺失的 `video_tasks` 表会直接返回，迁移失败则重新抛出异常。`app/db/*_dao.py` 的写失败 rollback 后 re-raise，`note.py` 的索引写入失败不能伪造 SUCCESS。
- `app/utils/task_manifest.py`：模块级 `RLock` 只保护同一进程的读-改-写与删除；跨进程检查—删除 TOCTOU 仍是 P2，不得在同步时标成已完成。
- `videonote_mcp/server.py`：普通 admission reservation、batch bypass、提交回滚及结构化清理诊断属于本地任务注册语义；`process_media` 仍为同步工具，不纳入任务注册表。

## #150 新增语义分叉（2026-09-04）

- `app/services/note_cache.py`：滑动 TTL + 总量 LRU（`VIDEONOTE_CACHE_TTL_DAYS` / `VIDEONOTE_CACHE_MAX_MB`）；上游若带无淘汰的永久缓存语义需人工合并。
- `app/downloaders/bilibili_comment.py`、`app/services/pipeline.py`、`app/services/note.py`：弹幕/评论聚合接收 `cancel_event`，取消错误不吞掉。


```bash
# 1. 记下当前 vendored 版本
git -C /path/to/BiliNote rev-parse HEAD

# 2. 只 diff 未分叉的文件（下载器适配 / whisper 实现等）
#    不要整树覆盖 app/

# 3. cherry-pick 单文件，对照上面的冻结清单人工合并
# 4. 更新本文件的 commit 号与日期
# 5. 在 docs/CHANGELOG.md 记一条「同步上游」
```

## 许可标注（docs/05 #45）

- `app/utils/abogus.py`（抖音 ABogus 签名）来自 **TikTokDownloader**，作者 JoeanAmier，
  **GPL-3.0** 许可 —— 与本仓库 MIT 混合分发。保留文件头出处声明；整体分发时如需
  规避 GPL 传染，可替换为纯 Python 实现或仅在独立进程调用。
- 其余 `app/` vendored 代码按上游 BiliNote 许可分发。

## 共享模块解耦分叉（2026-09-11）

- `app/utils/media_source.py` 从 `services/pipeline.py` 提取平台检测；pipeline 保留 `detect_platform` 兼容导入。`services/inspect.py` 不再导入完整流水线或反向导入 MCP 入口，元信息预检不初始化 DB/转写引擎。
- `app/utils/local_paths.py` 为本仓库新增的路径规整与 `LocalPathPolicy`；MCP 显式注入数据根/外部路径授权，独立预检可从环境取得相同默认策略。软链解析不绕过目录门禁，不能等同于跨进程 TOCTOU 防护。
- `videonote_mcp/task_artifacts.py` 是自有共享读取器，不属于上游；MCP/CLI/Resource 统一缓存优先和回退规则，但保留各入口的状态准入。`export/exporter.py` 不再为默认输出路径导入 `app.services.note`，改从 task_manifest 在调用时读取目录。
- 同步上游时保留上述依赖方向和权限语义；`tests/test_core_boundaries.py` 对隔离导入、入口回退一致性及目录访问规则做回归。未改动第三方模板原件或凭证逻辑。

## Windows ffmpeg / GPU 转写与显存释放分叉（v0.2.2，2026-09-15）

- `app/downloaders/common.py`：`run_ffmpeg_cancellable` 就地收口 —— 传入 `subprocess.PIPE` 降级为 `DEVNULL` 并告警（本函数只 `poll()`、从不读管道），并显式 `stdin=DEVNULL`（子进程不再继承 MCP 的 JSON-RPC stdin）。上游若恢复无 stdin 重定向或 PIPE 用法需人工合并。
- `app/downloaders/local_downloader.py`：移除 `convert_to_mp3` / `extract_cover` 两处 `PIPE` 传参（本地视频路径死锁根因）。与既有「本地转码改可取消 Popen」分叉同源。
- `app/transcriber/transcriber_provider.py`：新增 GPU 显存空闲释放（`VIDEONOTE_GPU_IDLE_RELEASE_SEC`，只关模型不摘单例 + 代次守卫/空闲复检/无锁 fail-closed）、`get_whisper_transcriber` 首次导入前后日志、`get_current_whisper_transcriber`；`env_int` 改为复用 `app/utils/env_checker.env_int`。评审修复：空闲复检与 close 收进同一把 `_idle_lock`（等待 `_cache_lock` 期间的新取用/换代不会再被旧回调误关，锁顺序固定 `_cache_lock → _idle_lock`）；模型首次加载成功即挂空闲计时器；尺寸切换改用 `retire()` 区分「可自愈的空闲卸载」与「不可复活的退役」。
- `app/transcriber/whisper.py`：`is_cuda()` 判据改为先问 ctranslate2（`is_ct2_cuda_available()`）、torch 仅兜底且探测异常按不可用；设备哨兵结构化日志；`transcript()` 在模型被空闲释放后按原尺寸自愈重建，并在 GPU 转写结束后挂空闲计时器。评审修复：新增 `retire()`/`_retired` 与 `TranscriberRetiredError`，退役实例不再重建游离模型 —— 仅当注册实例**同尺寸**时转交，否则明确报错（不静默混用模型尺寸、不污染原尺寸缓存键）；重建后的取消检查移入 `try/finally` 内，取消时也走 finally 重挂回收计时器。
- `app/utils/env_checker.py`：新增 `env_int`（供 `transcriber_provider` / `note_cache` / `universal_gpt` 共用，已收敛三处重复实现）与 ctranslate2 CUDA 探测（`get_cuda_device_count()` + **cuBLAS/cuBLASLt 双库**可加载，fail-closed）；此前该文件为上游原样。评审修复：探测只匹配**已安装 ctranslate2 的构建目标**（按大版本推断 `_ct2_cuda_major()`，4.x→CUDA 12、3.x 及更早→11，未知按 12），不再「11/12 任一对可加载即可用」——跨代回退不存在，否则只装 CUDA 11 的机器会被误判 GPU 可用。上游同步需人工合并。
- `app/services/note.py`：截图/视频理解路径的独立 ffmpeg 入口 `_extract_audio_from_video` 补 `-nostdin` + `stdin=DEVNULL`（issue #56 缺陷 2，与 `downloaders/common.py` 同源隔离）。
- `app/exceptions/task.py` / `app/services/pipeline.py`：新增轻量 `TranscriberRetiredError`（放共享异常模块，分块流水线无需为此加载整个 Whisper 引擎）；`_transcribe_with_preprocess` 在通用「单块失败跳过」之前显式透传它，避免缺块结果被当成功缓存写入任务/跨任务缓存。上游同步需人工合并。
- `app/gpt/universal_gpt.py`：`_env_int` 改复用 `app/utils/env_checker.env_int`（原为本仓库 #127 分叉，语义不变）。
- `videonote_mcp/config.py`：`OPENBLAS_NUM_THREADS=1`（setdefault，先于任何 numpy 导入）；`videonote_mcp/preheat.py`（本仓库新增）承载 Windows `VIDEONOTE_PREHEAT_TRANSCRIBER` 主线程预热（默认开，可关）的平台/开关判定与导入逻辑，`server.py` 只调用；抽出独立模块是因为 server 顶层 import 有启动副作用、无法在测试内直接验证该分支。

## Agent 视频交付与片段读取分叉（v0.3.0）

- `app/services/note.py`、`media_plan.py` 和 `video_analysis.py` 分离素材决策、Agent 视频交付与辅助分析。保留文字优先、显式预览、静音视频和取消行为，避免把独立模型失败后的画面转发给另一服务。
- `app/services/segment_intent.py` 与 `segment_locator.py` 处理时间、步骤和题号，证据不足时保留候选。下载层的 `partial.py`、`bilibili_segment.py` 与 `storyboard.py` 处理受限范围读取、分 P 和进度条预览，禁止无确认的整片回退。
- 抖音和小红书适配器、`douyin_page.py`、`share_cache.py`、`inspect.py` 与 `app/utils/` 的链接规整和脱敏共同支持分享文案、原始短链和短期元数据复用。合并上游变更时保留登录状态隔离与网络访问边界。
- `app/video_providers/` 为本仓库维护的服务适配层，包括 WeMM 权重和设备探测、视频协议、图文与文字网关。配套的 `tools/wemm/` 是源码构建辅助文件，未捆绑模型权重或原生程序。
- 快手原生预检、片段读取和下载共用作品编号及秒级时长。仅在固定的快手详情接口使用平台登录信息。短链跳转不携带登录信息，缓存按作品与账号区分。YouTube 预检与片段读取优先使用用户已配置的浏览器来源。

## 模型客户端兼容性（v0.3.0）

- `app/utils/openai_client.py` 通过 OpenAI SDK 导出的 `Timeout` 和 `DefaultHttpxClient` 构造请求，兼容使用 httpx 或 httpx2 的 SDK。上游同步时需保留代理设置、连接超时 10 秒、读写超时 300 秒及显式覆盖。只用仓库锁定的依赖无法复现 #81，需同时测试独立安装的 Wheel。
