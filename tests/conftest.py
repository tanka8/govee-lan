import sys
from pathlib import Path

# The core package has no Home Assistant imports; load it as the top-level package `core`.
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "custom_components" / "govee_lan"))
