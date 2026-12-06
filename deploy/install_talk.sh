#!/usr/bin/env bash
# Sage Talk's local speech to text: faster-whisper in Sage's venv, and its model fetched ahead
# so a clip never makes the Pi go online. Run as the Sage user, from install_pi.sh.
#
#   - faster-whisper, from PyPI
#   - Whisper's SAGE_TALK_STT_MODEL (default base.en, ~150 MB) into the model folder that
#     local_stt.model_dir() picks: /mnt/sagedata/sage_talk_models when the SD card is there
#   - OPT-IN, with --llm or TALK_LLM=1: llama.cpp's llama-server (built here, pinned to
#     LLAMA_CPP_TAG, -j2, 10-20 minutes, may swap) and the Llama 3.2 1B Instruct Q4_K_M GGUF
#     (~0.8 GB) for the tiny-question gate. Both are fetched now, never at run time. The model
#     is Meta's, under the Llama 3.2 Community License (https://www.llama.com/llama3_2/license/);
#     the GGUF is bartowski's quantisation on Hugging Face. Then set SAGE_TALK_LLM=1 in
#     /etc/sage/sage.env to turn it on (it is off by default).
#
# Re-running skips what is already there.
# Exit codes: 1 = the speech part failed; 2 = only the opt-in --llm part failed (speech is fine).
set -u
REPO="${1:?usage: install_talk.sh REPO [--llm]}"
WANT_LLM="${TALK_LLM:-}"
[ "${2:-}" != "--llm" ] || WANT_LLM=1
LLAMA_CPP_TAG="${LLAMA_CPP_TAG:-b6000}"
LLM_FILE="Llama-3.2-1B-Instruct-Q4_K_M.gguf"
# TODO: pin this to a Hugging Face commit (resolve/<commit>/...) or check a sha256 of the GGUF. Left on
# resolve/main because no revision or hash has been verified from here, and an invented one would
# break the download. Until then a moved or replaced file is fetched as-is (SAGE_TALK_LLM_URL can pin it).
LLM_URL="${SAGE_TALK_LLM_URL:-https://huggingface.co/bartowski/Llama-3.2-1B-Instruct-GGUF/resolve/main/$LLM_FILE}"
VENV="$REPO/raspberry_pi/venv"

# model_dir() falls back to the folder of the database Sage uses. /etc/sage/sage.env is
# root-only, so install_pi.sh passes SAGE_DB_PATH in the environment.
[ -z "${SAGE_DB_PATH:-}" ] || export SAGE_DB_PATH

"$VENV/bin/pip" install -q --index-url https://pypi.org/simple faster-whisper \
  || { echo "faster-whisper didn't install."; exit 1; }

cd "$REPO/raspberry_pi" && "$VENV/bin/python" - <<'PY' || { echo "Couldn't fetch the Whisper model."; exit 1; }
import local_stt
from faster_whisper.utils import download_model
d = local_stt.model_dir()
d.mkdir(parents=True, exist_ok=True)
print(f"Whisper {local_stt.model_name()}:", download_model(local_stt.model_name(), cache_dir=str(d)))
PY

# --- the tiny-question model (opt-in) ---------------------------------------
case "$WANT_LLM" in 1|true|yes|on) ;; *) exit 0 ;; esac

MDIR="$(cd "$REPO/raspberry_pi" && "$VENV/bin/python" -c 'import local_stt; print(local_stt.model_dir())')" \
  || { echo "Couldn't find the model folder."; exit 2; }
LLAMA_DIR="$(dirname "$MDIR")/llama.cpp"      # llama_helper.server_path() looks in $LLAMA_DIR/build/bin
BIN="$LLAMA_DIR/build/bin/llama-server"
for tool in git cmake g++ curl; do
  command -v "$tool" >/dev/null || { echo "Building llama.cpp needs $tool: sudo apt install git cmake g++ curl"; exit 2; }
done

if [ -x "$BIN" ] && [ "$(cat "$LLAMA_DIR/.sage_tag" 2>/dev/null)" = "$LLAMA_CPP_TAG" ]; then
  echo "llama-server $LLAMA_CPP_TAG already built."
else
  echo "Building llama.cpp $LLAMA_CPP_TAG (llama-server only, CPU, -j2). This takes a while."
  # clone beside the old copy; the old one goes only once the new clone worked
  NEW_DIR="$LLAMA_DIR.new"
  rm -rf "$NEW_DIR"
  git clone -q --depth 1 --branch "$LLAMA_CPP_TAG" https://github.com/ggml-org/llama.cpp "$NEW_DIR" \
    && rm -rf "$LLAMA_DIR" && mv "$NEW_DIR" "$LLAMA_DIR" \
    && cmake -S "$LLAMA_DIR" -B "$LLAMA_DIR/build" -DCMAKE_BUILD_TYPE=Release -DLLAMA_CURL=OFF \
         -DLLAMA_BUILD_TESTS=OFF -DLLAMA_BUILD_EXAMPLES=OFF -DLLAMA_BUILD_SERVER=ON \
    && cmake --build "$LLAMA_DIR/build" -j2 --target llama-server \
    && [ -x "$BIN" ] && echo "$LLAMA_CPP_TAG" > "$LLAMA_DIR/.sage_tag" \
    || { echo "llama.cpp didn't build. Talk keeps working without the model."; rm -rf "$NEW_DIR"; exit 2; }
fi

mkdir -p "$MDIR"
if [ -s "$MDIR/$LLM_FILE" ]; then
  echo "$LLM_FILE already there."
else
  echo "Fetching $LLM_URL (Llama 3.2 Community License)."
  rm -f "$MDIR/$LLM_FILE.part"
  curl -fL --retry 3 -o "$MDIR/$LLM_FILE.part" "$LLM_URL" && [ -s "$MDIR/$LLM_FILE.part" ] \
    && mv "$MDIR/$LLM_FILE.part" "$MDIR/$LLM_FILE" \
    || { rm -f "$MDIR/$LLM_FILE.part"; echo "Couldn't fetch the model."; exit 2; }
fi
echo "Done. Turn it on with SAGE_TALK_LLM=1 in /etc/sage/sage.env and restart Sage."
