"""Legacy entry point for the offline BitNet data import."""
import argparse
import sys
from pathlib import Path

# Support the historical direct script invocation from the project root.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from emberos.config import load_config
from emberos.model_packs import ModelError, install_model


def main():
    parser = argparse.ArgumentParser(description="Import catalog BitNet data from local media.")
    parser.add_argument("--quant-type", choices=("i2_s",), default="i2_s")
    parser.add_argument("--source", required=True, type=Path)
    args = parser.parse_args()
    try:
        path = install_model("bitnet", args.source, load_config())
    except (ModelError, OSError) as exc:
        parser.exit(1, f"{exc}\n")
    print(f"Imported verified BitNet data at {path}.")


if __name__ == "__main__":
    main()
