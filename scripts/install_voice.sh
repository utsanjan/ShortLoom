#!/usr/bin/env bash
# Installs the voice with feeling: Chatterbox Turbo, through the owner's fork of chatterbox-light,
# pinned to one commit. produce.yml and voice-check.yml both run this, so the voice that's
# checked is the voice that makes the videos. Run it after requirements.txt.
set -euo pipefail
FORK="git+https://github.com/DynaSage/Chatterbox-Light.git@8f8f684829a1da775c8a6061d37269d37560083e"
pip install -q torch==2.6.0 torchaudio==2.6.0 --index-url https://download.pytorch.org/whl/cpu
pip install -q -r requirements-voice.txt
pip install -q --no-deps "chatterbox-light @ $FORK"
