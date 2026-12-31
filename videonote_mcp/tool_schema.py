"""MCP 输入约束及多个工具共用的参数说明。"""
from inspect import cleandoc
from typing import Annotated, Any, Literal

from mcp import types
from mcp.server.fastmcp import FastMCP
from pydantic import Field

from videonote_mcp.preferences import Style as Style
from videonote_mcp.preferences import validate_patch


class VideoNoteMCP(FastMCP):
    """SDK 1.x 在绑定参数时会忽略额外字段。以客户端看到的字段为准，先拒绝拼写错误。"""

    async def list_tools(self) -> list[types.Tool]:
        tools = await super().list_tools()
        for tool in tools:
            # Python 3.13 会在编译时移除 docstring 缩进。各版本给客户端同一份文本。
            if tool.description:
                tool.description = cleandoc(tool.description)
            tool.inputSchema["additionalProperties"] = False
        return tools

    async def call_tool(self, name: str, arguments: dict[str, Any]):
        # 尤其不能把 cleanup(taskId=...) 静默变成一次全局清理。
        # 直接查 SDK 1.x 注册的参数，避免每次 task 轮询都重新构造整份工具目录。
        tool = self._tool_manager.get_tool(name)
        if tool is not None:
            fields = tool.parameters["properties"]
            if arguments.keys() - fields.keys():
                raise ValueError(
                    f"{name} 含不支持的参数。仅可传 {', '.join(fields)}。"
                    "凭证只在用户终端配置，不要通过 MCP 传入。"
                )
        # FastMCP 会对可选参数预解析 JSON，字符串 "null" 会丢失原本指定的清理范围。
        task_id = arguments.get("task_id")
        if name == "cleanup" and isinstance(task_id, str) and task_id.strip() == "null":
            raise ValueError("清理单个任务请传完整 task_id，不能传字符串 null。")
        if name == "update_config":
            # Validate before SDK coercion. Its validation trace can include the original secret.
            if "changes" in arguments:
                arguments = {**arguments, "changes": validate_patch(arguments["changes"])}
            if not isinstance(arguments.get("dry_run", False), bool):
                raise ValueError("dry_run 必须是布尔值。")
            reset = arguments.get("reset")
            if reset is not None and not (isinstance(reset, list) and all(isinstance(k, str) for k in reset)):
                raise ValueError("reset 必须是字段名数组。")
        return await super().call_tool(name, arguments)


# MCP 按工具而非 action 声明副作用。混合工具以风险最高的分支为准。
READ_LOCAL = types.ToolAnnotations(readOnlyHint=True, openWorldHint=False)
READ_NETWORK = types.ToolAnnotations(readOnlyHint=True, openWorldHint=True)
SUBMIT = types.ToolAnnotations(
    readOnlyHint=False, destructiveHint=False, idempotentHint=False, openWorldHint=True,
)
MODIFY_LOCAL = types.ToolAnnotations(
    readOnlyHint=False, destructiveHint=True, idempotentHint=False, openWorldHint=False,
)
MODIFY_NETWORK = types.ToolAnnotations(
    readOnlyHint=False, destructiveHint=True, idempotentHint=False, openWorldHint=True,
)

# 单条、批量与素材任务共用相同的类型与说明。
NoteFormat = Literal["toc", "link", "screenshot", "summary"]
Source = Annotated[str, Field(description="公开视频链接、含单条链接的分享文案，或数据目录内的本地路径、file:// URI。")]
Platform = Annotated[str | None, Field(description="通常省略以自动识别。仅在已知平台时指定，如 bilibili、youtube、local。")]
MediaMode = Annotated[Literal["auto", "speed", "quality"] | None, Field(
    description="默认按配置。auto 按需取画面，speed 仅读缓存或字幕，quality 获取音视频。"
)]
Intent = Annotated[str, Field(description="用户的目标，如「复现操作步骤」，供 auto 判断是否需要画面。")]
VideoModel = Annotated[bool, Field(description="指定已配置的辅助视频模型。远程服务可能上传素材并收费，须经用户授权。")]
CanViewVideo = Annotated[bool, Field(description="Agent 能直接分析连续视频才为 true。否则传 false，需画面时使用辅助模型。")]
Visual = Annotated[bool | None, Field(description="省略由素材策略决定。true 请求画面，与 speed 冲突。false 仅取文字。")]
Interval = Annotated[int | None, Field(description="抽帧间隔，单位秒。省略用配置，0 使用默认间隔 6 秒。")]
Grid = Annotated[list[int] | None, Field(description="抽帧拼图的两个正整数维度，例如 [3, 3]。", min_length=2, max_length=2)]
Comments = Annotated[bool | None, Field(description="是否附带 B 站弹幕和热门评论。省略用配置，初始关闭。")]
CommentsLimit = Annotated[int | None, Field(description="启用评论时的条数上限。默认 20，小于 1 按 1 处理。")]
Quality = Annotated[Literal["fast", "medium", "slow"], Field(description="下载质量档位。是否需要音视频由 media_mode 决定。")]
Provider = Annotated[str | None, Field(description="已配置的后备 LLM 供应商 ID。省略用 get_config 返回的 note_defaults.provider_id。")]
Model = Annotated[str | None, Field(description="上述供应商的模型名。省略用该供应商的默认模型或首个已登记模型。")]
Formats = Annotated[list[NoteFormat] | None, Field(description="笔记附加项，可组合目录、时间链接、截图和摘要。")]
NoteStyle = Annotated[Style | None, Field(description="本次笔记的写作风格。省略用配置，初始为 detailed。")]
Screenshot = Annotated[bool | None, Field(description="在笔记中插入截图。也可在 format 中指定 screenshot，与 speed 冲突。")]
Links = Annotated[bool, Field(description="在笔记中加入跳转到原片时间点的链接。")]
NotesDir = Annotated[str | None, Field(description="便携笔记副本的输出目录，支持 file://，默认限制在数据目录内。")]
Extras = Annotated[str | None, Field(description="追加到后备 LLM 提示词的写作要求，例如「列出操作清单」。")]
