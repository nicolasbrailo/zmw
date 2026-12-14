# ZmwSpeechToText

Offline speech-to-text service using NVIDIA's Canary 180M flash model (int8, through sherpa-onnx, on the CPU). Transcribes audio from SMS voice messages (relayed by ZmwSms), HTTP uploads, or MQTT file-path requests, and publishes results back to MQTT. Translates Spanish, German and French audio to English in the same pass. See the comment at the top of `zmw_speech_to_text.py` for the benchmark behind this choice (vs Whisper and Parakeet).

## Configuration

| Key | Description |
|-----|-------------|
| `stt.src_lang` | Language of the audio (default: `en`). Options: `en`, `es`, `de`, `fr`. Canary doesn't auto-detect, but with `en` it still translates Spanish |
| `stt.tgt_lang` | Language of the output text (default: `en`). Different from `src_lang` means translate |
| `stt.num_threads` | CPU threads for inference (default: `4`) |

## Dependencies

- `ZmwSms` -- Listens to `on_voice` announcements for incoming voice/audio messages (from ZmwTelegram). Received audio is transcribed and the result is published as a `transcription` announcement.

## WWW

- `/` -- Monitoring UI (served from `www/` directory)
- `POST /transcribe` -- Upload raw audio bytes, returns JSON `{source, req_id, transcription_purpose, file, text, confidence, audio_s, transcribe_s}`, or a 422 with `{source, req_id, transcription_purpose, file, error}` (also announced as `transcription_failed`) if it can't be decoded
- `GET /history` -- Last 20 transcription results as a JSON array, failures included (with `error` instead of `text`). Entries with a file also have `file_shown` (the path relative to its `allowed_paths` dir's parent, eg
  `tmp/zmw_homeboard_wakeword/x.wav`) and `file_downloadable` (whether `/audio` can serve it), for the UI; the MQTT history doesn't
- `GET /audio?path=<file>` -- Download the audio of a history entry: only files in the history, and in `allowed_paths`

## Who asked

An MQTT `transcribe` request may say who sent it, in `source` (eg `homeboard/kitchen`; `mqtt` if missing), and carry
an id of its own, `req_id` (a string or an int; null if missing). Both are echoed back as they came, in the
`transcription` announcement and in the history, and the UI shows them, so a requester can check an answer is for it.
Several requests can be in flight (they're decoded one at a time); each answer carries its own `file`, `source` and
`req_id`, in whatever order they finish.

Every transcription is announced to everyone, so a request may also say what its text is for, in
`transcription_purpose` (a string; null if missing). It's echoed back like `req_id`, and listeners use it to tell
whether to act on a transcription: ZmwAssistant only acts on `assistant`, eg what a homeboard heard after its wake
word, and not on a homeboard's wake word check (`wakeword_check`). SMS voice notes and HTTP uploads have none, so
nothing acts on them on its own; their requesters (or a later change) decide what to do with them.

A request that can't be transcribed (path not in `allowed_paths`, no such file, audio that can't be decoded, no path
at all) gets a `transcription_failed` announcement instead, `{source, req_id, transcription_purpose, file, error}`,
so its requester needn't wait. Silence isn't a failure: it's a `transcription` with empty `text`.

Nor is speech the model didn't understand, which is also an empty `text`. When Canary finds no speech it wants to end
the transcript at once, and sherpa-onnx then forces some token out: that comes back as punctuation only (usually `.`),
or on some very quiet clips as one token repeated (`T T T T ...`). Both are turned into an empty `text`. It also
happens on some clips with clear speech (about 1 in 8 of the wake word recordings tried): the requester should treat
an empty text as "not understood, say it again".

`confidence` keeps its keys (`language`, `language_prob`, `avg_log_prob`, `no_speech_prob`), but they're all `null`: Canary, through sherpa-onnx, doesn't report them.

## Model Loading

The STT model is loaded from disk at startup, before the service connects to MQTT; the service never downloads anything. Before the first start, run `make download_model` in the service's source dir: it puts the model (fixed, Canary 180M flash int8 from sherpa-onnx's `asr-models` release) in `stt_model/` in the run dir, and does nothing if it's already there. If the model is missing or fails to load, the service logs why and exits, and systemd keeps restarting it until it's fixed.

## MQTT

**Topic:** `zmw_speech_to_text`

### Commands

#### `transcribe`

Transcribe audio. Answered with a transcription, or transcription_failed

| Param | Description |
|-------|-------------|
| `wav_path?` | (preferred) Local path to WAV |
| `path?` | (fallback) Local path to audio |
| `source?` | Who asked (eg homeboard/kitchen), echoed back and shown in the history; default mqtt |
| `req_id?` | The requester's own id for this request (string or int), echoed back |
| `transcription_purpose?` | What the text is for (eg assistant, wakeword_check), echoed back so listeners can tell whether to act on it; ZmwAssistant only acts on assistant. Default null |

#### `get_history`

Service history

_No parameters._

Reply on `get_history_reply`: Transcription history, failures included (those have error instead of text)

Payload: `[{'source': 'Who asked', 'req_id': "The request's req_id, or null", 'transcription_purpose': "The request's transcription_purpose, or null", 'file': 'Path', 'text': 'Result', 'confidence': 'Confidence metrics', 'audio_s': 'Audio length (s)', 'transcribe_s': 'Transcription time (s)', 'error?': 'Why it failed'}]`

### Announcements

#### `transcription`

A transcription completed

| Field | Description |
|-------|-------------|
| `source` | http|sms|mqtt, or the request's source |
| `req_id` | The request's req_id, or null |
| `transcription_purpose` | The request's transcription_purpose, or null (always null for SMS voice notes and HTTP uploads) |
| `file?` | Path to file |
| `text` | Result; empty if nothing was understood |
| `confidence` | {'language': "Detected lang (null: Canary doesn't report it)", 'language_prob': 'Lang confidence (null)', 'avg_log_prob': 'Transcription confidence (null)', 'no_speech_prob': 'Probability of no speech (null)'} |
| `audio_s` | Length of the audio, in seconds |
| `transcribe_s` | Time it took to transcribe it (decoding included), in seconds |

#### `transcription_failed`

A transcribe request (or an SMS voice note, or an HTTP upload) couldn't be transcribed: path not allowed, no such file, or the audio couldn't be decoded. Not for audio with nothing understood: that's a transcription with empty text

| Field | Description |
|-------|-------------|
| `source` | As in transcription |
| `req_id` | As in transcription |
| `transcription_purpose` | As in transcription |
| `file` | Path to file, or null if the request had none |
| `error` | Why |
