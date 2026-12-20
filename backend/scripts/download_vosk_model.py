"""One-time, reproducible Vosk model setup.

Downloads vosk-model-small-en-us-0.15 (40MB, Apache-2.0, verified against
alphacephei.com/vosk/models) into VOSK_MODEL_PATH. The model binary is
never committed to Git — this script is the reproducible way to obtain it.

The `worker` service mounts the `tlearn_vosk_models` volume read-only, so
run this once against a writable mount of the same volume, e.g.:

    docker compose run --rm -v tlearn_vosk_models:/app/vosk-model worker \\
        python scripts/download_vosk_model.py

Idempotent: skips the download if the model already appears present.
"""

import os
import shutil
import urllib.request
import zipfile
from pathlib import Path

MODEL_URL = "https://alphacephei.com/vosk/models/vosk-model-small-en-us-0.15.zip"
MODEL_DIR_NAME = "vosk-model-small-en-us-0.15"


def main() -> None:
    target = Path(os.environ.get("VOSK_MODEL_PATH", "/app/vosk-model"))
    if (target / "conf").exists():
        print(f"Model already present at {target}, skipping download.")
        return

    target.parent.mkdir(parents=True, exist_ok=True)
    zip_path = target.parent / "vosk-model-download.zip"

    print(f"Downloading {MODEL_URL} ...")
    urllib.request.urlretrieve(MODEL_URL, zip_path)

    print("Extracting...")
    with zipfile.ZipFile(zip_path) as zf:
        zf.extractall(target.parent)

    extracted_dir = target.parent / MODEL_DIR_NAME
    # `target` is often a Docker volume mount point (e.g. tlearn_vosk_models),
    # which always exists and can't be removed/renamed-over (rmtree raises
    # "Device or resource busy") — move the extracted contents into it instead.
    target.mkdir(parents=True, exist_ok=True)
    for item in extracted_dir.iterdir():
        shutil.move(str(item), str(target / item.name))
    extracted_dir.rmdir()
    zip_path.unlink()
    print(f"Vosk model ready at {target}")


if __name__ == "__main__":
    main()
