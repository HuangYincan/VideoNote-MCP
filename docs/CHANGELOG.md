# CHANGELOG

> ⚠️ **历史档案（127KB，只追加）** —— 按关键节点的变更记录。
> 新 Agent **不要通读**。发版/节点回溯时用 `grep -n "批 21" docs/CHANGELOG.md` 定位。
> 新变更在文末追加，格式沿用「Wave X 批 N（日期 · 内容，N tests）」。

按关键节点记录项目变更（日期 + 做了什么 + 文档改了什么）。

## Wave F 批 20（2026-08-17 · 第 15 轮收敛验证 #131，667 tests）

- **发布门禁修复（A1）**：`.github/workflows/release.yml` wheel 内容校验删掉已不存在的 `app/events/__init__.py`（#130 B2 整链删除的同波遗漏）——此前打 v* tag 发布必失败。
- **blinker 死依赖（A2）**：pyproject.toml 删除「转写完成事件」注释与 `blinker>=1.9.0`（events 包已删、全仓零引用），`uv lock` 重新生成。
- **docs/05 状态回写（A3）**：#128/#129/#130 标题 ⏳ → ✅（批 16-19 均已实施完成）。
- **收敛判定**：第 15 轮双代理独立全库复扫——代理 B（app 流水线）无新增 finding、代理 A（工具面）仅上述 #130 同波遗漏；修复后**两代理一致「可停」**。长时任务收敛：19 轮扫描/批次共落地 200+ 项修复，667 tests + ruff F/I-clean 全绿。

## Wave F 批 19（2026-08-17 · 第 14 轮双代理扫描 #130，667 tests）

- **bool truthy-swallow 收口（A1）**：`config.py` 新增 `resolve_bool_config`（bool 直通 / `1·true·yes·on / 0·false·no·off` 词表 / 垃圾值 warning 回退 env/默认），`generate_note` / `prepare_note_material` 的 `video_understanding` / `include_comments` / `screenshot` 五处接入——字符串 `"false"` 不再恒为 True 白开视频理解烧多模态 token（#116 int 系收口后 bool 系的最后一窝）。
- **comments_limit 显式 0（A2）**：`comments_limit or 20` 改显式 `is not None` 判断——传 0 关评论不再被 falsy 吞成 20 条（#116 同族漏网）。
- **CLI 导出契约（A3）**：`export --out-dir` help 改「缺省 note_results/{task_id}/gen/」（与实际一致）；CLI 侧补 file:// 解码 + expanduser（#105 只修了 MCP 工具面，CLI 直传 URI 曾误报文件不存在）。
- **本地文件契约（A4/A5）**：`inspect_video` local 分支加 is_file 校验——幻影路径返回 `ok:false` + 明确错误，不再 ok:true 骗 Agent 喂 `generate_note` 到半路才报错；`merge_audio` 文件参数 `os.path.exists` → `Path.is_file()`（目录不再穿透到 ffmpeg 深处炸泛化错误）。
- **死链整链删除（B1/B2/A6）**：`app/db/sqlite_client.py` 整文件删除（全仓零引用 + CWD 相对 DB 路径死引信）；blinker `transcription_finished` 死链整链删除——server 注册点 + `app/events/` 包 + 4 个转写器 `on_finish` 方法全部清掉（信号永不触发、register_handler 纯空转的悬空接口）；server.py 移除无使用的 `env_bool` import。VENDOR.md / docs/02 同步。
- **RequestChunker 二分（B3）**：`chunk()` 主循环改 `_largest_fitting_prefix` 二分找最大可容纳前缀（fits 单调，_fits 调用从 O(段数) 降到 O(log 段数)，长转写不再每次重建整条消息 O(n²)）；`group_texts_by_budget` 同款二分。块边界与线性扫描完全一致——**400 随机 trial 差分验证 diffs=0**（超长段 split / comments 首块注入 / max_tokens 约束 / 异常一致性全覆盖）。

## Wave F 批 18（2026-08-17 · 第 13 轮双代理扫描 #129，666 tests）

- **SKILL/docs 红线与死点清扫（A1-A4）**：troubleshooting.md 改「填 key 一律走 `! videonote providers set`」（不再教 Agent 用 update_provider/add_provider 填 key 撞红线）；docs/04 `get_task_transcript` 改「默认空=前 50 段」（实现口径）、`cleanup_all` 去掉「/logs」（#121 C3 刻意不清）；docs/02 `cleanup_all` 改「同步清空全局索引」。
- **health_check 模型列表同源（A5）**：遍历 `get_registry().visible_model_names()`——自定义注册模型不再在 list 显示已下载、health 永远缺席，两个工具给 Agent 的就绪信号不再矛盾。
- **preflight/导出契约（A6/A7）**：多集建议改「一条 batch_generate_notes 服务端逐个排队」；export_transcript docstring 输出目录改「缺省为 note_results/{task_id}/gen/」（与实际一致）。
- **自定义大写模型名下载修复（A8）**：`download_transcriber_model` 改为「原 case 可解析则不动，仅内置档位小写容差」——注册名 "MyModel"（`add_custom_model`）不再被 lower 成 "mymodel" 报 unknown，CLI/MCP 两侧行为对齐。
- **默认值收敛（B1/B3）**：`get_whisper_transcriber` / `get_mlx_whisper_transcriber` 默认 base → small（#128 B3 漏掉的两个类型级 getter）；`merge_audio` 缺省落 `NOTE_OUTPUT_DIR/merged`（不再不确定 CWD，对清理失明）。
- **app 层文档死点（B2）**：bilibili_downloader / bilibili_subtitle 日志文案改引导 `! videonote login bilibili`——不再教被 MCP 拒绝的 `set_downloader_cookie` 用法（#128 A1 从工具面清到 app 层）。
- **半收口闭环（B4/B5/B6/B7）**：task_manifest `delete_task` 失败改 `logger.warning`（不再 except: pass 丢上下文）；note.py 内 `screenshot=True` 自闭合并入 format（直接调 note.generate 不再残留 Screenshot 标记）；kuaishou 转写器 `data:null` 守卫；transcriber_provider 释放旧实例前持 `old._lock`（切模型尺寸时进行中转写不再读空模型）。

## Wave F 批 17（2026-08-17 · 第 12 轮双代理扫描 #128，666 tests）

- **SKILL 死点 + 指引矛盾（A1/A7）**：troubleshooting.md 5 处 `set_downloader_cookie(cookie=…)` 改引导 `! videonote login bilibili`（Agent 按 SKILL 逐字执行不再撞「拒绝 cookie」红线）；tools.md `inspect_video` 改「多集全出用 `batch_generate_notes`、只一集用对应 url」——不再教逐条 subagent 撞并发上限。
- **下载/导出契约（A2/A3）**：`download_transcriber_model` 仅内置档位名 lowercase——直通 HF repo_id / 本地目录保持原 case，不再 1.5GB 白下而 preflight 仍报「未下载」；`export_transcript` 未知格式去重前先 `str(f)`——`formats=[1,"pdf"]` 不再 int/str 比较崩、`[["srt"]]` 不再 unhashable。
- **docstring 与行为对齐（A4）**：`cleanup_all`「数据库记录不动」改「同步清空全局索引 video_tasks」；`cleanup_note` include_note=True 的删索引副作用一并注明——文档不再与实现相反。
- **状态快照补缺（A5）**：`get_task_status` status.json 缺失也先查 `_status_memory`——提交时首写失败（磁盘满/只读）任务在跑不再误报 NOT_FOUND、与 list_tasks 的 PENDING 矛盾。
- **模型列表同源（A6）**：`list_transcriber_models` 遍历 `WhisperModelRegistry.visible_model_names()`——large-v1/自定义模型下载后不再永远「未下载」、反复误判重下。
- **CLI 默认分叉关闭（A8）**：`transcriber set` 未带 `--size` 时保留现有配置——用户配好 large-v3 → 切 groq → 切回 fast-whisper 不再悄悄降级 small。
- **groq 引擎可配置（B1）**：`GroqTranscriber` 按名称 `get_provider_by_name('groq')` 查找——`providers add` 建的 uuid 供应商也能驱动 groq 引擎（不再锁死内置 seed 行、无修复入口）。
- **产物目录统一（B2）**：note/pipeline/universal_gpt 三处 `NOTE_OUTPUT_DIR` 缺省统一 `get_data_dir()/note_results`——裸脚本产物不再落 CWD、对清理/status/list_task_files 失明。
- **默认值收敛（B3）**：transcriber_provider / whisper / mlx 兜底统一 `small`——绕过 config manager 的直接调用不再静默 base 降质。
- **临时目录 / 删除 / 日志（B4/B6/B7）**：`apply_diarization` `created=True` 在 mkdtemp 后立即置位（normalize 失败不再残留 `/tmp/vn_dia_*`）；`cleanup_temp_files` 沙箱化（仅任务目录内清理，绝不连带删用户源目录）；timeit 度量 print → `logger.info`（裸脚本/pytest 不再污染 stdout）。
- **快手接口防御（B5）**：`_extract_photo` 统一校验 `visionVideoDetail.photo` 与 `photoUrl`——视频被删/接口形状变更给可排查的明确错误，不再 `None['photo']` 天书 TypeError。

## Wave F 批 16（2026-08-17 · 第 11 轮双代理扫描 #127，666 tests）

- **任务索引时序（A1）**：note/material 任务提交时先 `insert_video_task(PENDING)` 再写状态——运行期每次 `_write_status` 不再刷「不在全局索引」warning，**FAILED 任务也进 list_tasks**（不再重启后孤儿目录）；`_submit_step_task` 顺序同步修正。
- **工具校验/形状补齐（A2/A5/A7）**：`delete_model` 先校验供应商（provider_id 拼错不再误报「模型不存在」）；`validate_url` ValueError 分支补 `platform: "unknown"`；`get_task_files` 成功路径补 `ok: true`（与 cleanup/export 同形状）。
- **转写来源统一（A3/A8）**：`export_transcript` 改 gen/transcript.json 优先、result.json 兜底——与 CLI 和 `_load_task_transcript` 同口径（#122 A2 漏掉的 server 出口）；`get_task_transcript` 切片 full_text 统一空格分隔（与全量一致，Agent 对比字节数不失真）。
- **Agent DX（A4/A6）**：`add_provider` docstring + CLI help 标注 type 恒为 custom（不再有永不生效的死参数）；`list_tasks(limit=0)` 返回空列表（不再钳成 1、误导「没有任务」）。
- **FunASR 设备兜底（B1）**：`device="cuda"` 请求加 CUDA 探测——无 CUDA 机器（Mac 全系/无 N 卡 Linux）回退 cpu，构造 AutoModel 不再崩、无「请用 cpu」提示。
- **并发互毁关闭（B2）**：`WhisperModelRegistry` add/remove_custom_model 加 class-level RLock——并发 RMW 不再互抹（cookie_manager #124 B15 / transcriber_config_manager #126 B9 的漏网兄弟）。
- **close 生效（B3）**：whisper/funasr/mlx 三个转写器实现 `close()`——transcriber_provider 的「防御性释放」不再静默 no-op，切模型尺寸时旧 large-v3（~3GB）不再双驻留。
- **内存/None/异常长尾（B4-B10）**：kuaishou 转写器流式上传文件对象（不再整文件 read() 进内存）；kuaishou caption null 守卫；douyin `download_video` `.get()` 链 + 显式错误；universal_gpt env 数值防御式解析；`add_provider` 失败改 `logger.error`（不再 print）；`convert_to_mp3` 缺省落数据目录；note.py 日志 `(title or '')[:40]`。

## Wave F 批 15（2026-08-17 · 第 10 轮双代理扫描 #126，643 tests）

- **导出门禁（C1）**：`export_transcript` 非 SUCCESS 任务返回 `{ok:false}`——FAILED/运行中不再导出成功；CLI `export` 同口径，两个读转写工具给 Agent 的结论不再相反。
- **cleanup 形状对齐（C2）**：`cleanup_all` 成功路径补 `ok: true`。
- **数值参数长尾（C3/C5）**：`fetch_comments` limit、`set_transcriber` diarization_speakers 统一 `_coerce_int`——垃圾值回退默认/None，不再裸 int 天书错误。
- **mlx 预校验可达（C4）**：`download_transcriber_model` mlx 分支提交前校验尺寸；`mlx_whisper` 顶层 import 改惰性——未装 extras 也能 import MLX_MODEL_MAP 做前置校验，缺依赖时给安装提示而非 ModuleNotFoundError。
- **配置解密边界（C6）**：`get_app_config` 解密 per-key try/except——手改 JSON 里的坏值只 drop 该 key，不再整包 `{}`（下一次 set 不再抹掉其余配置）。
- **CLI 口径（C7/C8）**：`transcriber set --size` help 补全 large-v3-turbo（自定义尺寸不再被 argparse 拒）；`export --out-dir` 规整 file:// URI，不再建字面 `file:` 目录。
- **validate 语义（C9）**：`validate_url` 本地路径加存在性检查——不存在返回 supported:false，不再与 generate_note 的拒绝矛盾。
- **并发互毁关闭（B1）**：预处理临时产物落独立 `vn_prep_`/`vn_dia_` 临时目录——两个并发任务处理同一本地文件时互不覆盖、互不误删。
- **资源与兼容（B2/B3/B4）**：youtube_subtitle Session try/finally close；dm_img patch 遇 TypeError 降级无 fatal 重调（旧版 yt-dlp 兼容）；b23.tv/v.douyin.com 短链解析 lru_cache（单任务 3-5 次 HEAD → 1 次）。
- **None/异常长尾（B5-B9）**：bcut/kuaishou 段文本 None 守卫 + per_size=0 拒绝上传空块；`_first_choice_content` 空内容错误同口径；`cleanup_all` 索引失败不再静默吞（warning + `index_error`）；`insert_video_task` 日志 `(title or "")[:40]`；`update_config` class-level RLock 补无锁 RMW。

## Wave F 批 14（2026-08-17 · 第 9 轮双代理扫描 #125，612 tests）

- **损坏配置不再抹掉其余配置（A1）**：`get_app_config` 遇损坏 JSON 打 warning + `.corrupt` 备份 + 按空配置处理——`set_app_config` 读 `{}` 写回把 default_model/notes_dir 全抹掉的窗口关闭。
- **CLI export 假成功修正（A2）**：`_errors` 不再被当导出格式计数——全部落盘失败时报「没有成功导出任何格式」+ 失败原因。
- **结果窗口可见（A3）**：SUCCESS 但 result.json 尚未落盘 → `result_pending: true`——Agent 不再拿到 result:null 却无从判断。
- **工具口径统一（A4/A6/A7/A9）**：`inspect_video` 改「多集全出笔记 → 一条 batch」；`fetch_subtitles` docstring 补 `{ok: true}`；模型下载校验与 `set_transcriber` 同源（自定义尺寸可预下载）；tools.md 补 `preflight.need_provider`。
- **数值参数天书错误（A5）**：6 处裸 `int()` 统一 `_coerce_int`——`"abc"` 等垃圾值 warning 回退默认，不再 invalid literal 崩后台任务。
- **转写默认 small（A8）**：配置兜底 `tiny` → `small`（与 #34 默认口径一致，中文质量不再被配置缺失拉低）。
- **cleanup 形状对齐（A11）**：`cleanup_task_files` 成功路径补 `ok: true`——Agent 统一按 ok 判读。
- **抖音短链缓存命中（B1）**：`v.douyin.com` 解析失败回退解短链——App 分享默认短链不再每次重下+重转写。
- **快手 download_video 免白转（B2）**：直接 `_download_mp4`，need_video 场景不再多一次全量 ffmpeg 转码 + 双份磁盘。
- **状态文件写入失败不再毁终态（B3）**：原子写失败回退保留已落盘 SUCCESS，只在无原文时写错误说明。
- **封面目录纳入全局清理（B4）**：`static/cover/` + `data/covers/` 随 cleanup_all 清理——local 任务不再永久累积。
- **短链只解一次（B6）**：b23.tv lookup 不再 BV/p 各解一次短链（慢网省 5-10s）。
- **ytdlp_retry 不再白等（B7）**：FileNotFoundError（yt-dlp 缺失/路径不存在）立即抛出——顺带修了 except 缺 `as e` 会 NameError 的隐藏 bug。
- **空 choices 明确报错（B8）**：`_first_choice_content` 统一 merge/summarize 两处——上游异常响应不再 IndexError 天书。
- **旧格式 cookie 兼容（B9）**：`{platform: "字符串"}` 旧格式照常读，垃圾值降级空串不裸崩。
- **full_text 线性拼接（B10）**：5 个转写器统一 `" ".join`——万段级转写不再 O(n²) 累计拷贝。
- **快手转码失败带链（B11）**：ffmpeg 失败 `from e` + 退出码/超时区分——后台任务不再只看一句话。
- **cleanup_all 批量删索引（B12）**：`delete_all_tasks` 单条 DELETE——大量任务时不再 N+1 SQL。
- **<1s 视频不再静默 0 帧（B13）**：duration<1s 回退 t=0 单帧 + warning。
- **pyannote 只加载一次（B14）**：Pipeline 模块级单例（首次失败不缓存，token 变化重载）——分离任务不再每次重建多 GB 模型。
- **bcut 分段读文件（B15）**：分片从文件 seek+read，多 GB 音频不再整读 + 切片复制——顺带修了多分片只留最后一片 etag 的隐藏 bug。
- **YouTube 代理 Session 释放（B16）**：显式 `close()`/`__del__`——连接池条目不再泄漏到 GC。
- **B5 测试补全**：KuaishouTranscriber（成功/空结果/业务错误/网络错误链）、BilibiliDmPatch（参数形状/幂等注入/缺失降级）、screenshot_marker（m:ss/[m:ss]/星号变体）首次覆盖。

## Wave F 批 13（2026-08-17 · 第 8 轮双代理扫描 #124，582 tests）

- **转写向导默认值漏 funasr（A1）**：`_TRANSCRIBER_ENGINES` 同源复用——当前引擎为 funasr 时回车确认不再无意识切回 fast-whisper。
- **add_model 幂等（A3）**：`get_model_by_provider_and_name` 查重——重复添加返回 `added:false`，models 表不再产生重复行。
- **CLI export 字符集误报（A4）**：默认格式解析共享 `resolve_default_export_formats()`（MCP/CLI/自动导出三处同源）——字符串 `"srt"` 不再被 `set()` 拆成字符报「未知格式 'r','s','t'」。
- **env_bool 垃圾值回退 default（A5）**：`"maybe"` 等手滑值不再把 default=True 的开关静默翻反。
- **转写配置布尔解析同源（A6）**：JSON 手填 `"false"` 字符串不再因 `bool("false")` 误开预处理/说话人分离。
- **模型下载去重原子化（A7）**：`model_download_state` 加模块锁 + `try_mark(key)` 原子原语——两个并发请求不再各起一个 worker 重下整个模型。
- **export_transcript 零格式显式报错（A8）**：`formats=[]` 不再 ok:true + formats:{} 假成功。
- **summarize 外来 segment 清洗（A9）**：未知键（words/id）过滤、缺 start/end/text 跳过留痕——第三方转写 dict 不再 TypeError 后台 FAILED。
- **result.json 损坏可见（A10）**：`get_task_status` 增加 `result_error` 字段——SUCCESS 但结果文件读不出不再静默 result:null。
- **batch 单集退化分支形状补齐（A11）**：truncated/remaining/platform/kind 与多集分支同键——Agent 按多集形状取值不再 KeyError。
- **preflight 可跳过 LLM 检查（A12）**：`need_provider=False` 时 material 流程不再被「无已填 key 的供应商」误导。
- **快手零字节 mp3 不再当成功产物（B1）**：转前 unlink 残留 + exists 分支校验非零字节——ffmpeg 中断残留的 0 字节 mp3 不再命中缓存被当转写产物。
- **checkpoint 写失败不炸主流程（B2）**：磁盘满/权限错误只 warning——LLM 成功输出不再被恢复辅助的写失败变成任务 FAILED。
- **ytdlp_retry 补 DNS 关键词（B3）**：`urlopen error [Errno -2] Name or service not known` 类 DNS 瞬时故障现在会重试。
- **抖音下载细节（B4/B5/B6）**：异常保留链（`from e`，消息不再是元组 repr）；音频下载改用注入 cookie 的实例 headers；duration 毫秒归一为秒（与 bilibili/youtube 口径一致）。
- **快手下载细节（B7/B8/B9）**：title 清洗统一（换行/空格进 DB 与 prompt 的历史问题消除）；`_download_mp4` 响应 with 托管 + raise_for_status（每任务连接池不再泄漏）；`get_video_details` 非 200 不再静默返 None。
- **bcut Etag None 守卫（B10）**：header 存在但值为 None 的异常网关响应不再 AttributeError。
- **封面短 hash 防互踩（B11）**：`{base}_{sha256(input)[:8]}_cover.jpg`——不同目录同名视频不再互相覆盖封面、先前笔记的 file:// 引用不再静默指错。
- **单帧超时不再毁整批（B12）**：`TimeoutExpired` 与 CalledProcessError 同处理——已抽出的几百帧不再因一帧超时全丢。
- **笔记/缓存原子写（B13）**：note.py 9 处产物写点改 `write_json_atomic`/`write_text_atomic`（tmp+replace）——转写缓存截断不再引发下次任务重下+重转写、note.md 不再半残不可恢复。
- **list_tasks 分页下推 SQL（B14）**：DAO 层 limit/offset（LIMIT/OFFSET）——长跑用户不再每次全表拉回 Python 切片。
- **Cookie 并发写锁（B15）**：类级 RLock 保护读-改-写区间——两个并发 set 不同平台不再互相覆盖。
- **第三方日志落盘（B16）**：文件 handler 挂 root（一次性）——httpx/yt-dlp 等依赖的 WARNING+ 进入 app.log，root level 保持 WARNING 防第三方 INFO 洪泛。
- **whisper 误删模型收窄（B18）**：仅 cache 损坏类异常（LocalEntryNotFoundError/本地 OSError）purge；网络抖动/404 只告警重试一次——不再整目录 rmtree 丢掉可断点续传的半截下载。
- **帧目录防互踩（B19）**：extract_frames 默认目录 `frames_{stem}_{uuid8}`——同名视频并发/重复处理不再互相覆盖帧文件。
- **B17 弃用 API**：抖音 msToken 签名路径 datetime.utcnow → timezone-aware（3.12+ DeprecationWarning 消除）。

## Wave F 批 12（2026-08-17 · 第 7 轮双代理扫描 #123，532 tests）

- **cleanup_all 模型下载守卫（A1）**：`include_models=True` 且仍有模型后台下载时拒绝（dl_state.downloading_keys）；CLI 向导扫 models/ 下 `.incomplete` 残留（huggingface 下载中标记）兜底另一进程的下载——删 models/ 不再打断下载线程、health_check 不报「已下载」的残缺模型。
- **步骤任务取消复查（A3）**：`_run_step_task` 在 step_fn 返回后复查 cancel_event——转写/抽帧跑完但取消信号已发时写 CANCELLED，不再与 cancel_note 返回的 CANCELLING 矛盾。
- **便携笔记目录原子占用（B7）**：`mkdir(exist_ok=False)` 替换 `exists()` 预检——两个同 notes_dir+同标题的并发任务不再选同一目录互相 rmtree 对方 Assets/；冲突回退 `-{task_id[:6]}`、极端兜底再拼随机段。
- **下载器注册表弱引用化（B5）**：`_created` 强引用 list 改 `weakref.WeakSet`——实例出作用域即 GC，`__del__` 的 SESSDATA cookie 清理真正触发（此前注释宣称能清、实际引用计数永不归零）；atexit 兜底对仍存活实例照常清理。
- **update_provider 异常透传（B8）**：`except: print + return None` 改 logger.error + raise ValueError——DB 锁等真实原因不再被伪装成「供应商不存在」；CLI 向导/子命令捕获后如实报出。
- **douyin %-格式化 bug（B10）**：`output_path % {...}` 改 `Path` 拼接——output_dir 含字面 `%`（如 `/tmp/100%off/`）不再 ValueError。
- **kuaishou 悬空 video_path（B9）**：mp3 缓存命中但 mp4 缺失时补下视频——VideoReader 不再拿不存在路径炸「视频处理失败」。
- **本地文件 sha256 缓存（B4）**：按 `(path, mtime_ns, size)` 缓存——同一任务 2-3 次身份解析共享一次哈希，文件修改自动失效。
- **字幕 API 去重（B1）**：`_get_transcript(skip_subtitle=True)`——generate 主路径已试过字幕时不再让 pipeline 层重复调用无字幕视频的字幕接口。
- **lookup_media 过滤 .tmp（B2）**：promote 原子替换之间进程被杀遗留的半成品不再被当音频复制给下游。
- **whisper_models 原子写（B6）**：`_write_custom` 用 write_json_atomic（tmp+replace）——中断不再留下截断的 whisper_models.json。
- **add_model 孤儿行（A7）**：先校验供应商存在——无 FK + SQLite 弱类型不再静默写入孤儿模型行。
- **transcript 真实状态（A8）**：`get_task_transcript` 非法 segment_range 读 status.json 真实状态（抽 `_read_task_status`），SUCCESS 任务不再误报 UNKNOWN。
- **CLI/MCP export 缺省统一（A6）**：CLI `export` 缺省格式从全三种收敛为 `["srt"]`（与 MCP export_transcript 同源）。
- **_status_memory 上限（A9）**：写盘持续失败时快照只增不删——上限 512 按最旧淘汰。
- **bcut Session 释放（B11）**：`close()` + `__del__` 兜底——每任务新实例的连接池不再泄漏到进程退出。
- **文案修正（A4/A5/A10）**：summarize_note docstring 不再宣传 screenshot/link（无视频文件/video_id 无法执行）；cleanup_all/CLI/SKILL/docs 从「清空 logs/」改为「logs/ 不清」（fd inode 陷阱 + 非任务产物）；config.set_app_config 注释改为「锁只保证单进程内线程安全」。

## Wave F 批 11（2026-08-17 · 第 6 轮双代理扫描 #122，500 tests）

- **json 导出不再覆盖转写缓存（A2）**：自动导出/工具缺省 out_dir 指向 gen/ 时，json 导出写 `transcript.export.json`（此前写 `transcript.json` 与 note.py 转写缓存规范来源同路径，覆盖后丢 raw 等完整字段）——exporter 统一 `_FORMAT_FILENAME` 映射。
- **json 导出保留 speaker（A2）**：`_seg_to_dict` 透传 speaker 字段（说话人分离结果进导出，会议纪要不丢信息）。
- **分 P 缓存精确匹配（B2）**：`?p=2` 请求不再命中 `{BV}_p1.mp4`（跨 P 通配拿错集画面）——带 p 精确 `{BV}_p{p}.mp4`，无 p 匹配 `{BV}.mp4` 或 `{BV}_p1.mp4`。
- **媒体缓存置 None 回归修复（B1）**：#119 的置 None 缺存在性检查——本地文件真实路径被吞（二次跑素材包 audio_path 恒空）；加 `is_file()` 存在才保留。
- **导出落盘失败 ok:False（A1）**：工具层 `ok = not errors`——全部格式失败不再报 ok:True（Agent 误以为导出成功实际零文件）。
- **inspect cookie 改 http_headers（B3）**：Netscape 临时文件绑死 `.example.com`、cookie 塞 generic 字段 yt-dlp 永不发送——改 `http_headers.Cookie` 直接注入，不再留临时文件。
- **模型下载去重 TOCTOU（A7）**：`mark_downloading` 前移到 submit 前——连续两次提交第二次立刻命中「下载中」，不再各起一个 worker 重下。
- **转写读取状态门禁（A3）**：`_load_task_transcript` 非 SUCCESS 返回 None——FAILED/运行中任务不再被误报成「成功拿转写」。
- **summarize 标记残留（A5）**：剥离 screenshot/link format（无视频文件/video_id 无法后处理）+ `strip_media_markers` 兜底清洗 `*Screenshot-*`/`*Content-*` 字面标记。
- **cancel 终态措辞区分（A8）**：FAILED →「任务已失败，无需取消」；CANCELLED →「任务已取消」——不再一律「任务已完成」误导 Agent。
- **CLI 清理运行中守卫（A6）**：setup 向导清理路径读磁盘 status.json 判终态，运行中任务要求二次确认（交互式可强清，区别于 MCP 硬拒绝）；`_press_any_key` 捕获 OSError（非交互 stdin 不崩）。
- **export 空列表契约（A4）**：`formats=[]` 显式零导出（不再被 `or ["srt"]` 重解释成默认 srt）。
- **ytdlp_retry 死代码清理（B4）**：删不可达 `raise last_exc`；attempts<=0 显式 ValueError（此前 raise None）。
- **尾部星号（B5）**：note_helper/screenshot_marker 正则消费闭合星号，`*Content-[04:16]*` 替换后不再残留尾部 `*`。

## Wave E 批 10（2026-08-17 · 自主改进轮 #121，469 tests）

- **batch 并发门禁旁路（C1）**：batch_generate_notes 文档承诺「排队等待」但 worker 毫秒级把任务置 running，第 4 条起逐条被门禁拒——thread-local 旁路（批量排队靠线程池承担，max_entries ≤ 50 封顶），批量结束复位。
- **diarize_media 临时文件清理（C2）**：归一化 wav 写源文件旁，每次调用永久残留（小时级数百 MB）——`finally` 成功/异常都清。
- **cleanup_all 不再清 logs/（C3）**：MCP 进程持有 mcp_stderr.log 打开 fd，unlink 后日志进入已删除 inode（文件消失、磁盘不回收、无报错）——logs/ 保留并记入 kept。
- **cancel_note 竞态收窄（C5）**：运行中任务取消只发协作信号（CANCELLING，终态由 worker 在阶段边界写）——此前 cancel 直接写盘 CANCELLED 会把 worker 刚写的 SUCCESS 覆盖成「已取消」而 result.json 已有完整笔记；排队中仍收尾写 + pop registry。
- **模型下载去重 + 大小写宽容（C10）**：download_transcriber_model 尺寸 strip+lower 后校验；is_downloading 命中返回「跳过重复提交」（此前排队重下 ~75MB-1.5GB）。
- **短视频零帧兜底（B1）**：video_reader 组不满整批 continue——短视频只有一组残组产出 0 张网格图静默成功；残组在还没有任何网格图时按单组拼接。
- **空转写按失败处理（B2）**：whisper 对静音/黑屏返回空——曾当成功缓存、任务 SUCCESS 后 LLM 拿空素材凭空生成笔记；直转/预处理两分支统一抛错。
- **B 站 p 越界显式失败（B4）**：显式 p 越界静默回退 pages[0]（调用方以为拿到第 p 集内容实际是第 1 集）——改返回 None 走转写。
- **分 P 缓存精确匹配（B5）**：`{BV}*.mp4` 前缀 glob 会把 BV12345_p1.mp4 命中给 BV1234 的查询——精确枚举 `{BV}.mp4` / `{BV}_pN.mp4`。
- **字幕回退临时目录（B6）**：yt-dlp 字幕文件曾写数据根从不清理——调用方没给 output_dir 时落专属临时目录、finally 清理。
- **groq/bcut 失败清理与检查（B7/B8）**：compress_audio ffmpeg 失败删临时 mp3（调用方拿不到路径无从删起）；bcut 上传业务 code≠0 显式 RuntimeError（此前 KeyError 裸崩）。
- **youtube embed/{id} 匹配（B9）**：url_parser 正则补 embed 形态。
- **收尾**：export_transcript 失败补 `ok:False`（C4）；inspect 失败归一批量形状（C6）；validate_url 死分支（C7）；终态弹内存快照（C9）；delete_model 只清「删的就是默认」的配置（C12）；update_provider 返回 changed（C13）；docstring 修正（C8/C11）；local cover makedirs（B3）。

## Wave E 批 9（2026-08-17 · 自主改进轮 #120，438 tests）

- **回归链修复（#120 R1）**：#119 把媒体缓存 miss 的 `audio.file_path` 置 None 后，缓存加载分支的 falsy 检查把 None 当「缓存有效」直接返回 → 切换转写引擎后重跑同视频 `Path(None)` 抛误导性 TypeError；改 `file_path is None or not is_file()` 视为失效重新下载。
- **screenshot/format 双向闭合（G1/G1b）**：布尔开关（screenshot/link）从不下发到 format 列表——screenshot=True 时视频白下载但 prompt 无标记指令 → LLM 不输出 `*Screenshot-[mm:ss]`、笔记无图；反向 format=["screenshot"] 但布尔 False 时有字幕就不下载视频 → 标记残留。server 层布尔并入 `_format`（去重）+ note 层 `_format` 回并布尔（`_download_media.need_video` 只认布尔）+ `need_full_download` 含 format 检查——两个方向都闭合。
- **chunker 评论预算只计首 chunk（G2）**：summarize 只把 comments_danmaku 注入首 chunk，但估算每个 chunk 都计评论 → 评论大时 chunk 数成倍膨胀、极端抛误导性「single segment too large to fit request」；估算与注入同语义。
- **quota 判定先于 429 重试 + merge 取消检查 + 降级走 logger**：`_is_retryable_error` 先识别配额耗尽（insufficient_user_quota / quota exceeded / 预扣费额度失败）再判 429——此前命中 429 判定可重试，白等 backoff + 白烧尝试；`_merge_partials` 组循环前检查取消（cancel 后仍在烧配额）；temperature 降级提示 print → logger（stdio 模式 stdout 被吞）。
- **CLI 向导加固（C1-C5/S4）**：wizard add 重名 ValueError 就地消化不崩；`_edit_provider` 更新失败如实报（此前失败也打印「已更新」）；`resolve_int_config` 上移 config.py，CLI 6 处裸 `int()` 接入（垃圾值不再进向导循环就崩）；`export` 未知格式入口拒绝 + 转写源与 server 同源（gen/transcript.json 优先、损坏回退 result.json、损坏分开报）；`login` 失败路径 `exit_on_fail=False` 供向导（失败不再带崩整个向导）；纯文本兜底选默认模型回车=保持（此前被当「清除」，管道/EOF 误删已设默认）。
- **死代码清理**：`app/services/task_serial_executor.py` 全仓零引用整文件删除（VENDOR.md 冻结清单同步）；`universal_gpt` 死属性 `self.screenshot/link`、`_chat_completion_create` 不可达 raise 与 `last_exc`。
- **修复期间发现的历史破坏**：claude 脚本编辑事故在 cli.py 留下 6 处 sys.exit 缩进错位（providers test/set、transcriber set/download 的 exit 被提出块外 → 成功路径也退出、login 成功块悬挂、export result.json 回退分支永远走不到）——全部恢复原始缩进 + 新增契约测试钉住。
- 新测试 tests/test_gpt_resilience.py（quota 不重试/429 仍重试/单次尝试、merge 取消、temperature 降级）+28。**438 passed + ruff F-clean**。

## Wave D 批 1-5（2026-08-17 · 52 项全部落地，198 tests）

- **批 1 安全（c5c65d2）**：print 全清（抖音/快手/helper/groq/video_helper——含 Cookie 打印）；tiktok 平台映射→generic；requests 全带 timeout；下载器惰性工厂 `get_downloader()` 每次新建实例 + atexit 兜底清理 cookie 文件（模块级单例 `__del__` 永不触发）；bilibili SRT 解析 CRLF 归一化。
- **批 2 发布（6c3ffa1）**：Dockerfile 删失效 `COPY events/`；pyproject 去掉 `events/**`；`fastmcp>=3,<4` pin；release.yml 加 test gate（ruff + pytest）、三处版本核对、`uv build --no-sources` + wheel 内容验证。
- **批 3 状态机（5a9755b）**：default_model 分支检查 key；cancel_note 竞态（`_status_is_terminal` 已终态不覆盖 SUCCESS）；result.json 原子写（tmp+replace）；`_parse_segment_range` 抛 ValueError→UNKNOWN；preflight 队列满提示；`_write_app_config` 加锁原子写。
- **批 4 可靠性（9ed1b47）**：ffmpeg 全带 timeout=120/600 + 失败反馈（generate_screenshot unlink 半成品）；note_cache 媒体 100MB 上限；缓存键 Windows 安全（`_fs_safe` 冒号→连字符）；时间戳正则 `\d+`；local cover 默认数据目录、douyin stream 分块下载 + aweme_id 校验、generic 下载后 exists 校验；ytdlp_retry 补 2 处（inspect/url 探测）。
- **批 5 分发/门禁/卫生（aaee3a8）**：install.sh 回退修复（marketplace 成功清用户级 mcp add、插件已装跳过 add、步骤 1/3）；plugin.json userConfig 补满 12 个 env；conftest 按 pid 隔离测试目录；CI Python 3.11/3.12/3.13 矩阵 + ruff/pytest 进 `[dependency-groups] dev`（版本随 lock 固定）+ tools/list 断言工具数；CLI export task_id 正则校验、登录失败只打印域名（不泄 crossDomain URL）；server 细节（_MAX_WORKERS 容错、is_file、model_size 校验、extract_frames 收敛 `_submit_step_task`、参数下限钳制）；universal_gpt content None 防护；openai_client http_client weakref.finalize 释放；transcriber rebuild 防御性 close 旧实例。

## 大型改动 6a-6i（2026-08-17 · 9 项全部落地）

- **6a 引擎与默认模型（8b78f65）**：whisper 默认 tiny→small；HF_HUB_DOWNLOAD_TIMEOUT 10→60；health_check 模型行区分 downloaded/downloading/failed(+error)/missing；新增 engine_advice（fast-whisper 配 tiny/base 时建议升级）。#39 语言自动选引擎评估后不做自动切换（需先跑推理才知语言、funasr 非默认安装），改显式建议。
- **6b 视频理解成本（3147ed3）**：`effective_frame_interval` 帧组封顶（≤24 组 3×3 网格，超限自适应拉大间隔不截尾）；截图/视频理解模式视频已下载后从本地提取音频，免第二次网络下载。
- **6c token 级切块（5e620d7）**：RequestChunker 双约束（字节 + token，汉字≈1 token 保守估计）；`OPENAI_MAX_TOKENS_PER_CHUNK` 默认 12000；merge 分组同步；source_signature 含切块策略（旧 checkpoint 不复用）。
- **6d 说话人分离进主路径（5ade3ed）**：`pipeline.apply_diarization` 转写完成后自动打 speaker（预处理/非预处理两路径，generate_note 与 transcribe_media/prepare_note_material 全部生效）；失败只 warning 不阻断；prompt 在 2+ 说话人时渲染 `[SPEAKER_00]` 前缀（会议纪要风格真正吃到 speaker）。
- **6e 播放列表批量（35f900e）**：新工具 `batch_generate_notes`（服务端 inspect 展开 + 逐个排队、max_entries 默认 10、单条失败收集继续）；工具数 37→38。
- **6f 工具面收敛（fa2c89c）**：MCP Resource `videonote://task/{task_id}/transcript`（时间轴纯文本含 speaker）；`_load_task_transcript` 公共函数。
- **6g 敏感信息加密（ce51514）**：新 `videonote_mcp/crypto.py`（Fernet 机器级密钥 `config/fernet.key` 0600、`enc:` 前缀、明文兼容迁移、key 丢失回退 None 不抛）；providers.api_key 与 app_config.hf_token 落盘加密；Claude builtin base_url `https://`→`https://api.anthropic.com/v1/`；`providers add --api-key` 改可选 + getpass 交互；export/merge 数据目录外输出 warning；VENDOR.md 标注 abogus.py GPL-3.0 来源。依赖新增 `cryptography>=42`。
- **6h vendor 边界（864fe9c）**：docs/02 同步纪律（冻结清单引用、惰性 import 约定）；docs/04 修正「所有方式共用同一数据目录」错误说法。
- **6i 插件更新路径（5745a84）**：plugin.json 加 version（版本维护点 3 处）；health_check 返回 plugin_version + 落后时 skill_refresh 点名提示；release 四处版本核对（pyproject/__init__/plugin.json/tag）。

## Wave E（2026-08-17 · E2 + E1 落地，216 tests）

- **E2 大纲传递（af4a198）**：多 chunk 笔记标题漂移根治——新增 `extract_outline`（从已生成 partials 提取 `#`~`####` 标题、清理 markdown 记号与 `*Content-[mm:ss]` 后缀、去重、上限 15 条/40 字）；summarize 循环给每个后续 chunk 的 prompt 注入「已生成的章节大纲」块（含 checkpoint 恢复的 partials，首个 chunk 不注入）；`generate_base_prompt` 新增 outline 参数；MERGE_PROMPT 加强（同义章节合并保留最早标题、分散内容按时间归并）。切块估算不含大纲（留 ~5% 余量）。新测试 tests/test_outline.py 11 项。
- **E1 可观测性收口（1ced97a）**：stderr 日志超限轮转（`VIDEONOTE_STDERR_LOG_MAX_MB` 默认 50MB → `.log.1`，防长跑体积失控）；`_open_stderr_log` 打开失败不再静默（原因打到原始 stderr）；atexit 退出摘要记录进行中/排队任务数（排查孤儿 ffmpeg/whisper 子进程）。新测试 tests/test_stderr_log.py 7 项。
- 文档：docs/06 新增 Wave E 章节；docs/05 #39/#44 标注更新。

## Wave E 批 8（2026-08-17 · 自主改进轮 #119，410 tests）

- **素材包 audio_path 悬空 + 分块连词 + 死代码（#119）**：① **P2** skip_download 字幕路径的 `audio.file_path` 是下载器拼出来的假路径（文件不存在，yt-dlp 只取 metadata）——跨任务媒体缓存 miss 是常态（字幕路径从不写媒体缓存），此前假路径原样透传素材包 → `audio_path` 指向不存在的文件，Agent Read 失败；改 miss 时置 None + info 留痕（诚实契约：无真实媒体不谎报路径；`promote_media` 对 None 安全跳过、audio.json 落盘 None 下次缓存加载一致）。② **P3** `_transcribe_with_preprocess` 的 `full_text = "".join(...)` 无分隔拼接——英文 chunk 边界连词（"hello"+"hello" → "hellohello"），改空格连接。③ **P3** `universal_gpt._is_insufficient_quota_error` 全仓零引用死代码删除。+2 测试。**410 passed + ruff F-clean**。

## Wave E 批 7（2026-08-17 · 自主改进轮 #90-#118，408 tests）

- **转写失败不静默 + 状态写保护（#118）**：第三轮并行扫描（transcriber 失败形状 + note.py 状态机）→ ① **P0** 预处理分块转写失败只 warning 跳过——全块失败静默返回空转写，上层当成功缓存、任务 SUCCESS 产空笔记；全失败改 raise（任务显式 FAILED，消息带块数与首个错误），部分失败汇总 warning + 返回 dict 附 `truncated` 标记（Agent 可见转写不完整）。② **P0 收敛** `_write_status` 写盘无保护——磁盘满/只读时裸抛进后台线程被吞、FAILED 重写循环同样失败，任务与状态机失联；加保护（写失败 logger.error 不裸抛）+ `_status_memory` 内存快照，`get_task_status` 读盘损坏时回退快照（「状态文件读取失败」误报 PENDING 消除）。③ **P1** `_write_status` 每次重打 started_at——PENDING→INITIALIZING→…→SUCCESS 全由本函数写，成功任务终态 `elapsed_secs≈0`；改保留旧值（首次提交起算）。④ **P1** funasr 空结果显式成功分支无留痕——warning（静音合法，引擎异常可排查）。⑤ **P2** `probe_duration` ffprobe 失败静默返回 0（未知时长被当「不长」跳过超长分块）→ warning；`_index_step_task` 无日志 pass → warning。+6 测试。**408 passed + ruff F-clean**。

## Wave E 批 6（2026-08-17 · 自主改进轮 #90-#117，402 tests）

- **format 字符串/混型校验（#117）**：`_check_style_and_format` 的 `set(formats)` 把字符串 `"toc"` 拆成字符集报「收到: ['c','o','t']」——合法格式被说成非法；int/str 混排（`[1, "toc"]`）还让 `sorted()` 裸 TypeError。入口显式要求字符串列表（与 export_transcript #104 口径一致），未知元素字符串化后报出。接入 generate_note / summarize_note（batch 委托 generate_note 自动受益）。+3 契约测试。**402 passed + ruff F-clean**。

## Wave E 批 5（2026-08-17 · 自主改进轮 #90-#116，399 tests）

- **下载器健壮性（f5bdc8b，#90）**：#36 剩余 4 子项——kuaishou 失败点抛明确 RuntimeError（原 TypeError/AttributeError/IndexError 三连）；Bcut 轮询指数退避 `min(1<<i, 5)` + 5 处 HTTP 补 timeout；generic cookie 从「写死 example.com 的 Netscape 文件（永不生效）」改 `http_headers` 直接注入；audio.json 实体悬空视为缓存失效重新下载。tests/test_downloader_robustness.py 16 项。
- **DB 路径修复（5ba8497，#91）**：`app/db/engine.py` 默认 `sqlite:///video_note.db` 是相对 CWD 路径——裸脚本/单文件测试在仓库根分裂出 DB（根目录残留垃圾的真实根因）；改 `get_data_dir()` 稳定路径；`cache_data` 弃用 vendored 旧 `DATA_DIR` env。
- **下载器集成测试（364e7ad，#92）**：真实下载器类 + mock yt-dlp 的全流程 15 项（字段契约/quality 映射/skip_download/多 P glob 缓存/ytdlp_retry 语义）；顺带修 `download_video` 提取失败 `None.mp4` 误导报错（改 ValueError）与 douyin tuple 错误形状。
- **插件 userConfig 对齐（05cb87a + 2c1ad9f，#93/#94）**：全仓 15 个 `VIDEONOTE_*` env 与 plugin.json 对齐（补 max_workers/stderr_log_max_mb，内部路径 3 个刻意不暴露）；`batch_generate_notes` 透传 generate_note 全部高级参数（link/视频理解/弹幕/notes_dir）；`_USER_CONFIG_MAPPED_ENV` 同步（CI 门禁拦截）。
- **死代码清理（#95）**：`app/gpt/` 删 5 个全仓零引用模块（openai_gpt / deepseek_gpt / qwen_gpt / utils / tools——gpt_factory 走 `OpenAICompatibleProvider` 直连，上游直连类死代码）；VENDOR.md 分叉清单同步；AST 全仓死模块普查确认无其余残留。**268 passed + ruff F-clean（Wave C 13 收口）**。
- **CLI 契约测试 + update_provider 假成功修复（#96）**：`ProviderService.update_provider` 对不存在供应商返回恒真 dict——CLI `providers set` 与 MCP `update_provider` 的「不存在」判空永不生效（不存在的 id 被报成「已更新」）；改 `updated_provider is None` 时返回 None。新 tests/test_cli.py 18 项（CLI 此前零测试覆盖：providers 加密落盘 enc:/掩码/交互取 key/错误路径、transcriber 配置闭环、export 渲染 transcript.srt、subprocess seed 验证）；另清 2 处旧 worktree 路径 docstring。**286 passed + ruff F-clean**。
- **style/format 白名单 enum 化（#97）**：4 个工具（generate_note/prepare_note_material/summarize_note/batch_generate_notes）签名 `Literal` 化——schema 呈现 enum（Agent 可见合法值）；`_check_style_and_format` 入口显式校验兜底（FastMCP 不做运行时参数校验，直接调用传非法 style 曾静默降级成「无风格笔记」）；校验在 provider 解析前（H6：不需要 provider 的错误先报）。+7 契约测试。**293 passed + ruff F-clean + 39 工具**。
- **fetch_comments limit 钳制（#98）**：`limit<=0` 令 fetcher 的 `len(seen) >= limit` 恒真——第一页即停止，**静默返回空评论**（ok:true 无数据，Agent 误判视频无评论）；入口钳制 `max(1, int(limit))`。+3 契约测试。**296 passed + ruff F-clean**。
- **notes_dir 数据目录外提示（#99）**：export/merge 的「只提示不拦截」warning（#45 口径）唯一漏网的是 notes_dir——便携笔记写任意绝对路径静默无声；generate_note 解析完缺省链（参数 → app_config → VIDEONOTE_NOTES_DIR）后统一校验，数据目录外打 warning（便携笔记是显式用户意图，不拦截；batch_generate_notes 委托 generate_note 自动继承）。+3 契约测试。**299 passed + ruff F-clean**。
- **grid_size 入口显式校验（#100）**：extract_frames 工具校验 grid_size，但 generate_note / prepare_note_material 直传——非法值（[0,0] / [1] / [1,2,3]）在流水线深处 VideoReader 才炸成「视频处理失败」泛化错误；校验提取为共享助手 `_check_grid_size`（与 style/format 同口径：None/空不拦、入口显式报错），接入 generate_note / prepare_note_material / extract_frames 三处；顺带清 note.py 2 处裸 `except:`。+7 契约测试。**306 passed + ruff F-clean**。
- **num_speakers 无效值显式提示（#101）**：`diarize_audio` 的 `kwargs = {"num_speakers": n} if n else {}`——0 / 负值 / 非 int 静默回退自动检测（用户显式传了无效值却无声无息）；入口校验打 warning 后回退，合法值照常透传。+4 单元测试。**310 passed + ruff F-clean**。
- **list_tasks 分页（#102）**：无上限返回全量（每行含 200 字 summary，长跑用户任务上百条时响应膨胀）；加可选 `limit` / `offset`（缺省全量，向后兼容；limit 钳制 ≥1，offset 钳制 ≥0）；skills tools.md 同步新签名。+4 契约测试。**314 passed + ruff F-clean**。
- **set_transcriber 引擎白名单（#103）**：未知 `transcriber_type` 被持久化后，运行时 `get_transcriber` 的 `TranscriberType(...)` 解析失败**静默回退 fast-whisper**——用户以为配了 groq/bcut 云端引擎，实际在跑本地 whisper；入口白名单校验（与 style/format 同口径；CLI 侧 argparse choices 本就安全），白名单与 TranscriberType 枚举同源防漂移。+3 契约测试。**317 passed + ruff F-clean**。
- **静默错误族收尾（#104）**：① summarize_note 的 transcript 形状——垃圾/空 dict/传 fetch 结果外层 `{"ok": ...}` 曾静默规整成空素材，LLM 拿零转写**凭空生成笔记**（幻觉内容还烧配额）；入口显式报错（provider 解析前，H6；只查字段存在不查内容——静音视频的 `segments: []` 是合法转写不拦）。② extract_frames 的 video_interval 非数值——`int("abc")` 失败静默回退默认 6（用户设了间隔却无声生效默认值）；与 num_speakers 同口径打 warning 后回退，数字字符串照常透传。③ export_transcript 未知格式——底层 exporter 只写 stderr 警告后静默跳过，Agent 请求 `["srt","pdf"]` 拿到 `ok:true` 实际缺 pdf；入口白名单校验（srt/vtt/json，与 exporter FORMATS 同源），config/env 缺省链解析后同样校验。+14 契约测试。**331 passed + ruff F-clean**。
- **误导错误收口（#105）**：① fetch_subtitles 的 platform 拼错（"bilibil"）——`pipeline.fetch_subtitles` 把 `get_downloader` 的 ValueError 吞掉转 None，工具误报「该视频没有可用平台字幕」（其余平台参数工具的平台错误都显式 FAILED，唯独此处静默转换）；入口白名单校验（与 SUPPORT_PLATFORM_MAP 同源防漂移），空串曾因 falsy 静默走自动检测一并显式报错。② merge_audio 不认 `file://`——全工具面唯一漏网（%20 未 unquote、`Path("file:///...")` 判不存在），入口统一 `_coerce_local_path` 规整。③ diarize_media 目录输入——`.exists()` 对目录为 True 穿透到 ffmpeg 深处炸「转换失败」，改 `.is_file()` 与其余本地文件工具同口径。+9 契约测试。**340 passed + ruff F-clean**。
- **app 层静默降级加固（#106）**：4 并行代理对 `app/` 全 8 目录二轮扫描（第一轮 E3 清 4 P0，本轮无 P1）→ 7 项：① 三个配置管理器（cookie/transcriber/proxy）损坏 JSON 静默当空——引擎悄悄回退 fast-whisper、cookie 悄悄消失，最重的是 `cookie_manager.set()` 读损坏文件写回会把**其它平台 cookie 永久抹掉**（数据丢失）；新增 `app/utils/json_store.py`（损坏 → warning + `.corrupt` 备份 + 空配置；`write_json_atomic` tmp+replace+0600）全部接入。② `check_whisper_model_exists` 模型名解析失败谎报「未下载」→ 区分 ValueError + warning。③ `chunk_duration_guess` probe 失败无日志回退 1800s → 分段时间轴漂移数十秒任务照常 SUCCESS，warning 留痕。④ note.py 全局索引同步失败 debug→warning（list_tasks 静默缺任务）。⑤ started_at 读取 `except:pass`→warning。⑥ universal_gpt checkpoint 损坏静默弃用白烧 LLM 配额 → warning。⑦ inspect 播放列表非 http 条目以成功形状返回 → 跳过 + warning，全坏显式错误。VENDOR.md 冻结清单同步。+17 测试（test_json_store.py 10 + test_app_silent_fallbacks.py 7）。**357 passed + ruff F-clean**。
- 文档：docs/05 第三轮 #90-#94、docs/06、CHANGELOG；skills tools.md 同步 batch 新签名；docs/05 Wave B 第 6 条过时 ⏸ 标记修正（Resource 6f 已落地）。
- **输出目录 file:// 规整 + 导出格式垃圾配置（#107）**：① 三处输出目录参数（`generate_note(notes_dir)` / `export_transcript(out_dir)` / `merge_audio(out_dir)`）统一 `_coerce_local_path` 规整——`file:///…` URI 直传曾 `Path("file:///…")` 在 CWD 下建字面 `file:` 垃圾目录，「数据目录外」提示也基于未规整值恒误报；batch 委托 generate_note 自动继承。② `app_config.default_export_formats` 非列表垃圾值（如字符串）令缺省链 `or` 短路——工具入口炸「必须是列表」、自动导出静默失败、env 回退永不生效；抽 `_resolve_default_export_formats()`（非列表 → warning + 回退 env）接入工具与 `_auto_export_transcript`。docstring 与 tools.md 标注输出目录支持 file://。+7 契约测试（OutputDirFileUriTest + DefaultExportFormatsJunkTest）。**364 passed + ruff F-clean**。
- **set_transcriber 尺寸入口校验（#108）**：#103 收口——引擎类型已白名单但 `whisper_model_size` 没有：`set_transcriber("fast-whisper", whisper_model_size="bogus")` 成功返回后配置落盘，任务跑到 TRANSCRIBING 才因模型加载失败（#106 之后 preflight 也只报「未下载」）。改用运行时同源的 `resolve_whisper_model`（whisper_models 注册表：内置档位 / 自定义名 / 含 `/` 的 HF repo_id / 已存在本地目录）入口校验，未知尺寸立即报错；CLI `transcriber set --size`（自由串，download 才有 choices）同口径拒绝。+7 测试（SetTranscriberSizeValidationTest 5 项 + CLI 2 项，含 repo_id/本地目录直通不被误伤）。**371 passed + ruff F-clean**。
- **merge 目录穿透 + batch 单集退化（#109）**：① `merge_audio` 目录输入——merge.py 的 `os.path.exists` 对目录为 True，穿透到 ffmpeg 深处才炸「转换失败」泛化错误（真因是「是目录不是文件」）；入口 `is_file`（与 diarize_media 同口径）返回「文件不存在或不是文件」，file:// 规整（#107）与 is_file 叠加生效。② `batch_generate_notes` 单集退化路径（`kind=="single"`）`_submit` raise 裸传中断调用——多条目循环有「单条失败收集继续」契约、单集没有；收进 errors 返回与多条目同形状（`ok:false, submitted:0`）。+5 契约测试。**376 passed + ruff F-clean**。
- **SKILL/文档与 batch 工具面对齐（#110）**：6e 落地 `batch_generate_notes`（服务端展开+排队）后 SKILL 仍是 subagent 时代的编排——`SKILL.md` 规则 2 / 默认路径步骤 4 / 工作流 3 处、`troubleshooting.md` 并发段 2 处、`docs/04` 1 处统一改为「合集/分P/播放列表 → 一条 batch（服务端排队）；互相独立的多个链接 → 各一个 subagent」。纯文档批次。**376 passed + ruff F-clean**。
- **cleanup 运行中任务防护（#111）**：`cleanup_note` / `cleanup_all` 对 `_task_futures` 中未完成的进行中/排队任务拒绝清理——直接删会破坏下载器/转写器正在写的 `raw/` / `gen/` 缓存，任务中途 `FileNotFoundError` 失败（被 FAILED 吞成误导错误）或状态文件在删除后被重建出幽灵任务；此前唯一防线是「cancel 再清理」靠 agent 自觉。`cleanup_note` 返回 `{ok:false, error: "先 cancel_note 或等终态"}`，`cleanup_all` 返回 `{ok:false, running, running_task_ids}`（agent 可按 ids 逐个取消）；判定用本进程 `_task_futures`（server 重启后自然放行，崩溃残留的 status.json 不误锁）。CLI 向导不动（交互式已有 `[status]` 展示 + 双重 confirm，且独立进程看不到 MCP 注册表）。+4 契约测试（CleanupRunningTaskGuardTest）。**380 passed + ruff F-clean**。
- **cleanup_note 便携笔记副本孤儿化修复（#112）**：`cleanup_task_files(include_note=True)` 此前只删 `task_dir`——便携笔记副本（`<notes_dir>/<标题>/note.md`，用户指定 `notes_dir` 时常在数据目录外）不在删除范围：数据目录内的副本漏删（`notes_dir` 指向数据目录子目录时），数据目录外的副本随 manifest 删除而永久失联（list_tasks / get_task_files 全查不到，磁盘残留含笔记+Assets 的目录），docstring 却声称「连最终笔记一起删」。修复：目录内副本（manifest 记录 + 沙箱校验通过）随 include_note=True 一起删；目录外副本沙箱红线不删，但经新增返回字段 `notes_kept_outside` 列出（Agent 可转告用户路径，不再静默孤儿）；CLI 向导清理后黄字报告；server docstring 与 tools.md 同步。+2 测试。**382 passed + ruff F-clean**。
- **LLM/转写调用超时收敛（#113）**：`build_openai_client` timeout 缺省 None → openai SDK 默认 600s（代理路径另写 600s）——上游 LLM API 挂死时任务卡 SUMMARIZING 10 分钟才超时，universal_gpt 再 ×3 重试（最坏 ~30 分钟/chunk），worker 槽占死、并发门禁拒掉所有新提交、cancel 无法在 chunk 边界生效；全项目外部调用都有超时（#58 ffmpeg 家族），唯独 LLM 调用是裸 SDK 默认。修复：构造点单点收敛 `DEFAULT_TIMEOUT = httpx.Timeout(300.0, connect=10.0)`（连接 10s 快速失败 + 读写 300s 兜底死读），LLM 主路径（gpt_factory → OpenAICompatibleProvider）与 groq 转写两个未传 timeout 的调用点同时受益，代理路径 httpx.Client 与客户端超时同源（删另写 600s 旧分支），显式传参（连通性测试 15s）不受影响。+4 测试（tests/test_openai_client.py）。**386 passed + ruff F-clean**。
- **app_config 整数配置缺省链加固（#116）**：video_interval / comments_limit 的 `get(...) or env_int(...)` truthy 短路——垃圾值（手动编辑 app_config.json 写入 `"abc"`）让 `int()` 在工具入口裸 ValueError 遮蔽 env 回退（#107 default_export_formats 同族）；`0`（显式关闭视频理解）被当 falsy 吞掉、app_config 优先级倒挂给 env。抽 `_resolve_int_config`（is not None + 防御性 int()，垃圾值 warning 后回退）接入 generate_note / prepare_note_material 4 处。+6 契约测试。**399 passed + ruff F-clean**。
- **preflight 队列检查与门禁同源（#115）**：`preflight` 的 queue 检查用 `len(_task_futures)`（含排队）且详情写「N/3 进行中」——`_guard_concurrency`（F7）只统计 running()、排队不占名额（batch 语义）；提交 10 集 batch 后（3 运行+7 排队）再对新视频 preflight 会误报「已满，请等任务完成」，门禁实际放行。修复：与门禁同源只统计 running()，详情「N/M 运行中（另 K 排队）」，运行中占满 `_MAX_WORKERS` 才拦。+2 契约测试。**393 passed + ruff F-clean**。
- **「无转写」文案误报修复（#114）**：三个读转写入口（`get_task_transcript` / MCP Resource `transcript_resource` / `export_transcript`）拿不到转写时一律笼统报「尚未成功或已清理 / 任务可能未成功」——任务还在 DOWNLOADING/TRANSCRIBING 时 Agent 据此向用户误报「任务失败了」。新增共享原因函数 `_transcript_unavailable_reason`（读 status.json 区分：运行中→「仍在运行（{status}）：先 get_task_status 等终态」；FAILED/CANCELLED→「未成功」；成功无转写→如实说；状态不可读→「可能已清理」）接入三处，`get_task_transcript` 结构化 status 字段保留。+5 契约测试（TranscriptUnavailableReasonTest）。**391 passed + ruff F-clean**。

## Wave E 批 3（2026-08-17 · 契约收尾 + 截图路径闭环，236 tests）

- **G2 收尾（06f011c）**：video_tasks 表 note 任务列 `note_dir` 改指 `gen/`（与 get_task_status 的 result.note_dir 一致），list_tasks 与 get_task_status 口径统一；NoteDirContractTest 2 项。
- **extract_frames 参数校验（1d5088b）**：interval 钳制 ≥1（非法值回退 6）；grid_size 必须两个正整数；3 项契约测试。
- **G5 退出取消 + YouTube cookie（90a6011）**：_exit_summary set 全部任务 cancel_event（提前终止 ffmpeg/whisper 子进程残留窗口，摘要注明已发送取消）；youtube_downloader 读 setup ③ 填的 youtube cookie → Netscape 临时文件（.youtube.com 域名、0600、__del__ 清理）→ `ydl_opts["cookiefile"]`（download / download_video 两路径）。
- **Assets/ absolutize 修复闭环（781e991）**：H4 修的 `_absolutize_images` 只匹配 `static/screenshots/` 旧全局模式，数据层重构后截图走 `gen/Assets/` + `Assets/xxx.jpg` 相对引用——旧正则不命中，Agent 拿到死路径。加 `base_dir` 参数 + 第二正则（resolve + 目录内校验防穿越），get_task_status 传 `base_dir=result.note_dir`；旧路径保留兼容旧任务；+3 测试。
- 文档：docs/04 get_task_status 补 G3 例外（素材包/transcribe 任务转写是主产物默认返回，仅 note 任务剥）；docs/05 登记 #89；docs/06 Wave E 追加。

## Wave E 批 2（2026-08-17 · E3 扫描 + F1-F9/G1-G4/H 组，225 tests）

- **E3 扫描**：4 并行代理对 Wave D/E 引入代码 + 全仓一致性做第三轮审计，4 个 P0 全部当场修复：
  - **P0 get_task_status 装饰器丢失**：`3c0c9a67` 重构随 `_stage_label` 抽取误删 `@mcp.tool()`，工具 38→37 却随 v0.1.5 发布；CI 数量断言被 batch_generate_notes 补足未红。已恢复，CI 升级精确 39 名单。
  - **P0 图片 token 估算回归**（6c 引入）：base64 图片按字符计数（一张 ≈ 数十万 token）致 video_understanding 静默失效。改结构感知 `_count_tokens`，`image_url.url` 按 1105 token/图固定估算。
  - **P0 merge 永不收敛**：合并轮次复用 `max_tokens_per_chunk`，partials 超限时无限递归。改 merge_chunker `max_tokens=None` + 分组不减少即 raise 明确错误。
  - **P0 wheel 缺 skills/**：release.yml 门禁断言 wheel 含 skills 但 include 没写 → 发布必失败。已加 `"skills/**"` 并重建验证。
- **F4-F9/G1-G4**：CLI key 交互输入（getpass）；provider_dao 解密 None 跳过写入；并发门禁 `not f.done()`→`f.running()`（排队不占名额，batch 语义成立）+ 新增排队放行契约测试；Fernet key O_EXCL 独占创建并发安全；退出摘要写 `sys.__stderr__`（修 atexit 时 logging handler 已关的 I/O error）；conftest 隔离数据目录。
- **G2 note_dir 契约**：`note_dir` 改指 `gen/`（note.md 真实所在），指定 `notes_dir` 时从 manifest 定位便携副本补 `portable_note_dir`。
- **G3 素材包转写保留**：transcribe_media / prepare_note_material 的转写是主产物，`get_task_status` 默认不再剥离（仅 note 任务剥；`raw` 恒剥）。
- **H 组 8 项**：docstring 死代码、`_local_video_exists` 空串/目录误判、started_at 损坏保护、**_absolutize_images 存量 no-op bug**（`m.group(2)` 越界致截图 absolutize 从未生效，新测试暴露）+ 路径穿越防护、stderr env 非法值回退、handoff 前置、install.sh `--no-dev`、`_stage_label` 文档。
- 文档：docs/02/03/00 工具数 39；docs/02/04 Fernet 加密说明 + env 表补 `VIDEONOTE_STDERR_LOG_MAX_MB` + funasr 引擎；docs/04 + skills 平台数口径统一 6；README wait_for_note 废弃标注；skills tools.md/output-formats.md note_dir 与素材包契约；docs/05 第三轮 #77-#85；docs/06 Wave E 更新。

## 第二轮全库扫描（2026-08-17 · 4 个并行审计代理）

- 工具层 / vendored 流水线 / 下载器 / 分发·文档·测试·CI 四路并行扫描，**无新增 P0**。
- 新增 #46-#76 共 31 条发现：P1 7 条（Cookie print 泄漏、tiktok 平台映射错误、requests 无 timeout、下载器 `__del__` 永不触发致 #10 修复未生效、Dockerfile 构建失败、release 无测试门禁、默认供应商不查 key）；P2 16 条（cancel_note 竞态、result.json 非原子写、ffmpeg 无 timeout、note_cache 媒体无上限/Windows 键、插件 userConfig 只覆盖 7/12 等）；P3 8 条（文档代差、CI 一致性无门禁等）。
- 关键结论已代码级核实（default_model 分支、cancel 竞态、preflight 队列、tiktok 映射、模块级单例、Dockerfile COPY、时间戳正则、缓存键冒号）。
- docs/05 追加「第二轮全库扫描」章节 + Wave D 建议落地顺序。

## 小项批（2026-08-17 · 7 项全部落地）

- **下载质量可配置 + yt-dlp 重试**：base.py 写死的 `self.quality` 删除；bilibili postprocessor 按 `quality` 映射码率（fast=32 / medium=64 / slow=128）；新增 `app/downloaders/common.py` 的 `ytdlp_retry`（仅重试网络类错误、指数退避 1.5s×2^i、3 次，业务错误立即抛），6 处 `extract_info` 接入。youtube/generic 保持 `bestaudio` 不转码（转码反而降质）。
- **`.env` 隔离**：6 处 vendored `load_dotenv()` 加守卫（`VIDEONOTE_DATA_DIR` 已设置则不加载），MCP/CLI 启动不再被 CWD `.env` 覆盖。
- **仓库垃圾清理**：删除 `API_BASE_URL` / `BACKEND_PORT` / `BACKEND_BASE_URL` 残留（note.py / config.py / video_helper.py）；截图封面返回 `file://` 绝对路径（不再伪造后端 URL）；顶层 `events/` 迁入 `app/events/`；删除根目录泄漏的旧 `video_note.db`。
- **小宇宙死代码删除**：`xiaoyuzhoufm_download.py` stub + 测试删除（从未接入，yt-dlp generic 已覆盖）。
- **错误形状统一**：`fetch_subtitles` 成功返回 `{ok: true, ...}`。
- **progress 判定**：FastMCP 3.4.5 stdio 下后台线程无 session 可用，推式通知架构不可行；`stage`/`elapsed_secs`（Wave B 已交付）为替代。结论记录在 docs/05 #21。
- kuaishou URL 正则改 raw string，消除 SyntaxWarning。
- 文档：docs/05 标记 #11/#21/#27/#29/#35/#36/#38/#41 状态；VENDOR.md 同步删除与迁移。

## 发布 v0.1.5（2026-08-17）

自 v0.1.4（08-06）以来的变化，全部随本版本发布：

- **插件化 setup**：`/videonote-setup` 命令（体检 → 填 key → 转写 → 默认值 → B站扫码 → 数据管理）、`/plugin configure` userConfig 默认值、install.sh 修「用户级 mcp add 遮蔽插件 env」。
- **正确性（Wave A）**：`file://` 本地路径、未知 task_id → NOT_FOUND、步骤任务写 SUCCESS 并入索引、截图/封面落数据目录（不再泄漏到 CWD）、MCP 拒绝 key/cookie/hf_token、`generate_note` 可省略 `provider_id`。
- **Agent DX（Wave B）**：SKILL 默认全自动少问、`inspect_video` 拆 B 站分 P / 播放列表为可提交 url、`health_check` 带 `server_version`/队列/`skill_refresh`、`get_task_status` 加 `stage`/`elapsed_secs`、`get_task_transcript` 默认截前 50 段、`export_transcript` 回传错误、`merge_audio` 默认写数据目录。
- **跨任务转写缓存（内容寻址）**：同一视频再次生成不重下 + 不重转写；命中时媒体一并复制（audio_path 不悬空）；空转写不进缓存。
- **配置工具**：`delete_provider` / `delete_model` / `test_provider` / `read_app_config`（敏感项过滤）。
- **提交前预检**：`preflight`（ffmpeg / 磁盘 / 转写器 / 供应商 key / 时长）。
- **工程**：ruff F 类全仓清零 + CI 步骤；pytest 套件 170 个全绿；`docs/02` / `VENDOR.md` 与实现对齐。

## 维护（2026-08-17 · CI ruff + 配置工具 + 预检）

- **ruff F 类清理**：`uvx ruff check --select F` 全仓清零（72 处自动修 + 10 处手动：重复 import、未用变量、`import torch` 探测 noqa）。CI 增加该步骤。
- **配置工具补齐**（Phase 2d）：MCP 新增 `delete_provider` / `delete_model(provider_id, model_name)` / `test_provider(provider_id)`（用已存 key 探测，不接受 key 参数）/ `read_app_config()`（返回 setup 默认值，过滤 hf_token / cookie / api_key 等敏感项）。`skills/videonote/reference/tools.md` 同步。
- **提交前预检**（Phase 2，审计 #37）：新增 `preflight(url?, platform?, provider_id?)` —— ffmpeg / 磁盘剩余（≥1GB）/ 转写器就绪 / 供应商 key+模型（与 generate_note 解析一致）/ 队列，url 非空时预解析时长（失败不拦截）。
- 测试 `tests/test_server_contracts.py` 新增 12 个（ProviderConfigToolsTest + PreflightTest），套件 158 → 170。

## 维护（2026-08-17 · 内容寻址转写缓存）

同一视频再次 `generate_note` / `prepare_note_material` 不再重下 + 重转写：

- **`app/services/note_cache.py`**：按 `platform:video_id` 缓存上次转写。身份从 URL 预解析（B 站 BV+p、YouTube v=、抖音 / TikTok；本地文件 sha256；b23 短链解析失败、快手 / generic 解析不出则不命中）。
- **转写按来源分键**：`subtitle`（平台字幕，引擎无关）/ `transcriber_type[:model_size]`（本地引擎拼尺寸）——切换引擎或模型尺寸不会误用旧结果。
- **命中路径最省事**：命中 → 把缓存 transcript 拷进 `{task_id}/gen/transcript.json`，下游已有的 `has_transcript → skip_download` 逻辑自动跳过下载与转写（只做元信息提取）。转写完成后按下载器权威 `audio_meta.video_id` promote（bilibili `_pN` 后缀归一化）。
- **淘汰**：无 LRU；`cleanup_all` 连 `note_cache/` 一起清（`task_manifest.get_cache_dir`）。
- **`get_task_status` 加 `stage` + `elapsed_secs`**：返回中文阶段标签（「转写中」）与任务已耗时（`status.json` 首次提交打 `started_at`，`note._update_status` 保留），轮询可报「转写中，已 3 分钟」。
- **媒体缓存 + 命中复制**（修复 audio_path 悬空）：完整下载时把音频一并收进 `note_cache/<ident>/media/`（引擎无关，local 跳过）；命中缓存时从媒体缓存复制到新任务 raw/，`audio_path` 指向真实文件而非悬空路径（`promote_media` / `lookup_media`）。
- **修 `logs/` 目录首启缺失**：`setup_environment()` 现在创建 `data/logs/`（原 server import 时 `open(logs/mcp_stderr.log)` 因目录不存在被 `except: pass` 吞掉，全新数据目录首启 stderr 重定向静默失效）。
- 测试 `tests/test_note_cache.py`（19 个：身份 / 分键 / 命中 / promote / 媒体缓存 / generate 集成），套件 133 → 154。

## 维护（2026-08-17 · Wave B Agent DX + SKILL 少问）

按 [docs/05-优化清单.md](05-优化清单.md) 做 Agent 更好用的一小刀（不发新版本号，仍 0.1.4）：

- **SKILL 默认全自动**：给链接就跑，不再先问全自动/手动、不再列 6 项确认、不主动问后续优化。用户说「手动」才逐项问。handoff 仅当返回 `handoff: true`。
- **`wait_for_note` 已废弃**：不再 `sleep`，立刻返回当前快照；进行中带 `deprecated`。用 `get_task_status` 轮询。
- **`get_task_transcript` 默认前 50 段**（`truncated` 时用 `"50-"` / `"all"`）。
- **`list_models` 形状统一**：`{ok, source, models:[{id, name}]}`（实时 API 与 DB 回退一致）。
- **`health_check.skill_refresh`**：给出 disable + install 刷新命令。
- **`export_transcript`** 把写入失败放进 `errors`；未配置导出格式时默认 `["srt"]`。
- **`merge_audio`** 默认输出 `note_results/merged/`，不再写 `Path.cwd()`。
- 文档 / `reference/tools.md` / docs/02 / docs/04 / docs/05 对齐。

## 维护（2026-08-17 · inspect_video 分 P / 播放列表）

- 新工具 `inspect_video`：只解析、不下载。B 站走 view API 列出 `pages`，YouTube/generic 用 yt-dlp `extract_flat` 列播放列表。
- 每条 `entries[].url` 可直接喂给 `generate_note` / `prepare_note_material`（B 站 `?p=N`，YouTube `watch?v=`）。Agent 按单视频流程处理；多集用 subagent。
- SKILL 规则 3 / 工作流第 2 步：先 inspect，再按 entries 提交。工具数 31 → 32。

## 维护（2026-08-17 · Wave A 落地）

按 [docs/05-优化清单.md](05-优化清单.md) 修正确性 + 可回归（不发新版本号，仍 0.1.4）：

- **步骤任务写 SUCCESS**：`transcribe_media` / `extract_frames` / `summarize_note` 完成后 `_write_status(SUCCESS)`，并 `insert_video_task` 进全局索引。
- **截图目录**：`note.py` 读 `IMAGE_OUTPUT_DIR`（兼容 `OUT_DIR`），默认数据目录，不再写 CWD。
- **`file://`**：`generate_note` / `prepare_note_material` / `diarize_media` 走 `_coerce_local_path`（unquote + Windows 盘符）。
- **未知 task_id → `NOT_FOUND`**（不再假 PENDING）；`wait_for_note` 立刻返回，并标明会阻塞 stdio。
- **密钥红线**：MCP `add_provider` / `update_provider` / `set_downloader_cookie` / `diarize_media` 拒绝 api_key / cookie / hf_token；填 key 走 CLI。`generate_note` / `summarize_note` 可省略 `provider_id`。
- **卫生**：xiaoyuzhou 去掉 import-time HTTP；cookie tempfile `0600` + unlink；抖音不再 print Cookie；`app_config.json` / downloader cookie `chmod 0600`；预处理清理不再二次拼 `_16k`，且不删源文件。
- **可观测**：`health_check` 含 `server_version` / 队列 / keyed_providers / funasr+mlx 是否已装；`__version__` = 0.1.4。
- **测试 / CI**：`tests/test_server_contracts.py` 等契约测试；CI `uv run --with pytest pytest -q`。
- **文档**：重写 `docs/02`、更新 `VENDOR.md` 冻结清单、对齐 31 工具与「最多 3 并发」口径（README / 04 / SKILL tools.md / CLAUDE.md）。

## 维护（2026-08-17 · 全栈优化点审计）

- 对照 MCP 层（31 个工具）、vendored `app/`、Skill/插件、CI 与文档，产出 [docs/05-优化清单.md](05-优化清单.md)（P0–P3 + Wave A/B/C）。
- 最高优先级（随后 Wave A 已修）：步骤任务不写 SUCCESS、`IMAGE_OUTPUT_DIR` 读成 `OUT_DIR`、主入口不认 `file://`、未知 task 假 PENDING、密钥可经 MCP 进对话。
- `docs/00` 索引补 05。

## 维护（2026-08-16 · README 快速开始精简）

- **中文 README 快速开始精简**：步骤 3 收敛为一行 `! videonote setup`（LLM-Key / B 站扫码 / CLI 向导，配置细节交向导与 Configure 页）；删除「插件默认值怎么填」NOTE 块。
- **README_EN 同步**：步骤 3 同口径精简，删除英文「How to fill in the plugin defaults」NOTE。
- **docs/04 保留 Configure 填法说明**：修掉对已删 README NOTE 的失效引用（改为「Configure 页每个字段下方的说明也列出了可填值」），填法细节作为详细手册内容保留。

## 维护（2026-08-16 · setup 整合进 Claude Code /plugin）

把 `videonote setup` 的**默认值类配置**整合进 Claude Code 插件安装体验（凭证类仍走终端，红线不变）：

- **`plugin.json` 加 `userConfig`**：`/plugin install` 时 Claude Code 逐项提示收非敏感默认值（笔记风格 / 截图 / 视频理解 / 评论弹幕 / 转写引擎 / 模型尺寸 / 笔记位置），**API key 不进 userConfig**（K1 决策，key 仍走 `! videonote providers set`）。
- **`marketplace.json` mcpServers 加 `env`**：`${user_config.*}` → `VIDEONOTE_*` / `TRANSCRIBER_TYPE` / `WHISPER_MODEL_SIZE` 注入 MCP server，作为「配置文件缺项时的兜底默认」。
- **`config.py` 新增占位符剔除 + env 解析助手**：`_purge_placeholder_env()` 在 `setup_environment()` 最前剔除 Claude Code 对「用户跳过未填项」透传的字面 `${user_config.x}`（防坏字符串当真实配置）；`env_or` / `env_bool` / `env_int` / `env_json_list` 供「配置文件优先、env 兜底」读取点解析。
- **`server.py` 默认值读取点加 env 兜底**：`generate_note` / `prepare_note_material` / `summarize_note` / `export_transcript` / 自动导出的 style / screenshot / video_understanding / video_interval / include_comments / comments_limit / default_export_formats 全部按「配置文件优先、env 兜底」读取（与 transcriber 现有模式一致）。
- **新插件命令 `/videonote-setup`**（`commands/videonote-setup.md`）：装完配置的显式入口 —— 体检 → 引导填 key → 转写模型下载 → 展示默认值 → B站扫码 → 数据管理。
- **SKILL / reference/tools.md / README（中英）/ docs/04 同步**：凭证命令改为「本会话 `!` 前缀」引导（`! videonote providers set` 隐藏输入、值不过对话；`! videonote login bilibili` 二维码渲染进会话终端）；全自动模式默认来源补 userConfig。
- **install.sh 修混合安装冲突**：旧版同时做用户级 `claude mcp add videonote`（env 为空）和 marketplace 插件安装，前者会遮蔽插件自带 MCP server 的 env —— 改为 marketplace 优先、仅失败时回退用户级 `claude mcp add` + 本地 Skill 链接；docs/04 加「混合安装注意」警示。
- **userConfig 说明补全**：`/plugin configure` 页**全部为键盘输入**（无下拉/开关，schema 无 enum）——布尔项输入 `true`/`false`、目录项输入绝对路径、字符串项直接输入英文 key；`plugin.json` 的 description 逐项写明可填值，README（中英）/ docs/04 补「插件默认值怎么填」说明。
- **防「装完没重启就配置」**：`/videonote-setup` 命令加**第 0 步「确认 MCP 工具已挂载」**——未挂载（`mcp__videonote__*` 不存在，通常是插件装完没重启会话）→ 立即停止并引导重启 / `/mcp` 排查 / `MCP_TIMEOUT` 重试，禁止 agent 用 CLI/读文件/猜数据目录代替 MCP 工具；SKILL 工作流第 1 步同步；docs/04 明确「重启前不要跑 /videonote-setup」。

## 维护（2026-08-06 · 发布 v0.1.4）

v0.1.3 → v0.1.4 的主要变更（稳定安装：`uvx --from git+https://github.com/HuangYincan/VideoNote-MCP@v0.1.4 videonote`）：

- **修复日志误落 CWD/logs**：`app/utils/logger.py` 日志目录改为首次 `get_logger()` 时延迟解析（不再在 import 时锁定），`videonote_mcp/cli.py` 的 `setup_environment()` 提前到 `provider_probe` import 之前——日志从 `~/logs`（CWD）回到数据目录 `~/.local/share/videonote-mcp/logs/`。

## 维护（2026-08-04 · 发布 v0.1.3）

v0.1.2 → v0.1.3 的主要变更（稳定安装：`uvx --from git+https://github.com/HuangYincan/VideoNote-MCP@v0.1.3 videonote`）：

- **context 轻量化**：`get_task_status` / `wait_for_note` 默认返回轻量结果（markdown/note_dir/title，不再把完整转写灌回 context）；新增 `get_task_transcript(task_id, segment_range)` 按需取转写（支持按段切片，长视频分段精修不撑爆 context）。
- **LaTeX 模板换源**：内置 LaTeX 模板换成 Gua927/Latex_Template 的 Math Note / English Article（去除 RUC 校徽水印，LPPL-1.3c 合规，新增 NOTICE.md + LICENSE）。
- **新增 typst 模板** `templates/typst/zju-lab/`：理工科笔记/实验报告/论文风，保留 ZJU 校徽/校名 logo（来自 Starlight0798/typst-zju-lab-template，MIT）。
- **文档**：README / README_EN / docs/04 / output-formats.md 同步新模板与用法；CHANGELOG 记录。

## 维护（2026-08-04 · 新增 typst 模板：zju-lab）

- **新增 typst 内置模板** `templates/typst/zju-lab/`：来自 [Starlight0798/typst-zju-lab-template](https://github.com/Starlight0798/typst-zju-lab-template)（MIT License）—— 理工科笔记 / 实验报告 / 论文风，含封面（课程/学院/姓名/学号/日期 + **保留 ZJU 校徽/校名 logo**）、目录、页眉页脚、两级标题、公式/图表编号、代码高亮、定理环境、参考文献。
- **用法**：`template.typ` / `imports.typ` / `img/` 与 `note.typ` 同目录，`#import "template.typ": project` + `#show: project.with(course: ..., watermark: "ZJU")`；依赖的 `@preview/*` 包由 typst 自动拉取；`typst compile note.typ note.pdf` 编译（可选，无 typst 则只交付 `.typ`）。
- **许可**：MIT 许可文本随模板保留（`LICENSE`），README 注明来源、ZJU logo 保留与适配其它学校方法。
- **文档同步**：`output-formats.md` typst 章节改写为 zju-lab 模板流程；README / README_EN / docs/04 提及 typst 内置模板；CHANGELOG 记录。

## 维护（2026-08-04 · LaTeX 模板换源：去除 RUC 水印）

- **LaTeX 导出模板更换**：内置模板从 4 个单文件风格（academic / lecture / meeting_minutes / minimal）换成 [Gua927/Latex_Template](https://github.com/Gua927/Latex_Template) 的两个子目录 —— `Math Note/`（数学/理工科笔记，`\documentclass{MathNote}`，中文版 `MathNoteCN`，含定理/引理/定义/推论/例题/命题/证明/注记环境）与 `English Article/`（英文文稿/演讲大纲，`\documentclass{article}` + 摘要/章节/多级列表/参考文献）。
- **去除 RUC 校徽水印**：删除两模板中 `\usepackage{background}` + `\backgroundsetup{...logo-RUC.png}` 的整页背景水印（`MathNote.cls` / `MathNoteCN.cls` / `English Article/main.tex`），并删除 `logo-RUC.png`；重编译 `main.pdf`、重新生成 README 预览图（image.png / image-1.png），产物均无水印。
- **LPPL-1.3c 合规**：模板头部加"改编自上游 + 修改说明"注释；新增 `templates/latex/NOTICE.md`（来源/修改内容/许可义务/变更日志）与 `LICENSE-LPPL-1.3c.txt`（许可原文）；模板 README 注明改编来源、修改点与上游链接，并声明由 VideoNote-MCP 维护、与上游作者无关。
- **文档同步**：`output-formats.md` LaTeX 章节改写为两模板流程（含 Math Note 需随带 `.cls`、连续编译两遍的说明）；README / README_EN / docs/04 模板名引用更新为 Math Note / English Article；CHANGELOG 记录。

## 维护（2026-08-04 · 发布 v0.1.2）

v0.1.1 → v0.1.2 的主要变更（详见下方各「维护」节点块；稳定安装：`uvx --from git+https://github.com/HuangYincan/VideoNote-MCP@v0.1.2 videonote`）：

- **品牌重命名**：BiliNote-Mcp → **VideoNote-Mcp**（Python 包 `videonote_mcp`、CLI `videonote`、Skill `skills/videonote`、环境变量 `VIDEONOTE_*`、数据目录 `~/.local/share/videonote-mcp`、GitHub 仓库 `HuangYincan/VideoNote-MCP`）。
- **数据层重构**：每任务一个文件夹 `note_results/{task_id}/`（`raw/` 下载物 + `gen/` 生成物隔离）；SQLite `video_tasks` 全局任务索引（title/status/summary/note_dir）+ 新工具 `list_tasks`；语义标题捕获；setup ④ 数据管理（列任务/清理单任务/全局清理）。
- **FunASR 中文引擎**：Paraformer-zh + VAD + 中文标点（可选重依赖，中文转写质量优于 faster-whisper）。
- **音频增强**：`merge_audio`（多文件合并 16kHz mono）、音频预处理（归一 + 超长分块）、`diarize_media` 说话人分离（pyannote 可选）、generic 下载器（yt-dlp 覆盖 1800+ 站点）。
- **多格式输出**：`export_transcript` 确定性导出 srt/vtt/json（不耗 LLM）+ setup 导出格式默认；LaTeX 模板资产 + output-formats reference（创意格式走 SKILL/Agent）；不支持的平台返回 `handoff:true` 由 Agent 接手。
- **流水线解耦**：独立步骤层 `app/services/pipeline.py` + 4 个新 MCP 工具（`fetch_subtitles` / `transcribe_media` / `extract_frames` / `summarize_note`）。
- **全量审计修复**：转写配置 / YouTube 字幕 / 截图 / 导出 / 路径安全等 28 文件。
- **文档**：README 中英模板化重构 + 头图定稿 + 真实端到端示例（`examples/note-generation-example/`）+ 数据目录路径统一 `~/.local/share/videonote-mcp`。

## 维护（2026-08-02 · 重命名 VideoNote-Mcp）

- **全面重命名**：项目从旧名更名为 **VideoNote-Mcp** —— Python 包 `videonote_mcp`、CLI 命令 `videonote`、Skill `skills/videonote`、环境变量 `VIDEONOTE_*`、数据目录 `~/.local/share/videonote-mcp`、数据库 `video_note.db`、GitHub 仓库 `HuangYincan/VideoNote-MCP`；旧命名体系（`*_mcp` / `-mcp` / `*_NOTE_*` 前缀等）全部替换为 `videonote*`。本条目为文档侧记录，代码侧重命名由并行工作完成。
- **README 模板化重构**：`README.md` / `README_EN.md` 中英按「流水线地图模板」重写 —— 顶部首图占位 + H1/tagline/语言切换 + 锚点 TOC；9 个流水线阶段（0 端到端 → 8 任务管理）各一节（职责段 + 工具表）；新增「流水线地图」总览表、最佳实践、贡献、致谢。
- **docs 归档**：安装（4 种方式）/ 配置 / 使用 / **环境变量表** / **更新** / **安全（API Key）** 等完整说明归档进 `docs/04-使用手册.md`，README 只保留概览与快速开始；`docs/02-架构设计.md` / `docs/03-预期效果.md` / `docs/00-文档索引.md` / `docs/01-目的与背景.md` 旧名引用全部清除并保持中立表述。
- **示例同步**：`examples/note-generation-example/README.md` 品牌、命令（`videonote`）、Skill 路径（`skills/videonote`）、仓库 URL（`HuangYincan/VideoNote-MCP`）同步更新。
- **Obsidian 宣传资料同步**：对外宣传文案中的旧名一并替换为 VideoNote-Mcp。

## 维护（2026-08-02 · 数据层重构：任务索引 + 语义标题 + raw/gen 隔离）

- **每任务一个文件夹（raw/gen 隔离）**：产物从扁平散落（`dl_{task_id}/`、`{task_id}.json`、`{task_id}_transcript.json` 等）重构为 `note_results/{task_id}/` 统一结构——`raw/`（下载媒体/字幕/封面）+ `gen/`（`transcript.json` / `note.md` / `Assets/` 截图 / `frames/` 帧 / 导出 srt·vtt·json）+ `status.json` / `result.json` / `manifest.json` 控制文件。note.py 落盘路径、server 读取点（`get_task_status`/`export_transcript`/`_run_note_task`/`_run_step_task`）、extract_frames save_dir、checkpoint 取舍全部适配。
- **全局任务索引（SQLite `video_tasks` 表扩展）**：加 `title/status/summary/note_dir` 列；`init_db` 用 `PRAGMA table_info` + `ALTER TABLE` 幂等迁移（兼容旧库）；DAO 重构（`insert_video_task` upsert、`update_task_status`、`list_tasks`、`delete_task`）；**修复 material 模式任务不写库的 bug**。
- **语义标题/简介**：`_save_metadata` 捕获 `_extract_note_title(markdown) or audio_meta.title` 作 title、转写前 200 字作 summary，写入全局索引；`get_task_status` result 补 `title`。
- **新 MCP 工具 `list_tasks()`**（工具 29 → **30**）：查全局索引返回 `[{task_id, title, status, summary, platform, created_at, note_dir}]`——Agent 据此枚举任务、按语义标题识别。
- **cleanup 适配新结构**：`task_manifest` 以任务文件夹为边界——`cleanup_note(include_note=False)` 删 `raw/` + `gen/` 内非笔记（保留 note.md + 控制文件），`include_note=True` 删整个任务夹 + 全局索引；`cleanup_all` 同步清空全局索引；新增 `record_task_meta`/`get_task_meta`。
- **setup ④ 数据管理**：向导加「④ 数据管理」——列任务（task_id | 标题 | 状态）、清理单任务（确认保留/连笔记）、全局清理；纯文本兜底同步。
- **测试**：`test_task_manifest`/`test_material_mode` 适配 task_dir 新结构；新增 `test_task_index`（迁移/DAO/list_tasks，隔离 DB）。全量回归绿（80 单测 + test_material_mode）。
- **文档**：docs/04（存储结构与清理 + 工具表）、README 中英（存储章节 + list_tasks 工具表）、SKILL reference/tools.md（任务索引与清理章节）、CHANGELOG 同步。
- **明确不做**：不迁移历史数据（旧扁平文件保留不读，`cleanup_all` 可清）；checkpoint 临时恢复文件暂留扁平层（成功即删，非最终产物）。

## 维护（2026-08-02 · FunASR 中文引擎）

- **FunASR Paraformer-zh 中文转写引擎**（可选重依赖）：新增 `app/transcriber/funasr_transcriber.py` —— `AutoModel(model="paraformer-zh", vad_model="fsmn-vad", punc_model="ct-punc")` 一个 pipeline 端到端输出**带标点**的中文文本 + VAD 段落时间轴（`sentence_info` 毫秒→秒映射为 `TranscriptSegment`）。中文质量优于 faster-whisper（Paraformer-zh WER ~8.4%）。**惰性加载**：模块顶层不 import funasr，未装时抛 RuntimeError 安装指引（复用 mlx/pyannote 可选依赖模式）。
- **注册与配置**：`transcriber_provider` 加 `FUNASR` 枚举 + 单例 + dispatch；`is_model_ready` 对 funasr 未装返回 `ready:false` + 安装指引（模型首次转写自动下载，无需预检模型文件）；pyproject 加 `funasr = ["funasr", "torch"]` extras。
- **CLI/setup 同步**：`videonote transcriber set funasr`、`_TRANSCRIBER_ENGINES` 加 funasr、InquirerPy 向导 + 纯文本兜底引擎列表 + 未装黄色警告 + 安装指引。
- **测试**：新增 `tests/test_funasr.py`（4 项：未装安装指引 / sentence_info 毫秒→秒映射 / 无句信息单段 / 空结果）。全量回归绿（73 单测 + test_material_mode）。
- **文档**：docs/04（转写引擎章节 + funasr 说明）、README 中英（命令 + 引擎列表）、SKILL reference/tools.md（set_transcriber("funasr") + 配置要点 + validate_url generic 更新）、CHANGELOG 同步。

## 维护（2026-08-02 · 音频能力扩展）

- **平台覆盖（generic 下载器）**：新增 `app/downloaders/generic_downloader.py` —— 用 yt-dlp 默认提取器（含 GenericIE 兜底）覆盖内置 5 平台之外的 **1800+ 站点**；`detect_platform` 未知 URL 返回 `"generic"`（不再 `"unsupported"`），`SUPPORT_PLATFORM_MAP` 加 `generic` 键，`validate_url` 对 generic 返回 `{supported:true, platform:"generic"}`。handoff 保留为 yt-dlp 也失败（登录墙/JS 渲染）时的兜底。清理 server.py 死代码 `_PLATFORM_HINTS`。
- **多文件合并**：新增 `app/services/merge.py` + MCP 工具 `merge_audio(files, out_dir?)` —— FFmpeg concat 把多段录音/会议分段/多个本地视频合并为 16kHz mono wav（自动统一转码），再转写/总结。工具 27 → **29**（+merge_audio +diarize_media）。
- **音频预处理**：新增 `app/transcriber/audio_preprocess.py`（`normalize_to_wav` 16kHz mono / `chunk_if_long` 超长分块 / `denoise` 可选 / `preprocess_pipeline`）；`pipeline.transcribe_audio` 插入预处理钩子（`enable_preprocess` 开启时归一+分块转写+时间偏移拼接，**默认关**、零硬依赖）；`transcriber_config_manager` 加 `enable_preprocess`/`diarization`/`diarization_speakers` 配置键。降噪（noisereduce）做成可选 extras，未装静默降级。
- **说话人分离（可选重依赖）**：新增 `app/services/diarization.py`（`diarize_audio` pyannote 3.x + `assign_speakers` 时间对齐）；`TranscriptSegment` 加 `speaker` 字段（默认 None 向后兼容）；MCP 工具 `diarize_media(audio_file, num_speakers?, hf_token?)`；pyproject 加 `diarization = [pyannote.audio, torch, torchaudio]` 与 `preprocess = [noisereduce, scipy]` 两个可选 extras。未装 pyannote / 缺 HF_TOKEN → RuntimeError 带安装指引（复用 mlx 模式）。
- **setup / CLI / health_check 同步**：`_wizard_transcriber` 加「音频预处理」「说话人分离」开关（pyannote 未装给黄色安装指引 + HF_TOKEN 询问）；`_setup_cli_fallback` 纯文本兜底同步；`videonote transcriber preprocess on/off`、`diarization on/off` 子命令；`set_transcriber` 透传新参数；`health_check` 增 `audio_enhance` 块（预处理/分离就绪 + noisereduce/pyannote 是否已装）。
- **测试**：新增 `tests/test_merge.py`（4 项）、`tests/test_audio_preprocess.py`（6 项）、`tests/test_diarization.py`（6 项）；`test_export.py` 平台断言更新为 generic。全量回归绿。
- **文档**：docs/04（工具表 + 音频增强章节 + 故障表）、README 中英（工具表 + 进阶音频增强）、SKILL reference（tools.md 音频增强章节 + 配置要点 + troubleshooting pyannote/generic 项）、CHANGELOG 同步。

## 维护（2026-08-02）

- **多格式输出层（解耦：MCP 机械格式 + SKILL 创意格式）**：
  - **新增 `videonote_mcp/export/` 包**（自有代码，仅确定性机械格式）：`srt.py` / `vtt.py` / `json.py` 纯渲染（时间轴换算，毫秒进位、`-->` 转义、空段兜底），`exporter.py` 落盘 `note_results/{task_id}/` 并记入 task manifest（可被 `cleanup_note` 清理）。
  - **新 MCP 工具 `export_transcript(task_id, formats?, out_dir?)`**（工具 26 → **27**）：读任务转写 → 导出 srt/vtt/json，**不耗 LLM**，同步返回 `{task_id, formats:{fmt:"file://路径"}}`。任务成功后若 setup ③ 配置了「导出格式默认」（`default_export_formats`），自动导出这些格式。
  - **新 CLI 子命令 `videonote export`**：`export list` / `export <task_id> --format srt,vtt,json [--out-dir]`；setup ③ 新增「导出格式默认」多选（checkbox，srt/vtt/json，清空 = 不自动导出）。
  - **创意格式走 SKILL + Agent**：思维导图（Mermaid）/闪卡/LaTeX/typst/**用户自定义模板**由 Agent 基于 MD 底稿生成，不新增 MCP 工具、不耗配置 provider（与 `agent_direct` 同哲学）。**新增 `skills/videonote/templates/latex/`** 4 个 LaTeX 风格模板资产（academic / lecture / meeting_minutes / minimal，frontmatter 元数据 + 占位符），用户选风格后 Agent 按模板生成 `.tex`（可选 `xelatex` 编译 PDF）；**新增 `skills/videonote/reference/output-formats.md`** 具体步骤；SKILL.md 加「🖨 输出格式」地图小节。
  - **平台接手（Agent 解析超范围链接）**：`pipeline.detect_platform` 未知 URL 返回 `"unsupported"`（不再 raise），新增 `pipeline.handoff_result()`；`validate_url` / `generate_note` / `prepare_note_material` 对不支持的平台返回结构化 `{supported:false, ok:false, handoff:true, hint}` —— Agent 读到 `handoff:true` 即用 WebFetch/浏览器/yt-dlp 通用模式接手解析，再以本地文件调用 `platform="local"`。SKILL 强制规则 6 / reference/troubleshooting 同步。
  - **文档**：docs/04（工具表 + 输出格式章节）、README（中英工具表 + 进阶输出格式章节）、CHANGELOG 同步；新增 `tests/test_export.py`（18 项：srt/vtt/json 渲染、exporter 落盘/manifest、detect_platform/handoff）。

## 维护（2026-08-01）

- **流水线模块解耦**：新增独立步骤层 `app/services/pipeline.py`（`fetch_subtitles` / `transcribe_audio` / `extract_frames` / `fetch_comments_danmaku` / `summarize_material` 五个无状态步骤函数），`NoteGenerator.generate()` 内部改为复用它们（`_get_transcript` / `_transcribe_audio` / `_fetch_comments_danmaku` / `_summarize_text` 改薄委托，行为不变）；新增 4 个独立 MCP 工具 —— `fetch_subtitles`（同步，只取字幕）、`transcribe_media`（异步，只做 ASR）、`extract_frames`（异步，本地 mp4 → 关键帧 file://）、`summarize_note`（异步，吃素材包做 LLM 总结）—— 只抓弹幕评论 / 只做语音识别 / 已有字幕+画面理解 / 已有 mp4 画面理解 等任意组合都可用（工具 22 → **26**）。新增 `tests/test_pipeline_steps.py`（14 项：字幕/转写/抽帧落盘/评论聚合/summarize 素材包，全 mock）。SKILL reference / README 中英 / CHANGELOG 同步。
- **README 结构调整**：「真实端到端使用示例」上移到「快速开始（TL;DR）」之后、安装之前（含三份成品笔记的直接链接 + 完整过程记录）；安装章节前新增「以下内容写给 Agent 看，人类可让 Agent 安装」说明；顺手修复「图片插入（便携笔记）」章节一处重复行。README 中英同步。
- **新增真实端到端使用示例 `examples/note-generation-example/`**：一次「3 个 B 站链接 + 输出目录」的极简 Prompt 自动生成三份精修笔记（参数确认 → 多视频并行 → 视频理解截图 → 弹幕/评论整合 → 基于字幕精修），附三份成品笔记（`note.md` 精修版 + `note_original.md` 原版 + `Assets/` 截图）与完整过程记录（`README.md`）。README 中英加「真实端到端使用示例」入口。
- **SKILL 全自动改为「列出完整参数待确认」**：任务开始问「全自动/手动」后，全自动不再静默套默认，而是**先用 setup 默认解析出本次任务将用的完整参数清单一次性列给用户确认**（生成方式/LLM 模型（或选 AGENT 直接生成 `agent_direct`）/ 风格 `default_style` / 视频理解默认 / 评论默认 / 截图默认 / **生成后是否 AGENT 后续优化**）；用户确认即生成，要改某项再以提问方式改，说「你定」用默认。「AGENT 直接生成」改为在**选 LLM 模型阶段**提供（默认用配置 LLM，可选 AGENT 直接生成，不走配置 LLM）。手动模式不变（逐个问）。SKILL.md / reference/tools.md / README（中英）/ docs/04 同步。
- **README 开发版「从 main 切到 dev」教程补全**：切 dev 的 MCP 命令前加 `claude mcp remove videonote`（若先前在 main，先移除插件默认 main MCP 再覆盖 dev，同名 `add @dev` 才生效）。README 中英 / docs/04 同步。
- **SKILL 双模式（全自动/手动）+ AGENT 直接生成**：
  - SKILL 强制规则新增第 0 条：任务开始**必须先问「全自动」还是「手动」** —— 全自动套用 setup 默认（默认模型 / `default_style` / 视频理解默认 / 评论默认 / 截图默认 / `agent_direct` 默认）不逐个问；手动逐个确认（现有流程）。「先确认参数」改为依模式而定（手动问 / 全自动用默认）。
  - 新增**「AGENT 直接生成」分支**（`agent_direct`，默认关）：`prepare_note_material(video_url, video_understanding?, video_interval?, include_comments?, comments_limit?)` 只跑下载→转写→（可选）抽帧→（可选）评论、**不调用配置 LLM**；`get_task_status` 轮询到 SUCCESS 后读素材包（`transcript.full_text` / `frames` / `comments_danmaku`），**AGENT 自己写笔记**（多模态下 Read 看图、问风格、有评论/弹幕时加「观众观点」章节；转写过长按章节分段精修或让用户指定重点）。
  - 新 MCP 工具 `prepare_note_material`：返回 `{kind:"material", title, transcript:{language, full_text, segments}, frames:[file://...jpg], comments_danmaku, video_path, audio_path}`。
  - setup ③ 新增 `default_style`（默认 detailed）/ `default_screenshot`（默认关）/ `agent_direct`（默认关）默认；`generate_note` 不传 style/screenshot/video_understanding/include_comments 即套默认。
  - SKILL / `reference/tools.md` / README（中英）/ docs/04 同步：全自动/手动模式说明 + AGENT 直接生成流程 + `prepare_note_material` 工具参考。
- **新增清理功能（task manifest + 三个 MCP 工具）**：
  - **可追踪**：任务产生的文件路径（下载音频/转写/markdown/status/result JSON、`dl_{task_id}/`、视频、便携笔记目录）由流水线**尽力而为**记入 `note_results/{task_id}.manifest.json`（`app/utils/task_manifest.py` 的 `record_task_paths`/`get_task_paths`，原子写 tmp+replace，失败不阻断生成）。
  - **新 MCP 工具**：`get_task_files(task_id)`（先查后清：manifest 记录 + `{task_id}*` 前缀扫描真实文件）、`cleanup_note(task_id, include_note=False)`（按任务清中间产物，默认保留最终笔记，`include_note=True` 连笔记+manifest 一起删）、`cleanup_all(include_config=False, include_models=False)`（全局恢复出厂：清空 note_results/static/screenshots/logs，默认保留 config/ 与 models/）。
  - **安全**：只删 manifest 记录 / 明确前缀模式（`note_results/{task_id}`、`dl_{task_id}`）的文件，删除前 `resolve()` 校验在数据目录内（防路径穿越），失败逐条跳过并返回统计；数据库 `video_note.db` 不动。
  - 工具共 **22 个**（原 18 + `prepare_note_material` + 3 清理）。SKILL reference / README（中英）/ docs/04 增补「清理与存储」章节与工具参考；新增 `tests/test_task_manifest.py`（9 项：record/dedup、先查后清、按任务清理保留/连删笔记、路径穿越拒绝、全局清理保留/清 config）。
- **README/docs 增补「开发版（dev 分支尝鲜）」**：dev 版安装（MCP `@dev` 覆盖 + marketplace 指 dev）与 main↔dev 切换/恢复命令、CLI 用 dev、共用数据目录等注意事项。README 中英 / docs/04 同步。
- **修「第二个工具调用挂起」（stderr 管道死锁）+ 并发门禁放宽 + subagent 编排**：
  - **根因**：后台任务大量日志/vendored print 写 stderr，Claude Code 客户端未及时排空 → stderr 管道（~64KB）塞满 → 服务器 logging 持锁阻塞 → 事件循环停 → 后续调用挂起。**修复**：MCP server 启动早期把 stderr 重定向到 `data/logs/mcp_stderr.log`（`os.dup2` + `sys.stderr`），协议只用 stdin/stdout，stderr 进文件不影响；实测修复后 stderr 未排空时第二个调用 0.0s 返回。
  - **并发门禁放宽**：从「有进行中任务就拒绝（强制串行）」改为「最多 `VIDEONOTE_MAX_WORKERS`（默认 3）个进行中任务，超出拒绝」—— 允许 subagent 并行提交多视频。
  - **SKILL**：多视频 → 主 agent 对每个视频起一个 subagent（各自 generate_note + 轮询 + 汇报），主 agent 汇总；主 agent 自己不在同一回合连续调用多个 generate_note。
  - README（中英）/ docs/04 / reference 同步。
- **修 MCP 在笔记目录泄漏 config/logs**：三个 CWD 相对路径的创建者 —— ① `server.py` 的 `app.*` 导入在 `setup_environment()` 之前（logger 用 `./logs`）；② `ProxyConfigManager` 硬编码 `config/proxy.json`；③ `WhisperModelRegistry` 硬编码 `config/whisper_models.json`。全部改为尊重 `VIDEONOTE_CONFIG_DIR`/`VIDEONOTE_DATA_DIR`（`server.py` 导入顺序调整 + 两个 config 管理器默认路径改环境变量），任意 CWD 启动都不再在笔记目录/当前目录冒出空的 config/logs。
- **笔记文件夹结构（一篇一夹）+ 评论/弹幕可视化**：
  - 指定 `notes_dir` 时每篇笔记一个文件夹 `<notes_dir>/<笔记标题>/note.md`（标题取 LLM 生成的笔记 H1，回退视频标题；同名冲突加短 task_id 后缀）—— 多篇互不覆盖；`NoteResult.note_dir` 返回真实子文件夹，server 据此报告位置。
  - `include_comments=True` 时 prompt 强制笔记输出「观众观点」章节（总结弹幕/评论区反复出现的观点、补充、纠错；无可总结写「（无）」）—— 之前只是「仅供参考」喂 LLM，笔记里不可见。
  - README（中英）/ docs/04 / CHANGELOG 同步。
- **SKILL 重构（核心精简 + reference 文件夹）**：SKILL 过长导致 agent 注意力分散、跳过「必须先确认参数」。`skills/videonote/SKILL.md` 重写为「⚡ 强制规则（违反=任务失败，含必须先确认参数）+ 紧凑工作流」；工具接口/配置挪到 `reference/tools.md`、故障排查/并发/B站细节挪到 `reference/troubleshooting.md`（agent 按需 Read）。强制「必须先问参数」放到正文最前。
- **MCP 取消任务 + 强制串行**：
  - 新增 `cancel_note(task_id)` 工具：取消进行中/排队任务（协作式 —— `threading.Event`，任务在各阶段边界 + LLM chunk 循环检查；排队任务可 `Future.cancel()` 释放 worker 槽）。`TaskStatus` 加 `CANCELLED`；`wait_for_note` 终止状态含 `CANCELLED`（不再空转超时）。
  - **`generate_note` 强制串行**：同一会话有进行中任务时**直接拒绝**新提交（并行提交多个 `generate_note` 会让 Claude Code 客户端挂起）—— 必须一次一个：提交 → 等到 SUCCESS/FAILED/CANCELLED → 再提交下一个；真正并行请开多个会话。
  - SKILL/README（中英）/docs/04 同步：串行 + cancel_note 说明。
  - 取消异常/助手独立到 `app/exceptions/task.py`（避免 note→gpt_factory→universal_gpt→note 循环导入）。

- **setup 向导 LLM 配置：连通性检测 + 默认模型**：
  - 供应商改为「管理」子菜单：✏ 编辑 key/base_url / 🔌 检测连接 → 列出可用模型 → 设默认 / ← 返回（选中供应商进入，非再点即编辑）。
  - 检测 = OpenAI 兼容 `GET /v1/models`（一次验证 key/base_url 并拿到模型列表，超时 15s）；`/v1/models` 不可用（部分中转站/自建网关）时降级「最小对话请求」chat 探测。
  - **默认模型**持久化到 `config/app_config.json`（`default_model:{provider_id}`，同时 dedup 写回 models 表）；`generate_note` **未指定 `model_name` 时优先用配置的默认模型**，再退 DB 第一条。
  - 新增非交互 `videonote providers test <id> [--default MODEL]`；`providers list` 显示 `默认=` 列。
  - 纯文本兜底向导（无 InquirerPy）同步支持「检测连接 + 选默认」。
  - 新增 `videonote_mcp/provider_probe.py`（`probe_models` / `probe_chat` 唯一 probe 源）；server 的 `_fetch_live_models` 改为委托它（Ollama 等无 key 供应商现在也能实时列模型）。
  - 坑位处理：选择项 name 不含 ANSI（原样显示）；探测用未掩码 key（`get_provider_by_id`）；子菜单左键只退一级；空 key 归一化只影响探测不影响生成。
  - README（配置①/`providers test`/速查表）、docs/04（子菜单 + 默认模型）、SKILL.md（默认模型一行）同步。
- **setup ③ 其他新增「视频理解默认」+ SKILL 强制问参数**：
  - setup ③ 可配**视频理解默认**（开/关 + 帧间隔秒数），持久化 `app_config.json`（`video_understanding` / `video_interval`）。
  - `generate_note` 的 `video_understanding` / `video_interval` 改为 `Optional`：**不传时**自动套用 setup 默认（默认关 / 0→6s）；**显式传入始终覆盖**（向后兼容）。
  - SKILL「确认参数」强化：**没有明确信息前必须问**用户 —— 是否启用视频理解 + 帧间隔秒数都要问；**即使配了默认，本次也要先问**，只有用户说「你定/用默认」才用默认值。
  - 纯文本兜底向导补「③ 其他（视频理解默认）」。
  - README / docs/04（③ 描述 + 视频理解章节）、SKILL.md 同步。
- **SKILL「后续优化」步骤**：生成成功后 agent **必须问用户**是否要根据已生成笔记 + 提取的字幕（`result.transcript` 完整转写）做后续优化（补齐细节/修正不一致/增强结构）；agent 侧精修、**不新增 MCP 工具**；转写过长时如实告知限制并按章节精修；不写回 `note_dir` 原始产物。
- **SKILL 强制问清单扩展 + `extras` 自定义风格**：
  - **笔记风格改为强制提问**：把**真实 9 种风格**（从 `app/gpt/prompt_builder.py` `note_styles` 核对）呈现给用户选 —— `minimal` 精简 / `detailed` 详细 / `academic` 学术 / `tutorial` 教程 / `xiaohongshu` 小红书 / `life_journal` 生活向 / `task_oriented` 任务导向 / `business` 商业风格 / `meeting_minutes` 会议纪要；没有明确信息前不得自行默认 `detailed`。
  - **支持自定义风格**：`generate_note` 新增 `extras` 参数（追加到 prompt 末尾的自定义指令，note.py 本已支持、之前未暴露）—— 用户自定义风格时把描述经 `extras` 传入。
  - **后续优化提前到步骤 4**（与模型/视频理解等并列强制问「生成后要不要基于字幕优化」），步骤 9 强化为「**必须处理，不能跳过**」（已答过则直接执行，没问过则呈现后必须补问）。
  - README / docs/04（工具参考补 `extras`）同步。
- **SKILL 并发流程修正（一次发一个，服务端并发）**：实测证明 MCP server 对并行 `generate_note` 全部 0.01s 返回（3 个并行毫秒级完成），**卡的是 Claude Code 客户端** —— 同一条消息塞多个并行 MCP 工具调用时，最后一个调用的响应收不到、任务也未提交（用户实测 3 集只提交成功 2 集）。修正：**一次发一个 `generate_note`**（拿 task_id 再发下一个），任务照常在服务端并发执行（`VIDEONOTE_MAX_WORKERS=3`）；多任务轮询用轻量 `get_task_status` 快照轮询，不用阻塞的 `wait_for_note`。提交前先告诉用户要依次提交哪些任务。README / docs/04 同步。
- **SKILL 后续优化强调「挖细节、讲透」**：优化执行改为以字幕/转写为权威源 —— **从里面挖出笔记没覆盖的细节、把每个要点展开讲透**（补充背景/原因/步骤/例子/关键数据与结论）；同时**保留原有的「补齐遗漏、修正不一致、增强结构」**三元组。
- **CI + 分支保护 + 版本发布**：
  - 新增 `.github/workflows/ci.yml`：push `main`/`dev` 或 PR 时跑冒烟（`uv sync` + server import + MCP tools/list + CLI），防止坏 commit 上线（`uvx --from git+` 安装直接拉 main，CI 是门禁）。
  - 新增 `.github/workflows/release.yml`：push `v*` tag 自动建 GitHub Release（**tag 驱动发布**）。
  - 新增 `dev` 分支：日常开发走 dev（功能分支 → PR → dev），dev 稳定后 PR → main 发布。
  - `main` 分支保护：要求 PR + CI 绿 + 1 个 review，直接 push 被拒 → **main 永远可用**。
  - 发布 `v0.1.0`（首个稳定版；稳定安装：`uvx --from git+https://github.com/HuangYincan/VideoNote-MCP@v0.1.0 videonote`）。
- **「评论/弹幕整合」配套（setup CLI / SKILL / docs）**：
  - 契约：`generate_note` 新增 `include_comments`（是否整合弹幕+评论区观点）/ `comments_limit`（评论条数，默认 20）；`app_config` 新键 `include_comments`(bool, 默认 False) / `comments_limit`(int, 默认 20)；新增独立工具 `fetch_comments(video_url, limit=20)` / `fetch_danmaku(video_url)`（需 B 站 SESSDATA；抓取失败不阻断笔记）。
  - setup ③ 新增「评论/弹幕整合默认」（开/关 + 评论条数，`max(1,int)` 异常兜底 20），持久化 `app_config.json`；主菜单 ③ 文案、纯文本兜底向导同步补上。
  - SKILL「确认参数」新增**必须问**条目：是否整合弹幕、评论区观点 —— 默认否，要则问条数；需 SESSDATA，没配引导 `videonote login bilibili` 扫码；**即使 setup 配了默认本次也先问**，只有用户说「你定/用默认」才用默认值；配置要点 / 故障排查表补对应行。
  - README / README_EN / docs/04（③ 描述、新增「整合弹幕+评论区观点」章节、工具参考补 `fetch_comments`/`fetch_danmaku` 与 `include_comments`/`comments_limit` 参数）同步。

## 维护（2026-07-31）

- 修复用户侧 MCP 注册：`--from` 需带 `git+` 前缀（`git+https://...`），且用 `claude mcp add --scope user` 注册到用户级。
- **整体重构 README.md**：章节顺序（前提→安装→配置→使用→工具→更新→安全→Skill）、CLI 命令统一简写 + 定义等价形式、key 配置收敛到「对话外 CLI」与安全红线一致、去重、新增安装方式对比表。
- **docs/04-使用手册.md 对齐 README 口径**：key 一律 CLI（`providers set`）、工具参考补 `update_provider`（15 个）、CLI 简写定义、安装方式表格、配置顺序（setup 向导 → LLM → 转写 → Cookie）、Skill 更新命令。
- **视频理解（画面切片）**：
  - 修复 `video_understanding=True` 时 `grid_size` 缺省为空 tuple 导致「视频处理失败」——改为自动默认 `[3,3]`（`screenshot` 模式 `[2,2]`）。
  - README / docs/04 新增「视频理解」章节（`video_understanding` / `video_interval` / `grid_size` 用法、需多模态模型）；docs/04 工具参考补全这些参数；SKILL.md 工作流加「用户想看画面」时的 agent 指引。
- **用户可配置笔记参数 + 图片插入便携笔记（Assets）**：
  - `generate_note` 新增 `notes_dir` 参数（便携笔记位置）；解析优先级：`notes_dir` → `VIDEONOTE_NOTES_DIR` env → `note_results/{task_id}/`。
  - `note.py`：`_insert_screenshots` 支持 `assets_dir`（截图写进 `Assets/`、markdown 用相对引用 `![...](Assets/xxx.jpg)`）；`generate()` 截图模式下写 `note.md` 与 `Assets/` 同层。
  - `server.py`：任务结果返回 `note_dir`。
  - SKILL.md：工作流新增「确认参数」步骤 —— 用户没指定时询问 LLM 模型/转写/风格/是否视频理解/是否插图片+保存位置。
  - README / docs/04：新增「图片插入（便携笔记）」章节。
  - 已单测 `_insert_screenshots` Assets 布局（相对引用 + 图片落盘）。
- **`videonote transcriber` CLI**：终端直接管理语音转写引擎 —— `list` / `set <engine> [--size]` / `download <size>`（本地 whisper 模型下载）；README / docs/04 补命令行。
- README「更新」章节改为**分安装方式表格**，补上 `uv tool install` 装的 CLI 更新命令 `uv tool upgrade videonote`（实测保留 `--with mlx-whisper`）。
- 修复误导提示：`transcriber_config_manager.is_model_ready` 的「请先在设置页下载」改为「请先执行 `videonote transcriber download <size>`」。
- cli.py 本地 whisper 尺寸补上 `large-v3-turbo`（后端早已支持）；README / docs/04 明确转写引擎列表（含 mlx-whisper 仅 macOS）、设备说明（whisper 自动检测 CUDA、CLI download 用 cpu 只因下载不推理）。
- README / docs/04「前提」补：本地 whisper 下载、GPU 加速（NVIDIA 用 `--with torch` 走 CUDA、macOS 用 `mlx-whisper`）。
- **setup 交互升级**：改用 InquirerPy —— 方向键选择 + 高亮、主菜单随时切换、可返回上一步，做成**随时可反复进入修改的配置入口**（① LLM 供应商 ② 转写引擎 ③ 其他/Cookie/笔记位置）。新增 `_download_whisper` 助手（transcriber download 也复用）；无 InquirerPy 时回退纯文本向导；非 TTY 优雅退出。
- **setup UX 打磨**：① 每步清屏 + 彩色/加粗标题（不留历史信息）；② **左键 = 返回上一级**（所有 select/text/secret 绑定 interrupt）；③ 平台 Cookie 改为下拉选择（bilibili/youtube/douyin/kuaishou/其他 + 返回）；④ **默认笔记位置持久化**（`config/app_config.json`，`generate_note` 读取：notes_dir → app_config → env → 默认）；⑤ 本地模型下载流程更清晰（已下载则跳过、未下载才确认）。
- **修复向导崩溃**：InquirerPy 左键绑定写错（缺 `key` 字段 + 用了不存在的 `cancel` action）导致 `KeyError: 'key'` —— 改为 `{"interrupt": [{"key": "left"}]}`（interrupt 是已注册 action，与 Ctrl-C 同效），select/text/secret/confirm 构造验证通过。
- **修复 B 站下载失败**：`bilibili_dm_patch` 未透传 yt-dlp 2026.07.04 新增的 `fatal` 参数导致 `TypeError` —— 已透传，实测用户视频 playinfo 正常。
- **SKILL 确认参数强化**：① LLM 模型 `list_models` 后**列出让用户选**（不悄悄自定）；② 本地转写模型未就绪时**必须问用户**下载或切云端（不静默切换）；③ 故障排查补 B 站 `fatal`/playurl 412 处理。
- **setup 补 mlx-whisper 下载入口**：之前 `_wizard_transcriber` 只在 fast-whisper 分支问下载，mlx 漏了；现本地引擎（fast-whisper/mlx）都检查已下载并询问。`videonote transcriber download` 新增 `--engine mlx-whisper`（macOS）。
- **setup 下载 UX**：① 确认下载后进入**专门「下载 X」界面**（进度条 + 完成停留，按回车返回，不再立刻跳回）；② 下载改用 `snapshot_download` + 自定义 tqdm 进度条（已验证 faster-whisper 能从同一缓存加载）；③ 修「当前尺寸」显示位置（只在当前引擎上显示，不再误标到其它引擎）。
- **修两处向导问题**：① InquirerPy 选择项 `name` 里嵌 ANSI 转义码会原样显示（`^[[1;32m...`）—— 改为纯文本标记；② mlx-whisper 未安装时给出明确指引（`--with mlx-whisper` 装法）而非 `No module named 'mlx_whisper'`（向导检测 mlx 可用性 + `_download_mlx_model` 抛清晰错误）。
- **向导 mlx 缺失不再卡住**：选 mlx-whisper 但环境没装时，显示指引后**主动问「改用 fast-whisper？」**（默认是），确认即切换并继续下载流程，不再「选完引擎没反应」。
- **CLI 参数分发更严**：`videonote` 收到未知参数（如 `--with` 放错位置）时**报错 + 用法提示**，不再静默启动 MCP server；只有**无参数**时才是 MCP server 模式（stdio 客户端启动）。
- **修向导选 mlx 后卡死**：mlx 路径会 `import mlx_whisper_transcriber` → `import mlx_whisper`（加载 MLX 框架很重、可能卡顿）。改为轻量：`check_mlx_whisper_model_exists` 用内联 repo 映射（不 import mlx_whisper，实测 0ms），mlx 可用性用 `find_spec` 判断；加「检查模型状态…」提示。
- **修 mlx 下载失败（numba 循环导入）**：`_download_mlx_model` 之前 import `mlx_whisper_transcriber`（其依赖链 numba 等有循环导入风险）。下载其实只需 `huggingface_hub.snapshot_download` —— 改为用内联 `MLX_REPO_MAP`，纯 HF 下载，不碰 mlx_whisper。
- **`notes_dir` 现在总是写 note.md**：之前只有截图模式才写便携笔记，用户指定 `notes_dir` 却不插图片时笔记不会写入该目录（agent 只能手动提取）。现在指定 `notes_dir`（或截图模式）都会把 `note.md` 写到目标目录，且 `result.note_dir` 总会返回（`_run_note_task` 按 notes_dir → 截图 顺序判断）。SKILL/README 同步。
- **B 站 AI 字幕说明 + 提示**：功能已实现（API 直拉支持 `ai_type`、yt-dlp 兜底 `writeautomaticsub`），但 B 站 AI 字幕需 **SESSDATA cookie**；无 cookie 时 API 返回空列表 → 只能走语音识别。`raw_info.subtitles={}` 只反映手动 CC（AI 字幕在 automatic_captions）。给 `download_subtitles`/`fetch_subtitles` 加了「配置 SESSDATA 即可用 AI 字幕跳过转写」的日志提示；SKILL 故障排查补对应项。
- **B 站扫码登录 `videonote login bilibili`**：终端渲染 ASCII 二维码（qrcode 库）→ 用户 B 站 App 扫码 → 自动轮询 → 提取并保存 SESSDATA（`CookieConfigManager`）。setup 向导「③ 其他」加「B 站扫码登录」选项。SKILL：B 站视频优先 AI 字幕，引导用户扫码/手动；README/docs 补命令与说明。已验证二维码渲染 + SESSDATA 提取保存（mock 测试）。
- **修扫码登录两处**：① 状态码搞反 —— B 站 `86101` 是**未扫码**（安静等待）、`86090` 才是已扫码待确认；② 成功 URL 可能是 **crossDomain ticket**（不带 SESSDATA query）—— 改为用 session 跟随重定向、从 Set-Cookie 提取 SESSDATA。均已 mock 验证。
- **修 SESSDATA 多条 cookie 冲突**：跟随 crossDomain URL 时 B 站会给不同 domain/path 设多条同名 SESSDATA，`requests.cookies.get()` 抛 `CookieConflictError` —— 改为手动遍历取第一条（mock 验证多 cookie 场景）。
- **扫码登录成功/过期后暂留**：成功保存或二维码过期后显示结果并「（按回车返回）」，不再立刻跳回上级菜单（与下载流程一致）。
- **模型管理 UX**：本地模型「已下载」和「下载完成」两种情况都**暂留**，显示模型位置 + 询问是否卸载（新增 `_show_uninstall_option` 助手、`_model_dir` 定位目录），不再一闪而过。
- **并发/多会话说明**：README 新增「环境变量（可选）」表（含 `VIDEONOTE_MAX_WORKERS`）与「多会话并行」说明；SKILL 新增「并发与多会话」章节（任务按 task_id 隔离、每会话默认 3 并发、资源注意）。
- **修 `ready: true` 误报**：`is_model_ready` 只查模型文件、没查环境是否装了对应包（mlx_whisper 可选）→ 文件在但包没装时误报就绪、任务才失败。现在用 `importlib.util.find_spec`（轻量、不 import）检查包可用性，mlx 缺包时 `ready=false` + 清晰原因；`transcriber_provider` 的误导文案（指向不存在的设置页）也改成 CLI 指引。
- **README 快速开始**：方式一下补「插件默认 MCP 不含 mlx-whisper」说明 + 手动覆盖命令（`claude mcp add videonote -- uvx --from ... --with mlx-whisper ...`）及冲突处理（`claude mcp remove` 或改用 `~/.local/bin/videonote`）。
- **修「笔记生成但任务 FAILED」**：`note.py` 的 `_note_dir` 未初始化 —— 未插图片且未指定 `notes_dir` 时，`if _note_dir is not None` 引用未赋值变量 → UnboundLocalError → 生成产物已落盘但任务标记 FAILED。补 `_note_dir = None` 初始化。

## 发布后维护（2026-07-31）

- 首次推送到 GitHub（`HuangYincan/VideoNote-MCP`，PUBLIC）。
- README 补全「一键安装」：仓库地址、clone 步骤、`install.sh` 等价手动步骤。
- **修复打包 bug**：`.gitignore` 的 `models/`/`data/` 无锚点规则误伤 `app/models/`、`app/db/models/`（wheel 缺失，仅本地 editable 安装可用）→ 改为根锚定 `/models/` `/data/`；`pyproject` 加 `requires-python <3.14` 上界（av/faster-whisper 无 3.14 wheel）、wheel 改用 `include` glob。
- 支持 **`uvx --from git+URL` 一键安装**：`claude mcp add videonote -- uvx --from git+https://github.com/HuangYincan/VideoNote-MCP videonote`（已验证，14 个工具全部可用）。
- README 增加「方式一：Claude 命令一行安装」。
- **修复安装后的数据目录 bug**：`videonote_mcp/config.py` 区分「源码 checkout（用仓库 data/）」「已安装包（用 `~/.local/share/videonote-mcp`，不写 site-packages）」；`path_helper.py` 的 `get_data_dir/get_model_dir/get_app_dir` 尊重 `VIDEONOTE_DATA_DIR/VIDEONOTE_MODEL_DIR` 环境变量，并修复上游 `get_data_dir` 返回 `data/data` 的 bug。
- **安装方式定稿**（实测耗时对比）：`uvx`（缓存命中 ~8s、新版 commit ~20s）**自动更新，推荐**；`uv tool install`（~1s 直接启动）固定版本、启动最快。README 以 `uvx` 为方式一。
- README 补充「使用说明」（agent 工作流 + 配置速查）与「Skill」章节（安装、触发方式）。
- **新增 plugin marketplace**：`.claude-plugin/marketplace.json`（Skill + MCP server 一起分发）。安装一条命令：
  `claude plugin marketplace add HuangYincan/VideoNote-MCP && claude plugin install videonote@videonote`。
  - Skill 移到 marketplace 规范路径 `skills/videonote/SKILL.md`；
  - `plugin.json` 故意不写 version → 每次 commit 即新版本（自动更新）；
  - `install.sh` 改用 marketplace 优先、本地链接兜底；
  - `.claude/settings.json` 加入 gitignore（机器本地插件状态不入库）。
  - 修复：仓库根 `.mcp.json` 与 marketplace 的 mcpServers 声明冲突（插件安装时会加载插件根的 `.mcp.json`，注册出错误的 `uv run` server）→ 移到 `examples/mcp.example.json` 作为手动示例。
- **内置供应商预置 + update_provider 工具**：空库启动自动 seed 7 个内置供应商（openai/deepseek/qwen/groq/ollama…，固定 id + 正确 base_url + 空 key），`update_provider(provider_id, api_key)` 填 key；groq 转写器按 id='groq' 找供应商，因此现在可直接用。工具增至 **15 个**。复制 `app/db/builtin_providers.json`（wheel 已确认包含）。
- README 新增「配置示例」：例一 LLM 供应商配置（update_provider + add_model），例二转写引擎切换（本地 whisper / 云端 groq）；docs/04 与 SKILL.md 同步更新。
- **安全修复**：
  1. `get_all_providers_safe` 上游 bug —— 误用 `serialize_provider`（非 safe）导致 `list_providers` 返回完整 api_key → 改为 `serialize_provider_safe`（掩码）。
  2. `update_provider` 日志打印 `filtered_data` 会带 api_key → 打码。
- README 增补：中转站/自建网关配置示例、「没有 LLM key」指南（Ollama 本地免费 / 免费额度注册）、「安全说明」章节（key 存本地 gitignored DB、MCP 响应掩码、明文存储提醒）。
- SKILL.md：前提补充「用户没有 key 优先用 Ollama」的 agent 处理路径。
- **API key 安全通道（对话外）**：新增 `videonote providers` CLI 子命令（`list` / `set` / `add`），用户在终端直接写 key，**key 不经过 agent 对话**（对话会发送到 agent 的 LLM 上游）。README 安全说明改为「别在对话里发 key」指引；SKILL.md 加安全红线（让用户用终端 CLI 填 key）。
- 修复：`builtins.print` 重定向挪到 `import app.*` 之前（douyin_downloader 等模块导入时打印会污染 CLI stdout / MCP stdio）。
- README「更新」章节**修正**：MCP（uvx）确认为自动更新；Skill/插件**不会自动升级**，实测需 `claude plugin disable videonote@videonote` + `claude plugin install videonote@videonote`（`install` 单独执行会因「已安装」被跳过）。
- 前提补充：**uv 为必需**（一行安装命令）；无 uv 走方式四（install.sh 内置 pip 兜底）。
- CLI 命令补充 PATH 无关写法：有 uv 用 `uvx --from ... videonote providers ...`；无 uv 用 `<仓库>/.venv/bin/videonote providers ...`。
- install.sh：skill 安装仅在**有 uv** 时走 marketplace（插件内 MCP 走 uvx），无 uv 自动回退本地链接，避免注册出起不来的 MCP。
- **CLI 轻量化重构**：新增 `videonote_mcp/cli.py`（console script 改指 `cli:main`）。`videonote providers ...` 只导入 provider 相关模块（启动快、无下载器/转写器 import 噪音）；MCP 模式懒加载 `server.py`。修复 CLI 终端输出被导入噪音污染的问题。
- **交互式初始化向导**：新增 `videonote setup` —— 隐藏输入 LLM API key（选内置/中转站供应商）、选语音转写引擎（本地 whisper / groq / bcut / mlx）、选模型尺寸、可选立即下载 whisper 模型。`install.sh` 装完后在交互终端自动唤起。

## 节点 1：仓库脚手架（2026-07-31）

- 新建独立仓库 `VideoNote-Mcp`（git init，分支 main）。
- 初始化目录结构：`videonote_mcp/`（占位）、`app/`（待移植）、`docs/`、`.claude/skills/videonote/`（待建）、`data/`。
- 写入 `pyproject.toml`（基础依赖，待 Phase 5 定稿）、`.gitignore`、`.python-version`(3.12)、`.mcp.json` 示例、`README.md` 骨架、`VENDOR.md`（记录上游 commit `bebf2e8c`）。
- 文档：创建 `docs/00`~`docs/04` 全部中文文档骨架（目的、架构、预期效果、使用手册、索引）。

## 节点 2：核心代码移植（2026-07-31）

- 从上游流水线项目的 `backend/app/` 复制核心流水线模块到 `app/`：downloaders / transcriber / gpt(含 provider) / db(含 models) / models / enmus / exceptions / decorators / validators / services(去 chat/vector_store/model/model_fallback) / utils(去 response/export/minio/ppt) + 顶层 `events/`（转写后清理信号）。
- 应用外科手术改动剥离 FastAPI/Web：`__init__.py` 置空、`services/provider.py`（jsonable_encoder + kombu.uuid → stdlib）、`services/note.py`（删 HTTPException）、`services/transcriber_config_manager.py`（routers.config → 新增 `utils/model_status.py`）。
- 所有文件 `py_compile` 语法通过。
- 文档：更新 `docs/02-架构设计.md`（vendored 边界与改动）、`VENDOR.md`（模块清单 + 同步步骤）。

## 节点 3：MCP 服务（2026-07-31）

- 编写 `videonote_mcp/config.py`（环境/数据目录初始化，先于 `app.*` import）与 `videonote_mcp/server.py`（FastMCP，14 个工具 + 后台任务线程）。
- 补齐遗漏子包：`app/downloaders/douyin_helper/`（ABogus 签名）、`app/downloaders/kuaishou_helper/`；补依赖 `gmssl`、`blinker`。
- 文档：更新 `docs/02`（MCP 层设计与运行时约定）、`docs/04`（工具参考表）、`docs/03`（能力清单对齐）。

## 节点 4：Skill（2026-07-31）

- 编写 `.claude/skills/videonote/SKILL.md`（agent 工作流、安装、配置、故障排查）。
- 文档：更新 `docs/04`（Skill 章节与安装方式）。

## 节点 5：打包与安装（2026-07-31）

- 依据 vendored 模块实际 import 定稿 `pyproject.toml` 运行时依赖（裁剪自 backend/requirements.txt：去掉 FastAPI/uvicorn/chromadb/celery/导出栈等；补 gmssl、blinker、fastmcp）。
- 编写 `install.sh`（venv + 安装 + `claude mcp add` 注册 + 链接 skill）、`videonote` console script、`.mcp.json` 示例。
- 修复 MCP stdio 关键问题：`app/utils/logger.py` 控制台日志改走 **stderr**（stdout 必须只承载 JSON-RPC）；进程级把 vendored 代码里的裸 `print()` 重定向到 stderr。
- 修复 `list_models`/`generate_note` 对 `get_models_by_provider`（返回 dict）的字段访问。
- 文档：更新 `docs/04`（安装/注册/配置/故障排查全流程）、`docs/03`（验收标准收尾）。

## 节点 6：验证（2026-07-31）

- **安装**：`uv sync` 干净安装（Python 3.12），生成 `videonote` console script。
- **MCP stdio**：initialize 握手成功，`tools/list` 返回 14 个工具；日志全部走 stderr，不污染协议。
- **健康检查**：ffmpeg ok、db ok。
- **转写**：`download_transcriber_model("tiny")` 下载成功，whisper tiny 将测试语音正确识别为中文（语言=zh）。
- **端到端**：`generate_note(本地 wav)` 完整跑通 下载→转写→**LLM 步骤**，用假 key 在 SUMMARIZING 干净失败（401 鉴权错误）——证明流水线到 LLM 边界全部可用；因无真实 API key，最终 Markdown 生成未实跑（上游已验证代码）。
- **工具矩阵**：9 项检查全 PASS（health_check / validate_url×4 / set-get_transcriber / 14 工具 / tiny 已下载）。
- **遗留**：`local_downloader` 封面提取对纯音频文件非致命化（改进）；`list_models` 字段访问修复。
- 文档：核对 `docs/` 与实现一致。

## Wave F 批 22（2026-08-18 · 第 17 轮四维全库扫描 #133，743 tests）

- **A1 SSRF 覆盖不全修复**：显式 platform=bilibili/kuaishou/douyin 曾绕过 #132 A1（只覆盖 generic/youtube 下载器内部）——短链解析器 / inspect / generate_note / prepare_note_material / fetch_subtitles 五处入口补 `assert_public_http_url`。
- **B1 显式 provider_id 空 key 校验**（#52 只修默认分支）；**B2 inspect 认 file://**（全工具面最后一块）；**B3 summarize_note full_text-only 拒绝**（防 LLM 零素材凭空生成）；**B7 quality 先于 provider 校验**；**B8 batch max_entries=0 提交 0 条**。
- **测试基建修复**：test_url_safety 类名非 Test 前缀从未被 pytest 收集——#132 A1 的 21 个 SSRF 回归测试实际从未执行，重命名后 36 用例进套件。
- **C1 依赖修正**：FastMCP 由 mcp 包自带（mcp.server.fastmcp），直接依赖从未被 import 的独立 fastmcp 包 → 改声明 `mcp>=1.29.0`，lock -500 行；**C2 VENDOR.md 分叉清单同步**；**C3 action-gh-release v2→v3**。
- **743 passed + ruff F/I-clean**（691 → +52：+14 契约/批量 + 36 收集修复 + 2 batch）。

## Wave G 批 23（2026-08-18 · 死代码清理专项 #134，743→741 tests）

用户确认清理后的专项轮（承接批 22 审计结论）。

- **删除 2 个死模块**：`app/validators/` 整包（video_url_validator 全仓零引用）、`app/exceptions/biz_exception.py`（零引用死类）。
- **删除 ~15 个死函数**：whisper_models 自定义模型写 API ×6（读端保留，写端改手工编辑 `config/whisper_models.json`）、delete_note + delete_task_by_video 链、bilibili delete_video、get_all_models、get_enabled_providers、mark_downloading/get_error、preprocess_pipeline、get_app_dir、apply_to_env、OpenAI provider test_connection、abogus 4 个生成辅助、record_task_meta。
- **工具冗余结论**：无实质冗余（wait_for_note = deprecated compat、_stage_label = micro-tool），**39 工具名单不变**。
- **741 passed + ruff F/I-clean**（743 − 2：删 WhisperRegistryConcurrencyTest + test_record_meta_preserved；WhisperModelsAtomicWriteTest 重写为 WhisperCustomJsonReadTest 2→2 净 0）。

## Wave H 批 24（2026-08-19 · 工具面精简 #135，39→18 工具，741→662 tests）

用户发起（工具数质疑 → 确认删配置 CRUD + 步骤工具，只读合并）。

- **删 21 个工具**：写配置 13（provider/model/transcriber/cookie CRUD——MCP 面零写配置入口，凭证红线最彻底）、流水线步骤 6（端到端已含）、wait_for_note（SKILL 本已禁用）、_stage_label（降级内部 helper）。
- **新增 `get_config(provider_id?)`**：只读配置汇总 + 可选连通性探测（用已存 key，不接受 key 参数）。
- **连带**：步骤任务链 + `_coerce_transcript` + 7 死符号删除；`_index_step_task` 误删恢复。
- **测试**：−79 + 5（GetConfigTest）= **662 passed + ruff F/I-clean**。
- **文档全同步**：ci.yml 名单、SKILL、commands、docs/02/04/00、README 中英。

## Wave H 批 25（2026-08-19 · 工具聚合 #136，18→16 工具，662→661 tests）

用户持续目标（六维评估：行为/简洁性/完备性/参数/目的/使用指南）第二轮。

- **validate_url 并入 inspect_video**：inspect 已覆盖全部检查（SSRF/local/file:///平台识别），合并后一次调用 = 识别平台 + 检查链接 + 拆多集。
- **get_task_files 并入 cleanup_note(dry_run)**：「先查后清」两工具合一——dry_run=True 只列出不删。
- **参数策略 docstring**：generate_note / batch_generate_notes 引导「除 url 外全可选，套 setup 默认」。
- **661 passed + ruff F/I-clean**；SKILL/commands/docs/README 中英全同步。

## Wave H 批 26（2026-08-19 · cleanup_all dry_run 预览 #137，661→664 tests）

用户持续目标第三轮（行为维度）。

- **cleanup_all(dry_run=True)**：预览将清理/保留目录与运行中任务（would_clean/would_keep），不删任何东西——`include_config`/`include_models` 的不可逆风险先预览再执行。
- **664 passed + ruff F/I-clean**；tools.md / docs/04 / commands 同步「先 dry_run 再执行」引导。

## Wave I 批 27（2026-08-22 · 工具精简 16→10 #138，692→708 tests）

用户持续目标第四轮（工具精简：16 → 10 工具）。

- **四组合并 + 扩展**（commit e02296d）：`task` 收编 get_task_status / get_task_transcript / cancel_note；`cleanup` 收编 cleanup_note / cleanup_all；`process_media` 收编 export_transcript / merge_audio / diarize_media；`health_check` 扩展收编 preflight。
- **不丢功能**：分段转写 / dry_run 先查后清 / need_provider / hf_token 蜜罐 / 运行中拒绝全保留。
- **708 passed + ruff F/I-clean**（692 + 16：契约测试迁移 + 新增 test_138_batch.py 16 tests）；CI 名单 16 → 10。

## Wave I 批 28（2026-08-24 · #32 转写器实例绑定修复，708→709 tests）

用户报障 issue #32：无官方字幕、需走本地转写的视频 100% 失败。

- **删除 note.py 悬空 @staticmethod**（commit 75571cb）：#134 死代码清理删 `delete_note` 时残留装饰器行，注释不打断绑定 → `_init_transcriber` 被误绑为静态方法，`self._init_transcriber()` 抛 `missing 1 required positional argument: 'self'`（本地复现 + 红绿验证）。回归测试打桩 `get_transcriber` 而非 `_init_transcriber` 本身，强制走 914 行真实绑定路径，防止同类回归再漏网。
- **709 passed + ruff F/I-clean**（708 + 1）；docs/06 批 28 同步登记。

## Wave I 批 29（2026-08-24 · 第 18 轮专项扫描 #139，709→712 tests）

#32 修复后用户要求的专项全库扫描（#32 同族：装饰器/绑定回归）。

- **三代理 + 双确定性 AST 扫描**：装饰器↔def 注释/代码分割全库 **0 命中**（#32 为唯一一次，已修复未复现）；历史清理 commit（#134 / 第 11-16 轮）删除侧**零残留**；真正风险在防回归机制缺失——mock 整体打桩掩盖绑定漂移（`_get_downloader`/`_update_status`/GPT/Bcut/Douyin 等 10+ 兄弟方法原样保留 #32 掩盖模式）+ CI 无真实转写路径兜底。
- **批次 1 绑定守卫测试**（commit a3bcac4）：新增 `tests/test_binding_guard.py` 四守卫——装饰器间隔 / staticmethod 用 self / classmethod 缺 cls / 绑定敏感方法禁整体 mock；`_init_transcriber` 4 处整体 mock 迁移到 `get_transcriber` 层。
- **批次 2 死代码/死注释清理**（commit c62a5e8）：whisper 类内 `is_torch_installed` 死静态方法、`transcriber_provider._init_transcriber` 改名 `_get_or_build_transcriber`、异常类 `code` 注解 `ProviderErrorEnum→int`、三处死注释（provider.py 旧下标序列化 / abogus 注释参数 / kuaishou 注释硬编码 Cookie）。
- **712 passed + ruff F/I-clean**；docs/05 #139 登记；troubleshooting 补「任务 FAILED + Python 异常原文」症状条目（#32 用户侧表现无排障指引）。

## Wave I 批 30（2026-08-24 · 第 18 轮建议后续实施 #139 C1-C4，713→714 tests）

用户指示优化——第 18 轮登记的四项「建议后续」全部落地。

- **批次 4 mock 下沉**（commit 97ed5ef）：#32 掩盖模式从 10+ 兄弟方法清除——`_get_downloader`/`_update_status`（删 mock）/`_transcribe_audio`/UniversalGPT/Bcut/`CookieConfigManager.get` 全部下沉到依赖层打桩；守卫 5（`inspect.getattr_static` descriptor 断言）兜底保留方法级 mock 的 Douyin/VideoReader/`_load_checkpoint`/`__upload_part`。
- **批次 5 staticmethod 类名调用**（commit 87f1d6f）：11 组 16 处 `self.<staticmethod>()` 改类名调用（Kuaishou 测试 mock 升类级——类名调用下实例 mock 失效，测试变红恰好证明纪律生效）；守卫 6 AST 断言全库强制。
- **批次 6 真实转写集成冒烟**（commit 76dd7d3）：`tests/test_integration_transcribe.py` 全库第一条真实转写执行路径（引擎实例化+模型加载+推理，本地 fast-whisper small 验证通过）；`@pytest.mark.integration` 默认跳过，ci.yml `workflow_dispatch` 手动 job 触发。
- **714 passed + ruff F/I-clean**；docs/05 #139 C 组全部转 ✅。

## Wave I 批 31（2026-08-25 · 安全扫描收尾 #140，714→723 tests）

- **SSRF 逐跳校验（A1 高）**：#133 A1 只覆盖入口 URL + 首跳 DNS——重定向目标与 API 返回资源直连 URL 全裸奔。`url_safety` 新增 `PublicOnlySession`（重写 `Session.send`——requests `resolve_redirects` 经 `self.send` 发下一跳，重写即覆盖初始 URL + 全部 Location 跳点）+ `public_get/public_head`，接入短链解析（b23.tv / v.douyin.com）、快手 `get_photo_id`、抖音 `extract_video_id`、B 站字幕 `_fetch_body`；`stream_download` 入口校验平台 API 返回的 `photoUrl/url_list` 直连资源。yt-dlp 内部重定向维持已知边界（网络侧 egress 白名单/代理为完整方案）。
- **全局清理越界拒绝（A2 中）**：`cleanup_all_files` 的 config/models 目录经 `VIDEONOTE_CONFIG_DIR/VIDEONOTE_MODEL_DIR` 可指向数据根外或符号链接到外部——`_empty` 直接清空会误伤用户数据（config 含 key/cookie、models 重下成本高）。改为 `config_models_inside_data_root()` 复用 `_safe_resolve` 判定，越界拒绝清理并列入 `kept_outside`（与便携笔记副本同沙箱红线）；MCP cleanup dry_run 如实标注「将拒绝清理」。
- **依赖审计（A3 中）**：`cryptography 49.0.0`（PYSEC-2026-3552 / CVE-2026-69247）→ `>=50.0.0`（uv.lock 同步）；`lightning 2.6.5`（PYSEC-2026-3624 / CVE-2026-58659）出自可选 diarization 依赖链，无修复版本——pyproject 注记暂缓启用该 extra。
- **凭据展示脱敏（A4 低）**：`proxy set/list`（含环境变量代理）与 `providers list`/向导/`get_config` 的 base_url 统一过 `sanitize_url`——带 `user:pass@` 的 URL 不再把凭据打进终端/MCP 输出。
- **固定 tmp + 0644 收尾（A5 低）**：`_atomic_write_json`（server）/ `record_task_paths`（task_manifest）/ `_save_checkpoint`（universal_gpt）接入 `json_store._unique_tmp` + 创建即 0600——#133 A2 登记项落地。
- **工作区卫生（A6 低）**：`.gitignore` 增加 `/node_modules/` 与 `/scripts/`（本地安全扫描脚本从 auth.json 读 key 并经命令行传 token，进程列表可见，不入库）。
- 相关文件分叉登记进 `VENDOR.md` 冻结清单（common / url_parser / douyin_downloader / kuaishou_helper / bilibili_subtitle）。

## Wave I 批 32（2026-08-25 · 安全复扫收尾 #141，723→738 tests）

- **stream_download 逐跳校验（A1 高）**：#140 只校验入口 URL——复扫复现 `requests.get` 自动跟随把公网入口 302 到内网/云元数据（169.254.169.254）的第二跳实际发出。改为 `allow_redirects=False` + 手动 `_follow_redirects_public` 循环：每跳先 `assert_public_http_url` 再发出，跳数上限 10（超限 TooManyRedirects）。回归测试：私网跳点从头未发出 / 公网跳链照常 / 自跳转封顶。
- **cleanup_all 全部目标越界检查（A2 高）**：#140 只覆盖 config/models——复扫实测 data/note_cache 符号链接到外部时裸 `_empty` 会删外部目录内容；NOTE_OUTPUT_DIR/IMAGE_OUTPUT_DIR 指向外部同理。统一 `cleanup_targets_inside_data_root()`（note_results/static/screenshots/static/cover/covers/note_cache/config/models 全部），越界拒绝清理并列 kept_outside；MCP cleanup dry_run 全目标准确标注。conftest 的 NOTE_OUTPUT_DIR 改数据根内布局（与 setup_environment 同构）。
- **base_url 凭据与文件权限（A3 中）**：`_validate_base_url` 拒绝 user:pass@（明文落库面消除；鉴权走 api_key）；connect 事件 chmod SQLite 数据文件 0600（PRAGMA 前，-wal/-shm 继承）；`setup_environment` 数据目录创建即 0700。
- **加密回退明文状态暴露（A4 中）**：`crypto.encrypt_status()`（fernet / plaintext-fallback）+ health_check `encryption` 检查项——key 创建/加密失败回退明文时用户可见，不再误以为已加密。
- **BilibiliDownloader 入口 SSRF（B1 低）**：download()/download_video() 补 `assert_public_http_url`（与 generic/youtube 同款内部防线）。
- **B2 残余面**：lightning（PYSEC-2026-3624）无修复版本，pyproject 已注记暂缓 diarization extra——保持禁用直至上游修复。
- VENDOR.md 冻结清单新增 `app/db/engine.py`（0600 安全收紧）。

## Wave I 批 33（2026-08-25 · 安全扫描收尾 #142，738→771 tests）

- **MCP 本地文件/危险操作边界（A1，中高）**：新增 `VIDEONOTE_ALLOW_EXTERNAL_PATHS`（默认关）——`generate_note`/`prepare_note_material` 本地视频入口、`notes_dir`/`process_media` 的 `out_dir`/`files`/`audio_file` 落在数据目录外默认拒绝（报错指明放行方式；放行后回到「只告警」）；新增 `VIDEONOTE_ALLOW_DESTRUCTIVE_CLEANUP`（默认关）——`cleanup(include_config/include_models)` 拒绝执行（dry_run 标注「将拒绝清理」）；边界按 `resolve()` 判定（目录内软链外部同拒）；两开关进插件 userConfig（allow_external_paths / allow_destructive_cleanup）。原「只提示不拦截」（#45/#99）升级为默认拒绝、显式放行。
- **模型 revision 固定（A2，中）**：内置 15 个模型仓库钉 main commit（2026-08-25 逐仓库查询）；faster-whisper 走 `WhisperModel(revision=)`（pyproject 下限 `>=1.1.1` → `>=1.2.0`）、mlx 走 `snapshot_download(revision=)`；映射单一来源（mlx 归并 `model_status.py`、whisper 归并 `whisper_models.BUILTIN_WHISPER_REVISIONS`；自定义/直通不固定）。
- **弹幕 XML 安全解析（A3，中）**：B 站弹幕 XML 解析前拒绝 `<!DOCTYPE`/`<!ENTITY`（3.11–3.13 无 forbid_dtd 参数，预扫等价）+ 响应体积上限 20 MiB（decode 前检查）。
- **YouTube EJS 开关（A4，中低）**：`VIDEONOTE_YTDLP_EJS`（默认开——2026+ YouTube JS challenge 硬要求）控制 `remote_components` 远程脚本拉取；组件名不可经 env 注入。
- **MD5 FIPS 兼容（A6，低）**：帧去重 MD5 加 `usedforsecurity=False`。
- **文档**：docs/05 #142 条目、docs/06 登记、04 手册「本地文件与安全边界」章节 + 环境变量表、skills tools.md 同步、VENDOR.md 冻结清单（whisper/mlx_whisper_transcriber/model_status/youtube_downloader）、00 基线更新（771 tests）。

## 小宇宙官方文稿（2026-08-30 · 一等平台接入，771→802 tests）

- **平台识别**：`xiaoyuzhoufm.com` / `xiaoyuzhou.fm` 不再落入 generic，`detect_platform` 返回 `xiaoyuzhou`。
- **官方文稿优先**：`POST /v1/episode-transcript/get` + Android UA 拉签名 CDN；有文稿则跳过本地下载+ASR（长节目不再卡在 fast-whisper）。RSS 转载优先 `transcriptMediaId`。
- **登录态**：access token 约 2 小时过期，配 refresh token 后 401 自动续期并写回 `downloader.json`。凭证走 `videonote login xiaoyuzhou` / `cookie set`，不进 MCP 工具。
- **回退**：未登录或该期无文稿 → yt-dlp 下音频 + 本地 ASR（原 generic 行为）。
- **文档 / Skill / VENDOR** 同步；改 Skill 后需刷新插件。

## 小宇宙扫码登录（2026-08-30 · `login xiaoyuzhou` 默认扫码，802→805 tests）

- **默认扫码**：`videonote login xiaoyuzhou` 走官网统一登录 `web-api.xiaoyuzhoufm.com/v1/auth/qrcode/create` + `/login`（clientId `xyz-web`），终端 ASCII 二维码，小宇宙 App 扫确认后保存 x-jike token。
- **后备**：`--token` 仍可粘贴 access/refresh；非交互继续 `cookie set`。凭证不进 MCP / 不打印明文。
- **setup 向导**「小宇宙登录」改为扫码。
- Skill / 04 / troubleshooting 同步；改 Skill 后需刷新插件。

## 小红书原生支持（2026-08-31 · `login xiaohongshu` 默认扫码，805→841 tests）

- **一等平台**：`xiaohongshu.com` / `xhslink.com` / `rednote.com` 不再落入 generic；`detect_platform` 返回 `xiaohongshu`。
- **原生下载**：解析笔记页 `__INITIAL_STATE__` 取视频直链（与 yt-dlp XiaoHongShuIE 同源字段），图文笔记明确报错。无官方字幕，走本地/云端 ASR。
- **登录**：`videonote login xiaohongshu` 默认扫码（edith `qrcode/create` + `qrcode/status`）；`--cookie` 粘贴浏览器 Cookie。凭证走 CLI，不进 MCP。
- **inspect / 转写缓存**：`inspect_video` 原生解析单条笔记；`note_cache` 按笔记 id 命中。
- Skill / 04 / VENDOR 同步；改 Skill 后需刷新插件。

## 小红书扫码改走官网 Chrome（2026-08-31 · 修复 login 406）

- **原因**：edith `qrcode/create` 拒绝旧版 x-s，HTTP 406 `{"code":-1,"success":false}`。
- **修复**：`videonote login xiaohongshu` 用本机 Chrome/Edge 打开官网登录页（Playwright），拦截官方签名后的 create 响应，终端仍出 ASCII 码；无浏览器时回退直连接口并提示 `--cookie`。
- 登录探测改为 GET 首页，不再打会 406 的 edith `user/me`。

## Wave I 批 34（2026-09-01 · 第 19 轮全库扫描 #143，847→864 tests）

- **结果边界收紧**（commit `53e56e4`）：B 站 yt-dlp 的完整 `raw_info` 不再写入 `audio.json` 或经 MCP 任务结果返回；缓存序列化、任务结果写入和历史结果读取均采用安全白名单，保留流水线所需 tags 与公开元数据。
- **错误信息脱敏**（commit `b84f33d`）：统一清洗错误文本中的签名 URL query/fragment、Authorization、Cookie、token/signature，并移除任务主异常日志的原始 traceback，覆盖 status、inspect、batch 与主要下载器错误边界。
- **B 站请求重试**（commit `87a0857`）：官方字幕、元信息、弹幕/评论 GET 增加复用逐跳 SSRF 守卫的有限重试；连接/超时、429、5xx 才重试，带指数退避和总 deadline，4xx 不重试。
- **工程卫生**（commit `314bb5d`）：清理抖音正则及测试文档字符串的 invalid escape `SyntaxWarning`，并以 `-W error` 编译验证。
- **文档同步**：活跃文档统一到 10 工具与 864 测试基线；删除当前流程中的旧步骤工具/不存在的 `models` CLI/`include_transcript` 参数说明；历史档案不改写。
- **建议后续**：yt-dlp 内部 egress/重定向 SSRF、DNS fail-open 与 fake-IP 代理兼容策略、Docker/Actions/插件可变版本固定、`pyannote.audio` 版本上界，分别需部署策略、产品决策或兼容矩阵确认。
- **验证**：`864 passed, 1 skipped, 10 subtests passed`；Ruff F/I clean，`git diff --check` 通过。

## Wave J 批 35（2026-09-01 · 第 20 轮扫描 #144，864→876 tests）

- **小红书 host 钉死（A2/A3，中）**：Cookie 域与笔记页 URL 按精确 host 后缀匹配；显式 `platform=xiaohongshu` 不能把任意公网页当笔记解析。
- **扫码出站（A1/A4，中）**：Chrome 响应/二维码只认 `*.xiaohongshu.com` 或 `xhsdiscover://`；小宇宙扫码改 `PublicOnlySession`，二维码钉官方域；Playwright 启动 15s 超时，失败路径关闭浏览器。
- **MCP 输出（A5，中）**：`inspect_video` 小红书条目 URL 剥 query（`xsec_token`）；task 结果元数据白名单见 #143。
- **官方文稿失败（B1，高）**：已登录小宇宙时网络/HTTP/CDN 失败抛 `OfficialTranscriptFetchError`，不再静默整集 ASR；5xx/超时重试一次。
- **登录探测 / 取消 / 缓存（B2/B3/B5/B9）**：首页须有 userId；ffmpeg 转码响应 `cancel_event`；扫码成功只认 `code_status==2`；转写缓存命中时笔记页失败用 URL 存根。
- **MCP docstring（B6）**：补小宇宙/小红书与 CLI 登录提示。
- **验证**：合入 `dev` 后 `876 passed, 1 skipped, 10 subtests passed`；Ruff F/I clean。

## Wave K 批 36（2026-09-01 · 第 21 轮扫描 #145，876→902 tests）

- **出站 SSRF 收口（A1–A3，中）**：B 站扫码跟随只认官方域并走 `PublicOnlySession`；必剪分片 PUT、抖音详情 GET、快手首页/GraphQL 全部纳入逐跳公网校验。
- **MCP/磁盘边界（A4–A6）**：`audio.json` 封面 URL 剥签名 query；inspect 回传链接用 `public_replay_url`（保留 `v`/`p`，丢掉 token）；inspect 本地路径与 generate_note 同数据目录门禁。
- **正确性（B1 高 / B2–B4/B6 中）**：抖音 HEAD 失败不再丢掉已有 `/video/{id}`；供应商 DB 故障与任务索引失败显式报错；Whisper 非 cache 错误不立刻重下。
- **工程卫生（C1/C3/C5/C6）**：删除 #144 暂缓的四个零引用符号；YouTube 字幕 HTTP 默认 5s/20s 超时；`app.log` 轮转；faster-whisper 惰性 import。
- **建议后续**：CLI export 外部目录、下载状态写 API 死代码、FastMCP 同步工具占事件循环、mlx 分块重复加载。
- **验证**：`902 passed, 1 skipped, 10 subtests passed`；Ruff F/I clean（commit `ba4a7dd`）。

## Wave L 批 37（2026-09-01 · 第 22 轮重试扫描 #146，902→906 tests）

- **转写器缓存恢复（B1）**：模型重建先构造新实例，成功后才关闭并替换旧实例；新模型加载失败时保留旧实例，避免缓存留下 `model=None` 的失效对象。
- **后台任务登记竞态（B2）**：`generate_note` 与 `prepare_note_material` 在 `_tasks_lock` 内完成取消事件登记、线程池提交和 Future 登记；极快 worker 不再与提交线程竞态留下注册表残骸。
- **终态状态可观测性（B3）**：终态 `status.json` 损坏且无内存快照时返回 `UNKNOWN`，不再伪造 `PENDING` 让 Agent 无限轮询。
- **batch 边界（B4）**：单集退化路径遵守 `max_entries=0`，只完成解析并返回 `submitted=0`，不再绕过批量上限提交任务。
- **建议后续**：A1 DNS rebinding 解析—连接 TOCTOU 仍需连接器/部署 egress 策略与 fake-IP 代理兼容矩阵确认。
- **验证**：`906 passed, 1 skipped, 10 subtests passed`；Ruff F/I clean（commit `1a31169`）。

## Wave M 批 38（2026-09-01 · 开放项收口 #147，906→920 tests）

- **DNS 钉死（A1，高）**：`pin_public_host` 在连接前重新解析并把本线程 `getaddrinfo` 钉到已校验公网 IP；`PublicOnlySession` 与 `stream_download` 每跳使用，堵住 DNS rebinding TOCTOU；fake-IP 代理段语义不变。
- **取消与清理（B4/B5）**：diarize 的 `normalize_to_wav` 失败也会清旁边的 `_16k.wav`；local/kuaishou ffmpeg 改为可取消的 Popen 轮询。
- **错误可见（B6/C2）**：Provider DAO 写失败不再假成功；CLI 模型下载接线进程内 downloading 态；删除零引用 `delete_model` / `TaskStatus.description` / `GPT.list_models`。
- **mlx（C7）**：依赖上游 `ModelHolder` 按 path 缓存；`close()` 释放匹配的驻留权重。
- **建议后续**：FastMCP 同步工具占事件循环、CLI export 外部目录、#143 部署侧 SSRF/版本钉死。
- **验证**：`920 passed, 1 skipped, 10 subtests passed`；Ruff F/I clean（commit `affae86`）。

## Wave N 批 39（2026-09-01 · 第 23 轮全库代码审查与修复 #148，920→948 tests）

- **任务持久化一致性**：SUCCESS 发布顺序固定为 `result.json → manifest → SUCCESS`；严格持久化失败转 FAILED；自动导出产物纳入最终 manifest。
- **并发与取消**：普通任务 admission、线程池提交、Future/Event 登记在同一锁内；提交失败回滚；取消贯穿字幕/转写/下载；batch 单次最多 50 条并由线程池排队。
- **数据层**：SQLite 每连接开启外键；旧 `models.provider_id` schema 迁移为字符串外键并保留孤儿模型；DAO rollback/re-raise；Provider 加密失败整笔回滚。
- **媒体与安全**：ffmpeg 音频抽取采用临时文件+原子替换；Fernet 加密 fail-closed；manifest strict 回读；ffprobe 有 120 秒 timeout 并校验非法时长。
- **报告与文档**：新增 `docs/07-全库代码审查报告.md`，同步 `docs/00`、`docs/04`、Skill、`VENDOR.md` 与历史档案。
- **开放 P2**：yt-dlp 内部 egress SSRF、manifest 清理 TOCTOU、stderr 日志路径安全仍需部署/网络策略或平台原语支持；本批不虚报为已解决。
- **验证**：`948 passed, 1 skipped, 10 subtests passed`；Ruff F/I clean；`git diff --check` 通过；实现已合入 `8b0aed8`，文档同步随后提交。

## Wave O 批 40（2026-09-03 · #149 流水线协作式取消、生命周期与迁移边界）

- **协作式取消**：取消事件贯穿平台字幕、下载、ASR、音频预处理、ffmpeg、VideoReader 抽帧、说话人分离和笔记后处理；可控 ffmpeg/流式下载子进程会 terminate/kill 收尾，`TaskCancelledError` 不再被 fallback 吞掉。第三方网络、模型推理或 SDK 阻塞调用不能被线程外硬中断；B 站弹幕/评论 helper 仍不接收 `cancel_event`。
- **任务生命周期**：普通任务 admission、reservation、submit、Future/Event 登记在同一锁内；batch 通过 thread-local bypass 不占普通 admission，由线程池排队。提交失败回滚任务目录、manifest、内存注册表和索引；清理失败以 `errors` / `manifest_error` / `index_error` / `cleanup_error` 诊断附加到原始异常，不覆盖根因。
- **同步媒体边界**：`process_media` 仍是同步工具，不登记任务注册表，没有可由 `task(action="cancel")` 控制的后台 task。
- **SQLite 与 DAO**：兼容迁移只在 SQLite 执行；缺失 `video_tasks` 表时迁移 helper 安全 no-op，迁移失败 re-raise；DAO insert/update/delete rollback 后 re-raise，完成阶段索引失败不能伪造 SUCCESS。
- **manifest 与 ffprobe**：manifest 模块级 RLock 只保护同进程读-改-写与删除，跨进程检查—删除 TOCTOU 仍为 P2；VideoReader 使用严格 120 秒 ffprobe，音频预处理探测失败则 best-effort 回退 1800 秒并记录 warning。
- **验证口径**：新增/更新 `tests/test_cancellation_pipeline.py`、`tests/test_149_migration.py` 及相关生命周期聚焦回归；#148 的全量 948 passed 为前序基线，本次文档回填不把未重跑的全量结果写成通过。
- **最终合并验证补充（2026-09-03）**：实现与文档最终落位 `dev`；全量 `pytest` 为 **963 passed, 1 skipped, 10 subtests passed**，Ruff F/I、`git diff --check`、import/CLI smoke 均通过。

## Wave 批 41（2026-09-04 · #150 本机 Agent 缓存治理与弹幕取消，commit `1eb6308`）

- **缓存**：`note_cache` 增加滑动 TTL（默认 30 天）与总量 LRU（默认 2048MB）；`0` 关闭对应限制。插件 userConfig 与 `get_config.note_cache` 暴露。
- **取消**：B 站弹幕/评论 helper 在请求边界检查 `cancel_event`，不再被 best-effort 异常处理吞掉取消。
- **导出**：CLI 缺省仍写任务 `gen/`，`--out-dir` 可指定桌面；MCP 导出仍受数据目录门禁。
- **明确不做**：yt-dlp 内部 SSRF、跨进程 manifest TOCTOU、stderr no-follow、batch 全局背压（本机 Agent 模型 / 已接受的产品语义）。
- **验证**：全量 `pytest` **973 passed, 1 skipped, 10 subtests passed**；Ruff F/I、`git diff --check` 通过。

## Wave 批 42（2026-09-04 · #151 Skill 默认当前 Agent 写笔记，commit `f027229`）

- **默认路径**：给链接 → `prepare_note_material` → 当前对话 Agent 读转写/帧写笔记。不需要配置 LLM key。
- **后备**：仅当 Agent 无法看图，或用户明确要求配置 LLM → `generate_note` / 合集 `batch_generate_notes`。
- **health_check**：`need_provider` 默认 False；合集预解析提示改为默认 prepare。
- **验证**：全量 `pytest` **981 passed, 1 skipped, 10 subtests passed**；Ruff F/I、`git diff --check` 通过。

## 抖音扫码登录（2026-09-09 · `login douyin` 默认扫码，981→1006 tests）

- **默认扫码**：`videonote login douyin` 走官网 SSO `sso.douyin.com/get_qrcode/` + `/check_qrconnect/`（aid `6383`），终端 ASCII 二维码，抖音 App 扫确认后跟随官方 `redirect_url` 收集 Cookie（需含 sessionid）写入 `downloader.json`。
- **安全**：二维码 URL 与登录回调只认 `douyin.com` / `snssdk.com`；出站走 `PublicOnlySession`；凭证不打印明文、不进 MCP。
- **后备**：`--cookie` 粘贴浏览器 Cookie；setup 向导「③ 其他」加「抖音扫码登录」。
- Skill / 04 / troubleshooting / VENDOR 同步；改 Skill 后需刷新插件。
- **验证**：全量 `pytest` **1006 passed, 1 skipped, 10 subtests passed**；Ruff F/I、`git diff --check` 通过。

## 抖音扫码改本机 Chrome（2026-09-10 · v0.1.27，直连 SSO 被风控成 HTML，1006→1019 tests）

- **原因**：`sso.douyin.com/get_qrcode/` 对 requests TLS/UA 返回 HTTP 200 `text/html` 风控页（`gfkadpd`），不是 JSON；CLI 误报「生成二维码失败: HTTP 200」。
- **修复**：`videonote login douyin` 默认用本机 Chrome/Edge 打开官网登录页，拦截 `passport/web/get_qrcode` + `check_qrconnect`（与小红书同款 Playwright）；终端仍出 ASCII 码。无浏览器时回退直连接口并提示 `--cookie`。二维码 URL 额外放行官方扫码页 `amemv.com` / `iesdouyin.com`；passport 状态 `new/scanned/confirmed/expired` 与旧数字码并存。
- Skill / 04 / troubleshooting / VENDOR 同步；改 Skill 后需刷新插件。
- **验证**：全量 `pytest` **1019 passed, 1 skipped, 10 subtests passed**；Ruff F/I、`git diff --check` 通过。

## 抖音扫码确认后 CLI 卡住（2026-09-10 · v0.1.28，1019→1024 tests）

- **原因**：官网 `get_qrcode` 带 `is_frontier` 时，「已扫码」仍走 HTTP，`confirmed` 可能只推 WebSocket；CLI 只拦 HTTP，就会一直停在「已扫码，请在手机上确认登录」。
- **修复**：用本机 Chrome 上下文主动短轮询 `check_qrconnect`（`is_frontier=0`），并收官方域 WebSocket JSON；扫码状态只前进不回退。passport 的 `4`/`refused` 视为过期（有 `redirect_url` 仍算成功）。
- **验证**：全量 `pytest` **1024 passed, 1 skipped, 10 subtests passed**；Ruff F/I 通过。


## 移除 Skills 分发（2026-09-10 发起，未发版）

- 删除原 `skills/`（含模板/参考文档）及 `/videonote-setup` 命令。按用户确认不保留备份分支，需要时从删除提交之前的 Git 历史恢复。
- 安装脚本改为直接注册 MCP，不再安装或链接 Skills；已有插件/同名 MCP 不自动覆盖。可选 Claude 插件仅保留 MCP 配置，打包及 Release 校验同步移除 Skills 依赖。
- MCP 10 工具保持不变；兼容字段 `health_check.skill_refresh` 返回空串，配置提示改为终端 CLI。中英文 README、MCP JSON 示例和使用/开发文档同步。
- **验证**：全量 **1033 passed, 1 skipped, 10 subtests passed**；Ruff F/I、shell 语法及 diff 检查通过；wheel/sdist 不含 Skills，官方 MCP SDK 对构建 wheel 的真实 stdio 握手、10 工具名单与 health_check 通过。没有发布新版本。


## 抖音扫码请求与登录生命周期修复（待发布，1024→1064 tests）

- **复现**：旧有 34 条抖音认证测试全通过，但新增首批 17 条时序回归全部失败；固定 90 次循环会在快速浏览器轮询时约 45 秒退出，慢请求又会超出承诺时长；确认后 Cookie 尚未落地便直接持久化，失败初始化/二维码渲染还会漏关会话。
- **请求实现**：官网实测 `get_qrcode` 是 GET、`check_qrconnect` 是带 token / `is_frontier=true` 的 POST 表单。删除「改写出码 URL，再用 APIRequestContext 发 GET」；观察并绑定当前二维码的实际请求，在网页内 fetch 相同方法/表单，移除旧 URL 签名并设置 `is_frontier=false`，保留官方 JS 和原生回调。继续支持实际观察到的旧 GET 轮询。
- **状态与有效期**：忽略无关响应和其他 token，错误响应不得触发成功，已确认状态不被晚到过期覆盖；页面自动换码后要求重试而非悄悄替换终端 token。按官网 `expire_time` 和单调时钟显示/限制剩余秒数（实测约 60 秒；缺省上限 180 秒），不按循环次数计时。
- **Cookie 与退出**：手机确认后先给官网回调 3 秒宽限，总计最多等待 15 秒落地主站可用 Cookie；优先读取最终 Cookie 而非早期快照；全生命周期 finally 关闭浏览器 / HTTP 后备会话，包含 Ctrl-C、出码失败和渲染失败。所有验证错误均显示警告，不再把 HTTP 500 等未知错误误报为成功。
- **验证**：全量 `pytest` **1064 passed, 1 skipped, 10 subtests passed**；Ruff F/I、`git diff --check` 通过。真实本机 Chrome 成功出码、浏览器内 POST 短轮询返回 HTTP 200 / `error_code=0`，并确认退出关闭浏览器、未保存凭证。**未进行真实手机扫码确认**；该段由延迟 Cookie / 回调的确定性回归覆盖，仍需用户本机完成最终验收。
- 手册、Skill 及其工具/排错参考同步；此节记录源码改动，不代表已经发布到 PyPI。安装版用户需在对应修复版发布后更新；更新 Skill 后刷新插件。


## 抖音扫码二次验证不可见、状态卡在已扫码（2026-09-10 · 待发布，1064→1074 tests）

- **人工复现**：手机确认成功后，网页登录页仍显示「身份验证」（短信/刷脸），主站没有 sessionid；脱敏诊断捕获 `check_qrconnect` 的 `error_code=2046`。不是单纯的 WebSocket/POST 轮询问题。
- **根因**：旧代码将所有非零错误码视为等待状态，丢失身份验证要求；浏览器以 headless 启动，用户看不到验证弹窗；CLI 只按二维码有效期计时，可能提前关闭验证窗口。
- **修复**：显示 Chrome/Edge/Chromium 窗口；2046 映射为独立二次验证状态。此时暂停后备请求，不跟随回调打断验证；即使原二维码过期/刷新、迟到 confirmed，也继续等待官方页面写入 Cookie。CLI 提示本人完成短信/刷脸并只延长一次、最多等待 5 分钟；关闭窗口可取消，直连回退遇验证则明确要求使用浏览器。
- **回归**：从人工诊断的脱敏状态构造实际调用链回放，先验证 2 项失败再修复。新增 10 项测试覆盖可见窗口、响应识别、超过二维码有效期后完成验证、confirmed 回调阶段触发验证、无 Cookie 不保存、关闭/超时及 HTTP 回退。
- **验证**：扫码相关 **84 passed**；全量 **1074 passed, 1 skipped, 10 subtests passed**；Ruff F/I 与 `git diff --check` 通过。完整短信/刷脸及成功落盘仍需本人在修复版完成，不把响应回放当作实机登录成功。
- **运行边界**：尚未发布或改动系统安装包；从仓库运行 `.venv/bin/python -m videonote_mcp.cli login douyin` 才能验证此次源码修改。凭证与验证码不得经 Agent 对话。


## 抖音浏览器已登录，附加校验却提示重扫（2026-09-10 · 待发布，1074→1091 tests）

- **用户现象**：二次验证已完成、浏览器已进入登录态，CLI 已保存 Cookie，却提示「登录态无效或未能确认，请重新扫码」。日志表明当前卡点已从扫码推进到登录后的独立 HTTP 校验；本次未获实际接口响应，不能据此断言已保存 Cookie 无效或一定可用。
- **确定性复现**：以合成的 HTML、空 JSON、异常状态回放真实 `CLI → DouyinBrowserQr.persist → verify_douyin_login` 路径；首批 4 项失败，扩展到 17 项时 12 失败 / 5 通过，证明未知校验结果被误报为登录失效。
- **修复**：区分「Cookie 已保存」「明确认证拒绝（401）」和「附加校验未能确认」。非 JSON、403/429、未知响应不再要求已登录用户重新扫码；保留 Cookie，可先尝试下载。不把普通 message=success 或错误响应里附带的账号字段当成认证成功。诊断只显示 HTTP 状态或短数字错误码，网络异常只记录类型，不回显响应正文或凭证。
- **验证**：新增 17 项回归全部通过；全量 **1091 passed, 1 skipped, 10 subtests passed**，Ruff F/I 与 `git diff --check` 通过。真实账号接口探测尚未执行，需用户明确授权后才能区分风控、响应兼容性与凭证问题；此轮修复的是已证实的误判，不冒充实机登录/下载验收成功。
- 手册、Skill、工具/排错参考及 VENDOR 同步；尚未发布。插件用户在对应版本发布后仍需刷新 Skill。

## 抖音同一视频多种链接归一（2026-09-10 · 待发布，1091→1099 tests）

- **现象**：同一条抖音视频常有 `/video/{id}`、精选页 `/jingxuan?modal_id={id}`、App 分享短链 `v.douyin.com/...` 三种形态。旧解析只认路径里的 `/video/(\\d+)`，精选页与「短链跳到精选页」提不出 aweme_id，转写缓存键变成 `douyin:None`，同一视频每次重下重转写。
- **修复**：`url_parser.extract_douyin_aweme_id` 统一提取 `modal_id` / `aweme_id` / `/video|note/{id}` / `iesdouyin.com/share/video`；短链只在本地解析不出 id 时才 HEAD。下载器与 `note_cache` 共用该解析。`detect_platform` 认 `iesdouyin.com`。
- **验证**：新增 8 项回归；全量 **1099 passed, 1 skipped, 10 subtests passed**；Ruff F/I 通过。未请求真实下载。


## 2026-09-10 — 修复抖音预检误走 yt-dlp（待发布）

- 用户报告扫码完成后，MCP 针对抖音长链、`modal_id` 精选页及 App 短链仍返回 `Fresh cookies (not necessarily logged in) are needed`。回归测试确认旧 `inspect_video` 不走原生下载器，即使原生元信息可用也会被 yt-dlp 失败阻断。
- `app/services/inspect.py` 新增抖音分支，复用 `DouyinDownloader.fetch_video_info` 的 Cookie/msToken/ABogus 路径；统一返回官方视频长链及秒级时长。缺详情、无效视频 ID、非视频条目保持失败；不回退到 yt-dlp，也不把未知响应一律解释为 Cookie 过期。
- `tests/test_douyin_inspect.py` 新增 35 项：三类输入、原生请求确实携带合成 Cookie 和签名、MCP 工具包装、元信息缺失/异常字段、原生错误透传、SSRF 入口守卫。初始 3 个核心用例复现原报错；修复后相关 46 项通过。官方 MCP SDK 的隔离 stdio 冒烟通过（10 工具、三种链接；HTTP 为合成响应，不是线上下载验收）。
- 排障核对发现源码数据目录有抖音 Cookie，但安装版默认目录无抖音 Cookie，客户端仍配置 uvx 安装版。手册和 Skill 补充版本/数据目录核对，避免让用户无效地反复扫码；未自动复制凭证、修改外部客户端配置或发布。
- 真实原生元信息探测停在 msToken 初始化的 TLS `ConnectError`，尚未发出视频详情请求；真实媒体下载和转写未验收。未把回归通过或浏览器已登录当作端到端成功。
- 验证：`pytest -q` → **1134 passed, 1 skipped, 10 subtests passed**；Ruff F/I 与 `git diff --check` 通过。


## 2026-09-10 — 抖音 msToken 初始化失败不再阻断详情请求（待发布）

- **实机定位**：在用户授权的只读范围内，仅向官方视频详情接口发送已保存的 Cookie，不跟随重定向、不下载媒体、不输出凭证。保留 ABogus 签名、将 msToken 留空，目标视频详情返回 HTTP 200、`status_code=0`、视频 ID 匹配。这证明先前 msToken 初始化的 TLS 错误不应直接阻断详情尝试，不能据此判定 Cookie 过期。
- **修复**：`DouyinDownloader.fetch_video_info` 捕获初始化器的预期 `ValueError`，在复查取消状态后保留 Cookie 与签名，以空 msToken 请求详情。成功取得的 token 保持原样；取消和非预期错误仍透传；初始化日志不回显异常原文，避免响应 token 泄露。详情失败仍失败，预检与下载入口共用该恢复行为。
- **确定性验证**：新增 `tests/test_douyin_mstoken_fallback.py`，初始核心 15 项中 10 失败 / 5 通过；修复后补齐下载入口与 MCP 包装，共 18 项通过，覆盖 TLS/HTTP/缺失与异常 token、有效 token、缓存、详情失败、取消及凭证不外泄。单测使用合成凭证和 HTTP，音频下载只做 mock，不是实机下载验收。
- **真实恢复分支验证**：重放先前初始化 TLS 失败（该步骤无网络），随后由修改后的生产代码发出真实签名详情请求，HTTP 200 / `status_code=0`，预检成功，目标时长 **579.22 秒**。未伪称完整实时 msToken 初始化、媒体下载或转写成功，也不以公开详情可访问证明账号身份校验成功。
- **全量**：`pytest -q` → **1152 passed, 1 skipped, 10 subtests passed**；Ruff F/I 与 `git diff --check` 通过。手册、Skill、排错参考、VENDOR 及活跃状态同步。未修改外部 Claude MCP 配置、复制 Cookie、发布或安装新版本；源码修复需要客户端改用源码及同一数据/配置目录后重启，发布后插件用户还需刷新 Skill。


## 2026-09-11 — 整合抖音修复、源码 MCP 配置与分支维护（未发版）

- **抖音登录**：二维码按官网剩余时间计时，绑定当前二维码的 GET/POST/WS 状态；手机确认后遇二次验证，保持可见浏览器并单独等待最多 5 分钟。取得主站 Cookie 后保存；附加 HTTP 校验无法确认时不再直接要求重扫。
- **抖音解析**：预检与下载复用原生 Cookie/msToken/ABogus 路径，避免旧版 yt-dlp `Fresh cookies` 误报。msToken 初始化预期失败时保留 Cookie 和签名继续尝试详情请求；短链、精选弹层和视频页共享 aweme_id 与转写缓存。元信息可访问不代表媒体下载或转写成功。
- **MCP 配置**：新增 `examples/mcp.source.example.json`，用 `uv --directory … run --frozen videonote` 固定源码入口；README 中英文版同时提供已发布包与源码 JSON。登录 CLI 必须与 MCP 使用相同源码及数据/配置目录，避免“扫码成功但另一实例仍无 Cookie”。不包含个人配置或凭证。
- **文档与分发**：保留 MCP-only 主线，不恢复 Skills/commands；同步使用手册、工具描述、架构文档、文档索引、VENDOR 和可编辑架构图，保留历史审查结论。增加配置示例/README 一致性与架构图回归。
- **分支维护**：CONTRIBUTING 明确仅 dev/main 为长期分支，临时分支合并后清理；交付时将 dev 快进同步到 main，不强推，不创建备份分支。CI 同时检查 Ruff F/I，并保留三版本矩阵和稳定的 Smoke test 汇总。
- **验证**：1164 passed、1 skipped、10 subtests passed；Ruff F/I、diff/shell 检查、wheel/sdist 构建通过。隔离源码 JSON 启动和 wheel 的实际 MCP stdio 均返回精确 10 工具，health_check 通过；wheel/sdist 无 Skills/commands。未重新执行真实平台登录、媒体下载或 ASR。
- **版本边界**：这是仓库整合，不是发版；版本号仍为 0.1.28，未发布 v0.2.1，未推送版本 tag。


## 2026-09-11 — MCP 来源指引与独立排版模板（未发版）

- **发现与排错**：初始化携带官方仓库、应用版本、简短用法及安全边界；`health_check` / `get_config` 返回 `project`，失败体检项给出 `code` / `next_steps`。提示核对安装版本与文档，避免把 main/dev 未发布修改当成当前已安装能力。
- **恢复模板而非 Skills**：历史 Math Note、English Article、Typst zju-lab 的 26 个原文件完整恢复到 `videonote_mcp/templates/`，含配套图片/预览/许可证；provenance 记录历史来源与 SHA-256。新增离线导出指南，不恢复 Skill、命令或备份分支。
- **不扩工具数量**：已有 `process_media` 新增 `action="template"`，支持列举、读取、复制；另提供模板和导出指南 Resources。仍为 10 个工具，无须调整 MCP JSON。复制仅写新的授权目录，不覆盖用户文件、不修改安装原件、不自动编译。
- **多格式边界**：SRT/VTT/JSON 继续确定性导出；LaTeX/Typst 由 agent 复用底稿填充副本。PDF 需实际编译并核对，缺依赖时交付源码；中文字体组、原样例标签警告、Typst 缓存/首次联网要求均写入指南。
- **验证与分发**：1197 passed、1 skipped、10 subtests passed；Ruff F/I、shell、源码/wheel 实际 MCP stdio 通过。wheel/sdist 含全部独立模板且无 Skills/commands，原文件哈希验证；CI 增加 wheel 冒烟。三套模板本机编译成功，中文 MathNoteCN 在副本采用已有 Fandol 字体后也编译成功。未执行真实媒体下载或 ASR。
- **文档与版本**：同步 README 中英文、架构、预期效果、手册、索引、开发指南和架构图；仅仓库维护，版本仍为 0.1.28，未发版。
- **实现提交**：`50db5f7`（独立模板与 MCP 指引）；PR #51 的 Python 3.11/3.12/3.13 与 Smoke test 检查通过。


## 2026-09-11 — 共享逻辑解耦与文档完整性（未发版）

- **预检依赖**：平台识别与本地路径策略提取到轻量共享模块，预检不再导入完整 pipeline 或反向导入 MCP。MCP 显式传入目录授权，独立预检无需启动 DB/转写引擎。
- **转写读取**：CLI/MCP/Resource 共用 `task_artifacts.py`，统一规范缓存优先及损坏/无效容器回退，保留合法空转写；不改写原缓存。已知失败/运行中任务拒绝导出，UNKNOWN 旧任务仍可恢复导出但不视为成功；Resource 仍需 SUCCESS。
- **确定性导出**：默认目录按调用时配置读取，不再为路径导入 note/DB/引擎；相对输出目录返回绝对 URI。保留 CLI 任意显式导出目录与 MCP 数据目录门禁的区别，不放宽授权。
- **仓库维护**：README 中英文、架构/手册/索引、接手与贡献指南、VENDOR 和架构图同步；修正“模板已移除”与退役工具说明，贡献流程不要求个人记忆或私有 Skills。历史原始模板未改动，10 工具与现有 MCP 配置兼容。
- **验证**：新增 66 项回归，全量 **1263 passed, 1 skipped, 10 subtests passed**；Ruff F/I、shell、diff 检查通过。源码/wheel 的实际 stdio 增加预检/路径拒绝、转写回退/导出验证；wheel/sdist 含新模块，无 Skills/commands，26 个模板原件哈希不变。
- **范围与版本**：server 任务生命周期与 CLI 启动副作用保留，跨进程 TOCTOU 未纳入本次；未重新运行真实登录/媒体下载/ASR 或模板编译。版本不变（0.1.28），未发布。

## v0.2.1 — 2026-09-11

- **抖音登录与预检**：整合手机确认后的浏览器二次验证等待、登录态保留与多种抖音链接归一；预检复用原生 Cookie/msToken/ABogus 路径，避免把可恢复状态误报为必须重扫。
- **独立 MCP 与模板**：保持精确 10 个工具和现有 MCP 配置兼容；移除 Skills/commands 分发，MCP 自描述官方仓库与用法；恢复 26 个原始 LaTeX/Typst 模板及许可证，模板通过工具/Resource 独立发现、读取和复制。
- **代码解耦**：提取本地路径策略、平台识别和任务转写读取模块；CLI/MCP/Resource 共享缓存回退规则，同时保留各入口的状态准入和目录授权语义；确定性导出不再为默认目录导入完整 note 流水线。
- **质量与文档**：同步 README、架构/手册、贡献指南、VENDOR 和可编辑架构图；新增 66 项回归。全量 **1263 passed, 1 skipped, 10 subtests passed**；源码与 wheel 的真实 stdio、三套模板原件哈希及分发排除规则均验证通过。
- **范围说明**：不分发 Skills/commands，不改变用户凭证；真实媒体下载、ASR 和跨进程 TOCTOU 仍不在本次自动验证范围。版本文件、`uv.lock` 和插件元数据统一为 `0.2.1`。

## v0.2.2 — 2026-09-15

> Windows 导入停顿 / ffmpeg 卡死 / GPU 转写与显存释放

- **GPU 转写**：`is_cuda()` 原以 `torch.cuda.is_available()` 为唯一判据，但 whisper 推理走 ctranslate2、全程不碰 torch —— 判据错位。改为先问 ctranslate2（`get_cuda_device_count()` + **cuBLAS 与 cuBLASLt 双库**实际可加载的两级探测，CUDA 12/11 两代都试），torch 仅作兜底且探测异常（如 torch 安装损坏抛 OSError）按不可用；新实现在所有组合下返回值均为旧实现的**超集**（只修正误判，绝不把 True 判成 False）。实测 8.88x（RTX 5060，large-v3-turbo，float16 vs CPU int8）。
- **显存空闲释放**：whisper 单例原永不释放（约 2.2GB 常驻）。新增 `VIDEONOTE_GPU_IDLE_RELEASE_SEC`（默认 180s）—— 转写结束挂计时器，空闲超时则关闭模型、下次用到自愈重建。释放只关模型**不摘单例**（摘槽位会让重建出的模型成为「游离模型」→ 永不归还 + 双份显存）；另加代次守卫、空闲复检、忙时非阻塞跳过、无锁 fail-closed、只释放 whisper。
- **ffmpeg 管道死锁（上游真 bug）**：`local_downloader` 的 `convert_to_mp3` / `extract_cover` 传 `stdout/stderr=PIPE`，而 `run_ffmpeg_cancellable` 只 poll、从不读管道 → ffmpeg 写满缓冲即死锁（**本地视频必现**；平台视频走「下载音频」不经转码，故长期未暴露）。修 2 处调用点，并在 helper 内把 PIPE 就地降级为 DEVNULL 收口（防后续误用）；另加 `stdin=DEVNULL`（实测让该路径从 237s → 12s）。
- **导入停顿（工程规避，根因未定）**：MCP 进程首次导入 faster_whisper（连带 av / numpy / ctranslate2）会停顿 48~455s（自愈、每进程一次、只在 MCP 启动的 server 里发生；普通进程 0/10）。新增 `VIDEONOTE_PREHEAT_TRANSCRIBER`（默认开）：在 `_pool` 创建前、主线程预热整条链，设 `0`/`false`/`off` 可退回惰性导入。同一活跃期内 A/B：无预热 total=401.3s（FROZEN）vs 有预热 4.3s（ok）。**根因未落到实证**；只预热 numpy 仅覆盖约 62%，必须整条链。
- **numpy 的 OpenBLAS 线程收口**：numpy 只被 faster_whisper 用于音频数组处理（不走 BLAS），而其 OpenBLAS 默认按核数起线程并提交内存（20 核实测 19 线程 / 685MB → 设 1 后 0 线程 / 45MB）。新增 `OPENBLAS_NUM_THREADS=1`（在 `setup_environment()` 里 setdefault，故先于任何 numpy 导入）。**刻意不设 `OMP_NUM_THREADS`**：ctranslate2 自带 libiomp5md 走 OpenMP，限它会让 CPU 回退路径慢 2.7 倍。GPU 转写实测无损失（3.19s vs 3.18s）。
- **env 整数解析收口**：`transcriber_provider` / `note_cache` 各自的 env 整数解析合并到 `app/utils/env_checker.env_int`（同一 import 期容错口径，避免配错环境变量导致 MCP 起不来）。
- **可观测性**：`get_whisper_transcriber()` 懒加载前后各一行日志，让上述停顿在日志里自解释（此前那几分钟完全空白，已有 2 个任务被误判卡死而取消）。
- **文档**：`docs/04` 更新 GPU 前置条件（cuBLAS/cuBLASLt 可被找到即可，不再需要 torch）与环境变量表；`docs/02` `VENDOR.md` 同步新增变量与分叉清单。
- **验证**：新增 `tests/test_gpu_idle_release.py`（37 用例 + 13 subtest，全绿）。全量 **1302 passed, 1 skipped, 23 subtests passed**（改动前 1265 + 1 + 10，失败集合逐条相同）；Ruff F/I 通过。

### 评审遗留修复（2026-09-15，同 PR #58）

- **CUDA ABI 判据（P1）**：探测改为只匹配**已安装 ctranslate2 的构建目标**（按大版本推断，4.x→CUDA 12、3.x 及更早→11，未知按 12）。原实现「CUDA 12 或 11 任一对库可加载即可用」在「有卡、无 GPU torch、只装 CUDA 11 运行库」的机器上误判 GPU 可用，实跑仍缺 CUDA 12 库；现有 `test_falls_back_to_other_cuda_generation` 固化了该错误行为，已改为负例。
- **回收竞态（S1/R5）**：空闲释放把「代次 + 空闲」复检与 `close()` 收进同一把 `_idle_lock`（锁顺序固定 `_cache_lock → _idle_lock`，实例锁仅非阻塞），等待 `_cache_lock` 期间发生的新取用/计时器换代不会再被旧回调关掉刚使用的模型。
- **退役与空闲卸载分离（R2）**：`WhisperTranscriber.retire()` 标记尺寸切换退役；退役实例下次被调用时转交当前注册实例，不再按旧尺寸重建脱离注册表、不受回收管理的游离模型。
- **取消边界（S3）**：模型重建结束、启动 ASR 之前补一次 `check_cancel`，避免重建期间被取消仍跑一次完整转写。
- **首建回收（R4）**：模型首次加载成功即挂空闲计时器，覆盖「加载后、进入 transcript() 前被取消」与「预处理在 ASR 前失败」的窗口。
- **note.py ffmpeg 入口（R3）**：`_extract_audio_from_video` 补 `-nostdin` 与 `stdin=DEVNULL`（issue #56 缺陷 2 的遗漏入口）。
- **Windows 预热可测（S2）**：预热逻辑抽到 `videonote_mcp/preheat.py`（零副作用），新增平台/开关/导入失败回归；另补 PIPE 降级、stdin 隔离、本地转码调用点、note 入口的回归。
- **验证**：全量 **1322 passed, 1 skipped, 27 subtests passed**；Ruff F/I 通过。CUDA ABI 结论依据锁定 CTranslate2 4.8.1 官方 wheel 的编译期 cuBLAS 主版本（跨代不自动回退）。

### 第二轮复审修复（2026-09-15，同 PR #58）

- **取消后的回收遗漏（Standards 1）**：重建后的 `check_cancel` 移入 `try/finally` 内，取消时也走 finally 重挂空闲回收计时器，不再出现「模型已重建但计时器恒为 None」。
- **退役转交的尺寸一致性（Spec 1，新回归）**：退役实例只在注册实例**同尺寸**时转交；尺寸不同则抛 `TranscriberRetiredError`，不再静默改用其他尺寸并沿用原缓存键（避免同一任务混用 large-v3/tiny 后仍以 large-v3 缓存、污染后续命中）。
- **退役/发布交接竞态（Spec 2）**：退役实例一律不自愈重建；退役与发布窗口内 `current is self` 也走报错，不再落入「按原尺寸重建」兜底生成游离模型。相应调整原先固化「无同尺寸可转交则重建」的测试。
- **验证**：全量 **1324 passed, 1 skipped, 27 subtests passed**；Ruff F/I、`git diff --check` 通过。

### 第三轮复审修复（2026-09-15，同 PR #58）

- **退役异常传播未贯通（Spec P2）**：`TranscriberRetiredError` 移到轻量共享模块 `app/exceptions/task.py`；`pipeline._transcribe_with_preprocess` 在通用「单块失败跳过」之前显式 `except TranscriberRetiredError: raise`。此前第一块成功、第二块退役被吞成「跳过该块」，流水线返回缺块结果并写入任务/跨任务缓存，后续同模型请求命中不完整缓存。新增端到端分块回归（第一块成功、第二块退役 → 异常向上传播；同时守卫通用单块失败仍按原语义跳过）。
- **验证**：全量 **1326 passed, 1 skipped, 27 subtests passed**；Ruff F/I、`git diff --check` 通过。

## v0.2.3 — 2026-10-12

- **setup 平台登录入口**：平台 Cookie、扫码和浏览器登录态独立为“③ 平台登录”，列表显示本地登录态（已登录/未登录），并支持清除；其他默认配置与数据管理顺延为④/⑤。
- **验证**：全量 **1328 passed, 1 skipped, 27 subtests passed**；Ruff F/I 与 `git diff --check` 通过。

## v0.2.4 — 2026-10-12

- **setup 菜单层级**：一级菜单去掉功能说明括号，LLM 配置移入“④ 其他”并改名为“MLLM供应商”；其括号显示当前供应商、Key 和默认模型配置状态。
- **菜单状态与任务管理**：二级选项括号统一展示当前配置状态；“⑤ 数据管理”改为“⑤ 任务管理”；纯文本 fallback、使用手册和回归测试同步更新。

## 2026-10-14 — 跨平台安装向导（待发版）

- **安装入口**：新增 `videonote install`，支持 Claude Code / Codex / Claude Desktop / Cursor；提供目标选择、显式非交互安装、只读预览、现有注册更新和唯一备份。Codex TOML 注释、其它服务与自定义设置保留；启用的旧插件、同名其它服务、损坏配置和检测到的并发编辑不自动覆盖。源码 shell 入口委托同一 Python 向导。
- **ASR 推荐与运行一致性**：Apple Silicon 推荐 MLX，CTranslate2 的 GPU/匹配运行库可用时推荐 CUDA，否则 CPU；保留既有引擎/尺寸，支持可选模型下载。终端配置和 MCP 使用相同 Python/extras、绝对运行路径、数据/配置/模型目录与 GPU 库搜索路径。已缓存模型执行实际短音频推理，关闭 VAD 并消费惰性生成器；注册前校验 MCP 握手，注册后回读配置。
- **轻量入口与分发**：console script 经 `__main__.py` 分发，install 帮助/预览不初始化 DB；新增 tomlkit 依赖及锁文件。手动注册和已有 MCP 协议保持兼容，不分发 Skills 或 commands，不触发 PyPI 发布。
- **文档与图示**：同步中英文 README、使用手册、架构/接手指南和 VENDOR 设备选择说明；一并纳入用户提供的中英文 Mermaid 流水线图。
- **验证**：新增 41 个安装器测试；全量 **1370 passed, 1 skipped, 27 subtests passed**；Ruff F/I、shell 语法、源码/wheel 独立 stdio、wheel 入口与分发边界检查通过。Codex 与 Claude Code 的官方 CLI 在临时配置目录完成真实注册回读，未修改实际客户端配置。CI 新增 Windows/Linux/macOS 安装器检查并纳入 Smoke test 汇总；远程三平台 CI 与实际 CUDA/MLX 模型推理尚待对应环境验收。

### 安装多选界面与 setup 客户端管理（2026-10-14，待发版）

- **终端 UI**：安装器与 setup 共享方向键 / 空格多选 / 回车确认界面；客户端列表标注检测状态，转写方案与模型尺寸使用菜单。帮助、预览、显式非交互安装保持轻量；缺少 InquirerPy 时回退文本交互。
- **setup 修复**：新增“① Agent 客户端”，主菜单从①连续到⑤；修复自定义左键绑定覆盖 Ctrl-C 中断的问题，所有复用该绑定的菜单均保留 Ctrl-C。
- **启用管理**：读取实际用户级注册，支持多选保留平台、确认后禁用其他平台。Codex 切换 enabled 并保留注释 / 参数；JSON 客户端在私有目录保存完整注册项后移除，重新勾选恢复原别名 / 参数 / env。保留其他服务；存档路径不匹配、别名占用、损坏配置、插件、重复注册及检测到的并发编辑不自动覆盖。新平台安装 / 更新复用同一安装器。
- **文档与验证**：同步中英文 README、使用手册、架构与接手指南；CI 三平台安装器检查纳入客户端管理测试。新增35个回归，全量 **1405 passed, 1 skipped, 27 subtests passed**；Ruff F/I、diff / shell 检查、打包与源码 / wheel 独立 stdio 均通过。真实 InquirerPy 输入验证多选、左键、Ctrl-C；临时 HOME 的 PTY 验证 setup 返回与 install 取消，未改动实际 Agent 配置。远程三平台 CI 与 GPU 实机验证仍待执行。

### 扩展客户端检测与多选卸载（2026-10-14，待发版）

- **客户端适配**：新增 OpenCode、Pi、Grok Build、Gemini CLI、Kiro、VS Code、GitHub Copilot CLI，总计11种。默认仅显示检测到 CLI / 配置的候选，另提供手动选择；支持对应用户级路径及配置目录环境变量。Pi CLI 限时检查原生 MCP 能力，旧版本要求升级。
- **原生配置**：统一客户端服务器映射与 command / env 转换，支持 OpenCode 命令数组、不同 JSON 映射与 TOML；OpenCode / VS Code JSONC 保留无关字段、注释和服务。修改后重新解析核对。重复键、损坏配置、双份 OpenCode 配置、插件与别名冲突不自动覆盖；Gemini 的 allowed / excluded 限制保留。
- **启用状态**：按各 Agent 原生开关或私有恢复存档管理；Gemini 处理独立启用状态文件，Grok Build 处理 enabled 与 disabled_mcp_servers。UI 改为“注册已启用 / 禁用”，仅表示磁盘配置，提示重启 / 重连，不宣称现有会话已断开。
- **卸载入口**：setup ① 新增“卸载 VideoNote 注册（多选）”，确认后删除所选用户级注册、禁用恢复存档及对应的原生禁用标记；保留其他 MCP、程序、模型、笔记和登录配置，先创建私有备份。客户端 / 存档快照、目标路径与并发变更均核对；多文件或多平台部分失败明确报告，不擅自处理插件 / 项目 / 兼容导入来源。
- **验证**：新增78个回归；基于上一提交、仅叠加本次功能文件的隔离全量 **1483 passed, 1 skipped, 27 subtests passed**。Ruff F/I、diff / shell 检查、打包与源码 / wheel 独立 stdio 均通过；临时 HOME 真实 PTY 完成 setup 多选卸载，官方 Codex CLI 确认 VideoNote 从列表移除，其他 MCP 保留。未修改实际 Agent 配置；远程三平台 CI、其余 Agent 实机运行及 GPU 推理待对应环境验证。

### 安装时展示现有转写配置并兼容旧用户（2026-10-14，待发版）

- **配置详情**：转写选择前列出引擎、模型、设备、预处理、说话人分离 / 人数、配置来源及文件 / 模型目录。区分保存值与程序默认；Groq 显示实际云端模型，MLX 显示 Apple GPU。“保留”不再重新询问模型尺寸，显式 `--model` 仍可覆盖。
- **历史配置发现**：独立轻量模块只读检查当前目录、所选 Agent 的旧注册、安装包用户目录与源码旧 `config/`；沿用原数据 / 配置 / 模型目录及有效转写环境默认值，不迁移文件或凭证。多套配置交互选择，非交互要求明确路径 / 环境；旧相对路径只在已知启动目录时解析。
- **原件保护**：引擎 / 尺寸未变时保持转写 JSON 原字节；改变时保留未知字段；安装记录保留未知顶层字段。不打印任意 env 或凭证；损坏、重复键、BOM 转写文件停止并保留原件。写入前严格回读并核对选择时的摘要，检测到变化停止，避免通用损坏恢复将原件重命名；此检查不构成跨进程事务。
- **验证**：新增30项回归；仅叠加本次文件的隔离全量 **1513 passed, 1 skipped, 27 subtests passed**。Ruff F/I、shell / diff 检查、打包与源码 / wheel stdio 均通过。临时 HOME 的真实 PTY 验证历史配置选择、详情显示与 Ctrl-C 取消，转写及 Agent 注册原字节保持不变；未修改实际客户端配置。远程三平台 CI 与 GPU 实机验证未执行；未发版。

### 统一终端配色与精简历史配置选择（2026-10-14，待发版）

- **共享主题**：install / setup 通过共享提示代理设置 InquirerPy 主题，标题 / 字段青色，当前值 / 成功绿色，当前选项黑字黄底，提醒黄色，错误红色，说明灰色。选项名称 / 值保持纯文本，勾选、默认选择、隐藏输入及左键 / Ctrl-C 绑定不变。客户端注册状态与安装进度使用语义配色。
- **终端兼容**：非 TTY、NO_COLOR、TERM=dumb 关闭颜色与标题清屏；Windows 检查并启用控制台 VT 能力，不支持时用纯文本。setup 原有输出也遵循同一颜色开关，未添加依赖。
- **历史配置选择**：详情区只显示一次配置 / 数据 / 模型目录，菜单改为来源与引擎 / 模型短摘要。MLX 在历史选择、转写详情和安装汇总中统一显示 Apple GPU / MLX；旧 cpu 是通用安装参数，不参与 MLX 设备选择，保留运行参数兼容。
- **验证**：新增11项回归；本次改动的隔离全量 **1524 passed, 1 skipped, 27 subtests passed**，Ruff F/I、diff / shell 检查、打包与源码 / wheel stdio 通过。临时 HOME 真实 PTY 验证 install / setup 配色、高亮、选择、左键返回与 Ctrl-C 取消，原转写及客户端注册保持原字节。三平台 CI 纳入主题回归；远程 CI 与 Windows 实机显示未验收，未发布。

## v0.2.5 — 2026-10-14

- **跨平台安装**：发布 `uvx videonote@latest install`，支持 Windows / Linux / macOS、11种 Agent 客户端检测与多选注册、只读预览和显式非交互安装；源码与注册后的 MCP 共用运行环境。
- **转写与旧用户**：推荐 Apple Silicon MLX / NVIDIA CUDA / CPU；安装前详细展示现有转写设置，沿用历史数据 / 配置 / 模型目录，多套配置先选择，保留现有模型与未知配置字段；损坏或检测到变化的转写文件不自动覆盖。
- **setup 与 UI**：主菜单编号修复，共享彩色多选界面；可管理 Agent 注册启用状态与多选卸载，卸载保留程序、模型、笔记和登录配置。路径详情只展示一次，MLX 设备显示 Apple GPU；普通日志与 NO_COLOR 输出纯文本。
- **验证**：本次发布范围的隔离全量 **1524 passed, 1 skipped, 27 subtests passed**；本地 Ruff F/I、shell / diff、打包与源码 / wheel 独立 stdio 已通过；真实临时 HOME 验证终端交互及 Codex 注册卸载。CI 增加 Windows / Linux / macOS 安装器矩阵。GPU 实际模型推理和其余客户端实机运行仍需对应环境验证。
- **分发**：项目、Python 包、插件与锁文件统一版本 `0.2.5`；安装说明改为 v0.2.5 起可用。

### v0.2.5 发布门禁：Windows 重定向输出编码（2026-10-14）

- 远程 Windows 安装器矩阵发现中文帮助 / 预览在旧代码页重定向输出时触发 UnicodeEncodeError；入口在 Windows 将 stdout / stderr 配置为 UTF-8，保留 stdlib 轻量分发。
- 原隔离子进程测试显式按 UTF-8 读取输出，并设置 USERPROFILE 隔离 Windows 用户目录；新增2项强制 cp1252 重定向的帮助 / 预览回归。最终隔离全量 **1526 passed, 1 skipped, 27 subtests passed**。

## 任务详情、来源记录与语义命名（2026-10-15，未发布）

- setup ⑤ 的任务列表可选择进入详情，分页阅读笔记、时间轴转写及评论弹幕，查看来源、处理信息和音视频 / 帧图 / 字幕等产物路径，并可刷新；支持纯文本序号交互、旧任务及损坏 / 已清理文件的回退。
- 新任务在线程池提交前记录 source.json，包含原始链接 / 本地路径、平台与任务类型；链接去除凭据、保留视频定位参数，排队和失败任务同样可追溯来源。
- Agent 写完笔记后按内容拟名，通过 task(action="rename", title=...) 更新任务索引；列表、详情与状态结果显示统一名称。任务 ID、来源和原始产物保持稳定；仅接受成功任务与合法单行名称，初始化指引、工具描述及素材结果均提示命名流程。
- 这批功能此前仅保存在本地工作区，未包含在 v0.2.5 发布标签内；本条记录不代表已经发布。
- 验证：基于最新 v0.2.5 主线的完整回归 **1565 passed, 1 skipped, 27 subtests passed**；新增39项详情 / 命名回归，Ruff F/I、diff / shell 检查及打包通过；wheel 已核对包含任务详情模块、浏览入口和命名操作。

## v0.2.6 — 2026-10-15

- **任务详情**：setup ⑤ 支持选择任务进入详情，分页阅读笔记、时间轴转写及评论弹幕，查看处理状态、原始来源和素材 / 导出文件路径；兼容旧任务、缺失产物及纯文本导航。
- **来源记录**：新任务提交前保存 source.json，记录任务类型、平台与原始链接 / 本地路径，去除链接凭据并保留视频定位参数，排队或失败任务同样可追溯。
- **语义任务名**：Agent 写完笔记后根据内容命名，通过 task(action="rename", title=...) 回写；列表、详情与状态查询使用统一名称，任务 ID、原始来源及产物保持稳定。
- **分发**：项目、Python 包、插件与锁文件统一为 0.2.6。这批功能此前未包含在 v0.2.5 中，旧版本用户需升级并重启客户端或重连 MCP。
- **验证范围**：完整回归 1565 passed, 1 skipped, 27 subtests passed；功能交付 PR 的 Python 3.11 / 3.12 / 3.13、Windows / Linux / macOS 安装器与汇总 CI 通过；源码及构建 wheel 的独立 stdio 验证任务命名协议与资源。未重新运行真实平台登录、媒体下载或 GPU 模型推理。

## install 默认随新版更新（2026-10-15，未发布）

- 发布包的 MCP 注册默认使用 `videonote@latest`（保留 MLX / FunASR extras、Python 与运行环境），在后续启动时检查新版；`--pin-version` 可选择当前精确版本，源码工作区仍使用本地 `uv run --frozen`。
- 环境准备、ASR 检查、MCP 握手及安装后 setup 固定当前安装器版本；最终注册和 installation.json 保存所选更新策略，并区分本次验证版本与后续实际运行版本。预览展示最终命令和策略，保持无写入、无下载。
- 旧固定注册需使用新版 install 确认更新一次；迁移保留别名、启用状态、自定义 env、超时及其它服务，沿用备份 / 原子替换 / 回读保护。`@latest` 注册在安装器版本变化后保持稳定，无需再次替换启动命令。
- 本批变更未包含在已发布的 v0.2.6 中。
- 验证：新增12项更新策略回归，完整回归 **1577 passed, 1 skipped, 27 subtests passed**；Ruff F/I、diff / shell、构建及源码 / wheel 独立 stdio 通过。真实 uvx 用本地无依赖 wheel 离线验证精确版本、`@latest` 及 MLX extras 的选择；解包 wheel 在临时 HOME 中验证默认 / 固定策略的安装预览无配置写入。未修改实际 Agent 配置或重新执行媒体下载 / ASR。


## v0.2.7 — 2026-10-15

- **setup 关于与更新**：配置向导标题显示版本，新增「⑥ 关于与更新」展示当前 setup 版本与运行方式；支持手动检查 PyPI 新版、打开项目主页 / 发行说明 / 使用手册，浏览器不可用时提供可复制的网址。纯文本模式同样可用。
- **按需检查**：进入 setup 不自动联网；更新检查限制超时和响应大小，按 PEP 440 比较版本，区分新版可用 / 已最新 / 当前版本领先；离线或异常响应可重试，不自动安装。明确区分 setup 版本和其它运行中 MCP 进程版本。
- **安装更新策略**：包含此前未发布的默认 `@latest` 注册，保留 MLX / FunASR extras、Python 与运行环境；`--pin-version` 可选固定版本。v0.2.6 及更早固定注册需通过新版 install 确认更新一次，之后在重启 / 重连 MCP 时获取新版；源码仍使用本地 `uv run --frozen`。
- **分发与验证**：项目、包、插件及锁文件统一为 0.2.7；新增29项回归，完整回归 **1606 passed, 1 skipped, 27 subtests passed**。Ruff F/I、锁文件 / diff / shell 检查、源码及 wheel 独立 stdio 通过；真实 PyPI 更新查询验证通过。网络异常与浏览器操作采用隔离测试，未修改真实 Agent 配置或执行媒体下载 / ASR。

## v0.3.0 — 2026-12-14

可以直接问「11 分 20 秒左右发生了什么」或「第二步是怎么做的」。VideoNote 会定位相关时间段，优先读取片段，交给能看视频的主 Agent。需要下载整片时，会先询问用户。

**安装与更新**　运行 `uvx videonote@latest install`，已有 `@latest` 注册的用户可直接重启或重连 MCP。运行 `uvx videonote@latest setup` 打开设置。使用源码或固定版本的注册，请在「Agent 管理」核对启动命令。

### 视频理解与片段回看

- 修复小红书预检后分享地址失效，支持 App 移动分享页和原短链。抖音详情接口不可用时可通过临时浏览器读取公开作品信息。两站均支持含单条链接的分享文案，新增匿名 MCP 分段验收脚本。

- 助手能直接看视频时使用原片。只能看图或文字时，首次调用传 `agent_can_view_video=False`，需要画面就交给支持视频输入的辅助模型。仍可通过 `use_video_model=True` 指定辅助分析。
- 片段任务保留 MP4，辅助模型可复用已保存的匹配片段。`task(action="media")` 按需生成拼图、单帧或音频。
- 小红书、抖音、快手、YouTube 和 TikTok 支持从简介时间目录定位步骤和小问。短视频可按片长限制本地语音采样范围。

- 视频理解支持自动判断、速度优先和质量优先，可结合字幕、画面和原声生成素材，支持按时间范围回看并提问。
- 新增本地 WeMM-Video GGUF 权重管理、Gemini、本机 HTTP 和通用 API。配置向导分开显示权重校验、设备检测、推理测试与保存结果。
- WeMM 支持自动、GPU 和 CPU 三种设备策略，提供 Metal、Linux / WSL2 CUDA 及 CPU 构建脚本。
- 运行 `videonote --version` 可确认 CLI 版本。使用 MCP 的 `health_check` 核对当前连接的服务端版本。
- 片段问答支持直接提交链接、按时间或带编号字幕定位、按范围获取 MP4 和进度反馈。需要下载全片时先返回确认提示。
- 新增步骤与小问的仅定位模式。字幕不足时结合章节、B 站进度条预览图和本地 Whisper 分段采样，向 Agent 返回时间、证据、读取量和需要核对的候选。
- B 站支持核对分 P、限定步骤和小问的搜索范围、分散检查长视频预览图，并提供原片跳转链接。证据不足时可查看带时间标记的候选拼图。

### 安装与设置

- 安装与设置新增分栏界面，支持鼠标、方向键和多字段表单。视频理解、笔记与导出可独立配置，运行 `videonote setup --plain` 可使用数字菜单。
- 首页、子菜单和确认框统一使用方向键移动、Enter 进入或确认、Esc 返回或取消。表单内左右键移动光标。
- 扫码登录、下载模型和安装验证在向导内展示进度与结果。
- 「Agent 管理」按本机检测结果展示独立卡片，区分程序、仅配置和接入状态。选择 Agent 后可接入、更新、启停、移除或查看配置。批量管理、手动添加和重新检测位于底部。
- 检查更新与测试辅助模型完成后在当前页等待返回。视频测试核对合成视频的颜色先后，文字测试核对口令，避免将无关回复当作通过。

### 平台兼容性和分发

- 时间定位支持「第一分钟37秒」、带空格的中文时间和全角冒号。整片确认保留用户询问的确切时刻，超出时长时明确提示。小红书访问参数仅按登录状态和任务短时复用，任务文件与公开结果保持脱敏。
- 能看视频的主 Agent 默认直接收到原片，显式抽帧请求仍可生成预览。视频服务的文字与图文协议会分别说明能力范围。
- 发布工作流检查 Wheel 和源码包，校验运行代码、模板与许可，使用独立依赖环境验证 MCP。发布阶段核对 SHA-256 后复用通过检查的构建产物。
- 修复 B 站、抖音和小红书短链首次解析失败后持续失败的问题。仅缓存成功识别的目标地址，失败后可在同一会话立即重试。
- 修复快手预检误用通用解析器的问题。预检与片段读取共用作品信息，统一以秒返回时长。快手要求页面验证或 TikTok 拒绝当前网络访问时，提示原因并停止，不询问整片下载。
- 平台卡片区分已配置、未配置和需重新配置。YouTube 切换登录来源前在当前页测试公开视频访问，验证失败保留原设置。旧版无效的浏览器来源不再计入已配置平台。
- 本地、CI 和发布构建通过 `tools/release-constraints.txt` 统一 Hatchling 版本。源码包校验新增 WeMM 构建脚本、探测代码和 CMake 文件的内容检查。

### 交互与任务管理

- 安装和设置页统一使用主卡片和底部扁长按钮。测试、刷新、返回、应用和取消等操作固定在底部，语音开关和导出格式直接显示在按钮上。移除与清理操作用不同颜色提示。
- 在最后一排按 ↓ 进入底栏，长列表可按 End 直达，按 ↑ 回到原卡片。输入框内保留左右键编辑。多选页手动添加 Agent 时保留已勾选项。
- 修复首次查看平台登录时创建空登录文件的问题。自定义平台提交信息不完整时显示未保存提示。
- 「浏览任务」和「清理任务」卡片统一显示任务名称、状态和创建时间。旧任务会尝试从笔记、视频信息或本地文件名恢复标题。焦点提示和清理确认页可核对同名任务的来源与 ID。
- 清理范围可选「仅清理素材」或「删除整条任务」，最终确认默认选中「取消」。修复损坏的任务状态会中断全局清理提示，以及部分文件清理失败仍显示成功的问题。
- 修复新安装后首次打开任务管理可能因任务表尚未创建而报错的问题。还没有运行过 MCP 时，浏览和清理入口均可正常显示空列表。

### 模型连接和安装验证

- 修复 [#81](https://github.com/HuangYincan/VideoNote-MCP/issues/81)。通过 `uvx` 安装并使用 OpenAI SDK 3.x 时，`generate_note` 可能在请求前报 `Invalid timeout`。直连与代理现在都使用 SDK 配套的 HTTP 客户端和超时类型，保留原有的超时设置。
- 在 CI 与发布流程中，使用独立安装的 Wheel 及其实际解析的依赖验证笔记模型连接。补充 YouTube 普通链接、短链、Shorts 和带列表链接的预检回归，验证只读取元信息并保留当前集数。
- 修复 Windows 无交互控制台时设置首页布局测试初始化失败的问题。所有窗口尺寸继续参与检查。

## 未发布

- 在 `videonote setup` 首页选择「语言 / Language」即可切换简体中文和英文，下次打开时沿用。数字菜单输入 `9`，临时切换可用 `--lang en` 或 `--lang zh`。详见 [#86](https://github.com/HuangYincan/VideoNote-MCP/issues/86)。
- 修复英文界面中部分取消和未保存提示消失、视频设置提示漏译及模型下载进度回到中文的问题。

## v0.3.1（待发布）

- [#87](https://github.com/HuangYincan/VideoNote-MCP/pull/87) 为设置向导加入英文界面。全屏、方向键和数字菜单均可切换语言，原有数字选项 1 到 8 保持不变。
- 只有在界面中确认选择才会保存语言偏好。尚未选择时，可用 `VIDEONOTE_UI_LANG=en` 默认打开英文界面。切换语言不会更改笔记、转写内容或模型配置。

## v0.3.2 · Agent 设置、任务清理与长视频转写

- 新增 `update_config` 和 `videonote config show/set/reset`。助手可预览、修改或重置 17 项非敏感偏好。用 `get_config().preferences` 读回，密钥与登录仍由用户在本机处理。
- **清理脚本需更新**。`cleanup` 默认只预览。单任务执行传完整 `task_id` 和 `dry_run=False`，全局执行传 `all_tasks=True, dry_run=False`。新增范围互斥检查，删除或索引更新部分失败时返回 `ok=false`。
- 原有 11 个工具保留名称，全部 12 个工具提供标题、参数说明和副作用注解。拒绝未知参数，`process_media` 不再展示禁止传入的 `hf_token`。
- 素材状态最多预览 50 段。按 `meta.next_segment_range` 逐页读完转写，文件导出仍使用全文。完成、失败和取消后的耗时停止增长。批量提交的返回链接去掉签名参数。
- `get_config` 提供实际使用的 `note_defaults`。停用的供应商不参与生成和联网探测。体检增加 ffprobe 检查及普通任务余量，模型缓存不可访问时仍可读取其余诊断。
- Docker 预装锁定的依赖及 FFmpeg，使用非 root 用户直接启动安装入口，模型缓存位于 `/app/data/models`。
- 修复全新安装时 PyAV 19 与 faster-whisper 1.2.1 不兼容导致的音频解码失败。安装包测试现在会实际解码一段 MP4 音轨。
