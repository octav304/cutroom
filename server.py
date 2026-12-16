from __future__ import annotations

import argparse
import ctypes
import json
import logging
import os
import platform
import re
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

APP_VERSION = "1.0.0"
DLL_HANDLES: list[object] = []
MODEL_LOCK = threading.Lock()
TRANSCRIBE_LOCK = threading.Lock()
MODEL_CACHE: dict[str, object] = {}
STATE_LOCK = threading.Lock()
STATE = {
    "ok": True,
    "engine": "Faster-Whisper",
    "version": APP_VERSION,
    "model_loaded": False,
    "model": "large-v3-turbo",
    "device": "unknown",
    "compute_type": "unknown",
    "gpu_name": None,
    "gpu_vram_mb": None,
    "busy": False,
    "stage": "starting",
    "message": "Starting the local transcription engine…",
    "last_error": None,
}


def set_state(**values: object) -> None:
    with STATE_LOCK:
        STATE.update(values)


def get_state() -> dict:
    with STATE_LOCK:
        return dict(STATE)


def add_cuda_dll_dirs() -> list[str]:
    """Make bundled CUDA 12 cuBLAS and cuDNN 9 DLLs visible to CTranslate2."""
    roots: list[Path] = []
    if getattr(sys, "frozen", False):
        roots.append(Path(getattr(sys, "_MEIPASS", Path(sys.executable).parent)))
        roots.append(Path(sys.executable).parent)
    else:
        script_dir = Path(__file__).resolve().parent
        roots.append(script_dir)
        # Windows embeddable Python keeps pip-installed wheels under this path.
        # Register NVIDIA DLL folders before importing CTranslate2.
        roots.append(script_dir / "python" / "Lib" / "site-packages")

    candidates: list[Path] = []
    for root in roots:
        candidates.extend([
            root / "nvidia" / "cublas" / "bin",
            root / "nvidia" / "cudnn" / "bin",
            root / "_internal" / "nvidia" / "cublas" / "bin",
            root / "_internal" / "nvidia" / "cudnn" / "bin",
        ])
        # PyInstaller layouts can put package data below _internal or the root.
        for pattern in ("nvidia/cublas/**/bin", "nvidia/cudnn/**/bin", "_internal/nvidia/cublas/**/bin", "_internal/nvidia/cudnn/**/bin"):
            candidates.extend(root.glob(pattern))

    added: list[str] = []
    for folder in candidates:
        if not folder.is_dir():
            continue
        value = str(folder.resolve())
        if value in added:
            continue
        try:
            DLL_HANDLES.append(os.add_dll_directory(value))
        except (AttributeError, OSError):
            pass
        os.environ["PATH"] = value + os.pathsep + os.environ.get("PATH", "")
        added.append(value)
    return added


def detect_gpu() -> tuple[int, str | None, int | None, str | None]:
    """Return CUDA device count, first NVIDIA GPU name/VRAM, and diagnostic."""
    add_cuda_dll_dirs()
    try:
        import ctranslate2
        count = int(ctranslate2.get_cuda_device_count())
    except Exception as exc:  # noqa: BLE001
        return 0, None, None, str(exc)

    name = None
    vram = None
    if os.name == "nt":
        candidates = [
            Path(os.environ.get("WINDIR", r"C:\Windows")) / "System32" / "nvidia-smi.exe",
            Path(r"C:\Program Files\NVIDIA Corporation\NVSMI\nvidia-smi.exe"),
        ]
        exe = next((str(p) for p in candidates if p.is_file()), "nvidia-smi")
    else:
        exe = "nvidia-smi"
    try:
        result = subprocess.run(
            [exe, "--query-gpu=name,memory.total", "--format=csv,noheader,nounits"],
            capture_output=True, text=True, timeout=8,
            creationflags=0x08000000 if os.name == "nt" else 0,
        )
        if result.returncode == 0 and result.stdout.strip():
            first = result.stdout.strip().splitlines()[0].split(",")
            name = first[0].strip()
            if len(first) > 1:
                try:
                    vram = int(float(first[1].strip()))
                except ValueError:
                    pass
    except Exception:  # noqa: BLE001
        pass
    return count, name, vram, None


def model_config(quality: str) -> tuple[str, str, str]:
    if quality == "fast":
        return "small", "int8_float16", "Faster compatibility mode (Whisper Small)"
    return "large-v3-turbo", "int8_float16", "Highest accuracy (Whisper Large-v3-Turbo)"


def get_model(quality: str):
    model_name, gpu_compute, description = model_config(quality)
    with MODEL_LOCK:
        if model_name in MODEL_CACHE:
            return MODEL_CACHE[model_name], model_name, STATE["device"], STATE["compute_type"]

        set_state(stage="loading_model", message=f"Loading {description}…", last_error=None)
        gpu_count, gpu_name, gpu_vram, cuda_error = detect_gpu()
        model_dir = os.environ.get("CUTROOM_MODEL_DIR")
        device = "cuda" if gpu_count > 0 else "cpu"
        compute_type = gpu_compute if device == "cuda" else "int8"

        # Keep a failed CUDA initialization visible. Do not silently run a slower
        # CPU model when an NVIDIA device was detected but its runtime is broken.
        if device == "cuda":
            set_state(device=device, compute_type=compute_type, gpu_name=gpu_name,
                      gpu_vram_mb=gpu_vram, stage="loading_model",
                      message=f"Loading {model_name} on {gpu_name or 'NVIDIA GPU'}…")
        else:
            set_state(device="cpu", compute_type=compute_type, gpu_name=None,
                      gpu_vram_mb=None, stage="loading_model",
                      message="No CUDA GPU was detected. Loading the same model on the CPU; this will be slower.",
                      last_error=cuda_error)

        try:
            from faster_whisper import WhisperModel
            model = WhisperModel(
                model_name,
                device=device,
                compute_type=compute_type,
                download_root=model_dir,
                cpu_threads=max(2, min(os.cpu_count() or 4, 8)),
                num_workers=1,
            )
        except Exception as exc:  # noqa: BLE001
            set_state(stage="error", busy=False, message="The speech model could not be loaded.", last_error=str(exc))
            raise RuntimeError(
                f"Could not load Whisper {model_name} on {device.upper()}. "
                f"Check that the NVIDIA driver is installed and restart Cutroom. Details: {exc}"
            ) from exc

        MODEL_CACHE[model_name] = model
        set_state(model_loaded=True, model=model_name, device=device, compute_type=compute_type,
                  gpu_name=gpu_name if device == "cuda" else None,
                  gpu_vram_mb=gpu_vram if device == "cuda" else None,
                  stage="ready", message=f"{description} ready on {gpu_name or device.upper()}.", last_error=None)
        return model, model_name, device, compute_type


class EngineServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True


class Handler(BaseHTTPRequestHandler):
    server_version = "CutroomEngine/1.0"
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt: str, *args) -> None:
        logging.info("%s - %s", self.client_address[0], fmt % args)

    def _authorized(self) -> bool:
        expected = self.server.token  # type: ignore[attr-defined]
        got = self.headers.get("X-Cutroom-Token", "")
        return bool(expected) and got == expected

    def _send_json(self, status: int, data: dict) -> None:
        raw = json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self) -> None:  # noqa: N802
        if not self._authorized():
            self._send_json(401, {"error": "Unauthorized local engine request."})
            return
        route = urlparse(self.path).path
        if route == "/health":
            self._send_json(200, {"ok": True, "version": APP_VERSION})
        elif route == "/status":
            count, name, vram, error = detect_gpu()
            state = get_state()
            self._send_json(200, {
                **state,
                "cuda_available": count > 0,
                "cuda_device_count": count,
                "gpu_name": state.get("gpu_name") or name,
                "gpu_vram_mb": state.get("gpu_vram_mb") or vram,
                "cuda_diagnostic": error,
                "python": platform.python_version(),
            })
        else:
            self._send_json(404, {"error": "Not found."})

    def do_POST(self) -> None:  # noqa: N802
        if not self._authorized():
            self._send_json(401, {"error": "Unauthorized local engine request."})
            return
        route = urlparse(self.path)
        if route.path == "/shutdown":
            self._send_json(200, {"ok": True})
            threading.Thread(target=self.server.shutdown, daemon=True).start()  # type: ignore[attr-defined]
            return
        if route.path != "/transcribe":
            self._send_json(404, {"error": "Not found."})
            return

        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            length = 0
        if length < 6400 or length > 64 * 1024 * 1024 or length % 4:
            self._send_json(400, {"error": "Invalid audio buffer size. Expected mono 16 kHz float32 PCM."})
            return

        params = parse_qs(route.query)
        language = (params.get("language", ["auto"])[0] or "auto").lower()
        quality = "fast" if params.get("quality", ["best"])[0] == "fast" else "best"
        if language not in {"auto", "ro", "en", "es", "fr", "de", "it"}:
            self._send_json(400, {"error": f"Unsupported language '{language}'."})
            return

        with TRANSCRIBE_LOCK:
            try:
                set_state(busy=True, stage="reading_audio", message="Preparing audio section…", last_error=None)
                raw = self.rfile.read(length)
                if len(raw) != length:
                    raise RuntimeError("The complete audio section was not received.")
                import numpy as np
                audio = np.frombuffer(raw, dtype="<f4").copy()
                if not np.isfinite(audio).all():
                    raise RuntimeError("The audio buffer contains invalid sample values.")

                model, model_name, device, compute_type = get_model(quality)
                set_state(busy=True, stage="transcribing", message=f"Transcribing with {model_name} on {device.upper()}…")
                started = time.monotonic()
                segments, info = model.transcribe(
                    audio,
                    language=None if language == "auto" else language,
                    task="transcribe",
                    beam_size=5,
                    word_timestamps=True,
                    vad_filter=False,
                    condition_on_previous_text=True,
                    temperature=0.0,
                )
                words: list[dict] = []
                segment_count = 0
                for segment in segments:
                    segment_count += 1
                    for word in segment.words or []:
                        if word.start is None or word.end is None:
                            continue
                        text = str(word.word or "")
                        if not text.strip():
                            continue
                        words.append({
                            "timestamp": [round(float(word.start), 3), round(float(word.end), 3)],
                            "text": text,
                        })
                elapsed = round(time.monotonic() - started, 2)
                set_state(busy=False, stage="ready", message=f"Ready. Last section took {elapsed}s.",
                          model_loaded=True, model=model_name, device=device, compute_type=compute_type,
                          detected_language=getattr(info, "language", None), last_error=None)
                self._send_json(200, {
                    "words": words,
                    "language": getattr(info, "language", None),
                    "language_probability": getattr(info, "language_probability", None),
                    "model": model_name,
                    "device": device,
                    "compute_type": compute_type,
                    "seconds": elapsed,
                    "segments": segment_count,
                })
            except Exception as exc:  # noqa: BLE001
                logging.exception("Transcription request failed")
                set_state(busy=False, stage="error", message="Transcription failed.", last_error=str(exc))
                self._send_json(500, {"error": str(exc)})


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Cutroom local Faster-Whisper engine")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--token", required=True)
    parser.add_argument("--model-dir", required=True)
    parser.add_argument("--log-file", required=True)
    parser.add_argument("--self-test", action="store_true")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    os.environ["CUTROOM_MODEL_DIR"] = str(Path(args.model_dir).expanduser())
    os.environ.setdefault("HF_HUB_DISABLE_TELEMETRY", "1")
    Path(args.model_dir).mkdir(parents=True, exist_ok=True)
    Path(args.log_file).parent.mkdir(parents=True, exist_ok=True)
    logging.basicConfig(
        filename=args.log_file,
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
        encoding="utf-8",
    )

    if args.self_test:
        add_cuda_dll_dirs()
        try:
            import faster_whisper
            import ctranslate2
            print(json.dumps({
                "ok": True,
                "faster_whisper": getattr(faster_whisper, "__version__", "unknown"),
                "ctranslate2": getattr(ctranslate2, "__version__", "unknown"),
                "cuda_device_count": ctranslate2.get_cuda_device_count(),
            }))
            return 0
        except Exception as exc:  # noqa: BLE001
            print(json.dumps({"ok": False, "error": str(exc)}))
            return 1

    add_cuda_dll_dirs()
    server = EngineServer((args.host, args.port), Handler)
    server.token = args.token  # type: ignore[attr-defined]
    set_state(stage="ready", message="Local transcription engine ready.")
    logging.info("Cutroom engine listening on %s:%s", args.host, args.port)
    try:
        server.serve_forever(poll_interval=0.25)
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
