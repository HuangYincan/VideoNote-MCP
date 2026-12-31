"""User-approved preferences are shared between MCP, the CLI and new tasks."""
import asyncio
import json
import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import Mock

import pytest
from mcp.shared.memory import create_connected_server_and_client_session

from videonote_mcp import server


@pytest.fixture
def config_root(tmp_path, monkeypatch):
    root = tmp_path / "config"
    root.mkdir()
    monkeypatch.setenv("VIDEONOTE_CONFIG_DIR", str(root))
    monkeypatch.setenv("VIDEONOTE_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path / 'video_note.db'}")
    monkeypatch.setenv("NOTE_OUTPUT_DIR", str(tmp_path / "note_results"))
    monkeypatch.setattr(server, "DATA_DIR", tmp_path)
    for key in ("VIDEONOTE_MEDIA_MODE", "VIDEONOTE_ALLOW_EXTERNAL_PATHS", "VIDEONOTE_DEFAULT_STYLE",
                "VIDEONOTE_DEFAULT_EXPORT_FORMATS", "WHISPER_MODEL_SIZE"):
        monkeypatch.delenv(key, raising=False)
    return root


def update(changes=None, **kwargs):
    return json.loads(server.update_config(changes=changes, **kwargs))


def test_preview_save_readback_and_reset(config_root, monkeypatch):
    monkeypatch.setenv("VIDEONOTE_DEFAULT_STYLE", "business")
    monkeypatch.setenv("VIDEONOTE_DEFAULT_EXPORT_FORMATS", '["vtt"]')
    changes = {"agent_direct": True, "default_style": "tutorial", "media_mode": "auto",
               "default_screenshot": True, "include_comments": True, "comments_limit": 12,
               "video_interval": 8, "default_export_formats": [], "enable_preprocess": True,
               "transcriber_type": "fast-whisper", "whisper_model_size": "tiny"}
    preview = update(changes, dry_run=True)
    assert preview["dry_run"] and not preview["applied"] and set(preview["changed"]) == set(changes)
    assert not list(config_root.iterdir())
    assert update(changes)["applied"]
    result = json.loads(server.get_config())
    assert {k: result["preferences"][k] for k in changes} == changes
    assert result["note_defaults"]["style"] == server._default_style() == "tutorial"
    assert result["transcriber"]["whisper_model_size"] == "tiny"
    assert not update(changes)["changed"]
    assert update(reset=["default_style", "default_export_formats", "whisper_model_size"])["applied"]
    prefs = json.loads(server.get_config())["preferences"]
    assert prefs["default_style"] == "business" and prefs["default_export_formats"] == ["vtt"]
    assert prefs["whisper_model_size"] == "small" and prefs["comments_limit"] == 12


def test_configuration_fields_are_strict_and_secrets_never_echoed(config_root):
    async def exercise():
        async with create_connected_server_and_client_session(server.mcp) as client:
            for args in (
                {}, {"changes": {}}, {"changes": {"media_mode": None}},
                {"reset": ["api_key"]}, {"reset": ["media_mode", "media_mode"]},
                {"reset": ["media_mode"], "changes": {"media_mode": "auto"}},
                {"changes": {"default_style": "minimal"}, "dry_run": 0},
                {"changes": {"default_style": "bad-secret-value"}},
                {"changes": {"default_style": "academic", "api_key": "secret-value"}},
                {"changes": {"video_remote_base_url": "https://secret-value.invalid"}},
                {"changes": {"allow_external_paths": True}}, {"changes": {"allow_destructive_cleanup": True}},
                {"changes": {"default_screenshot": "false"}}, {"changes": {"comments_limit": True}},
                {"changes": {"video_interval": -1}}, {"changes": {"diarization_speakers": 0}},
                {"changes": {"default_export_formats": ["txt"]}},
                {"changes": {"whisper_model_size": "../secret-value"}},
                {"changes": {"transcriber_type": "fast-whisper", "cookie": "secret-value"}},
                {"changes": {"default_model": "sk-secret-value"}},
            ):
                result = await client.call_tool("update_config", args)
                assert result.isError, args
                assert "secret-value" not in str(result)
            assert not list(config_root.glob("*.json"))
            valid = {"default_style": "meeting_minutes", "default_export_formats": ["srt", "vtt"]}
            for dry_run in (True, False):
                result = await client.call_tool("update_config", {"changes": valid, "dry_run": dry_run})
                assert not result.isError, result
                assert json.loads(result.content[0].text)["applied"] == (not dry_run)
            assert json.loads(server.get_config())["preferences"]["default_style"] == "meeting_minutes"
            reset = await client.call_tool("update_config", {"reset": ["default_style"]})
            assert not reset.isError and server._default_style() == "detailed"

    asyncio.run(exercise())


def test_update_preserves_unrelated_values_and_unreadable_ciphertext(config_root):
    path = config_root / "app_config.json"
    old = {"hf_token": "enc:unreadable", "video_local_api_key": "enc:keep", "future": {"v": 1}}
    path.write_text(json.dumps(old))
    result = update({"default_style": "academic"})
    assert "enc:" not in str(result) and "future" not in str(result)
    assert json.loads(path.read_text()) == {**old, "default_style": "academic"}
    if os.name != "nt":
        assert path.stat().st_mode & 0o077 == 0


@pytest.mark.parametrize("bad", ["{", "[]", '{"a":1,"a":2}'])
def test_corrupt_settings_block_mixed_write_without_losing_original(config_root, bad):
    path = config_root / "transcriber.json"
    path.write_text(bad)
    with pytest.raises(ValueError):
        update({"default_style": "minimal", "diarization": True})
    assert path.read_text() == bad and not (config_root / "app_config.json").exists()


def test_preferences_constrain_output_and_report_environment_override(config_root, monkeypatch):
    monkeypatch.setenv("VIDEONOTE_MEDIA_MODE", "auto")
    outside = config_root.parent.parent / "outside"
    with pytest.raises(ValueError):
        update({"notes_dir": str(outside), "default_style": "tutorial"})
    assert not (config_root / "app_config.json").exists()
    target = config_root.parent / "笔记"
    result = update({"notes_dir": target.as_uri(), "media_mode": "speed"})
    assert "VIDEONOTE_MEDIA_MODE" in str(result["warnings"])
    prefs = json.loads(server.get_config())["preferences"]
    assert prefs["notes_dir"] == str(target) and prefs["media_mode"] == "auto"
    assert not target.exists()
    for value in ("https://example.com/notes", "file://remote-host/notes"):
        with pytest.raises(ValueError):
            update({"notes_dir": value})


@pytest.mark.parametrize("existing", [True, False])
def test_mixed_write_rolls_back_if_transcriber_save_fails(config_root, monkeypatch, existing):
    from videonote_mcp import preferences

    old = {"default_style": "business", "video_local_api_key": "enc:keep"}
    app = config_root / "app_config.json"
    if existing:
        app.write_text(json.dumps(old))
    real_write = preferences.write_json_atomic

    def fail_second(path, data):
        if path.name == "transcriber.json":
            raise PermissionError("denied")
        real_write(path, data)

    monkeypatch.setattr(preferences, "write_json_atomic", fail_second)
    with pytest.raises(ValueError, match="未保存"):
        update({"default_style": "minimal", "enable_preprocess": True})
    assert app.exists() is existing
    if existing:
        assert json.loads(app.read_text()) == old
    assert not (config_root / "transcriber.json").exists()


def test_refuse_linked_config_file_without_modifying_target(config_root):
    target = config_root.parent / "private.json"
    target.write_text('{"preserve":true}')
    (config_root / "app_config.json").symlink_to(target)
    with pytest.raises(ValueError, match="符号链接"):
        update({"default_style": "academic"})
    assert target.read_text() == '{"preserve":true}'


def test_automatic_exports_follow_updated_preferences(config_root, monkeypatch):
    monkeypatch.setattr(server, "NOTE_OUTPUT_DIR", config_root.parent / "note_results")
    transcript = {"language": "zh", "full_text": "第一步",
                  "segments": [{"start": 0, "end": 2, "text": "第一步"}]}
    update({"default_export_formats": ["srt", "json"]})
    assert set(server._auto_export_transcript("test", transcript)) == {"srt", "json"}
    update({"default_export_formats": []})
    assert not server._auto_export_transcript("other", transcript)


def test_choose_existing_provider_and_model_without_network(config_root, monkeypatch):
    rows = [{"id": "a", "api_key": "private-a"}, {"id": "b", "api_key": "private-b"},
            {"id": "empty", "api_key": ""}, {"id": "off", "api_key": "private-c", "enabled": 0}]
    monkeypatch.setattr(server.ProviderService, "get_all_providers", lambda: rows)
    probe = Mock()
    monkeypatch.setattr(server, "probe_models", probe)
    for pid in ("off", "empty", "missing"):
        with pytest.raises(ValueError):
            update({"default_provider_id": pid, "default_style": "tutorial"})
    assert not (config_root / "app_config.json").exists()
    result = update({"default_provider_id": "b", "default_model": "org/model:free"})
    assert "private" not in str(result)
    assert server._resolve_default_provider_id() == "b"
    assert server._default_model("b") == "org/model:free"
    update({"default_provider_id": "a", "default_model": "other"})
    assert server._resolve_default_provider_id() == "a"
    rows[0]["enabled"] = False
    assert server._resolve_default_provider_id() is None
    update(reset=["default_model", "default_provider_id"])
    assert server._resolve_default_provider_id() == "b"
    assert not update(reset=["default_model", "default_provider_id"])["applied"]
    assert server._default_model("b") == "org/model:free"
    probe.assert_not_called()


def cli(*args):
    return subprocess.run([sys.executable, "-m", "videonote_mcp", "config", *args],
                          text=True, capture_output=True, timeout=45)


def test_cli_roundtrip(config_root):
    params = ["default_style=business", "default_export_formats=srt,json", "enable_preprocess=true"]
    dry = cli("set", "--dry-run", *params)
    assert dry.returncode == 0, dry.stderr
    assert not json.loads(dry.stdout)["applied"] and not (config_root / "app_config.json").exists()
    assert not (config_root.parent / "video_note.db").exists()
    result = cli("set", *params)
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout)["applied"]
    assert json.loads(server.get_config())["preferences"]["default_export_formats"] == ["srt", "json"]
    update({"comments_limit": 8, "media_mode": "quality"})
    prefs = json.loads(cli("show").stdout)["preferences"]
    assert prefs["comments_limit"] == 8 and prefs["media_mode"] == "quality"
    assert prefs["enable_preprocess"] and prefs["default_style"] == "business"
    assert cli("reset", "default_style").returncode == 0
    assert server._default_style() == "detailed"
    for args in [["api_key=secret-value"], ["comments_limit=3", "comments_limit=4"]]:
        invalid = cli("set", *args)
        assert invalid.returncode != 0 and "secret-value" not in invalid.stderr + invalid.stdout
    assert json.loads(server.get_config())["preferences"]["comments_limit"] == 8


def test_concurrent_config_cli_and_mcp_writes_are_merged(config_root):
    values = {"default_style": "tutorial", "comments_limit": 12, "video_interval": 3}
    with ThreadPoolExecutor(max_workers=3) as pool:
        jobs = [pool.submit(cli, "set", f"{k}={v}") for k,v in values.items()]
        for _ in range(8):
            update({"default_screenshot": True})
        for job in jobs:
            result = job.result()
            assert result.returncode == 0, result.stderr
    assert json.loads((config_root/"app_config.json").read_text()) == {**values, "default_screenshot": True}
    assert not (config_root.parent / "video_note.db").exists()
