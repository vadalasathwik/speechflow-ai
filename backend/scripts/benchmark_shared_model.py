"""Measure one shared Faster-Whisper process without downloading a model.

Run from ``backend/`` with an already-cached absolute model directory. Each
scenario is a fresh process so its peak RSS is attributable to that scenario.
Audio scenarios require a local file and never fetch a model automatically.
"""

from __future__ import annotations

import argparse
import json
import platform
import resource
import threading
import time
from pathlib import Path
from collections.abc import Callable

import av
import numpy as np

from app.core.config import Settings
from app.services.model_manager import SharedWhisperModelManager
from app.services.realtime import RealtimeTranscriber
from app.services.transcription import FasterWhisperTranscriptionService


def peak_rss_mib() -> float:
    value = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    # macOS reports bytes; Linux reports KiB.
    divisor = 1024 * 1024 if platform.system() == "Darwin" else 1024
    return round(value / divisor, 1)


def load_pcm16k(path: Path) -> np.ndarray:
    samples: list[np.ndarray] = []
    with av.open(str(path)) as container:
        stream = next(item for item in container.streams if item.type == "audio")
        resampler = av.AudioResampler(format="flt", layout="mono", rate=16_000)
        for frame in container.decode(stream):
            for converted in resampler.resample(frame):
                samples.append(converted.to_ndarray().reshape(-1).astype(np.float32))
    if not samples:
        raise ValueError("Audio fixture contains no decodable samples.")
    return np.concatenate(samples)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("model", type=Path, help="Existing local CTranslate2 model directory")
    parser.add_argument("--audio", type=Path, help="Existing representative audio fixture; never downloaded")
    parser.add_argument("--scenario", choices=["initialization", "batch", "realtime", "sequential", "concurrent"], default="initialization")
    args = parser.parse_args()
    if not args.model.is_dir():
        parser.error("model must be an existing local directory; refusing a network model lookup")
    if args.scenario != "initialization" and (args.audio is None or not args.audio.is_file()):
        parser.error("audio scenarios require an existing --audio fixture")

    settings = Settings(
        whisper_model=str(args.model),
        whisper_device="cpu",
        whisper_compute_type="int8",
        whisper_enable_script_retry=False,
        max_concurrent_transcriptions=1,
    )
    manager = SharedWhisperModelManager(settings)
    result: dict[str, object] = {"scenario": args.scenario, "model_source": "existing local directory"}

    started = time.perf_counter()
    manager.warm_up()
    result["cold_initialization_seconds"] = round(time.perf_counter() - started, 3)
    result["idle_peak_rss_mib"] = peak_rss_mib()
    started = time.perf_counter()
    manager.warm_up()
    result["warm_initialization_seconds"] = round(time.perf_counter() - started, 6)

    if args.scenario == "initialization":
        print(json.dumps(result))
        return

    assert args.audio is not None
    batch = FasterWhisperTranscriptionService(settings, manager)
    live = RealtimeTranscriber(settings, manager)
    if args.scenario in {"batch", "sequential"}:
        started = time.perf_counter()
        batch.transcribe(args.audio, "auto")
        result["batch_latency_seconds"] = round(time.perf_counter() - started, 3)
        result["batch_peak_rss_mib"] = peak_rss_mib()
    if args.scenario in {"realtime", "sequential"}:
        pcm = load_pcm16k(args.audio)
        started = time.perf_counter()
        live.infer(pcm, "auto", final=True)
        result["realtime_latency_seconds"] = round(time.perf_counter() - started, 3)
        result["realtime_peak_rss_mib"] = peak_rss_mib()
    if args.scenario == "concurrent":
        pcm = load_pcm16k(args.audio)
        start = threading.Barrier(3)
        outcomes: dict[str, str] = {}

        def run(name: str, operation: Callable[[], object]) -> None:
            start.wait()
            try:
                operation()
                outcomes[name] = "completed"
            except Exception as exc:
                outcomes[name] = type(exc).__name__

        batch_thread = threading.Thread(target=run, args=("batch", lambda: batch.transcribe(args.audio, "auto")))
        realtime_thread = threading.Thread(target=run, args=("realtime", lambda: live.infer(pcm, "auto", final=True)))
        started = time.perf_counter()
        batch_thread.start()
        realtime_thread.start()
        start.wait()
        batch_thread.join()
        realtime_thread.join()
        result["concurrent_latency_seconds"] = round(time.perf_counter() - started, 3)
        result["concurrent_outcomes"] = outcomes
    result["final_peak_rss_mib"] = peak_rss_mib()
    print(json.dumps(result))


if __name__ == "__main__":
    main()
