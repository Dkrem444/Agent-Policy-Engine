"""Helper so examples run straight from a clone, without installing the package."""

import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "src"))
SAMPLE_POLICY = HERE / "sample-policy.json"
