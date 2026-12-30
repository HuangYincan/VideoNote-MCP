"""Check an sdist and wheel against this checkout before publishing. No imports from the package."""

import argparse
import hashlib
import json
import tarfile
import tomllib
import zipfile
from email.parser import BytesParser
from pathlib import Path, PurePosixPath

ROOT = Path(__file__).resolve().parents[1]
FORBIDDEN = {
    "skills",
    "commands",
    ".claude",
    ".codex",
    ".venv",
    ".git",
    "node_modules",
    ".playwright-mcp",
    "__pycache__",
    ".pytest_cache",
    ".ruff_cache",
}
PRIVATE = {
    "app_config.json",
    "setup_ui.json",
    "downloader.json",
    "fernet.key",
    ".mcp.json",
    ".env",
    "SKILL.md",
}


def check_member(name: str) -> None:
    path = PurePosixPath(name)
    if (
        not path.parts
        or path.is_absolute()
        or ".." in path.parts
        or "\\" in name
        or path.parts[0] in ("data", "models", "config", "logs", "note_results", "dist")
        or FORBIDDEN.intersection(path.parts)
        or path.name in PRIVATE
        or path.suffix in (".db", ".sqlite3", ".log", ".pyc", ".bak")
    ):
        raise ValueError(f"Unexpected distribution member: {name}")


def verify(dist: Path, tag: str | None = None) -> None:
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))[
        "project"
    ]
    name, version = project["name"], project["version"]
    if tag is not None and tag != "v" + version:
        raise ValueError(f"Tag {tag!r} does not match v{version}")
    stem = f"{name}-{version}"
    wheel, source = dist / f"{stem}-py3-none-any.whl", dist / f"{stem}.tar.gz"
    required = {
        path.relative_to(ROOT).as_posix()
        for package in ("app", "videonote_mcp")
        for path in (ROOT / package).rglob("*.py")
    }
    templates = "videonote_mcp/templates/"
    provenance = json.loads(
        (ROOT / templates / "provenance.json").read_text(encoding="utf-8")
    )
    required.update(templates + path for path in provenance["files"])
    required.update({templates + "provenance.json", templates + "README.md"})
    required.add("app/db/builtin_providers.json")
    required.add("videonote_mcp/setup_en.json")
    with zipfile.ZipFile(wheel) as archive, tarfile.open(source) as sdist:
        members = set()
        for member in sdist:
            path = PurePosixPath(member.name)
            if path.parts[:1] != (stem,) or not (member.isfile() or member.isdir()):
                raise ValueError(f"Unexpected sdist entry: {member.name}")
            if member.isdir():
                continue
            relative = path.relative_to(stem).as_posix()
            check_member(relative)
            if relative in members:
                raise ValueError(f"Duplicate sdist member: {relative}")
            members.add(relative)
        names = archive.namelist()
        if len(names) != len(set(names)):
            raise ValueError("Duplicate wheel member")
        for entry in names:
            check_member(entry)
            if entry.split("/", 1)[0] not in (
                "app",
                "videonote_mcp",
                f"{stem}.dist-info",
            ):
                raise ValueError(f"Unexpected wheel entry: {entry}")
        source_only = {
            "LICENSE",
            "pyproject.toml",
            "tools/release-constraints.txt",
            "tools/wemm/build.py",
            "tools/wemm/probe.cpp",
            "tools/wemm/videonote.cmake",
        }
        missing = (required - set(names)) | ((required | source_only) - members)
        if missing:
            raise ValueError(f"Missing packaged files: {sorted(missing)}")
        for entry in sorted(required | source_only):
            expected = (ROOT / entry).read_bytes()
            if (
                (entry in required and archive.read(entry) != expected)
                or sdist.extractfile(f"{stem}/{entry}").read() != expected
            ):
                raise ValueError(f"Packaged file differs from checkout: {entry}")
        metadata = [
            archive.read(f"{stem}.dist-info/METADATA"),
            sdist.extractfile(f"{stem}/PKG-INFO").read(),
        ]
        for raw in metadata:
            headers = BytesParser().parsebytes(raw, headersonly=True)
            if headers["Name"] != name or headers["Version"] != version:
                raise ValueError("Distribution metadata version mismatch")
        if (
            archive.read(f"{stem}.dist-info/licenses/LICENSE")
            != (ROOT / "LICENSE").read_bytes()
        ):
            raise ValueError("Wheel license mismatch")
        print(
            f"Verified {stem}: {len(names)} wheel entries, {len(members)} source files, "
            f"{len(required)} matching files, {len(source_only)} source-only checks"
        )
    for path in (wheel, source):
        print(f"{hashlib.sha256(path.read_bytes()).hexdigest()}  {path.name}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dist", type=Path, default=ROOT / "dist")
    parser.add_argument("--tag")
    args = parser.parse_args()
    verify(args.dist, args.tag)
