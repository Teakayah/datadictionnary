"""Synthetic identities used in the development demo."""
import json
from pathlib import Path

DEMO_PERSONAS = json.loads(Path(__file__).with_name("personas.json").read_text(encoding="utf-8"))
