"""File types of a workspace artifact, by file extension.

One table for classification and for serving image bytes, so the type an
artifact is given and the Content-Type its file is served with cannot drift.
SVG is served as ``image/svg+xml`` and only ever shown through ``<img>``.
"""

from __future__ import annotations

from pathlib import Path

DOCUMENT_EXTENSIONS = {".md", ".txt", ".markdown", ".rst"}

# Files that are neither source code nor prose. They still render as a generic
# workspace leaf, but must not be presented as code (whose icon is file-code).
FILE_EXTENSIONS = {
    ".pdf",
    ".doc",
    ".docx",
    ".odt",
    ".rtf",
    ".xls",
    ".xlsx",
    ".ods",
    ".ppt",
    ".pptx",
    ".odp",
    ".epub",
    ".zip",
    ".tar",
    ".gz",
    ".tgz",
    ".bz2",
    ".xz",
    ".7z",
    ".rar",
    ".parquet",
    ".arrow",
    ".feather",
    ".h5",
    ".hdf5",
    ".npy",
    ".npz",
    ".pkl",
    ".pickle",
    ".sqlite",
    ".db",
    ".bin",
    ".dat",
    ".csv",
    ".tsv",
    ".wasm",
    ".jar",
    ".class",
    ".o",
    ".a",
    ".so",
    ".dylib",
    ".dll",
    ".exe",
}

IMAGE_MEDIA_TYPES: dict[str, str] = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".gif": "image/gif",
    ".webp": "image/webp",
    ".svg": "image/svg+xml",
}


def image_media_type(path: Path) -> str | None:
    """The media type for an image path (case-insensitive), else ``None``."""
    return IMAGE_MEDIA_TYPES.get(path.suffix.lower())


def extension_type(path: Path) -> str:
    """``image``, ``document``, ``code`` or ``file`` for a file, by extension (case-insensitive)."""
    if image_media_type(path) is not None:
        return "image"
    suffix = path.suffix.lower()
    if suffix in DOCUMENT_EXTENSIONS:
        return "document"
    if suffix in FILE_EXTENSIONS:
        return "file"
    return "code"
