"""voice_stt.py - speech to text for the app's voice commands, on the Pi only.

The web app records short spoken clips in the browser (it only cuts a clip when
someone is speaking, so silence is never sent) and posts each one here. The Pi
turns it into text with faster-whisper (local_stt.py). Audio is never sent to
Groq or any other cloud service: that is a hard privacy rule.
Needs the local model: sudo deploy/install_pi.sh --only talk
"""

from __future__ import annotations

import asyncio
import re

MAX_BYTES = 3 * 1024 * 1024

# What Whisper makes up from silence or noise.
_HALLUCINATIONS = {
    "thank you", "thanks for watching", "thank you for watching", "you", "bye", "okay", "ok",
    "subtitles by the amara.org community", "so", "uh", "um", "hmm", "mm", "mhm", "yeah",
}


# What older builds put in the hint: if Whisper hands any of it back it was made up.
_OLD_HINT = ("set an alarm for 7 30 am", "set a timer for 10 minutes", "cancel the 6 pm alarm", "start the stopwatch",
             "lights to 40 percent", "next song", "volume up", "what's playing")


def is_noise(text: str) -> bool:
    """Words Whisper hears in silence ("Thank you.", or its own hint) are not speech."""
    plain = re.sub(r"[^a-z0-9' ]", " ", (text or "").lower())
    plain = re.sub(r"\s+", " ", plain).strip()
    if not plain or plain in _HALLUCINATIONS:
        return True
    return any(h in plain for h in _OLD_HINT)


class VoiceError(Exception):
    def __init__(self, message: str, status: int = 400) -> None:
        super().__init__(message)
        self.status = status


async def transcribe(audio: bytes, content_type: str, seconds: float, wake: bool, lang: str = "en") -> str:
    """Always local. content_type, seconds, wake and lang are kept for the endpoint's callers."""
    if not audio or len(audio) < 1000:
        return ""
    if len(audio) > MAX_BYTES:
        raise VoiceError("That clip is too long.", 413)
    import local_stt
    try:
        text = await asyncio.to_thread(local_stt.transcribe, audio)
    except local_stt.LocalSTTError as e:
        raise VoiceError(str(e), e.status)
    return "" if is_noise(text) else text
