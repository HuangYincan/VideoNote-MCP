"""Build a pinned VideoNote-compatible WeMM CLI, without model weights."""

import argparse
import json
import subprocess
import sys
from pathlib import Path

REVISION = "c076ad2b6b58d5233e5d103f5b0d504755898d1c"
HERE = Path(__file__).resolve().parent


def checkout(folder, url, revision):
    if not folder.exists() or not any(folder.iterdir()):
        subprocess.run(["git", "init", str(folder)], check=True)
        subprocess.run(
            ["git", "fetch", "--depth=1", url, revision], cwd=folder, check=True
        )
        subprocess.run(
            ["git", "checkout", "--detach", "FETCH_HEAD"], cwd=folder, check=True
        )
    head = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=folder, text=True)
    if head.strip() != revision:
        raise SystemExit(f"源码版本不符，请指定空的 --work-dir：{folder}")
    subprocess.run(
        ["git", "diff", "--exit-code", "--quiet", "HEAD", "--"], cwd=folder, check=True
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("backend", choices=("metal", "cuda", "cpu"))
    parser.add_argument(
        "--work-dir",
        type=Path,
        default=Path.home() / ".cache/videonote-wemm" / REVISION,
    )
    parser.add_argument("--prefix", type=Path)
    parser.add_argument("--jobs", type=int, default=4)
    args = parser.parse_args()
    if sys.platform == "win32":
        parser.error("腾讯源码使用 POSIX 接口，请在 WSL2 中运行构建命令和 VideoNote")
    if args.backend == "metal" and sys.platform != "darwin":
        parser.error("Metal 仅适用于 macOS")
    if args.backend == "cuda" and sys.platform != "linux":
        parser.error("本构建脚本的 CUDA 模式面向 Linux / WSL2")
    if args.jobs < 1:
        parser.error("--jobs 必须为正整数")

    source = args.work_dir.expanduser().resolve()
    native = source / "native"
    build = native / ("build-" + args.backend)
    prefix = (
        (
            args.prefix
            or Path.home()
            / ".local/share/videonote-mcp/runtimes"
            / (REVISION[:7] + "-" + args.backend)
        )
        .expanduser()
        .resolve()
    )
    checkout(source, "https://github.com/Tencent/WeMM-Video.git", REVISION)
    lock = json.loads((native / "llama.cpp.lock.json").read_text())
    checkout(native / "vendor/llama.cpp", lock["repository"], lock["revision"])
    # Tencent's CMake project verifies the source manifest and the llama.cpp lock file.
    subprocess.run(
        [
            "cmake",
            "-S",
            str(native),
            "-B",
            str(build),
            "-DCMAKE_BUILD_TYPE=Release",
            f"-DCMAKE_PROJECT_wemm_native_INCLUDE={HERE / 'videonote.cmake'}",
            f"-DCMAKE_INSTALL_PREFIX={prefix}",
            f"-DPython3_EXECUTABLE={sys.executable}",
            "-DGGML_METAL=" + ("ON" if args.backend == "metal" else "OFF"),
            "-DGGML_CUDA=" + ("ON" if args.backend == "cuda" else "OFF"),
            "-DGGML_METAL_EMBED_LIBRARY=ON",
            "-DGGML_OPENMP=OFF" if sys.platform == "darwin" else "-DGGML_OPENMP=ON",
        ],
        check=True,
    )
    subprocess.run(
        ["cmake", "--build", str(build), "--parallel", str(args.jobs)], check=True
    )
    subprocess.run(["cmake", "--install", str(build)], check=True)
    runner = prefix / "bin/wemm-native"
    print(f"VIDEONOTE_WEMM_RUNNER={runner}", flush=True)
    info = json.loads(
        subprocess.check_output([str(runner), "--videonote-probe"], timeout=60)
    )
    if args.backend != "cpu" and not info["gpu"]:
        raise SystemExit("已编译，但 GPU 计算检测失败，请检查驱动及运行环境")
    print(info)


if __name__ == "__main__":
    main()
