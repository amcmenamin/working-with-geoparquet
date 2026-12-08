"""Print each GeoParquet layer name and its spatial reference.

Usage:
	uv run python utils/print_geoparquet_crs.py C:\\Data\\temp\\nz_latest\\nztopodev
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

import duckdb
from pyproj import CRS
from pyproj.exceptions import CRSError


def find_parquet_files(paths: list[Path], recursive: bool) -> list[Path]:
	"""Expand files and folders into a sorted list of Parquet files."""
	files: set[Path] = set()
	for path in paths:
		if path.is_dir():
			pattern = "**/*.parquet" if recursive else "*.parquet"
			files.update(item for item in path.glob(pattern) if item.is_file())
		elif path.is_file():
			files.add(path)
		else:
			raise FileNotFoundError(f"Path not found: {path}")
	return sorted(files)


def _read_geo_metadata(path: Path) -> dict[str, Any]:
	with duckdb.connect() as connection:
		connection.execute("SET enable_geoparquet_conversion = false")
		row = connection.execute(
			"""
			SELECT decode(value)
			FROM parquet_kv_metadata(?)
			WHERE decode(key) = 'geo'
			LIMIT 1
			""",
			[str(path)],
		).fetchone()
	if row is None:
		raise ValueError("GeoParquet 'geo' metadata not found")
	try:
		metadata = json.loads(row[0])
	except (TypeError, json.JSONDecodeError) as error:
		raise ValueError("GeoParquet 'geo' metadata is invalid JSON") from error
	if not isinstance(metadata, dict):
		raise ValueError("GeoParquet 'geo' metadata must be an object")
	return metadata


def _format_crs(value: object) -> str:
	if value is None:
		return "undefined"
	if not isinstance(value, dict):
		raise ValueError("invalid CRS metadata: expected a PROJJSON object")
	try:
		crs = CRS.from_json_dict(value)
	except (CRSError, TypeError, ValueError) as error:
		identifier = value.get("id")
		if not isinstance(identifier, dict):
			raise ValueError(f"invalid CRS metadata: {error}") from error
		try:
			crs = CRS.from_authority(
				str(identifier["authority"]),
				str(identifier["code"]),
			)
		except (CRSError, KeyError, TypeError, ValueError):
			raise ValueError(f"invalid CRS metadata: {error}") from error
	authority = crs.to_authority()
	if authority is not None:
		return f"{authority[0]}:{authority[1]} ({crs.name})"
	return crs.name


def read_spatial_reference(path: Path) -> str:
	"""Return the primary geometry column's spatial reference."""
	metadata = _read_geo_metadata(path)
	primary = metadata.get("primary_column", "geometry")
	columns = metadata.get("columns")
	if not isinstance(primary, str) or not primary:
		raise ValueError("GeoParquet primary geometry column is invalid")
	if not isinstance(columns, dict) or not isinstance(columns.get(primary), dict):
		raise ValueError(
			f"GeoParquet metadata for primary column {primary!r} not found"
		)
	column = columns[primary]
	if "crs" not in column:
		return "OGC:CRS84 (default)"
	return _format_crs(column["crs"])


def parse_arguments(argv: list[str] | None = None) -> argparse.Namespace:
	parser = argparse.ArgumentParser(description=__doc__)
	parser.add_argument(
		"paths",
		nargs="+",
		type=Path,
		help="GeoParquet files or folders containing *.parquet files.",
	)
	parser.add_argument(
		"--recursive",
		action="store_true",
		help="Search folders recursively.",
	)
	return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
	"""Print layer names and spatial references; return 1 for any errors."""
	arguments = parse_arguments(argv)
	try:
		files = find_parquet_files(arguments.paths, arguments.recursive)
	except FileNotFoundError as error:
		print(f"ERROR: {error}", file=sys.stderr)
		return 1
	if not files:
		print("No .parquet files found.", file=sys.stderr)
		return 1

	print("layer\tspatial_reference")
	has_errors = False
	for path in files:
		try:
			spatial_reference = read_spatial_reference(path)
		except (duckdb.Error, OSError, ValueError) as error:
			has_errors = True
			print(f"ERROR: {path}: {error}", file=sys.stderr)
			continue
		print(f"{path.stem}\t{spatial_reference}")
	return 1 if has_errors else 0


if __name__ == "__main__":
	sys.exit(main())
