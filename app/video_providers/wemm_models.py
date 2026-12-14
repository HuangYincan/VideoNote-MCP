"""Pinned Tencent GGUF releases. Only explicit CLI actions may fetch weights."""

import hashlib
import os
import shutil
from pathlib import Path

from app.utils.path_helper import get_model_dir

# Hugging Face model API siblings (LFS size and SHA-256) at the listed commits.
FILES = ("language.gguf", "mmproj.gguf", "audio.gguf")
BUNDLES = {
    "2B": (
        "0f56c419206d9ac9a360730e32986821784fe0e7",
        (
            (
                2512305792,
                "13dd7d543d2192c3acbcac902805a30ec853e1548705eb11f0e12e04e053f179",
            ),
            (
                668226688,
                "817c7d64075056b30b00deb5fa2cabf674b4aec39d62c144faeb3a0e99ced481",
            ),
            (
                2142112608,
                "dabe6de5222c4dbd0d3fb232ee67ebe5f068fd37edd434cbbda93a75b6aa9140",
            ),
        ),
    ),
    "4B": (
        "0104b562555132575e0a967a873717778cd99dee",
        (
            (
                5265885696,
                "5ee5bf9dc71ba80b01bfb8d33b6e6950e76d19b98409ab4b1b2d1eabf125211b",
            ),
            (
                672423040,
                "d8975168942007bb9e91f77ba309a1c5f96330bfedb4564238627548a5bca358",
            ),
            (
                2146317152,
                "e74dcf9b4dbbc6387f29f10110695c8d756259c44e5843b3c13bb4cd5f4c5f2f",
            ),
        ),
    ),
    "9B": (
        "0722bd9d5819e7ab70ec9fcd9db5133180ee10b6",
        (
            (
                11182547520,
                "80dacfa4eebaa7109e21385cce4d0d15f234527138d39b42439044c535fa0572",
            ),
            (
                918165536,
                "61993224fe1ee4aa38d905e68d8e15b87151072905b1f5703db47c8daf8f5c8d",
            ),
            (
                2158930752,
                "aa862a59ee88340d57496c2af498060ffcfaee85603220d8865340ab2dbd364d",
            ),
        ),
    ),
    "35BA3B": (
        "1291e077045cb30f64b3ec77c63789ec60113f4a",
        (
            (
                24280168480,
                "79eb545bf0bf8620c58c34f23284934848cdcd791b9b5e0b5f94af0949a65dae",
            ),
            (
                899283072,
                "98aa3b77e4c8cc128729dc6905259a3723b2dff9dce8555b597343abc2994ec0",
            ),
            (
                2142112576,
                "6c7ea32759c16060bf744954717712fca91b4783e7335ae4b23be34c3d49c095",
            ),
        ),
    ),
}


def runner():
    return shutil.which(os.environ.get("VIDEONOTE_WEMM_RUNNER") or "wemm-native")


def model_dir(size: str, directory: str = "") -> Path:
    if size not in BUNDLES:
        raise ValueError("未知的 WeMM GGUF 规格")
    if directory:
        return Path(directory).expanduser().resolve()
    return Path(get_model_dir("wemm-video")) / size / BUNDLES[size][0]


def total_size(size: str) -> int:
    return sum(n for n, _ in BUNDLES[size][1])


def matches(path: Path, expected: tuple[int, str], *, verify=False) -> bool:
    try:
        if not path.is_file() or path.stat().st_size != expected[0]:
            return False
        with path.open("rb") as f:
            if f.read(4) != b"GGUF":
                return False
            if verify:
                f.seek(0)
                return hashlib.file_digest(f, "sha256").hexdigest() == expected[1]
            return True
    except OSError:
        return False


def installed(size: str, directory: str = "", *, verify=False) -> bool:
    folder = model_dir(size, directory)
    return all(
        matches(folder / file, expected, verify=verify)
        for file, expected in zip(FILES, BUNDLES[size][1], strict=True)
    )


def download(size: str, *, tqdm_class=None) -> Path:
    from huggingface_hub import hf_hub_download

    folder = model_dir(size)
    revision, entries = BUNDLES[size]
    folder.mkdir(parents=True, exist_ok=True)
    missing = [
        (name, expect)
        for name, expect in zip(FILES, entries, strict=True)
        if not matches(folder / name, expect, verify=True)
    ]
    required = sum(expected[0] for _, expected in missing)
    if shutil.disk_usage(folder).free < required:
        raise RuntimeError(f"磁盘空间不足，剩余组件需要约 {required / 1e9:.2f} GB")
    for name, expected in missing:
        dest = folder / name
        try:
            hf_hub_download(
                repo_id=f"tencent/WeMM-Video-{size}-GGUF",
                revision=revision,
                filename=name,
                local_dir=str(folder),
                token=False,
                force_download=dest.exists(),
                **({"tqdm_class": tqdm_class} if tqdm_class else {}),
            )
        except Exception:  # noqa: BLE001 - hub exceptions may include signed URLs
            raise RuntimeError(
                f"下载 {name} 失败，请检查网络、磁盘和 Hugging Face 连接后重试"
            ) from None
        if not matches(dest, expected, verify=True):
            raise RuntimeError(f"{name} 校验失败，请重新下载")
    return folder
