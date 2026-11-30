"""Small helpers shared across Music Manager modules."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Iterable


def require_real_directory(path: Path, message: str) -> None:
    """Create a real directory without following a symlink in its own path.

    Ancestors above the nearest existing directory are not inspected, so an
    operating-system symlink such as ``/var`` does not reject a normal child.
    """
    current = path
    while True:
        if current.is_symlink():
            raise ValueError(message)
        parent = current.parent
        if parent == current:
            break
        # Check the parent before existence. Existence follows intermediate
        # symlinks, so a real child of a symlinked parent would look local.
        if parent.is_symlink():
            raise ValueError(message)
        if current.exists():
            break
        current = parent
    path.mkdir(parents=True, exist_ok=True)
    if (
        path.is_symlink()
        or not path.is_dir()
        or (path.parent != path and path.parent.is_symlink())
    ):
        raise ValueError(message)


def clean_error(error: BaseException) -> str:
    """Return an exception description suitable for a report cell."""
    message = " ".join(str(error).split())
    if message:
        return f"{type(error).__name__}: {message}"
    return type(error).__name__


def first_tag(tags: Any, keys: Iterable[str]) -> str:
    """Return the first non-empty value from a Mutagen tag mapping."""
    if tags is None:
        return ""

    for key in keys:
        try:
            value = tags.get(key)
        except (AttributeError, KeyError, TypeError):
            continue

        # Native ID3 frames expose their values through ``text``.
        value = getattr(value, "text", value)
        if isinstance(value, list):
            value = value[0] if value else ""
        # Native MP4 track numbers use a list containing (track, total).
        if isinstance(value, tuple):
            if value and all(isinstance(item, int) for item in value[:2]):
                current = value[0]
                total = value[1] if len(value) > 1 else 0
                value = f"{current}/{total}" if total else current
            else:
                value = value[0] if value else ""
        if isinstance(value, bytes):
            value = value.decode("utf-8", errors="replace")
        if value is not None and str(value).strip():
            return str(value).strip()
    return ""
