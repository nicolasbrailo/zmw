import io
import os
import threading
import time

import av
import numpy as np
import sherpa_onnx

from zzmw_lib.logs import build_logger

log = build_logger("Stt")

# Fixed: the code below is Canary specific. `make download_model` puts it in the run dir; keep its STT_MODEL in sync
_MODEL = './stt_model/sherpa-onnx-nemo-canary-180m-flash-en-es-de-fr-int8'
_SAMPLE_RATE = 16000
# A text that's only one word, this many times or more, is Canary stuck on a token, not speech
_MIN_REPEATS = 8


def _decode_audio(source):
    """Any audio file or file object PyAV reads -> 16 kHz mono float32 samples"""
    resampler = av.AudioResampler(format='flt', layout='mono', rate=_SAMPLE_RATE)
    chunks = []
    with av.open(source) as container:
        for frame in container.decode(audio=0):
            chunks.extend(f.to_ndarray().reshape(-1) for f in resampler.resample(frame))
        chunks.extend(f.to_ndarray().reshape(-1) for f in resampler.resample(None))
    return np.concatenate(chunks) if chunks else np.zeros(0, dtype=np.float32)


def _understood(text):
    """The text, or '' when Canary understood nothing (consumers take an empty text as "not understood").

    When Canary finds no speech it wants to end the transcript right away; sherpa-onnx then forces the best non end
    token out, so that comes back as punctuation only (usually "."). On some very quiet clips it instead repeats one
    token over and over ("T T T T ...").
    """
    if not any(c.isalnum() for c in text):
        return ''
    words = text.split()
    if len(words) >= _MIN_REPEATS and len(set(words)) == 1:
        return ''
    return text


class Stt:
    def __init__(self, cfg):
        self._src_lang = cfg.get('src_lang', 'en')
        self._tgt_lang = cfg.get('tgt_lang', 'en')
        num_threads = cfg.get('num_threads', 4)
        log.info("Loading STT model '%s' (src_lang=%s tgt_lang=%s num_threads=%d)",
                 _MODEL, self._src_lang, self._tgt_lang, num_threads)
        if not os.path.isdir(_MODEL):
            raise FileNotFoundError(f"STT model not found at {os.path.abspath(_MODEL)}. Download it with `make "
                                    f"download_model` in {os.path.dirname(os.path.abspath(__file__))}")
        self._recognizer = sherpa_onnx.OfflineRecognizer.from_nemo_canary(
            encoder=os.path.join(_MODEL, 'encoder.int8.onnx'),
            decoder=os.path.join(_MODEL, 'decoder.int8.onnx'),
            tokens=os.path.join(_MODEL, 'tokens.txt'),
            src_lang=self._src_lang, tgt_lang=self._tgt_lang, num_threads=num_threads)
        # Requests come from their own threads; parallel decodes would only fight over the same cores
        self._lock = threading.Lock()
        log.info("Canary STT model loaded")

    def transcribe_file(self, path):
        """Transcribe audio from a file path: (text, confidence, timing), or None if file doesn't exist."""
        if not os.path.isfile(path):
            log.warning("File not found, skipping transcription: %s", path)
            return None
        log.info("Transcribing file %s", path)
        return self._transcribe(path)

    def transcribe_bytes(self, audio_bytes):
        """Transcribe audio from raw bytes."""
        log.info("Transcribing %d bytes of audio", len(audio_bytes))
        return self._transcribe(io.BytesIO(audio_bytes))

    def _transcribe(self, source):
        t0 = time.monotonic()
        samples = _decode_audio(source)
        text = ''
        if len(samples):
            with self._lock:
                stream = self._recognizer.create_stream()
                stream.accept_waveform(_SAMPLE_RATE, samples)
                self._recognizer.decode_stream(stream)
            raw = stream.result.text.strip()
            text = _understood(raw)
            if raw and not text:
                log.info("Nothing understood (model said '%s')", raw[:80])
        elapsed = time.monotonic() - t0

        # Canary (through sherpa-onnx) gives no detected language nor token probabilities. The keys stay, so
        # consumers (eg homeboard's UI) see the same payload
        confidence = {
            'language': None,
            'language_prob': None,
            'avg_log_prob': None,
            'no_speech_prob': None,
        }

        timing = {
            'audio_s': round(len(samples) / _SAMPLE_RATE, 2),
            # Decoding the audio and transcribing it
            'transcribe_s': round(elapsed, 2),
        }

        log.info("Transcription of %.1fs of audio completed in %.2fs: '%s'",
                 timing['audio_s'], elapsed, text)
        return text, confidence, timing
