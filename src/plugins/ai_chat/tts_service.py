"""Small loopback bridge; the local model runtime is no longer used."""
from __future__ import annotations

import hashlib
import json
import os
import sys
import time
from pathlib import Path

import uvicorn
import httpx
from dotenv import load_dotenv
from fastapi import FastAPI
from pydantic import BaseModel, Field

PROJECT_ROOT = Path(__file__).resolve().parents[3]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))
load_dotenv(PROJECT_ROOT / ".env", override=False)

from src.cloud_tts import CloudTts, TtsError

TEMP_DIR = PROJECT_ROOT / "temp_audio"
TOKEN = os.getenv("TTS_LIFECYCLE_OWNER_TOKEN", "")
LIFECYCLE_OWNER_FINGERPRINT = hashlib.sha256(TOKEN.encode()).hexdigest() if TOKEN else ""
engine = CloudTts(os.environ, TEMP_DIR)
app = FastAPI(title="Aliyun TTS bridge")


def log_synthesis(request, *, code: str, elapsed: float, error=None, result=None):
    """Keep request sizes and safe error categories, never text or credentials."""
    route = engine.routes.get(request.voice_id)
    record = {
        "time": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "persona": route.persona if route else "unknown",
        "model": route.model if route else "",
        "characters": sum(len(segment) for segment in request.segments),
        "segments": len(request.segments),
        "max_total_seconds": request.max_total_seconds,
        "code": code,
        "elapsed_seconds": round(elapsed, 3),
        "error_type": type(error).__name__ if error else "",
        "http_status": error.response.status_code if isinstance(error, httpx.HTTPStatusError) else None,
        "duration_seconds": result.get("duration_seconds") if result else None,
    }
    try:
        path = PROJECT_ROOT / "logs/cloud-tts.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(record, ensure_ascii=False) + "\n")
    except OSError:
        pass


class TtsRequest(BaseModel):
    artifact_id: str = ""
    segments: list[str] = Field(default_factory=list)
    pauses_ms: list[int] | None = None
    voice_id: str = ""
    language: str = "zh"
    emotion: str = "affection"
    max_total_seconds: int = 60
    bypass_cache: bool = False
    trim_trailing_noise: bool = False


@app.get("/health")
async def health() -> dict:
    return {
        "ok": engine.ready,
        "engine": "aliyun-bailian-tts-bridge",
        "provider": "aliyun_bailian",
        "models": sorted({route.model for route in engine.routes.values()}),
        "loaded": False,
        "runtime_imported": False,
        "language": "zh",
        "languages": ["zh", "ja"],
        "gpu_memory_mb": None,
        "lifecycle_owner_fingerprint": LIFECYCLE_OWNER_FINGERPRINT,
    }


@app.post("/tts")
async def tts(request: TtsRequest) -> dict:
    started = time.perf_counter()
    try:
        result = await engine.synthesize(request.segments, request.voice_id,
                                         request.artifact_id, request.max_total_seconds)
        log_synthesis(request, code="succeeded", elapsed=time.perf_counter() - started, result=result)
        return {**result, "total_seconds": round(time.perf_counter() - started, 3)}
    except Exception as exc:
        # Never expose provider response bodies, signed URLs, credentials or text.
        if isinstance(exc, TtsError):
            code = exc.code
        elif isinstance(exc, httpx.HTTPStatusError):
            status = exc.response.status_code
            code = {
                400: "provider_request_rejected",
                401: "authorization_failed",
                403: "authorization_failed",
                404: "model_not_found",
                408: "request_timeout",
                413: "provider_request_rejected",
                422: "provider_request_rejected",
                429: "provider_rate_limited",
            }.get(status, "provider_synthesis_failed" if status >= 500 else "provider_request_rejected")
        elif isinstance(exc, (httpx.TimeoutException, TimeoutError)):
            code = "request_timeout"
        elif isinstance(exc, (httpx.ConnectError, httpx.NetworkError)):
            code = "connection_failed"
        else:
            code = "tts_failed"
        print(f"tts_failed code={code} kind={type(exc).__name__}", flush=True)
        log_synthesis(request, code=code, elapsed=time.perf_counter() - started, error=exc)
        return {"ok": False, "error": code,
                "total_seconds": round(time.perf_counter() - started, 3)}


if __name__ == "__main__":
    uvicorn.run(app, host="127.0.0.1", port=7861)
