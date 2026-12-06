#!/usr/bin/env bash
# Sage Talk's local speech to text: faster-whisper in Sage's venv, and its model fetched ahead
# so a clip never makes the Pi go online. Run as the Sage user, from install_pi.sh.
#
#   - faster-whisper, from PyPI
#   - Whisper's SAGE_TALK_STT_MODEL (default base.en, ~150 MB) into the model folder that
#     local_stt.model_dir() picks: /mnt/sagedata/sage_talk_models when the SD card is there
#
# Re-running skips what is already there.
set -u
REPO="${1:?usage: install_talk.sh REPO}"
VENV="$REPO/raspberry_pi/venv"
ENV_FILE=/etc/sage/sage.env

# model_dir() falls back to the folder of the database Sage uses.
if [ -z "${SAGE_DB_PATH:-}" ] && [ -r "$ENV_FILE" ]; then
  SAGE_DB_PATH="$(grep '^SAGE_DB_PATH=' "$ENV_FILE" | cut -d= -f2-)"
  export SAGE_DB_PATH
fi

"$VENV/bin/pip" install -q --index-url https://pypi.org/simple faster-whisper \
  || { echo "faster-whisper didn't install."; exit 1; }

cd "$REPO/raspberry_pi" && "$VENV/bin/python" - <<'PY' || { echo "Couldn't fetch the Whisper model."; exit 1; }
import local_stt
from faster_whisper.utils import download_model
d = local_stt.model_dir()
d.mkdir(parents=True, exist_ok=True)
print(f"Whisper {local_stt.model_name()}:", download_model(local_stt.model_name(), cache_dir=str(d)))
PY
