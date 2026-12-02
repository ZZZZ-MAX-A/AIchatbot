"""Internal entry point; launched automatically by local ASR clients."""
from pathlib import Path
import argparse
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from src.local_asr_service import serve

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--instance")
    args = parser.parse_args()
    serve(instance=args.instance)
