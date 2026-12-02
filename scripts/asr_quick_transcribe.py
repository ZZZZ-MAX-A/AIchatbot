"""Interactive drag/drop wrapper with durable output and subprocess crash logs."""
from __future__ import annotations

from datetime import datetime
from pathlib import Path
import shlex
import subprocess
import sys
import tempfile
import traceback

ROOT = Path(__file__).resolve().parents[1]
OUTPUT_ROOT = ROOT / "output" / "asr-transcripts"
ASR_PYTHON = ROOT / "tools" / "asr" / ".venv" / "Scripts" / "python.exe"


def parse_dropped_paths(line: str) -> list[str]:
    """Console drag/drop text is data, never a shell command."""
    line = line.strip()
    if not line:
        return []
    # A single unquoted path may contain spaces; prefer it if it exists.
    single = line[1:-1] if line[:1] in ('"', "'") and line[-1:] == line[:1] else line
    if Path(single).is_file():
        return [single]
    return [part[1:-1] if part[:1] in ('"', "'") and part[-1:] == part[:1] else part
            for part in shlex.split(line, posix=False)]


def run_files(files: list[str], *, output_root: Path = OUTPUT_ROOT, language="zh") -> int:
    output_root.mkdir(parents=True, exist_ok=True)
    folder = Path(tempfile.mkdtemp(prefix=datetime.now().strftime("%Y%m%d_%H%M%S_"), dir=output_root))
    log_path = folder / "运行日志.log"
    print("\n本次结果将保存到：" + str(folder), flush=True)
    print("正在识别，请等待；结束后会显示文字文件位置。", flush=True)
    code = 1
    with log_path.open("w", encoding="utf-8-sig") as log:
        def emit(message):
            print(message, flush=True)
            log.write(message + "\n")
            log.flush()
        emit("本次输入：" + "; ".join(files))
        try:
            # An isolated child also preserves logs on native inference crashes.
            command = [str(ASR_PYTHON), "-u", str(ROOT / "scripts" / "asr_transcribe.py"),
                       "--language", language,
                       "--output", str(folder / "识别报告.json"), "--text-dir", str(folder), "--"]
            command.extend(str(Path(file).resolve()) for file in files)
            with subprocess.Popen(command, cwd=ROOT, stdin=subprocess.DEVNULL,
                                  stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                  text=True, encoding="utf-8", errors="replace",
                                  creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)) as child:
                for line in child.stdout:
                    emit(line.rstrip("\r\n"))
                code = child.wait()
        except (OSError, ValueError):
            emit("识别程序未能完成：\n" + traceback.format_exc())
        emit(f"\n识别进程退出码：{code}")
    text_files = sorted(folder.glob("*.txt"))
    lines = ["识别完成。" if code == 0 else "识别失败或部分文件失败，请查看运行日志.log。",
             f"本次已保存 {len(text_files)} 份文字结果。",
             "结果目录：" + str(folder), "", *[str(path) for path in text_files],
             "", "日志：" + str(log_path)]
    (folder / "运行结果.txt").write_text("\n".join(lines) + "\n", encoding="utf-8-sig")
    print("\n" + "\n".join(lines), flush=True)
    return code


def main(argv=None):
    for stream in (sys.stdin, sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--language", choices=("zh", "auto", "en", "ja", "ko", "yue"), default="zh")
    parser.add_argument("files", nargs="*")
    args = parser.parse_args(sys.argv[1:] if argv is None else argv)
    files = args.files
    if not files:
        print("请把音频或视频文件拖进这个窗口，然后按 Enter。", flush=True)
        print("也可以关闭窗口，把文件直接拖到 CMD 文件图标上。", flush=True)
        try:
            files = parse_dropped_paths(input("文件路径："))
        except (EOFError, ValueError, UnicodeError):
            print("没有读到有效路径，请重新拖入完整文件路径。", flush=True)
            return 1
    if not files:
        print("未选择文件，本次未进行识别。", flush=True)
        return 1
    if args.language == "zh":
        return run_files(files)
    return run_files(files, language=args.language)


if __name__ == "__main__":
    raise SystemExit(main())
