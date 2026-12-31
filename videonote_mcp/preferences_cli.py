"""JSON output for videonote config, independent of the MCP server and TUI."""
import argparse
import json
import sys

from app.db.model_dao import get_models_by_provider
from app.services.transcriber_config_manager import TranscriberConfigManager
from app.utils.local_paths import LocalPathPolicy
from videonote_mcp import preferences
from videonote_mcp.config import get_app_config


def _parse(items: list[str]) -> dict:
    fields = {}
    for item in items:
        key, sep, value = item.partition("=")
        if not sep or key in fields or key not in preferences.PreferencePatch.model_fields:
            raise ValueError("请使用不重复的 字段名=值。可用字段见 videonote config set --help。")
        if key == "default_export_formats":
            fields[key] = [part.strip() for part in value.split(",")] if value else []
        elif key in ("comments_limit", "video_interval", "diarization_speakers"):
            try:
                fields[key] = int(value)
            except ValueError:
                raise ValueError(f"{key} 需要整数。") from None
        elif key in ("include_comments", "agent_direct", "default_screenshot", "video_understanding",
                     "enable_preprocess", "diarization"):
            if value.lower() not in ("true", "false"):
                raise ValueError(f"{key} 需要 true 或 false。")
            fields[key] = value.lower() == "true"
        else:
            fields[key] = value
    return fields


def config_cli(argv: list[str]) -> None:
    parser = argparse.ArgumentParser(prog="videonote config", description="读取或修改非敏感设置，结果为 JSON。")
    actions = parser.add_subparsers(dest="action", required=True)
    actions.add_parser("show", help="查看当前生效的偏好")
    fields = "\n".join(f"  {key}  {field.description}"
                       for key, field in preferences.PreferencePatch.model_fields.items())
    for name, hint, usage in (("set", "保存一项或多项偏好", "KEY=VALUE"), ("reset", "恢复指定偏好的默认值", "KEY")):
        sub = actions.add_parser(name, help=hint, formatter_class=argparse.RawDescriptionHelpFormatter,
                                 description="布尔值用 true/false，格式用 srt,vtt,json。不要传入密钥、Cookie 或令牌。",
                                 epilog=fields)
        sub.add_argument("--dry-run", action="store_true", help="仅校验和预览，保留原设置")
        sub.add_argument("items", nargs="+", metavar=usage)
    args = parser.parse_args(argv)
    try:
        if args.action == "show":
            config = get_app_config()
            provider = preferences.default_provider(config)
            model = preferences.default_model(config, provider, get_models_by_provider)
            result = {"preferences": preferences.effective(
                config, TranscriberConfigManager().get_config(), provider, model,
            )}
        else:
            changes = _parse(args.items) if args.action == "set" else {}
            reset = args.items if args.action == "reset" else []
            result = preferences.update(
                changes, reset, dry_run=args.dry_run, paths=LocalPathPolicy.from_environment(),
            )
    except (ValueError, OSError) as exc:
        parser.error(str(exc))
    print(json.dumps(result, ensure_ascii=False), file=sys.stdout)
