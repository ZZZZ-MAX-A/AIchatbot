"""CPU-only, local-file ASR recognition shared by future platform adapters."""
from __future__ import annotations

from dataclasses import asdict, dataclass
from pathlib import Path
import re
import subprocess
import tempfile
import time


SAMPLE_RATE = 16000
MODEL_NAME = "sherpa-onnx-sense-voice-zh-en-ja-ko-yue-2024-07-17"
DEFAULT_MODEL = Path(__file__).resolve().parents[1] / "tools" / "asr" / MODEL_NAME


class RecognitionError(RuntimeError):
    pass


@dataclass(frozen=True)
class SpeechSegment:
    start: float
    end: float
    text: str


@dataclass(frozen=True)
class Transcript:
    text: str
    segments: tuple[SpeechSegment, ...]
    audio_seconds: float
    decode_seconds: float
    inference_seconds: float
    cpu_seconds: float
    status: str

    def to_dict(self):
        result = asdict(self)
        result["realtime_factor"] = round(self.inference_seconds / self.audio_seconds, 4) if self.audio_seconds else None
        result["timing_basis"] = "audio_windows_not_word_alignment"
        return result


def decode_local_audio(path: Path, target: Path, *, max_seconds: int, ffmpeg: str) -> float:
    """Normalize with a bounded output; reject overlong input rather than silently truncate."""
    if not 1 <= max_seconds <= 1800:
        raise ValueError("max_seconds must be between 1 and 1800")
    path = Path(path).resolve(strict=True)
    if not path.is_file() or path.stat().st_size > 500 * 1024 * 1024:
        raise RecognitionError("音频文件不存在或超过 500 MB 限制")
    args = [ffmpeg, "-nostdin", "-hide_banner", "-loglevel", "error", "-y",
            "-protocol_whitelist", "file,pipe", "-threads", "1", "-i", str(path),
            "-map", "0:a:0", "-vn", "-t", str(max_seconds + 1), "-ac", "1",
            "-ar", str(SAMPLE_RATE), "-threads", "1", "-f", "s16le", str(target)]
    try:
        run = subprocess.run(args, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                             stderr=subprocess.PIPE, timeout=120,
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.TimeoutExpired):
        raise RecognitionError("本地音频解码失败或超时") from None
    if run.returncode or not target.is_file():
        raise RecognitionError("无法解码该文件的音轨；QQ 原始 SILK 需先由消息端转成 WAV")
    size = target.stat().st_size
    if size > max_seconds * SAMPLE_RATE * 2:
        raise RecognitionError(f"音频超过本次 {max_seconds} 秒限制，未提交识别")
    if size < 2:
        raise RecognitionError("音频没有可读取的采样")
    return size / (SAMPLE_RATE * 2)


def audio_windows(samples, *, sample_rate=SAMPLE_RATE, chunk_seconds=25):
    """Prefer low-energy boundaries in the last five seconds of each bounded window."""
    import numpy as np
    start, length = 0, len(samples)
    maximum = int(chunk_seconds * sample_rate)
    if maximum < sample_rate:
        raise ValueError("chunk_seconds must be at least one")
    step = max(1, sample_rate // 10)
    while start < length:
        end = min(start + maximum, length)
        if end < length:
            search_start = max(start + maximum // 2, end - 5 * sample_rate)
            cuts = list(range(search_start, end, step))
            if cuts:
                energy = [float(np.mean(samples[cut:min(cut + step, end)] ** 2)) for cut in cuts]
                quietest = min(range(len(cuts)), key=energy.__getitem__)
                if energy[quietest] < 0.0001:
                    end = cuts[quietest] + step // 2
        yield start, end, samples[start:end]
        start = end


class LocalRecognizer:
    """Load once per CLI process; four CPU threads by default, no CUDA provider."""
    def __init__(self, model_dir: Path = DEFAULT_MODEL, *, threads=4, language="zh"):
        if not 1 <= threads <= 8 or language not in {"auto", "zh", "en", "ja", "ko", "yue"}:
            raise ValueError("Unsupported thread count or language")
        model_dir = Path(model_dir).resolve()
        model = model_dir / "model.int8.onnx"
        tokens = model_dir / "tokens.txt"
        if not model.is_file() or not tokens.is_file():
            raise RecognitionError("SenseVoice INT8 模型或 tokens.txt 尚未安装")
        import sherpa_onnx
        started = time.perf_counter()
        try:
            self.recognizer = sherpa_onnx.OfflineRecognizer.from_sense_voice(
                model=str(model), tokens=str(tokens), num_threads=threads,
                language=language, use_itn=True, provider="cpu", debug=False,
            )
        except RuntimeError as exc:
            raise RecognitionError("SenseVoice 模型加载失败，请检查模型完整性与运行环境") from exc
        self.load_seconds = time.perf_counter() - started
        self.threads = threads

    def transcribe(self, path: Path, *, max_seconds=1800) -> Transcript:
        import imageio_ffmpeg
        import numpy as np
        cpu_start = time.process_time()
        with tempfile.TemporaryDirectory(prefix="aike-asr-") as temp:
            raw = Path(temp) / "audio.pcm"
            started = time.perf_counter()
            duration = decode_local_audio(path, raw, max_seconds=max_seconds,
                                          ffmpeg=imageio_ffmpeg.get_ffmpeg_exe())
            decode_seconds = time.perf_counter() - started
            samples = np.fromfile(raw, dtype="<i2").astype(np.float32) / 32768.0
        segments = []
        started = time.perf_counter()
        for start, end, audio in audio_windows(samples):
            # Exact/near-digital silence should never be turned into invented speech.
            if float(np.max(np.abs(audio))) < 0.0001:
                continue
            stream = self.recognizer.create_stream()
            stream.accept_waveform(SAMPLE_RATE, audio)
            try:
                self.recognizer.decode_stream(stream)
            except RuntimeError as exc:
                raise RecognitionError("本地语音推理失败，本次没有完整转写结果") from exc
            text = re.sub(r"<\|[^|]*\|>", "", stream.result.text).strip()
            if text:
                segments.append(SpeechSegment(round(start / SAMPLE_RATE, 3), round(end / SAMPLE_RATE, 3), text))
        elapsed = time.perf_counter() - started
        return Transcript("\n".join(s.text for s in segments), tuple(segments), duration,
                          decode_seconds, elapsed, time.process_time() - cpu_start,
                          "ok" if segments else "no_speech_detected")
