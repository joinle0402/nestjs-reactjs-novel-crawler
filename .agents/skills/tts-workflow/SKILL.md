---
name: tts-workflow
description: >-
  Map of the novel text-to-speech workflow across the React UI, NestJS API,
  and Python worker. Use when changing TTS jobs, MP3 generation, edge-tts,
  VieNeu, chapter chunking, background music, voice or rate settings, samples,
  or TTS resume and stop. Read this before opening TTS files.
---

# TTS workflow

Project graph: `C-Users-ASUS-Desktop-workspace-project-novel-crawler`.

Use this map, then `search_graph` / `get_code_snippet` for the one symbol you will change. Do not open `worker/tts.py` from the top.

## Flow

1. UI: `frontend/src/features/tts/` — `TtsSettingsPage`, `TtsRunModal`, `ttsApi`, `useTtsQueries`.
2. API: `TtsController` → `TtsService`, `TtsSettingsService`, `TtsSampleService` (`backend/src/tts/`).
3. Process: `TtsWorkerService` starts `worker/tts_worker.py`, which runs `worker/tts_job_runner.py`. Offline engines are served by a long-lived broker (`worker/tts_engine_server.py`) so the model is loaded once per session.
4. Audio: `generate_mp3_for_novel` in `worker/tts.py`.
5. Job rows: `worker/tts_jobs.py`. Chapter MP3 path: `worker/db.py`.

Crawl may call TTS when `run_tts=True`. Crawl job rules live in the `crawler-workflow` skill.

## Contract

- Scopes: `missing`, `failed`, `chapters` (`TTS_SCOPES`).
- Job statuses: `pending`, `running`, `stopped`, `completed`, `failed` (`TTS_JOB_STATUSES`).
- Engines: `edge-tts` (default), `vieneu`, `zerotts`, and `vina` (`TTS_ENGINES`). Voice lists stay in `voicesForEngine` in `backend/src/tts/entities/tts-job.entity.ts`. Do not copy the voice list into this skill. `vina` (Vina-TTS micro) wraps the external Rust `vina-tts` binary CLI (`VINA_TTS_BIN`/`~/.vina-tts`, no Python venv) and shares the offline chunking path; `Hoài My (Clone)` is cloned from `ref_voices/hoaimy.wav` on engine load. Vina defaults to `--threads 4` (`VINA_TTS_THREADS`, 0 = binary default), chunk trung gian là WAV (đuôi `.wav`), và binary tự chuẩn hóa `--lufs -16` nên `_ProgressiveChapterWriter`/`_tts_chapter` bỏ lượt `loudnorm` thứ hai cho `vina`.
- Offline engines run in a detached, long-lived `worker/tts_engine_server.py`, discovered through `worker/.runtime/engine-<engine>.json` (pid/port/token/fingerprint) by `worker/engine_client.py`. The process is reused across jobs, previews and crawl, so a new job does not reload the model. `close_vieneu()` / `close_zerotts()` / `close_vina()` only drop in-flight sockets; they do not stop the engine. `keepEngineWarm` in `tts_settings.json` (default false) decides reuse: false = `release_engines_if_not_kept` in `worker/tts.py` stops the engine right after a job/preview and the server also self-stops after 5 idle minutes as a safety net; true = the engine stays warm and idle shutdown follows `engineIdleMinutes` (0 = never, env `TTS_ENGINE_IDLE_MINUTES` wins). `worker/stop_engines.py` stops them manually. Engine code, env (`VIENEU_BACKEND`, model id, HF cache) or clone voices changing the fingerprint forces a reload.
- One active TTS worker at a time. Respect `tts_worker.lock`.
- Skip chapters that already have a valid MP3, and chapters with no content.
- `_normalize_tts_text` only strips tags, URLs, control characters, emoji, and known junk. Do not rewrite, summarize, or paraphrase the story.
- VieNeu packs sentences with quote-aware semantics: a sentence adjacent to quoted dialogue joins the chunk ignoring the sentence cap (char budget `VIENEU_CHUNK_*` stays the hard limit); gaps between chunks follow the boundary kind — `VIENEU_PAUSE_PARAGRAPH_MS` (620), `VIENEU_PAUSE_SENTENCE_MS` (360), `VIENEU_PAUSE_CLAUSE_MS` (180) with `VIENEU_PAUSE_JITTER` (±18%) so the rhythm is not metronomic. `_prepare_vieneu_speech` only adjusts pauses and punctuation. Edge-TTS still uses `_split_text_into_chunks` and `TTS_CHUNK_SIZE`.
- Chunking needs ffmpeg. Without ffmpeg, still write the voice MP3. Mixing a library track at Drive upload also needs ffmpeg; if ffmpeg is missing that upload job fails and the voice file stays as it is.
- MP3 generation honours `bgmEnabled` (from `tts_settings.json`; job snapshots it in `bgm_enabled`). When on and ffmpeg + BGM path exist, `_tts_chapter` mixes the BGM into the chapter MP3 before loudness norm and marks the chapter `has_bgm`; mixing failure keeps the voice file and leaves the flag false. When off, the MP3 is voice only. Chapters with multiple chunks and ffmpeg are progressive: `_tts_chapter_progressive` / `_ProgressiveChapterWriter` encode chunk-by-chunk (optional BGM aligned by offset, per-chunk loudnorm, one MP3 stream) into `<stem>.partial.mp3`; once ≥30% of chunk chars are written it publishes `partial_mp3_path` while `tts_status` stays `processing`; the final renames that partial to `mp3_path`, clears `partial_mp3_path`, marks `completed`; stop/fail clears partial and its `has_bgm`. Single-chunk or no-ffmpeg chapters keep the old merge→mix→loudnorm path. The player also layers a track from `worker/bgm/` beside the voice; the selector under the bottom bar defaults to the first library track unless the listener turned background music off, and it offers an explicit "Không nhạc nền" option. Drive upload mixes the chosen track into a temp copy.
- Chapter carries `has_bgm` (`chapters.has_bgm`, API `hasBgm` on detail/list/neighbor) meaning the stored MP3 already has background music baked in. Player defaults BGM off for such chapters (per-track override, does not overwrite the listener's saved choice). TTS sets it from whether it mixed BGM; also settable via `set_chapter_has_bgm` in `worker/db.py` or `PUT /chapters/:id { hasBgm }`.
- Stopping or interrupting resets processing chapters (and clears `partial_mp3_path`) so a later run can resume (`reset_processing_tts_chapters`).
- Phạm vi chương của job đang chạy sửa được tại chỗ (`PUT /tts/jobs/current/range`): worker đọc lại `scope`/`chapter_range` mỗi ~2s, thêm chương mới và bỏ chương chưa bắt đầu; chương đang tạo dở vẫn hoàn thành.

API surface on `TtsController`: `getSettings`, `updateSettings`, `savedSample`, `sample`, `audioFile`, `preview`, `current`, `logs`, `start`, `stop`, `updateActiveRange`.

## Where to look

| Change | Start here |
| --- | --- |
| Start, stop, preview, progress | `TtsService` in `backend/src/tts/tts.service.ts` |
| Engine, voice, rate | `TtsSettingsService` and `worker` settings loader |
| Sample playback | `TtsSampleService`, `worker/tts_sample.py` |
| Launch or stop the worker | `TtsWorkerService`, `worker/tts_worker.py` |
| Which chapters get audio | `generate_mp3_for_novel` |
| Per-chapter synthesis and chunks | `_tts_chapter`, `_tts_chapter_progressive` / `_ProgressiveChapterWriter` (progressive partial), `_tts_chapter_content`; edge-tts `_split_text_into_chunks`; VieNeu `_split_vieneu_chunks_with_gaps`; merge/gaps `_merge_mp3_files` |
| Nghe sớm khi TTS đang chạy | `chapters.partial_mp3_path` (`partialMp3Path` / `hasPartialMp3`), live stream `GET /audios/chapters/:id/live` (`AudiosController.streamChapterLiveAudio`, `stream-growing-audio-file.ts`), frontend `getChapterLiveAudioUrl` + `AudioPlayerContext` (tự chuyển sang file final khi xong) |
| VieNeu process | `worker/tts_vieneu.py` |
| ZeroTTS process | `worker/tts_zerotts.py` |
| Vina-TTS process | `worker/tts_vina.py` (gọi binary `vina-tts`; model trong `~/.vina-tts` hoặc `VINA_HOME`) |
| Engine warm process, idle TTL, fingerprint | `worker/engine_client.py`, `worker/tts_engine_server.py`, `worker/stop_engines.py` |
| Chapter range parsing | `backend/src/tts/chapter-range.ts` and `worker/chapter_range.py` |
| Đổi phạm vi job đang chạy | `TtsService.updateActiveRange`, `_generate_all_mp3` (`chapter_supplier`) |
| Background music library | `backend/src/bgm/`, `worker/bgm_library.py`; playback in `AudioPlayerContext` |

Tests matching `*.spec.ts` are excluded from the graph. Read those files directly when the change needs a test.

## Maintaining this skill

After changing TTS code in this session, patch this file only when the change makes a fact here false or incomplete. That means a new or removed entry point, status, scope, engine, invariant, or cross-layer contract.

Leave this file unchanged for bugfixes that keep the same contract, private helper renames, formatting, comments, logs, UI copy, voice-label edits, and reverted experiments.

When a patch is required:

1. Edit the single stale bullet, table row, or contract line. Add one row when a new entry point appears.
2. Append one changelog line. Do not edit older lines.
3. Do not regenerate, reorder, or restyle the rest of this file.

If the code and this file disagree, trust a fresh `get_code_snippet`, then fix the one wrong line.

## Changelog

- 2026-09-27 — Initial map: scopes, engines, worker chain, normalize and resume invariants.
- 2026-09-27 — VieNeu sentence packing and pause gaps; edge-tts chunk size unchanged.
- 2026-10-01 — VieNeu runs `VIENEU_BACKEND=torch` via `worker/.env` (RTX GPU, ~8x onnx speed); torch backend needs `transformers` + CUDA torch wheel in `.venv-vieneu`.
- 2026-10-01 — VieNeu packing now quote-aware (dialogue glue drops the sentence cap, char budget governs); `VIENEU_CHUNK_PAUSE_MS` 250→350. Reference voice `hoaimy.wav` regenerated from edge-tts (26.9s sample).
- 2026-10-14 — Generation writes voice-only MP3. Library tracks play beside the voice; Drive mixes the selected track before upload.
- 2026-10-14 — Player BGM selector sits under the bottom bar and defaults to the first library track. `Just_Stay_Aakash_Gandhi.mp3` is imported into `worker/bgm/catalog.json` once.
- 2026-10-17 — Chapter `has_bgm` flag added (`chapters.has_bgm`, API `hasBgm`); player defaults BGM off for MP3s already mixed with music; BGM selector gains explicit "Không nhạc nền" option while default stays the first library track.
- 2026-10-17 — TTS generation mixes BGM into the chapter MP3 again when `bgmEnabled` is on (settings + per-job `bgm_enabled`) and sets `has_bgm` from the mix result; `bgmEnabled` toggle restored in TTS settings UI.
- 2026-10-17 — Added `zerotts` engine (ZeroTTS, ONNX CPU): own `.venv-zerotts` + `tts_zerotts.py` process, shares the VieNeu sentence chunking and `VIENEU_CHUNK_*`/pause invariants; rate % ignored like VieNeu.
- 2026-10-21 — Offline engines now live in a detached broker (`tts_engine_server.py`) reused across jobs/previews/crawl; added `engineIdleMinutes` setting (0 = never) and `worker/stop_engines.py`.
- 2026-10-21 — Default offline voice switched to the `Quỳnh Anh` preset (real-voice preset beats the edge-tts clone on WER/brightness); chunk gaps now follow boundary kind with jitter instead of a flat 350ms; preview/chapter `asyncio.Semaphore` moved inside the run loop for Python 3.8.
- 2026-10-31 — Added `keepEngineWarm` (default false): engine offline tắt ngay khi xong job/preview qua `release_engines_if_not_kept`; server tự tắt sau 5 phút rảnh làm lưới an toàn. Bật mới giữ model ấm và dùng `engineIdleMinutes`.
- 2026-11-07 — Sửa phạm vi chương của job đang chạy không cần dừng: `PUT /tts/jobs/current/range` (`updateActiveRange`), worker poll `chapter_supplier` mỗi ~2s để thêm chương và bỏ chương chưa bắt đầu.
- 2026-12-29 — TTS progressive: chunk đầu ≥30% ký tự ghi ra `partial_mp3_path` (đã BGM + loudnorm) qua encoder MP3 một stream; backend `GET /audios/chapters/:id/live` stream tail `no-store`, frontend phát sớm và tự chuyển sang final cùng vị trí; final vẫn chỉ set `mp3_path`/`completed` khi xong.
- 2026-12-30 — Added `vina` engine (Vina-TTS micro, Rust binary CLI): shares offline chunking, contract `worker/tts_vina.py`, `vina` voices reuse the VieNeu preset list plus cloned `Hoài My (Clone)`, no separate venv.
- 2027-01-01 — Tối ưu tốc độ Vina: mặc định `--threads 4`; chunk trung gian WAV (bỏ encode/decode MP3 thừa, cũng áp dụng cho VieNeu/ZeroTTS); bỏ loudnorm thứ hai cho Vina vì binary đã chuẩn hóa -16 LUFS.
