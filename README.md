# OriginAI Media Transcription

Upload an audio or video file, follow its status, and get a transcript with the detected language and timestamps. The runnable service uses a PostgreSQL-backed queue and a separate worker running a [Whisper model from Hugging Face](https://huggingface.co/Systran/faster-whisper-base). The production design uses **100,000 files per day** as a capacity planning scenario.

## Architecture

```mermaid
flowchart LR
    subgraph PROD["Target production"]
        direction TB
        pc["Client"] --> pa["API gateway + auth"]
        pa --> ps["Job API"]
        ps --> pd[("PostgreSQL: jobs + outbox")]
        ps -. "signed upload" .-> pc
        pc --> pi[("Private S3: source media")]
        pi -- "ObjectCreated" --> iq["SQS ingest + DLQ"]
        iq --> iv["Validate object and pin its version"]
        iv --> pd
        pd -- "outbox" --> cq["SQS preprocessing + DLQ"]
        cq --> ff["Isolated FFmpeg + VAD chunking"]
        ff --> cs[("Private S3: audio chunks")]
        ff --> pd
        pd -- "outbox" --> gq["SQS inference + DLQ"]
        gq --> gpu["Warm batched GPU workers, EKS + KEDA"]
        cs --> gpu
        gpu --> m["Persist chunks and merge timestamps"]
        m --> pd
        m --> pr[("Private S3: transcript")]
        ps --> pr
        pd -- "outbox" --> wh["Signed webhook delivery"]
        wh --> pc
        ps -. "status polling" .-> pc
        ff -. "metrics and traces" .-> ot["OpenTelemetry"]
        gpu -. "metrics and traces" .-> ot
        ev["CI golden-set evaluation"] -.-> gpu
    end

    subgraph LOCAL["Runnable Docker Compose"]
        direction TB
        lc["Browser / API client"] --> la["FastAPI + HTML/JS"]
        la --> ld[("PostgreSQL: jobs + Procrastinate")]
        la --> lv[("Private Compose media volume")]
        ld --> lw["One separate worker"]
        lv --> lw
        lw --> lf["Bounded FFmpeg / ffprobe"]
        lf --> lm["Warm faster-whisper Base, INT8 CPU"]
        lm --> ld
        la -. "status polling" .-> lc
        lw -. "structured logs and RTF" .-> ll["Docker logs"]
    end
```

| Production component | Runnable equivalent | Trade-off |
| --- | --- | --- |
| Gateway, auth and tenant quotas | FastAPI on localhost, global capacity of three | Suits one trusted reviewer. |
| Private, versioned S3 and signed uploads | Private Compose volume, uploaded through the API | One host and a small upload limit. |
| S3 event intake, SQS and DLQs | One PostgreSQL-backed Procrastinate queue | Job state and task insertion share one transaction. |
| Isolated decoder, chunk fan-out and GPU fleet | Bounded FFmpeg and one warm CPU worker | Three-minute limit protects CPU and memory. |
| PostgreSQL status, private transcript storage and webhooks | PostgreSQL transcript and status polling | One storage system and one client integration. |
| OpenTelemetry, scaling and golden-set evals | JSON job logs, test suite and model smoke test | Evidence for the local workflow and a plan for measuring production. |

## Quick Start

Docker with Compose v2 is the only local requirement. Docker downloads the base images and locked dependencies on the first build. The worker downloads the pinned public model on first start and reuses it from a volume. No Hugging Face account is needed for the default model.

```sh
docker compose up --build
```

Open [the upload page](http://localhost:8000) or [Swagger](http://localhost:8000/docs). If port 8000 is busy, run `APP_PORT=8010 docker compose up --build` and use port 8010.

```sh
BASE_URL=http://localhost:8000
curl -i -F 'file=@sample.mp4' -F 'initial_prompt=OriginAI' "$BASE_URL/api/v1/jobs"
curl -sS "$BASE_URL/api/v1/jobs/<job_id>"
```

The included `sample.mp4` uses short synthetic English speech and a plain video frame.

To see durable queueing, run `docker compose stop worker`. Upload a new file or use a distinct glossary value, check that the job is `queued`, then run `docker compose start worker`. Poll the same job ID until the transcript is available.

Copy `.env.example` to `.env` to change limits or model settings. Use `WHISPER_LANGUAGE=he` with the Hebrew-specific example. GPU execution needs a compatible CUDA image and a GPU-enabled deployment. Drain pending work before changing the transcription configuration.

## API reference

| Endpoint | Response |
| --- | --- |
| `POST /api/v1/jobs` | Multipart `file` and optional `initial_prompt`. Returns `202` with the job ID and status URL. Identical active submissions share a job. A valid cached result returns `200` with the existing job ID. |
| `GET /api/v1/jobs/{id}` | Status, timestamps, error or result. The result contains text, language, optional language detection probability, duration and timed segments in seconds. Unknown and expired IDs return `404`. |
| `GET /health/live` | API process liveness. |
| `GET /health/ready` | Database connectivity. The API can accept a job while its worker is offline. |

The API returns `413 upload_too_large` for oversize uploads, `415 unsupported_media_type` for unsupported content, and `503 queue_full` or `uploads_busy` with `Retry-After: 10` when capacity is full. After acceptance, media errors appear in the job with `corrupt_media`, `no_audio_stream`, `duration_exceeded`, `media_timeout`, or `empty_speech`.

## Architecture decisions

- **Asynchronous request and reply.** Upload time and inference time vary. A durable job ID lets the browser resume after a refresh and allows the worker to limit concurrency. Live streaming is a separate product for microphone or call audio. [Asynchronous Request-Reply](https://learn.microsoft.com/en-us/azure/architecture/patterns/asynchronous-request-reply)
- **One local transaction.** The application writes the job row and calls Procrastinate on the same psycopg connection under a short PostgreSQL lock. A failed commit cannot publish a queue task by itself. Media is staged first. After an uncertain commit outcome, the cleanup pass removes old unreferenced files. [Procrastinate external connections](https://procrastinate.readthedocs.io/en/stable/howto/production/external_connection.html)
- **Audio-only ASR.** The requested output is speech, so the worker decodes the first audio track and uses a dedicated ASR model with language detection and segment timestamps. Faster-whisper provides a CTranslate2 runtime, CPU INT8 and Silero VAD. VAD can reduce speech hallucinations on silence. It cannot guarantee that all emitted text was spoken. [faster-whisper](https://github.com/SYSTRAN/faster-whisper) · [Whisper model card](https://huggingface.co/openai/whisper-base)

## Explicit Assumptions & Shortcuts

| Local assumption or shortcut | Production design |
| --- | --- |
| A trusted user on localhost, without authentication | Authenticate each request, authorize each job and enforce per-tenant rate and backlog limits. |
| Temporary media in a shared volume | Private object storage, short-lived signed upload authorizations, immutable version references and lifecycle rules. |
| 25 MiB and 180 seconds of decoded audio | Separate byte and duration policies, direct upload, and bounded chunking for long recordings. |
| Whisper Base INT8 on one CPU worker | Benchmark multilingual and language-specific checkpoints. Use warm batched GPU replicas if quality, latency and utilization justify them. |
| Queued jobs survive restart. A worker killed mid-task can leave a running job stuck. | Recover stale work with leases or queue visibility timeouts, bounded retries and attempt tokens to prevent stale writes. |
| First audio stream, segment timestamps and browser polling | Add track selection and signed webhooks as product needs grow. Evaluate forced alignment and diarization separately. |
| Results expire after 24 hours. Input media is removed on handled completion or failure. | Retention per tenant, orphan cleanup, audited deletion and matching lifecycle rules for derived files. |
| FFmpeg subprocess timeout, allowlists, and non-root execution | Patch the decoder and isolate it from network access, credentials and other tenants. Add OS-level resource limits and a hard inference deadline. |

## Production operation and evaluation

- **Delivery.** Match each S3 event to the upload reservation and pin the accepted object version. Expire abandoned reservations and reconcile uploads whose events were delayed. Persist stage state and the outbox message together. Consumers acknowledge after a durable write and handle redelivery using stage and chunk identifiers. Route exhausted attempts to a DLQ and mark the user-visible job failed. Apply backoff to webhook delivery and include a signed timestamp and event identifier. [S3 events](https://docs.aws.amazon.com/AmazonS3/latest/userguide/EventNotifications.html) · [Transactional outbox](https://docs.aws.amazon.com/prescriptive-guidance/latest/cloud-design-patterns/transactional-outbox.html) · [SQS visibility](https://docs.aws.amazon.com/AWSSimpleQueueService/latest/SQSDeveloperGuide/sqs-visibility-timeout.html)
- **Capacity.** At a ten-minute mean, 100K files/day is one million audio minutes/day and about 694 audio minutes per wall-clock minute on average. A planning peak at 3× average is about 2,083 audio minutes per minute. Set scaling targets with measured throughput and allowed queue time. KEDA can read SQS counts, and an application metric can report queued audio minutes. Alert on oldest job age and exhaustion, and track p95 queue wait, decode and inference time, failure codes, and RTF. For an AWS deployment, compare operating the worker fleet with SageMaker Async, which can queue model requests and read/write payloads in S3. [KEDA SQS scaler](https://keda.sh/docs/latest/scalers/aws-sqs/) · [SageMaker Asynchronous Inference](https://docs.aws.amazon.com/sagemaker/latest/dg/async-inference.html)
- **Long audio and quality.** Split near silence when possible. Overlap when a hard cut is needed, keep offsets, and remove duplicated text in the overlap. Evaluate Whisper large-v3-turbo and a Hebrew-focused checkpoint against representative, consented audio. Keep separate scores for silence, code-switching, names and numbers. Report WER and CER against human references. Add forced alignment or diarization only with evaluation data that covers timestamp and speaker errors. [Hugging Face ASR evaluation](https://github.com/huggingface/audio-transformers-course/blob/main/chapters/en/chapter5/evaluation.mdx) · [ivrit.ai model card](https://huggingface.co/ivrit-ai/whisper-large-v3-turbo)
- **Local measurement.** Worker JSON logs report model load time once, and `audio_seconds`, `decode_seconds`, `inference_seconds` and `rtf` for processed audio. `RTF = (decode + inference seconds) / audio seconds`. An RTF below 1 means processing was faster than the recording length. Upload, queue wait and model load are outside this metric.

### Local smoke results

Docker Desktop on Apple Silicon (Linux ARM64), Whisper Base INT8 on CPU, four inference threads. The model loaded from the local cache in **0.47 s**. First-run download time is separate.

| Synthetic input | Audio | Decode + inference | RTF | Result |
| --- | ---: | ---: | ---: | --- |
| English MP4, included as `sample.mp4` | 7.99 s | 0.83 s | 0.104 | English, 2 segments |
| Hebrew WAV | 6.09 s | 0.77 s | 0.126 | Hebrew, 1 segment, one spelling error |
| Silent WAV | 3.00 s | 0.36 s | 0.119 | `empty_speech` |

These clips verify the local flow. The production cost example uses separate GPU throughput assumptions.

## Unit Economics

**Public list prices checked December 28, 2026 · USD · pay-as-you-go.** This is a transcription-layer comparison. Google Cloud Speech-to-Text V2 Dynamic Batch is **$0.003 per audio minute**, with lower-priority processing. The self-operated example runs batched faster-whisper on a Google Compute Engine `g2-standard-4` with an NVIDIA L4 in Iowa (`us-central1`) at **$0.7068 per VM hour** on demand. No commitments or Spot prices are applied. [Speech-to-Text pricing](https://cloud.google.com/speech-to-text/pricing) · [Accelerator-optimized VM pricing](https://cloud.google.com/products/compute/pricing/accelerator-optimized)

| Mean duration | Audio min/day at 100K files | Managed dynamic batch/day | Self-operated VM/day |
| --- | ---: | ---: | ---: |
| 3 min | 300,000 | $900 | $353 |
| 10 min | 1,000,000 | $3,000 | $1,178 |
| 30 min | 3,000,000 | $9,000 | $3,534 |

Managed cost = audio minutes × $0.003. VM cost = audio minutes ÷ 10 ÷ 60 × $0.7068. The assumed **10 audio minutes per billed VM minute** includes effective utilization as a planning input. At this throughput, self-operated batched inference can substantially reduce compute spend, about 61% in this example. The estimate excludes preprocessing, queues, storage, networking, and engineering time. A purchase decision needs measured throughput, comparable quality and a queue-latency target.

## Verification

```sh
uv sync --locked
uv run ruff check .
uv run ruff format --check .
uv run mypy app
uv run pytest -m 'not integration'
```

Media tests use FFmpeg and ffprobe on `PATH`. PostgreSQL tests run with `TEST_DATABASE_URL` pointed at a disposable database whose name ends in `_test`. They clear tables in that database between tests. With the Compose stack running, the following uses its isolated network and the same test image on each run:

```sh
docker compose exec db createdb -U transcription transcription_test
docker build --target test -t originai-transcription:test .
docker run --rm --network originai-transcription_default \
  -e TEST_DATABASE_URL=postgresql+psycopg://transcription:local-demo@db:5432/transcription_test \
  originai-transcription:test pytest
```
