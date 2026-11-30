"""Process-scoped Faster-Whisper model ownership and inference admission."""

from __future__ import annotations

import threading
from collections.abc import Callable, Generator
from contextlib import contextmanager
from app.core.config import Settings, get_settings


class ModelInitializationError(Exception):
    """The configured Faster-Whisper model could not be loaded."""


class InferenceCapacityError(Exception):
    """All configured inference lanes are busy; callers must not queue indefinitely."""


ModelFactory = Callable[[str, str, str], object]


def default_model_factory(model: str, device: str, compute_type: str) -> object:
    from faster_whisper import WhisperModel

    return WhisperModel(model, device=device, compute_type=compute_type)


class SharedWhisperModelManager:
    """Own exactly one model and a bounded inference gate for this Python process."""

    def __init__(self, settings: Settings | None = None, model_factory: ModelFactory | None = None) -> None:
        self.settings = settings or get_settings()
        self._model_factory = model_factory or default_model_factory
        self._model: object | None = None
        self._model_lock = threading.Lock()
        self._inference_slots = threading.BoundedSemaphore(self.settings.max_concurrent_transcriptions)

    def get_model(self) -> object:
        """Load once, safely, without making callers perform their own imports/caching."""
        if self._model is not None:
            return self._model
        with self._model_lock:
            if self._model is None:
                try:
                    self._model = self._model_factory(
                        self.settings.whisper_model,
                        self.settings.whisper_device,
                        self.settings.whisper_compute_type,
                    )
                except Exception as exc:
                    raise ModelInitializationError("Speech recognition model is unavailable.") from exc
        return self._model

    def warm_up(self) -> None:
        self.get_model()

    @contextmanager
    def inference_slot(self) -> Generator[object, None, None]:
        """Yield the shared model only when a lane is immediately available.

        Loading is done before admission so simultaneous first callers converge on one
        model initialization instead of being rejected while initialization is in flight.
        """
        model = self.get_model()
        if not self._inference_slots.acquire(blocking=False):
            raise InferenceCapacityError("Speech recognition is busy. Try again shortly.")
        try:
            yield model
        finally:
            self._inference_slots.release()


_manager: SharedWhisperModelManager | None = None
_manager_lock = threading.Lock()


def get_shared_model_manager() -> SharedWhisperModelManager:
    global _manager
    if _manager is None:
        with _manager_lock:
            if _manager is None:
                _manager = SharedWhisperModelManager()
    return _manager
