from __future__ import annotations

import threading
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from app.core.config import Settings
from app.services.model_manager import InferenceCapacityError, SharedWhisperModelManager
from app.services.realtime import RealtimeTranscriber
from app.services.transcription import FasterWhisperTranscriptionService, InferenceError


class FakeModel:
    def __init__(self) -> None:
        self.calls: list[tuple[object, dict[str, object]]] = []
        self.fail_next = False

    def transcribe(self, audio: object, **kwargs: object):
        self.calls.append((audio, kwargs))
        if self.fail_next:
            self.fail_next = False
            raise RuntimeError("simulated inference failure")
        return [SimpleNamespace(start=0, end=1, text="Hello नमस्ते")], SimpleNamespace(
            language="hi", language_probability=1.0, all_language_probs=None
        )


def test_batch_and_realtime_services_share_one_model(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    settings = Settings(whisper_enable_script_retry=False, max_concurrent_transcriptions=1)
    model = FakeModel()
    loads = 0

    def factory(_name: str, _device: str, _compute_type: str) -> FakeModel:
        nonlocal loads
        loads += 1
        return model

    manager = SharedWhisperModelManager(settings, factory)
    batch = FasterWhisperTranscriptionService(settings, manager)
    live = RealtimeTranscriber(settings, manager)
    monkeypatch.setattr("app.services.transcription.get_audio_duration", lambda _path: 1.0)

    batch.transcribe(tmp_path / "sample.wav", "hi-en")
    live.infer(np.zeros(16_000, dtype=np.float32), "hi-en")

    assert loads == 1
    assert manager.get_model() is model
    assert len(model.calls) == 2


def test_concurrent_first_access_initializes_one_model() -> None:
    settings = Settings(max_concurrent_transcriptions=1)
    model = FakeModel()
    load_started = threading.Event()
    allow_load = threading.Event()
    results: list[object] = []
    loads = 0
    loads_lock = threading.Lock()

    def factory(_name: str, _device: str, _compute_type: str) -> FakeModel:
        nonlocal loads
        with loads_lock:
            loads += 1
        load_started.set()
        assert allow_load.wait(timeout=2)
        return model

    manager = SharedWhisperModelManager(settings, factory)
    first = threading.Thread(target=lambda: results.append(manager.get_model()))
    second = threading.Thread(target=lambda: results.append(manager.get_model()))
    first.start()
    assert load_started.wait(timeout=2)
    second.start()
    allow_load.set()
    first.join(timeout=2)
    second.join(timeout=2)

    assert loads == 1
    assert results == [model, model]


def test_capacity_is_bounded_and_released_after_failure(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    settings = Settings(whisper_enable_script_retry=False, max_concurrent_transcriptions=1)
    model = FakeModel()
    manager = SharedWhisperModelManager(settings, lambda *_args: model)

    with manager.inference_slot():
        with pytest.raises(InferenceCapacityError):
            with manager.inference_slot():
                pass

    batch = FasterWhisperTranscriptionService(settings, manager)
    monkeypatch.setattr("app.services.transcription.get_audio_duration", lambda _path: 1.0)
    model.fail_next = True
    with pytest.raises(InferenceError):
        batch.transcribe(tmp_path / "sample.wav", "en")

    batch.transcribe(tmp_path / "sample.wav", "en")
    assert len(model.calls) == 2
