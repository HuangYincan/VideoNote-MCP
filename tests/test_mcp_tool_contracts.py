"""MCP discovery and behavior exercised without credentials or media downloads."""

import asyncio
import json
import os
from concurrent.futures import Future
from unittest.mock import Mock

import pytest
from mcp.shared.memory import create_connected_server_and_client_session

from videonote_mcp import server


def test_tools_describe_each_argument_and_operation():
    tools = asyncio.run(server.mcp.list_tools())
    for tool in tools:
        assert tool.title and tool.description, tool.name
        assert tool.description == tool.description.strip()
        assert "\n    " not in tool.description
        assert tool.annotations is not None, tool.name
        assert tool.inputSchema["additionalProperties"] is False
        fields = tool.inputSchema["properties"]
        for name, schema in fields.items():
            assert schema.get("description", "").strip(), (tool.name, name)
        assert not {"api_key", "cookie", "hf_token"} & fields.keys(), tool.name
    catalog = {tool.name: tool for tool in tools}
    assert {t.name for t in tools if t.annotations.readOnlyHint} == {
        "inspect_video", "list_tasks", "get_config", "health_check",
    }
    assert {t.name for t in tools if t.annotations.destructiveHint} == {
        "task", "process_media", "cleanup", "update_config",
    }
    assert {t.name for t in tools if t.annotations.openWorldHint is False} == {
        "task", "list_tasks", "cleanup", "update_config",
    }
    assert catalog["cleanup"].inputSchema["properties"]["dry_run"]["default"] is True
    assert catalog["cleanup"].inputSchema["properties"]["all_tasks"]["default"] is False
    assert catalog["generate_note"].inputSchema["properties"]["quality"]["enum"] == ["fast", "medium", "slow"]


@pytest.mark.parametrize("task_id", ["", "   "])
def test_blank_task_id_never_selects_global_cleanup(monkeypatch, task_id):
    delete = Mock(return_value={})
    monkeypatch.setattr(server, "cleanup_all_files", delete)
    monkeypatch.setattr(server, "_task_futures", {})
    with pytest.raises(ValueError, match="task_id"):
        server.cleanup(task_id=task_id)
    delete.assert_not_called()


@pytest.mark.parametrize("args", [
    {"task_id": "one", "dry_run": 0},
    {"dry_run": False, "all_tasks": "false"},
    {"task_id": "one", "dry_run": False, "include_note": "false"},
])
def test_python_cleanup_requires_boolean_flags(monkeypatch, args):
    delete = Mock(return_value={})
    monkeypatch.setattr(server, "cleanup_all_files", delete)
    monkeypatch.setattr(server, "cleanup_task_files", delete)
    with pytest.raises(ValueError, match="布尔"):
        server.cleanup(**args)
    delete.assert_not_called()


def test_cleanup_invalid_arguments_cannot_trigger_deletion(monkeypatch):
    delete = Mock(return_value={})
    monkeypatch.setattr(server, "cleanup_all_files", delete)
    monkeypatch.setattr(server, "cleanup_task_files", delete)
    monkeypatch.setattr(server, "_task_futures", {})

    async def exercise():
        async with create_connected_server_and_client_session(server.mcp) as client:
            for args in (
                {"taskId": "typo"}, {"task_id": "one", "dryRun": True},
                {"task_id": "one", "dry_run": False, "all_tasks": True},
                {"task_id": None, "dry_run": False}, {"task_id": "null", "dry_run": False},
                {"task_id": "null", "all_tasks": True, "dry_run": False},
                {"task_id": " null "}, {"all_tasks": True, "dry_run": "false"},
                {"dry_run": False}, {"all_tasks": True, "dry_run": 0},
                {"all_tasks": True, "dry_run": False, "taskId": "one"},
                {"task_id": "one", "dry_run": False, "include_note": "yes"},
            ):
                response = await client.call_tool("cleanup", args)
                assert response.isError, args
            for args in ({}, {"task_id": "one"}, {"all_tasks": True}):
                response = await client.call_tool("cleanup", args)
                assert not response.isError
                assert json.loads(response.content[0].text)["dry_run"]
            for name, args in (
                ("process_media", {"action": "template", "hf_token": "secret-value"}),
                ("get_config", {"api_key": "secret-value"}),
                ("list_tasks", {"unsupported": "secret-value"}),
            ):
                response = await client.call_tool(name, args)
                assert response.isError
                assert "secret-value" not in str(response)

    asyncio.run(exercise())
    delete.assert_not_called()


def test_single_task_preview_explains_scope_and_reports_running_work(monkeypatch):
    monkeypatch.setattr(server, "_task_futures", {"one": Future()})
    monkeypatch.setattr(server, "list_task_files", lambda tid: {"task_id": tid, "existing": ["note.md"]})
    delete = Mock()
    monkeypatch.setattr(server, "cleanup_task_files", delete)
    preview = json.loads(server.cleanup("one"))
    assert preview["dry_run"] and preview["running"] and not preview["include_note"]
    assert "保留" in preview["note"]
    preview = json.loads(server.cleanup("one", include_note=True))
    assert preview["running"] and preview["include_note"] and "删除任务目录" in preview["note"]
    delete.assert_not_called()


@pytest.mark.parametrize("failure", [
    {"errors": ["denied"]}, {"index_error": "locked"}, {"manifest_error": "read only"},
    {"cleaned": {"note_results": {"errors": ["failure"]}}},
])
def test_cleanup_partial_failure_reports_unsuccessful(monkeypatch, failure):
    monkeypatch.setattr(server, "_task_futures", {})
    global_cleanup = "cleaned" in failure
    monkeypatch.setattr(server, "cleanup_all_files" if global_cleanup else "cleanup_task_files",
                        Mock(return_value=dict(failure)))
    scope = {"all_tasks": True} if global_cleanup else {"task_id": "one"}
    response = json.loads(server.cleanup(**scope, dry_run=False))
    assert response == {**failure, "ok": False}


def test_health_reports_missing_ffprobe_separately(monkeypatch):
    monkeypatch.setattr(server.shutil, "which", {"ffmpeg": "/bin/ffmpeg"}.get)
    health = json.loads(server.health_check())
    checks = {check["name"]: check for check in health["checks"]}
    assert checks["ffmpeg"]["ok"] and not health["ok"]
    assert checks["ffprobe"]["code"] == "FFPROBE_NOT_READY"
    assert "ffprobe" in str(checks["ffprobe"]["next_steps"])


def test_inaccessible_model_cache_does_not_abort_diagnostics(tmp_path, monkeypatch):
    blocked = tmp_path / "not-a-directory"
    blocked.write_text("unchanged", encoding="utf-8")
    monkeypatch.setenv("VIDEONOTE_MODEL_DIR", str(blocked))
    monkeypatch.setenv("VIDEONOTE_CONFIG_DIR", str(tmp_path))
    monkeypatch.setenv("TRANSCRIBER_TYPE", "fast-whisper")
    result = json.loads(server.health_check())
    checks = {check["name"]: check for check in result["checks"]}
    assert "queue" in checks and not checks["transcriber"]["ok"]
    assert "VIDEONOTE_MODEL_DIR" in checks["transcriber"]["detail"]
    assert checks["transcriber"]["next_steps"]
    assert result["whisper_models"] == [] and result["whisper_models_error"]
    transcriber = json.loads(server.get_config())["transcriber"]
    assert not transcriber["ready"] and "VIDEONOTE_MODEL_DIR" in transcriber["reason"]
    assert blocked.read_text(encoding="utf-8") == "unchanged"


@pytest.mark.parametrize("batch, running, ready", [(False, False, False), (True, True, True)])
def test_health_matches_admission_for_reserved_and_batch_tasks(monkeypatch, batch, running, ready):
    future = Future()
    if running:
        future.set_running_or_notify_cancel()
    setattr(future, server._CONCURRENCY_RESERVED_ATTR, not batch)
    setattr(future, server._CONCURRENCY_BATCH_ATTR, batch)
    monkeypatch.setattr(server, "_MAX_WORKERS", 1)
    monkeypatch.setattr(server, "_task_futures", {"only": future})
    health = json.loads(server.health_check())
    check = next(c for c in health["checks"] if c["name"] == "queue")
    assert health["available_slots"] == int(ready)
    assert health["queue_length"] == 1
    assert check["ok"] is ready
    if ready:
        server._guard_concurrency()
    else:
        with pytest.raises(ValueError, match="上限"):
            server._guard_concurrency()


def test_effective_defaults_match_preflight_and_generation(monkeypatch):
    config = {"default_model:off": "wrong", "default_style": "tutorial"}
    disabled = {"id": "off", "enabled": 0, "api_key": "private-off"}
    enabled = {"id": "on", "enabled": 1, "api_key": "private-on"}
    monkeypatch.setattr(server, "get_app_config", lambda: config)
    monkeypatch.setattr(server.ProviderService, "get_all_providers", lambda: [disabled, enabled])
    monkeypatch.setattr(server.ProviderService, "get_provider_by_id", {"on": enabled, "off": disabled}.get)
    monkeypatch.setattr(server, "get_models_by_provider", lambda pid: [{"model_name": f"first-{pid}"}])
    monkeypatch.setenv("VIDEONOTE_DEFAULT_STYLE", "business")
    monkeypatch.setattr(server, "_guard_remote_url", Mock())
    monkeypatch.setattr(server, "_index_step_task", Mock())
    monkeypatch.setattr(server, "_write_status", Mock())
    submit = Mock()
    monkeypatch.setattr(server, "_submit_registered_task", submit)
    probe = Mock()
    monkeypatch.setattr(server, "probe_models", probe)
    for expected in (
        {"provider_id": "on", "model_name": "first-on", "style": "tutorial"},
        {"provider_id": "on", "model_name": "saved", "style": "business"},
    ):
        raw = server.get_config()
        assert "private-on" not in raw and "private-off" not in raw
        assert json.loads(raw)["note_defaults"] == expected
        ok, detail = server._preflight_provider(None)
        assert ok and expected["model_name"] in detail
        server.generate_note("https://example.com/v")
        assert {k: submit.call_args.kwargs[k] for k in expected} == expected
        config.pop("default_style", None)
        config["default_model:on"] = "saved"
    server.generate_note("https://example.com/v", style="academic", model_name="override")
    assert submit.call_args.kwargs["model_name"] == "override"
    assert submit.call_args.kwargs["style"] == "academic"
    assert not server._preflight_provider("off")[0]
    with pytest.raises(ValueError, match="停用"):
        server.generate_note("https://example.com/v", provider_id="off")
    with pytest.raises(ValueError, match="停用"):
        server.get_config(provider_id="off")
    probe.assert_not_called()


@pytest.mark.parametrize("status", ["SUCCESS", "CANCELLED", "FAILED"])
def test_terminal_elapsed_stops_at_completion(monkeypatch, tmp_path, status):
    monkeypatch.setattr(server, "NOTE_OUTPUT_DIR", tmp_path)
    folder = tmp_path / "job"
    folder.mkdir()
    path = folder / "status.json"
    path.write_text(json.dumps({"status": status, "started_at": 10}), encoding="utf-8")
    os.utime(path, (22, 22))
    assert json.loads(server.task("job"))["elapsed_secs"] == 12
    server._write_status("job", status)
    saved = json.loads(path.read_text(encoding="utf-8"))
    assert saved["started_at"] == 10 and saved["finished_at"] > 22
    os.utime(path, (100, 100))
    result = json.loads(server.task("job"))
    assert result["elapsed_secs"] == round(saved["finished_at"] - 10, 1)
    if status == "FAILED":
        assert "health_check" in result["next_steps"][0]


def test_long_material_pages_are_contiguous_without_changing_source(monkeypatch, tmp_path):
    monkeypatch.setattr(server, "NOTE_OUTPUT_DIR", tmp_path)
    folder = tmp_path / "lecture"
    folder.mkdir()
    (folder / "status.json").write_text('{"status":"SUCCESS","started_at":"NaN"}', encoding="utf-8")
    segments = [{"text": f"片段{i}", "start": i, "end": i + 1} for i in range(121)]
    full = " ".join(s["text"] for s in segments)
    original = {"kind": "material", "transcript": {"segments": segments, "full_text": full, "raw": "omit"}}
    path = folder / "result.json"
    path.write_text(json.dumps(original), encoding="utf-8")
    status = json.loads(server.task("lecture"))
    assert status["elapsed_secs"] is None
    preview = status["result"]["transcript"]
    assert "raw" not in preview and preview["segments"] == segments[:50]
    assert "片段50" not in preview["full_text"]
    assert preview["meta"]["truncated"] and "50-100" in status["next_steps"][0]
    restored = list(preview["segments"])
    for span in ("50-100", "100-121"):
        assert preview["meta"]["next_segment_range"] == span
        preview = json.loads(server.task("lecture", action="transcript", segment_range=span))
        restored.extend(preview["segments"])
    assert preview["meta"]["next_segment_range"] is None and restored == segments
    assert json.loads(server.task("lecture", action="transcript", segment_range="all"))["full_text"] == full
    assert json.loads(path.read_text(encoding="utf-8")) == original


def test_batch_submits_signed_url_but_does_not_echo_it(monkeypatch):
    signed = "https://www.xiaohongshu.com/explore/x?xsec_token=private&p=2"
    monkeypatch.setattr("app.services.inspect.inspect_video", Mock(return_value={
        "ok": True, "kind": "single", "platform": "xiaohongshu",
    }))
    generate = Mock(return_value='{"task_id":"one","status":"PENDING"}')
    monkeypatch.setattr(server, "generate_note", generate)
    result = server.batch_generate_notes(f"分享 {signed} 快来看看")
    assert generate.call_args.args[0] == signed
    assert "private" not in result and "xsec_token" not in result
    assert json.loads(result)["tasks"][0]["url"] == "https://www.xiaohongshu.com/explore/x?p=2"


def test_partial_playlist_reports_unsent_episodes_even_if_all_visible_entries_submitted(monkeypatch):
    monkeypatch.setattr("app.services.inspect.inspect_video", Mock(return_value={
        "ok": True, "kind": "multi", "platform": "youtube", "total": 100, "truncated": True,
        "entries": [{"p": 1, "url": "https://www.youtube.com/watch?v=one"}],
    }))
    generate = Mock(return_value='{"task_id":"one","status":"PENDING"}')
    monkeypatch.setattr(server, "generate_note", generate)
    result = json.loads(server.batch_generate_notes("https://www.youtube.com/playlist?list=demo"))
    assert result["submitted"] == 1 and result["remaining"] == 99 and result["truncated"]
    assert result["tasks"][0]["url"].endswith("?v=one")
