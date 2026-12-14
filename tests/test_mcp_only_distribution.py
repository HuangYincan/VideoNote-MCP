"""MCP 独立分发：不安装/打包 Skills，工具协议保持兼容。"""
import json
import os
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path
from unittest import mock

from videonote_mcp import __version__, installer, server
from videonote_mcp.hardware import Hardware
from videonote_mcp.mcp_clients import Client

REPO = Path(__file__).resolve().parents[1]


def test_distribution_versions_and_cli_match(tmp_path):
    project = tomllib.loads((REPO / "pyproject.toml").read_text())["project"]
    plugin = json.loads((REPO / ".claude-plugin/plugin.json").read_text())
    packages = tomllib.loads((REPO / "uv.lock").read_text())["package"]
    locked = next(p for p in packages if p["name"] == project["name"])
    assert project["version"] == plugin["version"] == locked["version"] == __version__
    for flag in ("-V", "--version"):
        version = subprocess.check_output(
            [sys.executable, "-m", "videonote_mcp", flag], cwd=REPO, text=True,
            env={**os.environ, "VIDEONOTE_DATA_DIR": str(tmp_path / "unused")},
            timeout=10,
        )
        assert version.strip() == f"VideoNote-MCP v{__version__}"
    assert not (tmp_path / "unused").exists()


def test_skills_and_skill_commands_are_not_distributed():
    assert not (REPO / "skills").exists()
    assert not (REPO / "commands").exists()


def test_wheel_only_packages_mcp_and_pipeline():
    config = tomllib.loads((REPO / "pyproject.toml").read_text())
    assert config["tool"]["hatch"]["build"]["targets"]["wheel"]["include"] == [
        "videonote_mcp/**", "app/**",
    ]


def test_optional_plugin_only_registers_mcp():
    plugin = json.loads((REPO / ".claude-plugin/plugin.json").read_text())
    assert "skills" not in plugin
    assert "commands" not in plugin
    assert plugin["mcpServers"]["videonote"]["command"] == "uvx"
    assert plugin["mcpServers"]["videonote"]["args"] == ["videonote@latest"]


def test_health_check_keeps_legacy_field_without_skill_install_advice():
    result = json.loads(server.health_check(need_provider=False))
    assert result["skill_refresh"] == ""


def _installer(tmp_path):
    repo = tmp_path / "checkout with spaces"
    repo.mkdir()
    shutil.copy2(REPO / "install.sh", repo / "install.sh")
    cli = repo / ".venv/bin/videonote"
    cli.parent.mkdir(parents=True)
    cli.write_text("#!/bin/sh\nexit 0\n")
    cli.chmod(0o755)
    (cli.parent / "python").symlink_to(sys.executable)
    fakebin = tmp_path / "bin"
    fakebin.mkdir()
    uv = fakebin / "uv"
    uv.write_text("#!/bin/sh\nexit 0\n")
    uv.chmod(0o755)
    home = tmp_path / "home"
    home.mkdir()
    env = {**os.environ, "PATH": f"{fakebin}:/usr/bin:/bin", "HOME": str(home)}
    return repo, cli, fakebin, home, env


def test_installer_registers_mcp_without_installing_or_linking_skills(tmp_path):
    repo, cli, _, home, env = _installer(tmp_path)
    calls = tmp_path / "videonote-args"
    env["INSTALL_CALLS"] = str(calls)
    cli.write_text('#!/bin/sh\nprintf "%s\\n" "$@" > "$INSTALL_CALLS"\n')

    result = subprocess.run(
        ["/bin/bash", str(repo / "install.sh"), "--yes", "--client", "codex"], cwd=repo, env=env,
        stdin=subprocess.DEVNULL, capture_output=True, text=True, check=True,
    )

    assert calls.read_text().splitlines() == ["install", "--yes", "--client", "codex"]
    assert not (home / ".claude/skills").exists()
    assert "/videonote-setup" not in result.stdout


def test_installer_without_claude_still_delegates_to_python_preview(tmp_path):
    repo, cli, _, home, env = _installer(tmp_path)
    calls = tmp_path / "videonote-args"
    env["INSTALL_CALLS"] = str(calls)
    cli.write_text('#!/bin/sh\nprintf "%s\\n" "$@" > "$INSTALL_CALLS"\n')
    result = subprocess.run(
        ["/bin/bash", str(repo / "install.sh"), "--dry-run"], cwd=repo, env=env,
        stdin=subprocess.DEVNULL, capture_output=True, text=True, check=True,
    )

    assert calls.read_text().splitlines() == ["install", "--dry-run"]
    assert "安装 Python 依赖" in result.stdout
    assert not (home / ".claude/skills").exists()


def test_marketplace_does_not_reference_removed_assets():
    marketplace = json.loads((REPO / ".claude-plugin/marketplace.json").read_text())
    for plugin in marketplace["plugins"]:
        assert "skills" not in plugin
        assert "commands" not in plugin
        assert plugin["source"] == "./"


def test_example_config_works_without_a_source_checkout():
    config = json.loads((REPO / "examples/mcp.example.json").read_text())
    assert config["mcpServers"]["videonote"] == {
        "type": "stdio", "command": "uvx", "args": ["videonote@latest"],
    }


def test_existing_mcp_is_not_removed_or_overwritten_by_installer(tmp_path, monkeypatch):
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.setenv("VIDEONOTE_CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.setattr(installer, "find_runner", lambda _: "uvx")
    monkeypatch.setattr(installer, "inspect_hardware", lambda: Hardware("linux", "x86_64", False, False, False, "CPU"))
    path = tmp_path / "mcp.json"
    original = '{"mcpServers":{"videonote":{"command":"uvx","args":["videonote@latest"]}}}'
    path.write_text(original)
    monkeypatch.setattr(installer, "clients", lambda *_: [Client("cursor", path)])
    with mock.patch.object(installer, "runtime_action") as prepare, mock.patch.object(installer, "register") as register:
        assert installer.main(["--yes", "--client", "cursor", "--asr", "cpu"]) == 1
    prepare.assert_not_called()
    register.assert_not_called()
    assert path.read_text() == original
    assert not (tmp_path / ".claude/skills").exists()


def test_provider_preflight_uses_cli_instead_of_deleted_skill_command():
    with mock.patch.object(server, "_resolve_default_provider_id", return_value=None):
        ok, detail = server._preflight_provider(None)
    assert ok is False
    assert "videonote setup" in detail
    assert "/videonote-setup" not in detail


def test_installer_does_not_shadow_an_existing_plugin_mcp(tmp_path, monkeypatch):
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / ".claude"))
    monkeypatch.setenv("VIDEONOTE_CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.setattr(installer, "find_runner", lambda _: "uvx")
    monkeypatch.setattr(installer, "inspect_hardware", lambda: Hardware("linux", "x86_64", False, False, False, "CPU"))
    (tmp_path / ".claude").mkdir()
    (tmp_path / ".claude/settings.json").write_text('{"enabledPlugins":{"videonote@videonote":true}}')
    monkeypatch.setattr(installer, "clients", lambda *_: [Client("claude-code", tmp_path / ".claude/.claude.json", "claude")])
    with mock.patch.object(installer, "runtime_action") as prepare, mock.patch.object(installer, "register") as register:
        assert installer.main(["--yes", "--client", "claude-code", "--asr", "cpu"]) == 1
    prepare.assert_not_called()
    register.assert_not_called()


def test_source_config_pins_checkout_without_personal_configuration():
    config = json.loads((REPO / "examples/mcp.source.example.json").read_text())
    assert config["mcpServers"]["videonote"] == {
        "type": "stdio",
        "command": "uv",
        "args": [
            "--directory", "/absolute/path/to/VideoNote-MCP",
            "run", "--frozen", "videonote",
        ],
    }


def test_manual_json_matches_published_example():
    import re

    published_config = json.loads((REPO / "examples/mcp.example.json").read_text())
    text = (REPO / "docs/04-使用手册.md").read_text()
    blocks = re.findall(r"```json\n(.*?)\n```", text, re.DOTALL)
    parsed = [json.loads(block) for block in blocks]
    assert published_config in parsed


def test_readmes_link_to_installation_manual():
    for name in ("README.md", "README_EN.md"):
        assert "](docs/04-使用手册.md#安装)" in (REPO / name).read_text(), name


def test_architecture_diagram_is_mcp_only_without_embedded_assets():
    diagram = json.loads((REPO / "docs/videonote-mcp-architecture.excalidraw").read_text())
    assert diagram["type"] == "excalidraw"
    assert not diagram.get("files")
    text = "\n".join(e.get("text", "") for e in diagram["elements"])
    assert "MCP-only" in text
    assert "Skill" not in text
    assert "skills/" not in text
    assert "douyin" in text
