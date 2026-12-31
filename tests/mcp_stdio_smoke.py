"""隔离 stdio 冒烟：源码/wheel，验证工具、偏好、预检、转写导出与模板；不下载视频/模型。"""
import argparse
import asyncio
import base64
import hashlib
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import zipfile
from contextlib import closing
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

EXPECTED = sorted([
    "batch_generate_notes", "cleanup", "generate_note", "get_config", "health_check",
    "inspect_video", "inspect_video_segment", "list_tasks", "prepare_note_material", "process_media", "task",
    "update_config",
])
REPOSITORY = "https://github.com/HuangYincan/VideoNote-MCP"


def payload(result):
    assert not result.isError, result
    return json.loads(result.content[0].text)


async def smoke_artifacts(session: ClientSession, data: Path):
    """Exercise shared modules through the actual protocol, including packaged installs."""
    source = data / "本地 视频.mp4"
    source.write_bytes(b"metadata-only existence check")
    inspected = payload(await session.call_tool("inspect_video", {"url": source.as_uri()}))
    assert inspected["ok"] and inspected["entries"][0]["url"] == str(source)
    outside = data.parent / "outside.mp4"
    outside.write_bytes(b"must not expose")
    denied = payload(await session.call_tool("inspect_video", {"url": outside.as_uri()}))
    assert not denied["ok"] and "VIDEONOTE_ALLOW_EXTERNAL_PATHS" in denied["error"]

    task_id = "smoke-transcript"
    task_dir = data / "note_results" / task_id
    (task_dir / "gen").mkdir(parents=True)
    status_file = task_dir / "status.json"
    status_file.write_text('{"status":"SUCCESS"}', encoding="utf-8")
    cache = task_dir / "gen" / "transcript.json"
    cache.write_text("[]", encoding="utf-8")  # unusable cache must fall back everywhere
    transcript = {"language": "zh", "full_text": "离线共享转写",
                  "segments": [{"start": 0, "end": 1, "text": "离线共享转写"}]}
    (task_dir / "result.json").write_text(json.dumps({"transcript": transcript}), encoding="utf-8")
    # A transaction context commits the fixture but leaves the file open on Windows.
    with closing(sqlite3.connect(data / "video_note.db")) as db, db:
        db.execute("INSERT INTO video_tasks (video_id, platform, task_id, title, status, note_dir) VALUES (?, ?, ?, ?, ?, ?)",
                   (task_id, "local", task_id, "旧任务名", "SUCCESS", str(task_dir)))
    renamed = payload(await session.call_tool("task", {
        "task_id": task_id, "action": "rename", "title": "离线转写素材整理",
    }))
    assert renamed == {"ok": True, "task_id": task_id, "title": "离线转写素材整理"}
    status = payload(await session.call_tool("task", {"task_id": task_id}))
    assert status["result"]["title"] == renamed["title"]
    listed = payload(await session.call_tool("list_tasks"))
    assert next(task for task in listed if task["task_id"] == task_id)["title"] == renamed["title"]
    read = payload(await session.call_tool("task", {"task_id": task_id, "action": "transcript"}))
    assert read["ok"] and read["full_text"] == transcript["full_text"]
    resource = await session.read_resource(f"videonote://task/{task_id}/transcript")
    assert transcript["full_text"] in resource.contents[0].text
    exported = payload(await session.call_tool("process_media", {
        "task_id": task_id, "formats": ["srt", "vtt", "json"],
    }))
    assert exported["ok"] and set(exported["formats"]) == {"srt", "vtt", "json"}
    content = json.loads((task_dir / "gen" / "transcript.export.json").read_text(encoding="utf-8"))
    assert content["full_text"] == transcript["full_text"]
    assert cache.read_text(encoding="utf-8") == "[]"
    # A missing ID or misspelled flag must never turn a preview into a deletion.
    for args in ({}, {"task_id": task_id}, {"all_tasks": True}):
        assert payload(await session.call_tool("cleanup", args))["dry_run"] is True
    for args in ({"taskId": task_id}, {"task_id": task_id, "dryRun": True}, {"dry_run": False}):
        assert (await session.call_tool("cleanup", args)).isError
    assert cache.is_file()
    # Status is bounded, while paging and file exports still cover the whole transcript.
    segments = [{"start": i, "end": i + 1, "text": f"句{i}"} for i in range(53)]
    transcript = {"segments": segments, "full_text": " ".join(s["text"] for s in segments)}
    (task_dir / "result.json").write_text(json.dumps({
        "kind": "material", "transcript": transcript,
    }), encoding="utf-8")
    preview = payload(await session.call_tool("task", {"task_id": task_id}))["result"]["transcript"]
    assert len(preview["segments"]) == 50
    rest = payload(await session.call_tool("task", {
        "task_id": task_id, "action": "transcript", "segment_range": preview["meta"]["next_segment_range"],
    }))
    assert rest["meta"]["next_segment_range"] is None
    assert preview["segments"] + rest["segments"] == segments
    assert payload(await session.call_tool("process_media", {"task_id": task_id, "formats": ["json"]}))["ok"]
    saved = json.loads((task_dir / "gen" / "transcript.export.json").read_text(encoding="utf-8"))
    assert saved["full_text"] == transcript["full_text"] and len(saved["segments"]) == 53
    status_file.write_text('{"status":"FAILED"}', encoding="utf-8")
    failed = payload(await session.call_tool("process_media", {"task_id": task_id}))
    assert not failed["ok"] and "FAILED" in failed["error"]


async def smoke_segment(session: ClientSession, data: Path):
    if not all(shutil.which(name) for name in ("ffmpeg", "ffprobe")):
        print("Skipping offline clip test (requires FFmpeg and ffprobe)")
        return
    source = data / "片段源.mp4"
    subprocess.run([
        "ffmpeg", "-nostdin", "-v", "error", "-f", "lavfi", "-i",
        "testsrc2=size=256x144:duration=4:rate=10", "-f", "lavfi", "-i",
        "sine=duration=4", "-c:v", "libx264", "-c:a", "aac", str(source),
    ], check=True)
    # A fresh install can resolve a different PyAV than uv.lock. Exercise Whisper's
    # actual decoder without downloading weights or starting an inference job.
    from faster_whisper.audio import decode_audio

    samples = decode_audio(str(source), sampling_rate=16000)
    assert samples.ndim == 1 and 3.9 <= len(samples) / 16000 <= 4.1 and samples.any()
    job = payload(await session.call_tool("inspect_video_segment", {
        "video_url": str(source), "start": 0.5, "end": 2.5,
    }))
    params = {"task_id": job["task_id"]}
    for _ in range(100):
        reply = await session.call_tool("task", params)
        assert len(reply.content) == 1
        state = payload(reply)
        if state["status"] in ("SUCCESS", "FAILED", "CANCELLED"):
            break
        await asyncio.sleep(0.2)
    assert state["status"] == "SUCCESS", state
    result = state["result"]
    assert result["analysis_by"] == "agent" and not result["visual_analysis"]
    assert Path(result["clip_path"]).is_file() and result["clips"][0]["has_audio"]
    assert not result["frames"] and "sheet" not in result["clips"][0]
    assert "agent_can_view_video=False" in str(state["next_steps"])
    denied = await session.call_tool("inspect_video_segment", dict(params, agent_can_view_video=False))
    assert denied.isError and "辅助模型" in denied.content[0].text
    for kind in ("sheet", "frame", "audio"):
        args = dict(params, action="media", media_type=kind)
        if kind == "frame":
            args["at"] = 1.5
        reply = await session.call_tool("task", args)
        meta = payload(reply)
        assert meta["media_type"] == kind
        assert reply.structuredContent == {"result": reply.content[0].text}
        if kind == "frame":
            assert meta["clip_time"] == 1
        attachment = reply.content[1]
        assert attachment.type == ("audio" if kind == "audio" else "image")
        raw = base64.b64decode(attachment.data, validate=True)
        assert raw.startswith(b"RIFF" if kind == "audio" else b"\xff\xd8\xff")
    print("stdio OK: faster-whisper audio decode, MP4, timestamped sheet, frame and audio")


async def smoke(package_root: Path, data: Path, tools_json: Path | None = None):
    params = StdioServerParameters(
        command=sys.executable, args=["-m", "videonote_mcp"], cwd=str(data.parent),
        env={"PYTHONPATH": str(package_root), "PATH": os.environ.get("PATH", ""),
             "VIDEONOTE_DATA_DIR": str(data), "VIDEONOTE_CONFIG_DIR": str(data / "config"),
             "NOTE_OUTPUT_DIR": str(data / "note_results"),
             "DATABASE_URL": f"sqlite:///{data / 'video_note.db'}"},
    )
    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            init = await session.initialize()
            assert init.serverInfo.websiteUrl == REPOSITORY
            assert "health_check" in init.instructions and "process_media" in init.instructions
            tools = await session.list_tools()
            if tools_json:
                tools_json.write_text(tools.model_dump_json(by_alias=True, exclude_none=True, indent=2),
                                      encoding="utf-8")
            assert sorted(t.name for t in tools.tools) == EXPECTED
            for name in ("prepare_note_material", "generate_note", "batch_generate_notes"):
                fields = next(t for t in tools.tools if t.name == name).inputSchema["properties"]
                assert "media_mode" in fields and "intent" in fields and "api_key" not in fields
                assert fields["use_video_model"]["default"] is False
            segment = next(t for t in tools.tools if t.name == "inspect_video_segment")
            assert {"video_url", "task_id", "at", "step", "allow_full_download", "locate_only", "search_start", "search_end"} <= set(segment.inputSchema["properties"])
            assert not segment.inputSchema.get("required")
            assert segment.inputSchema["properties"]["use_video_model"]["default"] is False
            for tool in tools.tools:
                assert tool.title and tool.description and tool.annotations, tool.name
                assert tool.inputSchema["additionalProperties"] is False
                fields = tool.inputSchema["properties"]
                assert all(field.get("description") for field in fields.values()), tool.name
                assert not {"api_key", "cookie", "hf_token"} & fields.keys(), tool.name
                if tool.name in ("inspect_video_segment", "prepare_note_material"):
                    assert "agent_can_view_video" in tool.inputSchema["properties"]
                    assert "只能看" in tool.description
            process = next(t for t in tools.tools if t.name == "process_media")
            assert "template" in process.inputSchema["properties"]["action"]["enum"]
            task_tool = next(t for t in tools.tools if t.name == "task")
            assert "rename" in task_tool.inputSchema["properties"]["action"]["enum"]
            assert "title" in task_tool.inputSchema["properties"]
            assert "media" in task_tool.inputSchema["properties"]["action"]["enum"]
            health = payload(await session.call_tool("health_check"))
            config = payload(await session.call_tool("get_config"))
            assert {"provider_id", "model_name", "style"} <= config["note_defaults"].keys()
            changes = {"default_style": "tutorial", "default_export_formats": ["srt", "json"]}
            preview = payload(await session.call_tool("update_config", {"changes": changes, "dry_run": True}))
            assert not preview["applied"]
            assert (await session.call_tool("update_config", {"changes": {"api_key": "invalid"}})).isError
            saved = payload(await session.call_tool("update_config", {"changes": changes}))
            assert saved["applied"]
            current = payload(await session.call_tool("get_config"))["preferences"]
            assert {key: current[key] for key in changes} == changes
            payload(await session.call_tool("update_config", {"reset": list(changes)}))
            assert payload(await session.call_tool("get_config"))["preferences"] == config["preferences"]
            assert health["available_slots"] == health["max_workers"]
            assert health["project"]["repository"] == config["project"]["repository"] == REPOSITORY
            assert init.serverInfo.version == health["server_version"] == config["project"]["server_version"]
            assert health["data_dir"] == str(data)
            assert health["skill_refresh"] == ""
            for check in health["checks"]:
                if not check["ok"]:
                    assert check["next_steps"]
            await smoke_artifacts(session, data)
            await smoke_segment(session, data)
            resources = await session.list_resources()
            assert {"videonote://templates", "videonote://help/export"} <= {str(r.uri) for r in resources.resources}
            guide = await session.read_resource("videonote://help/export")
            assert "GUIDE.md" in guide.contents[0].text
            catalog = payload(await session.call_tool("process_media", {"action": "template"}))
            assert len(catalog["templates"]) == 3
            for template in catalog["templates"]:
                tid = template["id"]
                src = payload(await session.call_tool("process_media", {
                    "action": "template", "template_id": tid, "template_file": template["entrypoint"],
                }))
                assert src["content"]
                # 文件 URI 必须来自选定源码 / 解包后的 wheel，不能误用开发仓库的资源。
                assert all(f["uri"].startswith(package_root.as_uri() + "/") for f in src["files"])
                resource = await session.read_resource(f"videonote://templates/{tid}")
                assert json.loads(resource.contents[0].text)["template_id"] == tid
                out_dir = data / "exports" / tid
                copied = payload(await session.call_tool("process_media", {
                    "action": "template", "template_id": tid, "out_dir": str(out_dir),
                }))
                assert copied["copied"] and (out_dir / template["entrypoint"]).is_file()
                assert (out_dir / ("LICENSE" if template["format"] == "typst" else "LICENSE-LPPL-1.3c.txt")).is_file()
            traversal = await session.call_tool("process_media", {
                "action": "template", "template_id": "latex-math-note", "template_file": "../../config.json",
            })
            assert traversal.isError
    print(f"stdio OK: metadata, {len(EXPECTED)} tools, preferences, local inspection, transcript fallback/export, resources, 3 offline templates (licenses verified), path rejection")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--wheel", type=Path)
    parser.add_argument("--tools-json", type=Path, help="将实际 MCP tools/list 响应保存为 JSON，供 TDQS 离线检查")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="videonote-smoke-") as temporary:
        root = Path(temporary).resolve()
        package_root = Path(__file__).resolve().parents[1]
        if args.wheel:
            package_root = root / "wheel"
            with zipfile.ZipFile(args.wheel) as wheel:
                names = wheel.namelist()
                assert not any(n.startswith(("skills/", "commands/")) or n.endswith("/SKILL.md") for n in names)
                for name in names:
                    assert not Path(name).is_absolute() and ".." not in Path(name).parts
                wheel.extractall(package_root)
            templates = package_root / "videonote_mcp/templates"
            assert (templates / "README.md").is_file()
            provenance = json.loads((templates / "provenance.json").read_text())
            assert len(provenance["files"]) == 26
            for name, sha256 in provenance["files"].items():
                assert hashlib.sha256((templates / name).read_bytes()).hexdigest() == sha256
            # #81: uvx may resolve a different SDK and HTTP backend than uv.lock.
            # Run the same offline client tests against the unpacked wheel, outside the checkout.
            subprocess.run(
                [sys.executable, str(Path(__file__).resolve().with_name("test_openai_client.py"))],
                cwd=root,
                env={**os.environ, "PYTHONPATH": str(package_root),
                     "VIDEONOTE_DATA_DIR": str(root / "client-data"),
                     "VIDEONOTE_CONFIG_DIR": str(root / "client-data" / "config")},
                check=True,
            )
        # Exercise the catalog outside the checkout, using an isolated settings directory.
        env = {"PATH": os.environ.get("PATH", ""), "PYTHONPATH": str(package_root),
               "PYTHONIOENCODING": "utf-8", "VIDEONOTE_DATA_DIR": str(root / "setup")}
        if os.name == "nt":
            env["SYSTEMROOT"] = os.environ["SYSTEMROOT"]  # Required by asyncio on Windows.

        def setup(answers, *args):
            return subprocess.run(
                [sys.executable, "-m", "videonote_mcp", "setup", "--plain", *args],
                cwd=root, env=env, input=answers, stdout=subprocess.PIPE, encoding="utf-8", check=True, timeout=60,
            ).stdout

        switched = setup("9\n2\n8\n", "--lang", "zh")
        assert "9. 语言 / Language" in switched and "1. Agents" in switched and "Exited setup" in switched
        assert "1. Agents" in setup("8\n")  # A fresh process uses the saved language.
        assert "1. Agent 管理" in setup("8\n", "--lang", "zh")
        asyncio.run(smoke(package_root, root / "data", args.tools_json))


if __name__ == "__main__":
    main()
