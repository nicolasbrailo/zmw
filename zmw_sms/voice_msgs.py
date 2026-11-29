""" Voice messages backends receive: transcoded to WAV for STT, and kept on disk only for the latest few. """
import os
import subprocess

from zzmw_lib.logs import build_logger

log = build_logger("ZmwSmsVoice")

MIME_EXT_MAP = {
    'audio/ogg': '.ogg',
    'audio/mpeg': '.mp3',
    'audio/mp4': '.m4a',
    'audio/x-wav': '.wav',
    'audio/wav': '.wav',
    'audio/flac': '.flac',
    'audio/aac': '.aac',
}

MAX_VOICE_DURATION_SECS = 60
_MAX_WAV_SIZE_BYTES = 5 * 1024 * 1024
_MAX_VOICE_FILES = 30


def transcode_to_wav(src_path):
    """ Transcode an audio file to WAV (PCM 16-bit, 16kHz mono) for STT compatibility.
    Returns the wav path on success, or None on failure or if the result is too large. """
    wav_path = os.path.splitext(src_path)[0] + '.wav'
    try:
        subprocess.run(
            ['ffmpeg', '-i', src_path, '-ar', '16000', '-ac', '1', '-c:a', 'pcm_s16le', '-y', wav_path],
            check=True, capture_output=True, timeout=30)
    except FileNotFoundError:
        log.warning("ffmpeg not found, can't transcode to wav")
        return None
    except subprocess.TimeoutExpired:
        log.error("ffmpeg transcode timed out for %s", src_path)
        return None
    except subprocess.CalledProcessError as ex:
        log.error("ffmpeg transcode failed for %s: %s", src_path, ex.stderr, exc_info=True)
        return None

    wav_size = os.path.getsize(wav_path)
    if wav_size > _MAX_WAV_SIZE_BYTES:
        log.warning("Transcoded WAV too large (%d bytes), removing %s", wav_size, wav_path)
        os.remove(wav_path)
        return None

    return wav_path


def cleanup_old_voice_files(download_dir):
    """ Remove oldest files in download_dir, keeping at most _MAX_VOICE_FILES """
    try:
        files = [os.path.join(download_dir, f) for f in os.listdir(download_dir)
                 if os.path.isfile(os.path.join(download_dir, f))]
    except FileNotFoundError:
        return
    if len(files) <= _MAX_VOICE_FILES:
        return
    files.sort(key=os.path.getmtime)
    for f in files[:len(files) - _MAX_VOICE_FILES]:
        try:
            os.remove(f)
            log.debug("Cleaned up old voice file %s", f)
        except OSError:
            log.warning("Failed to remove old voice file %s", f, exc_info=True)
