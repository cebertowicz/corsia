#!/usr/bin/env python3
"""Derive the free-threaded dependency sets from the backend lock."""

from __future__ import annotations

import argparse
from pathlib import Path

LOCK = Path(__file__).with_name("requirements.lock")
SOURCE_BUILDS = {"duckdb", "fastuuid", "pycrdt", "zstandard"}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("component", choices=("backend", "source-builds", "litellm"))
    component = parser.parse_args().component
    seen: set[str] = set()
    for line in LOCK.read_text().splitlines():
        name = line.split("==", 1)[0].split(" @ ", 1)[0].lower().replace("_", "-")
        if name in SOURCE_BUILDS | {"tokenizers", "onnxruntime", "litellm"}:
            if name in seen:
                raise ValueError(f"duplicate locked dependency: {name}")
            seen.add(name)
        if component == "source-builds":
            if name in SOURCE_BUILDS:
                print(line)
        elif component == "litellm":
            if name == "litellm":
                print(line)
        elif name not in {"onnxruntime", "litellm"}:
            if name == "tokenizers" and line != "tokenizers==0.23.1":
                raise ValueError("locked tokenizers changed; review the 3.14t override")
            print("tokenizers==0.23.3" if name == "tokenizers" else line)
    missing = (SOURCE_BUILDS | {"tokenizers", "onnxruntime", "litellm"}) - seen
    if missing:
        raise ValueError(f"missing locked dependencies: {', '.join(sorted(missing))}")


if __name__ == "__main__":
    main()
