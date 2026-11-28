"""Publish a complete new file without replacing an existing destination."""

import os
from pathlib import Path
from tempfile import NamedTemporaryFile


def check_new_file(path: Path) -> None:
    """Refuse existing entries, including dangling links, before preparation."""
    if os.path.lexists(path):
        raise FileExistsError(f"Output already exists: {path}")
    if not path.parent.is_dir():
        raise FileNotFoundError(f"Output parent directory does not exist: {path.parent}")


def publish_new_file(path: Path, data: bytes) -> None:
    """Stage in the parent directory and atomically link without clobbering."""
    check_new_file(path)
    staged: Path | None = None
    try:
        with NamedTemporaryFile(
            prefix=f".{path.name}.", suffix=".tmp", dir=path.parent, delete=False
        ) as stream:
            staged = Path(stream.name)
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.link(staged, path)
    finally:
        if staged is not None:
            staged.unlink(missing_ok=True)
