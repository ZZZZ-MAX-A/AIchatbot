"""Transcribe local audio with SenseVoiceSmall INT8 on CPU."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sys
import threading
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from src.local_asr import DEFAULT_MODEL, LocalRecognizer, RecognitionError


def main(argv=None):
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("audio", type=Path, nargs="+")
    parser.add_argument("--model-dir", type=Path)
    parser.add_argument("--threads", type=int, default=4, choices=range(1, 9))
    parser.add_argument("--language", default="zh", choices=("auto", "zh", "en", "ja", "ko", "yue"))
    parser.add_argument("--max-seconds", type=int, default=1800)
    parser.add_argument("--output", type=Path, help="Optional local JSON transcription report")
    parser.add_argument("--text-dir", type=Path, help="Save one UTF-8 text file per successful transcription")
    args = parser.parse_args(argv)
    if not 1 <= args.max_seconds <= 1800:
        parser.error("--max-seconds must be 1–1800")
    try:
        import psutil
        import sherpa_onnx
        process = psutil.Process()
        baseline = process.memory_info().rss
        peak = [baseline]
        stopped = threading.Event()
        def sample_memory():
            while not stopped.wait(0.05):
                peak[0] = max(peak[0], process.memory_info().rss)
        sampler = threading.Thread(target=sample_memory, daemon=True)
        sampler.start()
        try:
            label = "SenseVoiceSmall INT8"
            print(f"正在加载 {label}（CPU，{args.threads} 线程）……", flush=True)
            model_dir = args.model_dir or DEFAULT_MODEL
            engine = LocalRecognizer(model_dir, threads=args.threads, language=args.language)
            report = {"engine": label + " + sherpa-onnx", "provider": "cpu",
                      "model_dir": str(model_dir.resolve()), "precision": "int8",
                      "version": sherpa_onnx.__version__, "threads": args.threads,
                      "language": args.language, "model_load_seconds": round(engine.load_seconds, 3), "results": []}
            failed = False
            for index, path in enumerate(args.audio, start=1):
                started = time.perf_counter()
                try:
                    result = engine.transcribe(path, max_seconds=args.max_seconds)
                    record = {"file": str(path.resolve()), **result.to_dict(),
                              "total_seconds": round(time.perf_counter() - started, 3)}
                    print(f"\n{path.name}：音频 {result.audio_seconds:.2f} 秒，识别 {result.inference_seconds:.2f} 秒，"
                          f"解码 {result.decode_seconds:.2f} 秒", flush=True)
                    print(result.text or "没有识别到语音。", flush=True)
                    if args.text_dir:
                        args.text_dir.mkdir(parents=True, exist_ok=True)
                        target = args.text_dir / f"{index:02d}_{path.stem[:80]}.txt"
                        target.write_text((result.text or "[没有识别到语音]") + "\n", encoding="utf-8-sig")
                        record["text_file"] = str(target.resolve())
                        print("文字已保存：" + str(target.resolve()), flush=True)
                except (RecognitionError, OSError, ValueError) as exc:
                    failed = True
                    record = {"file": str(path.resolve()), "status": "error", "error": str(exc)}
                    print(f"\n{path.name}：识别失败：{exc}", flush=True)
                report["results"].append(record)
            memory = process.memory_info()
            peak[0] = max(peak[0], memory.rss)
            report.update(baseline_rss_mib=round(baseline / 2**20, 1),
                          sampled_peak_rss_mib=round(peak[0] / 2**20, 1),
                          os_peak_rss_mib=round(getattr(memory, "peak_wset", peak[0]) / 2**20, 1),
                          logical_cpus=os.cpu_count())
            print(f"\n模型加载 {engine.load_seconds:.2f} 秒；进程峰值内存约 {report['os_peak_rss_mib']} MiB。", flush=True)
            print("识别使用 CPU；退出后释放模型内存。", flush=True)
            if args.output:
                args.output.parent.mkdir(parents=True, exist_ok=True)
                args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
                print("本地报告：" + str(args.output.resolve()))
            return int(failed)
        finally:
            stopped.set()
            sampler.join(timeout=1)
    except (ImportError, RecognitionError, ValueError) as exc:
        print("语音识别未就绪：" + str(exc), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
