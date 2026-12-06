"""Locate the large, machine-local Lemonade data (runtime, models, cache).

Resolution order, first match wins:
1. ``LEMONMESH_DATA_ROOT`` environment variable;
2. ``<repo>/LemonMesh Ekstra`` (portable bundle next to the checkout, git-ignored);
3. ``D:\\LemonMesh`` (layout used on the original development PC).
"""
import os
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
BUNDLE_NAME = "LemonMesh Ekstra"
LEGACY_ROOT = Path(r"D:\LemonMesh")


def data_root():
    configured = os.environ.get("LEMONMESH_DATA_ROOT")
    if configured:
        return Path(configured)
    bundled = PROJECT_ROOT / BUNDLE_NAME
    return bundled if bundled.is_dir() else LEGACY_ROOT


def default_runtime_dir():
    return str(data_root() / "cache" / "bin" / "llamacpp" / "cpu")


def default_models_dir():
    return str(data_root() / "models")
