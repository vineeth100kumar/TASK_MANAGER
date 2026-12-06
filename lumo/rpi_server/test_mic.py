#!/usr/bin/env python3
"""LUMO JARVIS Microphone & Audio Diagnostic Tool
Tests local microphone capture, audio volume levels, (speech-to-text is disabled by policy), and Jarvis speech.
Usage:
    python3 test_mic.py
"""

import sys
import time
import math
import asyncio

print("=" * 60)
print("  LUMO JARVIS Microphone & Audio Diagnostic Tool")
print("=" * 60)

# Step 1: Check sounddevice and PortAudio
try:
    import sounddevice as sd
    import numpy as np
    print("[✓] sounddevice and numpy are installed.")
except ImportError as e:
    print(f"\n[!] Error importing audio libraries: {e}")
    print("\nTo fix on Raspberry Pi:")
    print("  sudo apt update && sudo apt install -y libportaudio2")
    print("  pip install sounddevice numpy")
    sys.exit(1)

# Step 2: List audio devices
print("\n[+] Scanning audio input devices...")
devices = sd.query_devices()
input_devices = []
default_idx = sd.default.device[0] if sd.default.device else -1

for idx, dev in enumerate(devices):
    if dev.get("max_input_channels", 0) > 0:
        is_def = (idx == default_idx)
        star = " ★ [DEFAULT]" if is_def else ""
        print(f"  [{idx}] {dev['name']} ({dev['max_input_channels']} in, {int(dev['default_samplerate'])}Hz){star}")
        input_devices.append((idx, dev))

if not input_devices:
    print("\n[!] No audio input devices found!")
    print("    If using a Bluetooth mic, ensure it is connected:")
    print("    bluetoothctl info")
    print("    pactl list sources short")
    sys.exit(1)

# Step 3: Select device
selected_dev = None
print("\nPress ENTER to test the default mic, or type the device number:")
try:
    choice = input("Device choice [default]: ").strip()
    if choice.isdigit() and int(choice) < len(devices):
        selected_dev = int(choice)
except (KeyboardInterrupt, EOFError):
    print("\nExiting.")
    sys.exit(0)

dev_name = sd.query_devices(selected_dev)['name'] if selected_dev is not None else "System Default"
dev_rate = int(sd.query_devices(selected_dev)['default_samplerate']) if selected_dev is not None else 16000
# Prefer 16000Hz if supported, else native rate
sample_rate = 16000
try:
    sd.check_input_settings(device=selected_dev, samplerate=sample_rate, channels=1, dtype='int16')
except Exception:
    sample_rate = dev_rate

print(f"\n[+] Selected device: '{dev_name}' ({sample_rate}Hz mono)")
print("\nGet ready to speak into the microphone for 4 seconds...")
for countdown in [3, 2, 1]:
    print(f"  Starting in {countdown}...", end="\r", flush=True)
    time.sleep(1)

print("\n🎙️  RECORDING NOW! Speak clearly into your mic! (e.g. 'Jarvis, set optics to cyan')...")

# Step 4: Record audio buffer
duration_sec = 4.0
try:
    audio_data = sd.rec(
        int(duration_sec * sample_rate),
        samplerate=sample_rate,
        channels=1,
        dtype='int16',
        device=selected_dev
    )
    sd.wait()
except Exception as e:
    print(f"\n[!] Recording failed: {e}")
    sys.exit(1)

print("[✓] Recording complete!")

# Step 5: Check audio volume (RMS)
raw_bytes = audio_data.tobytes()
count = len(raw_bytes) // 2
import struct
shorts = struct.unpack(f"<{count}h", raw_bytes)
sum_sq = sum(s * s for s in shorts)
rms = math.sqrt(sum_sq / count) / 32768.0

vu_blocks = int(min(1.0, rms * 15) * 30)
vu_bar = "█" * vu_blocks + "░" * (30 - vu_blocks)
print(f"\n[+] Audio Signal Level:")
print(f"    RMS: {rms:.4f}  |{vu_bar}|")

if rms < 0.005:
    print("    [!] Warning: Signal level is very low or silent.")
    print("        Check mic volume or mute switch on your Bluetooth headset.")
else:
    print("    [✓] Clear audio signal detected!")

# Step 6: Speech-to-text is disabled here: cloud STT is banned by policy (speech is
# transcribed on the Pi only, by the main Sage backend), so this script stops after the mic check.
print("\n[!] Cloud speech-to-text is disabled by policy; stopping after the mic check.")
sys.exit(0)
