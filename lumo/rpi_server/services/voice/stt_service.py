import logging
from typing import Optional
from config import GROQ_API_KEY

logger = logging.getLogger("STTService")

class STTService:
    """Legacy speech-to-text stub: the Groq Whisper call was removed (cloud speech-to-text is disabled by policy)."""
    def __init__(self, api_key: str = GROQ_API_KEY, model: str = "whisper-large-v3-turbo"):
        self.api_key = api_key
        self.model = model

    def is_configured(self) -> bool:
        return False

    @staticmethod
    def detect_format(data: bytes, fallback_mime: Optional[str] = None) -> tuple:
        """Detects container format from audio header magic bytes or fallback mime."""
        if not data:
            return "audio.wav", "audio/wav"
        if data.startswith(b"RIFF"):
            return "audio.wav", "audio/wav"
        elif data.startswith(b"\x1a\x45\xdf\xa3"):
            return "audio.webm", "audio/webm"
        elif data.startswith(b"OggS"):
            return "audio.ogg", "audio/ogg"
        elif data.startswith(b"ID3") or (len(data) > 2 and data[:2] in (b"\xff\xfb", b"\xff\xf3", b"\xff\xf2")):
            return "audio.mp3", "audio/mpeg"
        elif (len(data) > 8 and data[4:8] in (b"ftyp", b"moov", b"wide")) or (len(data) > 2 and data[:2] in (b"\xff\xf1", b"\xff\xf9")):
            return "audio.mp4", "audio/mp4"

        if fallback_mime:
            fm = fallback_mime.lower()
            if "webm" in fm:
                return "audio.webm", "audio/webm"
            elif "mp4" in fm or "m4a" in fm or "aac" in fm:
                return "audio.mp4", "audio/mp4"
            elif "ogg" in fm:
                return "audio.ogg", "audio/ogg"
            elif "mp3" in fm or "mpeg" in fm:
                return "audio.mp3", "audio/mpeg"
            elif "wav" in fm:
                return "audio.wav", "audio/wav"

        return "audio.wav", "audio/wav"

    async def transcribe_wav(self, wav_bytes: bytes, mime_type: Optional[str] = None) -> Optional[str]:
        """Disabled by policy: speech never goes to a cloud service. Sage's own backend
        (raspberry_pi/voice_stt.py, local faster-whisper) is the only speech-to-text."""
        logger.warning("Cloud speech-to-text is disabled by policy; speech-to-text runs on the Pi only.")
        return None
