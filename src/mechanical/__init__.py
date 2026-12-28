"""Mechanical-flow calculations, independent of HTTP and data fetching."""

import json
from pathlib import Path

CONFIG_DIR = Path(__file__).resolve().parents[2] / "config"


def load_parameters() -> dict:
    return json.loads((CONFIG_DIR / "mechanical_flow_params.json").read_text(encoding="utf-8"))
