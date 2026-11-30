# Cloud deployment benchmark

## Scope

This document records measurements made on 2026-11-30 and distinguishes them
from deployment estimates. No model was downloaded for this work, and no
production infrastructure was changed.

## Original architecture and problem

The batch service (`FasterWhisperTranscriptionService`) and the WebSocket
service (`RealtimeTranscriber`) previously each owned a lazy `WhisperModel`
and a separate `BoundedSemaphore`. A process that served both paths could load
the configured Large-v3 Turbo model twice. Its work admission was also split:
one batch job and one live job could infer at the same time even when each
service was configured for one lane.

## Shared model architecture

`app.services.model_manager.SharedWhisperModelManager` is the sole
process-scoped owner of the Faster-Whisper model. It:

- uses a lock for one lazy model initialization;
- is shared by batch and realtime service singletons;
- has one central, non-blocking bounded inference gate controlled by
  `MAX_CONCURRENT_TRANSCRIPTIONS` (default `1`);
- releases the gate in `finally`, including when an inference fails; and
- rejects excess batch work with HTTP 429 and live work through the existing
  WebSocket `error` flow with a clear busy message.

Audio decoding, language selection, prompts, retry policy, WebSocket message
types, session handling, and database behavior are unchanged.

## Actual local measurement

Command, run against the existing local Turbo cache:

```bash
cd backend
.venv/bin/python scripts/benchmark_shared_model.py /path/to/existing/large-v3-turbo --scenario initialization
```

| Measurement | Result | Status |
| --- | ---: | --- |
| Cold initialization | 1.550 s | measured |
| Warm initialization | 0.000001 s | measured |
| Idle peak RSS after model load | 1,943.0 MiB | measured |
| Batch peak RSS and latency | unavailable | no repository audio fixture was present |
| Realtime peak RSS and latency | unavailable | no repository audio fixture was present |
| Sequential / concurrent audio results | unavailable | no repository audio fixture was present |

The observed idle RSS is consistent with the earlier roughly 1,939 MiB local
measurement. It is a macOS Apple Silicon result, not a Linux-cloud guarantee.
No synthetic silence was used as a substitute for representative speech, so no
transcription latency or accuracy claim is made.

## Repeatable follow-up benchmark

Use a known, permitted English/Hindi/mixed recording already available locally;
the script refuses model names and requires an existing local model directory,
so it cannot trigger a Hugging Face download.

```bash
cd backend
MODEL=/absolute/path/to/existing/large-v3-turbo
AUDIO=/absolute/path/to/representative.wav
.venv/bin/python scripts/benchmark_shared_model.py "$MODEL" --scenario initialization
.venv/bin/python scripts/benchmark_shared_model.py "$MODEL" --audio "$AUDIO" --scenario batch
.venv/bin/python scripts/benchmark_shared_model.py "$MODEL" --audio "$AUDIO" --scenario realtime
.venv/bin/python scripts/benchmark_shared_model.py "$MODEL" --audio "$AUDIO" --scenario sequential
.venv/bin/python scripts/benchmark_shared_model.py "$MODEL" --audio "$AUDIO" --scenario concurrent
```

Each invocation is a fresh process, making its reported peak RSS attributable
to that scenario. The concurrent scenario intentionally proves the deployment
admission policy: with one configured lane, one operation completes and the
other reports overload instead of creating an unbounded queue or a second
model load.

## Memory and capacity conclusion

Memory savings from a batch-plus-live workload have **not** been directly
measured because no audio fixture was available. The expected avoided duplicate
model residency is approximately one local model RSS (about 1.9 GiB before
additional inference working memory); this is an estimate, not a benchmark
result.

An 8 GB, 2+ vCPU, always-on Linux host appears sufficient for one Uvicorn
worker, one shared CPU INT8 Turbo model, one active inference lane, normal OS
overhead, and limited live-session buffers. It is not yet proven on the target
provider. Do not run multiple Uvicorn workers: every process has its own model
manager and would load another model.

Provision at least 20 GB of persistent disk for the image, logs, and model
cache. Pre-populate that cache and enable startup warmup only after the model
is present; model download must never happen on a user transcription request.

## Oracle Linux ARM64 risks

- The Docker image and Python dependencies must be built for `linux/arm64`;
  never reuse an x86-only image.
- Validate the platform wheels/native libraries for CTranslate2, PyAV, and
  NumPy during the image build.
- CPU inference speed, resident memory, and thread behavior may differ from
  the measured Apple Silicon machine.
- Confirm persistent block storage, firewall/TLS configuration, and actual
  Always Free capacity before treating Oracle as a dependable recruiter demo.

## Recommended next deployment step

Build the existing backend Dockerfile for the selected target architecture,
mount a persistent pre-populated model cache, then run the five benchmark
scenarios above on that host before wiring any public domain or deployment
automation. Promote the 8 GB sizing only if the target-host results leave a
meaningful memory margin under a representative batch and live workload.
