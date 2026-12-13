"""Opt-in real MCP check for public short-video shares, using anonymous temp data.

Run with one or more public Douyin or Xiaohongshu share URLs. Each video must
have sound and be at least ten seconds long. Never confirms a full download.
"""

import argparse
import asyncio
import base64
import json
import os
import sys
import tempfile
from pathlib import Path

import av
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


async def verify(session, url):
    async def call(tool, **args):
        reply = await session.call_tool(tool, args)
        if reply.isError:
            raise ValueError(f"{tool} 调用失败，请检查链接与平台可用性")
        return json.loads(reply.content[0].text), reply.content

    info, _ = await call("inspect_video", url=url)
    if not info["ok"]:
        raise ValueError(info.get("error", "预检失败"))
    entry = info["entries"][0]
    duration = entry.get("duration") or 0
    if duration < 10:
        raise ValueError("请选择时长已知且至少 10 秒的有声视频")
    start = round(min(23, duration * 0.45), 2)
    job, _ = await call(
        "inspect_video_segment",
        video_url=url if entry.get("use_original_url") else entry["url"],
        start=start,
        end=start + 3,
        agent_can_view_video=True,
    )
    params = {"task_id": job["task_id"]}
    for _ in range(320):
        state, _ = await call("task", **params)
        if state["status"] in ("SUCCESS", "FAILED", "CANCELLED"):
            break
        await asyncio.sleep(0.5)
    else:
        await call("task", **params, action="cancel")
        raise ValueError("等待片段超时，已请求取消")
    result = state.get("result") or {}
    if result.get("acquisition") != "range" or not result.get("clip_path"):
        raise ValueError(state.get("message") or "未取得片段")
    assert not result.get("needs_confirmation") and not result["video_model_requested"]
    assert "xsec_token" not in json.dumps([info, state])
    with av.open(result["clip_path"]) as clip:
        assert clip.streams.video and clip.streams.audio
        assert abs(clip.duration / av.time_base - 3) < 0.25
    for kind in ("frame", "audio"):
        meta, content = await call(
            "task",
            **params,
            action="media",
            media_type=kind,
            **({"at": start + 1} if kind == "frame" else {}),
        )
        assert meta["media_type"] == kind
        data = base64.b64decode(content[1].data, validate=True)
        assert data.startswith(b"RIFF" if kind == "audio" else b"\xff\xd8\xff")
    print(
        f"{info['platform']} OK · {start:g}–{start + 3:g} 秒 · {result['downloaded_bytes'] / 1024**2:.2f} MiB · MP4、画面和音轨通过"
    )


async def main(root, urls):
    data = root / "data"
    params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "videonote_mcp"],
        cwd=str(root),
        env={
            "HOME": str(root),
            "PATH": os.environ.get("PATH", ""),
            "PYTHONPATH": str(Path(__file__).resolve().parents[1]),
            "VIDEONOTE_CONFIG_DIR": str(data / "config"),
            "VIDEONOTE_DATA_DIR": str(data),
            "VIDEONOTE_MODEL_DIR": str(data / "models"),
            "NOTE_OUTPUT_DIR": str(data / "note_results"),
            "DATABASE_URL": f"sqlite:///{data / 'video_note.db'}",
            "VIDEONOTE_VIDEO_DEPLOYMENT": "grid",
        },
    )
    failed = False
    async with (
        stdio_client(params) as (read, write),
        ClientSession(read, write) as session,
    ):
        await session.initialize()
        for index, url in enumerate(urls, 1):
            try:
                await verify(session, url)
            except (ValueError, AssertionError, OSError) as exc:
                print(f"样例 {index} 未通过 · {exc or '媒体校验失败'}")
                failed = True
    return int(failed)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("urls", nargs="+")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="vn-public-") as folder:
        raise SystemExit(asyncio.run(main(Path(folder).resolve(), args.urls)))
