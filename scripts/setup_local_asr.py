"""Install isolated SenseVoiceSmall INT8 CPU recognition."""
from __future__ import annotations

import argparse
import hashlib
from pathlib import Path
import subprocess
import sys
import time
import urllib.request
import venv

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from src.local_asr import MODEL_NAME

# Upstream csukuangfj export: pin content, including on mirror downloads.
FILES = {
    "model.int8.onnx": ("sha256", "c71f0ce00bec95b07744e116345e33d8cbbe08cef896382cf907bf4b51a2cd51"),
    "tokens.txt": ("git-blob-sha1", "2cfc92fc2ff26aaa690b7c01fd96b41109413881"),
}


def content_hash(path: Path, algorithm: str) -> str:
    digest = hashlib.sha256() if algorithm == "sha256" else hashlib.sha1()
    if algorithm == "git-blob-sha1":
        digest.update(f"blob {path.stat().st_size}\0".encode())
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def download_model(host: str):
    directory = ROOT / "tools" / "asr" / MODEL_NAME
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    for name, (algorithm, expected) in FILES.items():
        target = directory / name
        if target.is_file() and content_hash(target, algorithm) == expected:
            print(f"已校验：{name}", flush=True)
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        partial = target.with_name(target.name + ".download")
        url = f"https://{host}/csukuangfj/{MODEL_NAME}/resolve/main/{name}"
        print(f"下载：{name}（{host}）", flush=True)
        try:
            last = time.monotonic()
            total = 0
            with opener.open(url, timeout=60) as response, partial.open("wb") as output:
                while chunk := response.read(1024 * 1024):
                    output.write(chunk)
                    total += len(chunk)
                    if time.monotonic() - last >= 10:
                        print(f"  {total / 2**20:.1f} MiB", flush=True)
                        last = time.monotonic()
            if content_hash(partial, algorithm) != expected:
                raise ValueError(f"{name} 校验失败，不安装该文件")
            partial.replace(target)
        finally:
            partial.unlink(missing_ok=True)
        print(f"校验通过：{name}", flush=True)
    return directory


def main(argv=None):
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mirror", action="store_true", help="Use hf-mirror.com; still verify upstream file hashes")
    parser.add_argument("--index-url", default="https://pypi.org/simple", help="Python package index")
    parser.add_argument("--model-only", action="store_true", help="Download/verify model without modifying packages")
    args = parser.parse_args(argv)
    environment = ROOT / "tools" / "asr" / ".venv"
    python = environment / ("Scripts/python.exe" if sys.platform == "win32" else "bin/python")
    if not args.model_only:
        if not python.is_file():
            venv.create(environment, with_pip=True)
        subprocess.run([str(python), "-m", "pip", "install", "--index-url", args.index_url,
                        "-r", str(ROOT / "scripts" / "requirements-asr.txt")], check=True)
    directory = download_model("hf-mirror.com" if args.mirror else "huggingface.co")
    print(f"模型已准备好：{directory}\n可使用项目根目录的 测试语音转文字.cmd。")


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        print(f"本地 ASR 安装未完成：{type(error).__name__}。请检查网络或使用 --mirror 重试。", file=sys.stderr)
        raise SystemExit(1)
