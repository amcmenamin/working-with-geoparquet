"""Shared helpers for locating raster sources and GeoParquet metadata."""

from __future__ import annotations

import json
from collections.abc import Sequence
from pathlib import Path
from urllib.parse import urlparse

import pyarrow as pa

DEFAULT_DATA_PATH = "https://data.source.coop/epoch/forest-typology-2020/"


def build_raster_path(
    data_path: str | Path,
    version: str,
    year: str | int,
    location: str,
    tile_name: str,
) -> str:
    """Build a local or HTTP(S) raster path from catalogue components."""
    parts = (version, str(year), location, tile_name)
    base = str(data_path)
    if urlparse(base).scheme in {"http", "https"}:
        return "/".join((base.rstrip("/"), *(part.strip("/") for part in parts)))
    return str(Path(base).joinpath(*parts))


def normalize_raster_source(source: str | Path) -> str:
    """Normalize known catalogue URLs to their direct data endpoint."""
    source_string = str(source)
    parsed = urlparse(source_string)
    if parsed.hostname == "source.coop":
        return parsed._replace(netloc="data.source.coop").geturl()
    return source_string


def set_dataset_bbox(schema: pa.Schema, bounds: Sequence[float]) -> pa.Schema:
    """Set the dataset bounding box in a GeoParquet Arrow schema."""
    metadata = dict(schema.metadata or {})
    geo = json.loads(metadata[b"geo"])
    primary_column = geo["primary_column"]
    geo["columns"][primary_column]["bbox"] = list(bounds)
    metadata[b"geo"] = json.dumps(geo).encode("utf-8")
    return schema.with_metadata(metadata)
