#!/usr/bin/env bash
# Builds the stand-alone app into dist/. Run from the repository root with the runtime fingerprint
# (see fingerprint.sh) as the only argument. Everything that decides what is built into the app
# belongs in this file, because a change here makes the next release a full download.
set -euo pipefail

python -c "import sys; assert sys.version_info[:2] == (3, 12), sys.version"
python -m pip install --upgrade pip
python -m pip install -r requirements.txt pylibrb pyinstaller
python -c "from tempo.stretch import rubberband_available as ok, engine_problem as why; print('Rubber Band R3 ready:', ok(), why())"

echo "$1" > tempo_runtime.txt
python -c "import tempo; print(tempo.__version__)" > tempo_version.txt
SEP=":"; [ "$RUNNER_OS" = "Windows" ] && SEP=";"
ICON=packaging/icon/Tempo.ico; [ "$RUNNER_OS" = "macOS" ] && ICON=packaging/icon/Tempo.icns
pyinstaller --noconfirm --windowed --name Tempo --icon "$ICON" \
  --add-data "tempo/assets${SEP}tempo/assets" \
  --collect-all imageio_ffmpeg --collect-all pylibrb --collect-data certifi \
  --exclude-module torch --exclude-module demucs \
  --add-data "tempo_runtime.txt${SEP}." --add-data "tempo_version.txt${SEP}." \
  run_tempo.py
