"""随包分发的短指引：不读凭证、不联网，不依赖客户端自动抓取 README。"""
import sys
from urllib.parse import quote

REPOSITORY_URL = "https://github.com/HuangYincan/VideoNote-MCP"
MANUAL_PATH = "docs/04-使用手册.md"

SERVER_INSTRUCTIONS = f"""VideoNote-MCP：视频转写与笔记，官方仓库 {REPOSITORY_URL}。无需安装 Skills。
首次使用或异常时先 health_check、get_config，按 checks[].next_steps 处理。inspect_video 只解析来源和分集。
整片优先 prepare_note_material，由当前 Agent 根据转写和画面写笔记，无需总结模型密钥。
用户要求修改后续偏好时，先查 get_config().preferences，用 update_config(changes=...) 保存后读回确认。
可用 dry_run=true 预览，用 reset 指定需要恢复默认值的字段。CLI 等价命令为 videonote config show/set/reset。
临时需求直接传任务参数。凭证、服务地址与路径权限不通过 update_config 修改。
preferences.agent_direct=false 表示偏好已配置的总结模型。经授权后单篇用 generate_note，批量用 batch_generate_notes。
供应商与模型默认值见 note_defaults。调用远程服务可能上传素材和收费，仅按用户授权操作。
提交后用原 task_id 调用 task 轮询，勿重复提交。忘记 ID 用 list_tasks(limit=20) 查找。
素材状态最多附前 50 段。若 result.transcript.meta.next_segment_range 非空，用 task(action="transcript",
segment_range=该范围) 续读，按 meta.next_segment_range 读到 null。未读完时不要声称已覆盖全片。
清理先调用 cleanup 预览。用户确认后传 dry_run=false 及完整 task_id，仅确认清空全部任务时用 all_tasks=true。
素材策略 media_mode 默认 auto，intent 传任务目标。用户只要字幕用 speed，要求完整音视频用 quality。
先判断自己能否直接分析连续视频。能看视频时用视频工具打开 clips[].path 或 video_path。
只能看图片、抽帧或读文字时，首次调用 inspect_video_segment 或 prepare_note_material 就传
agent_can_view_video=false，需要画面时直接调用辅助视频模型。不要先取拼图、逐帧截图或靠静态图推断动作经过。
若视频工具打不开已取回的文件，调用 inspect_video_segment(task_id=片段任务ID, question=原问题, agent_can_view_video=false) 复用。
辅助模型未配置或调用失败时说明限制，提示 videonote setup → 视频理解 → 辅助模型。不要用拼图代替视频分析。
仅当用户指定截图或需核对细节时可用 task(action="media", media_type="frame", at=原片秒数)。附件会传给宿主。
片段时间从零开始，原片秒数为片内秒数加 clips[].start。只描述实际看过的内容，区分 VideoNote 提供素材与模型分析。
用户指定辅助分析可传 use_video_model=true。远程服务可能上传素材并收费，须符合用户授权。不要寻找临时文件。
检查 media_decision 与 visual_analysis 的覆盖范围。用户只问某时刻或某一步时，跳过整片任务，直接
inspect_video_segment(video_url=原链接, at=秒数 或 step=序号, question=原问题)，已有任务可改用 task_id。
仅需步骤或小问的边界时加 locate_only=true，核对 evidence 和 locator.method。preview_asr_inferred 的时间是推测值。
若 needs_time_range=true，检查 locator.candidates，核实后传 start/end 继续。无法判断时请用户补充时间，不能擅自下载整片。
各视频平台可用 search_start 和 search_end 限定定位区间，单位为原片秒数。B 站按链接指定的分 P 查找。
小红书优先使用 App 分享短链。若预检条目标记 use_original_url=true，后续直接使用用户原链接，不展示访问参数。
若返回 locator.preview_sheet，先看带时间标记的预览图，结合候选语音核对。B 站和 YouTube 可用 play_url 跳转到原片对应时间。
轮询 task 时，向用户汇报当前阶段、已读取的数据和用时。若 needs_confirmation=true，先展示风险并等待用户明确同意，
再用待确认的 task_id 和 allow_full_download=true 继续，保留 agent_can_view_video 参数。用户未同意时不得改用整片工具绕过。
写完笔记后必须根据内容拟定简短、具体的语义任务名（优先采用笔记标题，如「Transformer 自注意力机制讲解」），
调用 task(task_id, action='rename', title='语义任务名') 回写名称后再交付。名称需描述主题，避免只用 ID、平台名或「视频笔记」；
task_id 是稳定标识，名称存入 title 并显示在任务列表与详情；不额外调用后备 LLM 起名。
初始化在用户终端运行同版本 videonote setup；登录用 videonote login <平台>。
CLI 与 MCP 须同版本、同 VIDEONOTE_DATA_DIR / VIDEONOTE_CONFIG_DIR。
API Key、Cookie、短信/刷脸验证只在用户终端或官方页面处理，不经 Agent 对话。
安装看 README.md，操作/排障看 {MANUAL_PATH}；先核对 health_check.server_version，
优先读对应发布版本的文档（有 tag 才按 tag 查），main/dev 可能包含尚未发布的修改，不盲目升级/重装/扫码。
MCP 未启动时无法自检，请从 README 和客户端启动日志排查；不能访问仓库时说明限制，不能假装已读。
多格式导出：SRT/VTT/JSON 用 process_media(action='export')；LaTeX/Typst 用
process_media(action='template') 列模板，template_id 选模板，template_file 读文本，out_dir 复制配套文件。
也可读 videonote://templates 和 videonote://help/export。基于已有底稿生成，不重复下载/转写。
模板随包提供，无需 Skills；PDF 需要本机编译器/字体/宏包，未编译成功只能交付源码，不能把样例 PDF 当用户产物。
"""


def project_info(version: str) -> dict:
    return {
        "repository": REPOSITORY_URL,
        "server_version": version,
        "documentation": {
            "install": f"{REPOSITORY_URL}/blob/main/README.md",
            "manual": f"{REPOSITORY_URL}/blob/main/{quote(MANUAL_PATH)}",
            "releases": f"{REPOSITORY_URL}/releases",
            "export_resource": "videonote://help/export",
        },
        "version_policy": "main/dev 文档可能领先已安装版本；先核对 server_version，有对应发布 tag 时优先读该版本文档。",
        "credential_policy": "凭证只在用户终端/官方页面输入，不发送给 Agent。",
    }


def add_next_steps(checks: list[dict]) -> None:
    """只丰富失败检查项，保留原有 ok/detail 判定；不执行安装、删除或配置修改。"""
    if sys.platform == "darwin":
        ffmpeg = "在用户终端安装 FFmpeg；已安装 Homebrew 时可运行 brew install ffmpeg。"
    elif sys.platform == "win32":
        ffmpeg = "在用户终端安装 FFmpeg 并加入 PATH；已启用 winget 时可运行 winget install --id Gyan.FFmpeg -e。"
    else:
        ffmpeg = "使用当前发行版的包管理器安装 FFmpeg；Debian/Ubuntu 示例：sudo apt install ffmpeg。"
    steps = {
        "ffmpeg": [ffmpeg, "重启 MCP 客户端以刷新 PATH，再调用 health_check。"],
        "ffprobe": [ffmpeg, "确认 ffprobe 与 ffmpeg 都在 PATH 中，重启 MCP 客户端后再调用 health_check。"],
        "db": ["检查 data_dir 的可写权限与数据库占用；保留数据库，不自动删除或重建。", "对照官方使用手册排查后重试 health_check。"],
        "encryption": ["检查配置目录可写性；不要删除已有加密密钥，也不要把密钥或配置原文发给 Agent。", "修复权限后重新运行同版本 videonote setup，再调用 health_check。"],
        "disk": ["确认 data_dir 可访问并检查可用空间。", "需要清理时先 cleanup(dry_run=True) 预览，得到用户确认后再清理，不删除配置/模型。", "重新调用 health_check。"],
        "transcriber": ["用 get_config 检查引擎和下载进度，正在下载时不要重复发起。", "按用户要求用 update_config 更换引擎或规格。获准下载后可运行同版本 videonote transcriber download <size> --engine <engine>，仅限 fast-whisper / mlx-whisper 内置规格。", "核对 CLI/MCP 的数据与配置目录一致，再调用 health_check。"],
        "provider": ["仅使用后备 LLM 时需要供应商。用 get_config 查看已启用的账户和模型。", "经用户授权，用 update_config 设置 default_provider_id 与 default_model。缺少凭证时由用户在本机运行 videonote setup。", "重新调用 health_check(need_provider=True)。"],
        "queue": ["用 list_tasks / task 查看运行中的任务并等待完成；仅经用户确认后取消不再需要的任务。", "空出运行名额后重试，不重复提交同一视频。"],
    }
    for check in checks:
        if not check["ok"] and check["name"] in steps:
            check["code"] = f"{check['name'].upper()}_NOT_READY"
            check["next_steps"] = steps[check["name"]]
