FROM python:3.11-slim AS base

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

# libgl1/libglib for pymupdf's rendering deps; build-essential for any sdist
# fallbacks; ffmpeg normalizes speaking-submission audio for Vosk (Step 3).
# espeak-ng is AI Speaking Partner's TTS engine (Phase 3) -- called ONLY as
# an external subprocess (see app/services/speaking/tts/espeak_provider.py),
# exactly like ffmpeg above, never imported as a Python package. This is a
# deliberate license-safety choice: espeak-ng is GPL-3.0, but invoking an
# external GPL binary via subprocess and using its output file is the same
# "separate program" pattern this project already uses for ffmpeg, not a
# Python-level import that embeds GPL code into this process -- unlike
# every evaluated local neural TTS alternative (Piper, Kokoro), which
# either ARE GPL-3.0 packages or dynamically load the GPL-3.0 espeak-ng
# shared library directly into the Python process. Confirmed present on
# Debian 13 (trixie, this image's base) via apt.
RUN apt-get update && apt-get install -y --no-install-recommends \
    build-essential \
    libglib2.0-0 \
    ffmpeg \
    espeak-ng \
    && rm -rf /var/lib/apt/lists/*

COPY . .
# setuptools floor: PYSEC-2026-3447 (fixed in 83.0.0) and GHSA-xmj3-9gf7-h52w (fixed in 84.1.0) affect the 79.0.1 that ships with the base image
RUN pip install --upgrade pip "setuptools>=84.1.0" && pip install -e ".[dev]"

# Experimental pronunciation-scoring prototype (LOCAL-PRONUNCIATION-PROTOTYPE)
# -- opt-in build arg, default false, so a plain `docker compose build`
# with no override behaves EXACTLY as before this feature existed: no
# extra ~1.56GB of CPU-only ML wheels/models in either image. Only the
# `worker` service in docker-compose.yml passes this arg, and since Round 17
# it passes `${INSTALL_PRONUNCIATION:-false}` (owner decision pending: the
# extra pulls transformers 4.x, which has open advisories); the `api`
# service never does, since it never runs this stage. Even when installed,
# the stage is still OFF at runtime unless
# settings.speech_pronunciation_enabled is also set.
ARG INSTALL_PRONUNCIATION=false
RUN if [ "$INSTALL_PRONUNCIATION" = "true" ]; then \
      pip install --extra-index-url https://download.pytorch.org/whl/cpu -e ".[pronunciation]"; \
    fi

EXPOSE 8000

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
