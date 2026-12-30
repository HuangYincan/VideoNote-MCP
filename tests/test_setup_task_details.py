"""Setup task browsing with real disk artifacts; no network, ASR or LLM calls."""
import json
from types import SimpleNamespace
from unittest import mock

import pytest

from videonote_mcp import cli
from videonote_mcp.setup_i18n import setup_language
from videonote_mcp.task_details import (
    read_task_details,
    task_display_title,
    transcript_text,
)


def write_json(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")


@pytest.fixture
def task(tmp_path, monkeypatch):
    root = tmp_path / "note_results"
    monkeypatch.setenv("NOTE_OUTPUT_DIR", str(root))
    record = {"task_id": "demo", "title": "视频学习笔记", "platform": "youtube",
              "status": "PENDING", "created_at": "2026-10-14T12:30:00"}
    directory = root / record["task_id"]
    write_json(directory / "status.json", {"status": "SUCCESS", "message": "完成"})
    write_json(directory / "source.json", {"kind": "note", "platform": "youtube",
                                          "input": "https://www.youtube.com/watch?v=abcdefghijk"})
    (directory / "gen").mkdir()
    (directory / "gen" / "note.md").write_text("# 学习笔记\n\n这是完整笔记。", encoding="utf-8")
    write_json(directory / "gen" / "transcript.json", {
        "language": "zh", "full_text": "视频原文", "segments": [{"start": 62, "end": 65, "text": "视频原文"}],
    })
    monkeypatch.setattr("app.db.video_task_dao.list_tasks", lambda: [record])
    monkeypatch.setattr(cli, "_show_header", lambda *_: None)
    monkeypatch.setattr(cli, "_press_any_key", lambda: None)
    return record, directory, root


class ScriptedPrompts:
    def __init__(self, answers):
        self.answers = iter(answers)
        self.choices = []
        self.confirmations = []

    def confirm(self, message, default, keybindings):
        self.confirmations.append((message, default))
        return SimpleNamespace(execute=lambda: next(self.answers))

    def select(self, message, choices, keybindings, default=None):
        self.choices.append(choices)
        answer = next(self.answers)
        if isinstance(answer, BaseException):
            raise answer
        assert answer in [choice["value"] for choice in choices]

        return SimpleNamespace(execute=lambda: answer)


def test_details_prefer_disk_status_and_note_over_index_and_result(task):
    record, directory, root = task
    write_json(directory / "result.json", {"markdown": "旧的笔记", "transcript": {"full_text": "旧转写"}})
    before = {path: path.read_bytes() for path in directory.rglob("*") if path.is_file()}
    detail = read_task_details(record, root)
    assert detail["status"] == "SUCCESS" and not detail["status_from_index"]
    assert "完整笔记" in detail["markdown"]
    assert detail["transcript"]["full_text"] == "视频原文"
    assert detail["source"].endswith("v=abcdefghijk")
    assert detail["note_paths"] == [directory / "gen" / "note.md"]
    assert before == {path: path.read_bytes() for path in directory.rglob("*") if path.is_file()}


def test_browse_note_transcript_files_and_return_to_list(task, capsys):
    _, directory, _ = task
    (directory / "raw").mkdir()
    (directory / "raw" / "video.mp4").write_bytes(b"test")
    inq = ScriptedPrompts(["demo", "note", "back", "transcript", "back", "files", "back", "back", "back"])
    cli._wizard_data_list(inq)
    output = capsys.readouterr().out
    assert "生成笔记" in output and "原始来源" in output
    assert "这是完整笔记。" in output
    assert "[00:01:02 → 00:01:05] 视频原文" in output
    assert str(directory / "raw" / "video.mp4") in output
    assert "[已完成]" in inq.choices[0][0]["name"]  # Index still says PENDING.
    assert [choice["value"] for choice in inq.choices[-1]] == ["demo", "refresh", "back"]


def test_english_task_view_preserves_artifacts_and_cleanup_scope(task, capsys):
    record, directory, _ = task
    note = directory / "gen" / "note.md"
    note.write_text("# 取消 {0}\n\n> 来源链接：https://example.com/\n\n原文", encoding="utf-8")
    original = note.read_bytes()
    browse = ScriptedPrompts(["demo", "note", "back", "back", "back"])
    clean = ScriptedPrompts(["demo", False, True])
    with setup_language("en"):
        cli._wizard_data_list(browse)
        with mock.patch("app.utils.task_manifest.cleanup_task_files", return_value={"deleted": []}) as cleanup:
            cli._wizard_data_cleanup_one(clean)
    output = capsys.readouterr().out
    assert "[Completed]" in browse.choices[0][0]["name"]
    assert browse.choices[1][0]["name"] == "Read notes"
    assert "取消 {0}" in output and "原文" in output
    assert "Remove assets only" in clean.confirmations[0][0]
    assert all(record["title"] in message and not default for message, default in clean.confirmations)
    cleanup.assert_called_once_with(record["task_id"], include_note=False)
    assert note.read_bytes() == original


def test_cleanup_and_browse_use_same_readable_names(task, monkeypatch):
    record, _, _ = task
    other = dict(record, task_id="other-id-12345678", status="FAILED")
    monkeypatch.setattr("app.db.video_task_dao.list_tasks", lambda: [record, other])
    browse, clean = ScriptedPrompts(["back"]), ScriptedPrompts(["back"])
    cli._wizard_data_list(browse)
    cli._wizard_data_cleanup_one(clean)
    choices = clean.choices[0]
    assert choices[:2] == browse.choices[0][:2]
    assert [row["value"] for row in choices] == ["demo", "other-id-12345678", "back"]
    assert all(row["name"].startswith("视频学习笔记") for row in choices[:2])
    assert "[已完成]" in choices[0]["name"] and "2026-10-14 12:30" in choices[0]["name"]
    assert "[失败]" in choices[1]["name"] and "other-id" in choices[1]["name"]


@pytest.mark.parametrize("placeholder", ["", "demo", "youtube", "（无标题）", None])
def test_legacy_task_titles_fall_back_to_saved_artifacts(task, placeholder):
    record, directory, root = task
    record["title"] = placeholder
    write_json(directory / "gen" / "audio.json", {"title": "原始视频标题"})
    for expected in ("学习笔记", "原始视频标题"):
        clean = ScriptedPrompts(["back"])
        cli._wizard_data_cleanup_one(clean)
        assert clean.choices[0][0]["name"].startswith(expected)
        assert read_task_details(record, root)["title"] == expected
        (directory / "gen" / "note.md").unlink(missing_ok=True)
    assert record["title"] == placeholder


def test_cleanup_uses_readable_local_name_and_does_not_display_remote_link(task):
    record, directory, _ = task
    (directory / "gen" / "note.md").unlink()
    record.update(title="local", platform="local")
    write_json(directory / "source.json", {"kind": "material", "platform": "local",
                                           "input": "file:///secret/lesson%201.mp4"})
    clean = ScriptedPrompts(["back"])
    cli._wizard_data_cleanup_one(clean)
    assert clean.choices[0][0]["name"].startswith("lesson 1")
    assert "secret" not in clean.choices[0][0]["name"]
    record.update(title="https://example.com/video?token=private", platform="bilibili")
    write_json(directory / "source.json", {"kind": "material", "platform": "bilibili",
                                           "input": "https://example.com/video?token=private"})
    clean = ScriptedPrompts(["back"])
    cli._wizard_data_cleanup_one(clean)
    name = clean.choices[0][0]["name"]
    assert "B 站" in name and "素材" in name and "private" not in name


def test_legacy_large_material_keeps_early_title_without_loading_transcript(task):
    record, directory, root = task
    record.update(title="youtube", video_id="abcdefghijk")
    (directory / "gen" / "note.md").unlink()
    (directory / "gen" / "audio.json").write_text("broken")
    result = directory / "result.json"
    write_json(result, {"kind": "material", "title": "有字幕的长课", "transcript": "长" * 100000})
    with mock.patch("pathlib.Path.read_text", side_effect=AssertionError("unbounded read")):
        assert task_display_title(record, root) == "有字幕的长课"
    write_json(result, {"kind": "material", "title": "abcdefghijk"})
    write_json(directory / "source.json", {"platform": "youtube", "kind": "segment"})
    assert task_display_title(record, root) == "YouTube · 片段回看"


def test_local_title_can_equal_video_id_and_needs_no_metadata_reads(task):
    record, _, root = task
    record.update(platform="local", title="产品设计周会", video_id="产品设计周会")
    with mock.patch("pathlib.Path.open", side_effect=AssertionError("unexpected disk read")):
        assert task_display_title(record, root) == "产品设计周会"


def test_cleanup_ignores_invalid_task_ids_before_reading_files(task, monkeypatch, capsys):
    record, _, _ = task
    invalid = [{"task_id": value} for value in ("../outside", " padded ", "", None, 42)]
    monkeypatch.setattr("app.db.video_task_dao.list_tasks", lambda: [*invalid, record])
    prompts = ScriptedPrompts(["back"])
    with mock.patch.object(cli, "read_task_status", return_value="SUCCESS") as read:
        cli._wizard_data_cleanup_one(prompts)
    assert [row["value"] for row in prompts.choices[0]] == ["demo", "back"]
    assert read.call_count == 1
    assert "标识无效" in capsys.readouterr().out


def test_global_cleanup_warns_by_name_and_handles_damaged_status(task, capsys):
    record, directory, root = task
    write_json(directory / "status.json", {"status": "TRANSCRIBING"})
    write_json(root / "damaged" / "status.json", [])
    write_json(root / "damaged" / "source.json", {"kind": "material", "platform": "xiaohongshu"})
    prompts = ScriptedPrompts([False])
    with mock.patch("app.utils.task_manifest.cleanup_all_files") as cleanup:
        cli._wizard_data_cleanup_all(prompts)
    cleanup.assert_not_called()
    output = capsys.readouterr().out
    assert record["title"] in output and "小红书 · 准备素材" in output
    assert prompts.confirmations[0][1] is False


@pytest.mark.parametrize("failure", ["errors", "index_error", "manifest_error"])
def test_cleanup_incomplete_does_not_claim_success(task, capsys, failure):
    prompts = ScriptedPrompts(["demo", True, True])
    with mock.patch("app.utils.task_manifest.cleanup_task_files", return_value={failure: "failed"}):
        cli._wizard_data_cleanup_one(prompts)
    output = capsys.readouterr().out
    assert "视频学习笔记" in output and "未完全清理" in output and "✓ 已清理" not in output


def test_cleanup_confirms_title_and_uses_exact_selected_id(task, monkeypatch, capsys):
    record, _, _ = task
    other = dict(record, task_id="other-id-12345678", status="SUCCESS")
    monkeypatch.setattr("app.db.video_task_dao.list_tasks", lambda: [record, other])
    clean = ScriptedPrompts([other["task_id"], False, True])
    with mock.patch("app.utils.task_manifest.cleanup_task_files", return_value={"deleted": []}) as cleanup:
        cli._wizard_data_cleanup_one(clean)
    cleanup.assert_called_once_with(other["task_id"], include_note=False)
    assert len(clean.confirmations) == 2
    assert all("视频学习笔记" in message and not default for message, default in clean.confirmations)
    out = capsys.readouterr().out
    assert "other-id" in out and "已清理「视频学习笔记」" in out


@pytest.mark.parametrize("include_note", [False, True])
def test_cleanup_same_title_and_id_prefix_only_changes_selected_task(
    tmp_path, monkeypatch, include_note, request
):
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    from app.db import video_task_dao
    from app.db.models.video_tasks import VideoTask

    root = tmp_path / "note_results"
    monkeypatch.setenv("VIDEONOTE_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("NOTE_OUTPUT_DIR", str(root))
    engine = create_engine("sqlite://")
    request.addfinalizer(engine.dispose)
    VideoTask.__table__.create(engine)
    monkeypatch.setattr("app.db.engine.SessionLocal", sessionmaker(bind=engine))
    first, second = "abc123450001", "abc123450002"
    for tid in (first, second):
        directory = root / tid
        video_task_dao.insert_video_task(tid, "local", tid, "课程回放", "SUCCESS")
        write_json(directory / "status.json", {"status": "SUCCESS"})
        write_json(directory / "gen" / "transcript.json", {"full_text": tid})
        (directory / "gen" / "note.md").write_text(tid, encoding="utf-8")
        (directory / "raw").mkdir()
        (directory / "raw" / "video.mp4").write_bytes(tid.encode())

    def contents(tid):
        return {p.name: p.read_bytes() for p in (root / tid).rglob("*") if p.is_file()}

    before = contents(first)
    prompts = ScriptedPrompts([second, include_note, True])
    monkeypatch.setattr(cli, "_press_any_key", lambda: None)
    cli._wizard_data_cleanup_one(prompts)
    assert contents(first) == before
    remaining = {row["task_id"] for row in video_task_dao.list_tasks()}
    if include_note:
        assert remaining == {first}
        assert not (root / second).exists()
    else:
        assert remaining == {first, second}
        assert set(contents(second)) == {"status.json", "note.md"}
        assert contents(second)["note.md"] == second.encode()


def test_material_task_explains_agent_note_and_shows_comments(task, capsys):
    record, directory, _ = task
    (directory / "gen" / "note.md").unlink()
    write_json(directory / "source.json", {"kind": "material", "input": "/input/lecture.mp4", "platform": "local"})
    write_json(directory / "result.json", {"kind": "material", "comments_danmaku": "观众评论", "audio_path": "/missing/audio.wav"})
    inq = ScriptedPrompts(["comments", "back", "files", "back", "back"])
    cli._wizard_task_detail(inq, record)
    output = capsys.readouterr().out
    assert "供 Agent 撰写笔记" in output and "观众评论" in output
    assert "/input/lecture.mp4" in output
    assert "（文件缺失或已清理）" in output
    assert "note" not in [choice["value"] for choice in inq.choices[0]]


def test_failed_and_cleaned_tasks_remain_browsable(task, capsys):
    record, directory, _ = task
    (directory / "gen" / "note.md").unlink()
    (directory / "gen" / "transcript.json").unlink()
    write_json(directory / "status.json", {"status": "FAILED", "message": "下载失败"})
    cli._wizard_task_detail(ScriptedPrompts(["files", "back", "back"]), record)
    output = capsys.readouterr().out
    assert "下载失败" in output and "未生成可用笔记" in output
    assert "暂无可用文件" in output
    assert "https://www.youtube.com/watch?v=abcdefghijk" in output


def test_refresh_reads_new_status_and_new_note(task, capsys):
    record, directory, _ = task
    (directory / "gen" / "note.md").unlink()
    write_json(directory / "status.json", {"status": "TRANSCRIBING"})

    class RefreshPrompts(ScriptedPrompts):
        def select(self, **kwargs):
            prompt = super().select(**kwargs)
            if len(self.choices) == 1:
                write_json(directory / "status.json", {"status": "SUCCESS"})
                (directory / "gen" / "note.md").write_text("# 刷新后的笔记", encoding="utf-8")
            return prompt

    cli._wizard_task_detail(RefreshPrompts(["refresh", "note", "back", "back"]), record)
    output = capsys.readouterr().out
    assert "转写中" in output and "已完成" in output and "刷新后的笔记" in output


def test_long_content_pagination_and_back(task, capsys, monkeypatch):
    monkeypatch.setattr("shutil.get_terminal_size", lambda *_: (80, 24))
    content = "\n".join(f"正文第 {index} 行" for index in range(30))
    cli._task_preview(ScriptedPrompts(["next", "next", "prev", "back"]), "笔记预览", content)
    output = capsys.readouterr().out
    assert "正文第 0 行" in output and "正文第 29 行" in output


def test_escape_cancels_detail_then_returns_to_task_list(task):
    inq = ScriptedPrompts(["demo", KeyboardInterrupt(), "back"])
    cli._wizard_data_list(inq)
    assert inq.choices[-1][0]["value"] == "demo"


@pytest.mark.parametrize("key", ["\x03", "\x1b"])
def test_real_interrupt_keys_return_from_details(task, key):
    from InquirerPy import inquirer
    from prompt_toolkit.application import create_app_session
    from prompt_toolkit.input import create_pipe_input
    from prompt_toolkit.output import DummyOutput

    record, _, _ = task
    with create_pipe_input() as pipe, create_app_session(input=pipe, output=DummyOutput()):
        pipe.send_text(key)
        cli._wizard_task_detail(inquirer, record)


def test_empty_task_list_returns_without_prompt(task, capsys, monkeypatch):
    monkeypatch.setattr("app.db.video_task_dao.list_tasks", lambda: [])
    cli._wizard_data_list(ScriptedPrompts([]))
    assert "暂无任务记录" in capsys.readouterr().out


def test_fresh_setup_can_browse_and_clean_before_mcp_first_runs(tmp_path):
    """A shared pytest process has already imported the task model, hiding startup omissions."""
    import os
    import subprocess
    import sys
    from pathlib import Path

    data = tmp_path / "data"
    env = dict(os.environ, HOME=str(tmp_path), USERPROFILE=str(tmp_path), PYTHONUTF8="1",
               VIDEONOTE_DATA_DIR=str(data), VIDEONOTE_CONFIG_DIR=str(data / "config"),
               NOTE_OUTPUT_DIR=str(data / "note_results"), DATABASE_URL=f"sqlite:///{data / 'fresh.db'}")
    result = subprocess.run(
        [sys.executable, "-m", "videonote_mcp", "setup", "--plain"],
        cwd=Path(__file__).resolve().parents[1], env=env, input="6\n1\n\n2\n\n4\n8\n",
        capture_output=True, encoding="utf-8", timeout=30,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.count("暂无任务记录") == 2


def test_plain_text_browsing_supports_details(task, capsys, monkeypatch):
    answers = iter(["1", "1", "0", "0", "0"])
    monkeypatch.setattr(cli, "_ask", lambda *_args, **_kwargs: next(answers))
    cli._wizard_data_list(None)
    assert "这是完整笔记。" in capsys.readouterr().out


def test_corrupt_artifacts_fall_back_without_repair(task):
    record, directory, root = task
    (directory / "status.json").write_text("[]", encoding="utf-8")
    (directory / "gen" / "transcript.json").write_text("broken", encoding="utf-8")
    write_json(directory / "result.json", {"transcript": {"full_text": "备用转写"}})
    detail = read_task_details(record, root)
    assert detail["status"] == "PENDING" and detail["status_from_index"]
    assert detail["transcript"]["full_text"] == "备用转写"
    assert len(detail["warnings"]) == 2
    assert (directory / "gen" / "transcript.json").read_text() == "broken"


def test_portable_note_survives_missing_canonical_artifacts(task, tmp_path):
    record, directory, root = task
    (directory / "gen" / "note.md").unlink()
    portable = tmp_path / "我的笔记" / "note.md"
    portable.parent.mkdir()
    portable.write_text("> 来源链接：https://user:password@youtube.com/watch?v=abcdefghijk&token=secret\n\n# 便携笔记", encoding="utf-8")
    write_json(directory / "manifest.json", {"paths": [portable.as_uri()]})
    (directory / "source.json").unlink()
    detail = read_task_details(record, root)
    assert detail["note_paths"] == [portable]
    assert detail["kind"] == "note"
    assert detail["source"] == "https://youtube.com/watch?v=abcdefghijk"


def test_legacy_material_source_reconstructed_only_for_valid_identifier(task):
    record, directory, root = task
    (directory / "source.json").unlink()
    (directory / "gen" / "note.md").unlink()
    record.update(platform="bilibili", video_id="BV1xx_p3")
    detail = read_task_details(record, root)
    assert detail["source"] == "https://www.bilibili.com/video/BV1xx?p=3"
    assert "旧任务" in detail["source_hint"]
    record["video_id"] = "demo"
    assert read_task_details(record, root)["source"] == ""


def test_invalid_task_id_rejected_before_read(task):
    record, _, root = task
    record["task_id"] = "../../outside"
    with pytest.raises(ValueError, match="非法 task_id"):
        read_task_details(record, root)


def test_transcript_handles_empty_and_malformed_segments():
    assert transcript_text({"full_text": "全文", "segments": []}) == "全文"
    assert transcript_text({"full_text": "", "segments": [None, {"start": "bad", "end": None, "text": "文本"}]}) == "[? → ?] 文本"


@pytest.mark.parametrize("material", [False, True])
def test_submission_persists_source_before_worker_without_url_credentials(tmp_path, monkeypatch, material):
    from videonote_mcp import server

    monkeypatch.setattr(server, "NOTE_OUTPUT_DIR", tmp_path)
    monkeypatch.setattr(server, "_task_events", {})
    monkeypatch.setattr(server, "_task_futures", {})
    monkeypatch.setattr(server, "_batch_ctx", mock.Mock(bypass_guard=False))

    def submit(*args, **kwargs):
        data = json.loads((tmp_path / "queued" / "source.json").read_text())
        assert data == {"kind": "material" if material else "note", "platform": "youtube",
                        "input": "https://youtube.com/watch?v=abcdefghijk&p=2"}
        raise RuntimeError("executor unavailable")

    with mock.patch.object(server._pool, "submit", side_effect=submit):
        with pytest.raises(RuntimeError, match="executor unavailable"):
            server._submit_registered_task("queued", mock.Mock(), platform="youtube", material_only=material,
                                           video_url="https://user:password@youtube.com/watch?v=abcdefghijk&p=2&token=secret#private")
    assert not server._task_events and not server._task_futures


def test_source_write_failure_rolls_back_task_submission(tmp_path, monkeypatch):
    from videonote_mcp import server

    monkeypatch.setattr(server, "NOTE_OUTPUT_DIR", tmp_path)
    monkeypatch.setenv("NOTE_OUTPUT_DIR", str(tmp_path))
    monkeypatch.setenv("VIDEONOTE_DATA_DIR", str(tmp_path))
    task_id = "sourcefailure"
    write_json(tmp_path / task_id / "status.json", {"status": "PENDING"})
    monkeypatch.setattr(server.uuid, "uuid4", lambda: mock.Mock(hex=task_id))
    with mock.patch.object(server, "_index_step_task"), mock.patch.object(server, "_write_status"), \
         mock.patch.object(server, "_atomic_write_json", side_effect=OSError("disk full")), \
         mock.patch.object(server._pool, "submit") as submit:
        with pytest.raises(OSError, match="disk full"):
            server.prepare_note_material("https://youtube.com/watch?v=abcdefghijk", platform="youtube")
    submit.assert_not_called()
    assert not (tmp_path / task_id).exists()
