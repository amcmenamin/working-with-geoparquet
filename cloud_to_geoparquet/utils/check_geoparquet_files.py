"""Check GeoParquet files: ``geo`` metadata against the data, and layout.

Default checks (one scan of the geometry column plus the Parquet footer):

- GeoParquet version, geometry encoding and primary column.
- Declared CRS against the coordinate values and the CRS area of use.
- ``geo`` bbox against the measured extent, including antimeridian bboxes.
- ``geometry_types`` against the geometry types and Z values present.
- The per-row ``bbox`` covering column: declared (GeoParquet 1.x only, since
  2.0 readers use native statistics), and enclosing every row.
- Null and empty geometries.
- Row group size and spatial clustering, which control remote read cost.

``--deep`` adds geometry validity and polygon ring orientation.

Usage:
	uv run python utils/check_geoparquet_files.py C:\\Data\\nz_latest\\nztopo
"""

from __future__ import annotations

import argparse
import csv
import json
import statistics
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import duckdb
from pyproj import CRS, Transformer
from pyproj.exceptions import CRSError

BBox = tuple[float, float, float, float]

OK = "OK"
WARN = "WARN"
MISMATCH = "MISMATCH"
ERROR = "ERROR"
SEVERITY = {OK: 0, WARN: 1, MISMATCH: 2, ERROR: 3}

# Allowed overshoot of the CRS area of use, as a fraction of its size.
AREA_OF_USE_MARGIN = 0.1
# Relative tolerance when comparing extents and per-row bboxes with geometry.
# The bbox covering is often float32, which keeps about seven digits.
EXTENT_TOLERANCE = 1e-6
# Report an antimeridian bbox when it is less than this fraction of the
# width of the plain west-to-east bbox.
ANTIMERIDIAN_WIDTH_RATIO = 0.5
# Row groups whose bboxes cover more than this fraction of the file extent,
# on average, are reported as not spatially clustered.
CLUSTERING_COVERAGE_LIMIT = 0.5
LARGE_ROW_GROUP_BYTES = 256 * 1024 * 1024
SMALL_ROW_GROUP_BYTES = 1024 * 1024
SMALL_ROW_GROUP_MIN_FILE_BYTES = 32 * 1024 * 1024
EXAMPLE_LIMIT = 5

GEOARROW_ENCODINGS = {
	"point",
	"linestring",
	"polygon",
	"multipoint",
	"multilinestring",
	"multipolygon",
}
GEOMETRY_TYPE_NAMES = {
	"POINT": "Point",
	"LINESTRING": "LineString",
	"POLYGON": "Polygon",
	"MULTIPOINT": "MultiPoint",
	"MULTILINESTRING": "MultiLineString",
	"MULTIPOLYGON": "MultiPolygon",
	"GEOMETRYCOLLECTION": "GeometryCollection",
}
ID_COLUMN_CANDIDATES = ("id", "fid", "topo_id", "t50_fid", "objectid")


@dataclass
class FileCheck:
	"""Result of checking one GeoParquet file."""

	path: Path
	status: str = OK
	crs_label: str = ""
	crs_kind: str = ""
	geometry_extent: BBox | None = None
	antimeridian_extent: BBox | None = None
	metadata_bbox: BBox | None = None
	covering_extent: BBox | None = None
	geometry_types: tuple[str, ...] = ()
	row_count: int = 0
	row_groups: int = 0
	row_group_coverage: float | None = None
	issues: list[str] = field(default_factory=list)

	def add(self, status: str, message: str) -> None:
		"""Record an issue and raise the file status to at least ``status``."""
		self.issues.append(f"{status}: {message}")
		if SEVERITY[status] > SEVERITY[self.status]:
			self.status = status


@dataclass
class GeometryScan:
	"""Aggregates from one scan of the geometry and covering columns."""

	extent: BBox | None
	covering_extent: BBox | None
	type_counts: dict[str, int]
	row_count: int
	null_count: int
	empty_count: int
	bad_covering_rows: int


def _format_bbox(bbox: BBox | None) -> str:
	if bbox is None:
		return ""
	return ",".join(f"{value:.10g}" for value in bbox)


def _format_bytes(size: float) -> str:
	for unit in ("B", "KiB", "MiB", "GiB"):
		if size < 1024 or unit == "GiB":
			return f"{size:.0f} {unit}" if unit == "B" else f"{size:.1f} {unit}"
		size /= 1024
	return f"{size:.1f} GiB"


def _quote_identifier(name: str) -> str:
	return '"' + name.replace('"', '""') + '"'


def _is_lon_lat(bbox: BBox) -> bool:
	"""Return whether every coordinate fits longitude/latitude ranges."""
	west, south, east, north = bbox
	return (
		-180.0 <= west <= 180.0
		and -180.0 <= east <= 180.0
		and -90.0 <= south <= 90.0
		and -90.0 <= north <= 90.0
	)


def _extents_match(first: BBox, second: BBox) -> bool:
	"""Compare two extents with a tolerance relative to their magnitude."""
	scale = max(1.0, *(abs(value) for value in (*first, *second)))
	tolerance = EXTENT_TOLERANCE * scale
	return all(abs(a - b) <= tolerance for a, b in zip(first, second))


def _bbox_from_metadata(value: Any) -> BBox | None:
	"""Return a 2D bbox from a GeoParquet 4- or 6-value bbox list."""
	if not isinstance(value, list) or len(value) not in (4, 6):
		return None
	if len(value) == 6:
		value = [value[0], value[1], value[3], value[4]]
	try:
		west, south, east, north = (float(item) for item in value)
	except (TypeError, ValueError):
		return None
	return west, south, east, north


def _read_geo_metadata(
	connection: duckdb.DuckDBPyConnection, path: Path
) -> dict[str, Any] | None:
	row = connection.execute(
		"""
		SELECT decode(value)
		FROM parquet_kv_metadata(?)
		WHERE decode(key) = 'geo'
		""",
		[str(path)],
	).fetchone()
	return json.loads(row[0]) if row is not None else None


def _read_schema(connection: duckdb.DuckDBPyConnection, path: Path) -> dict[str, str]:
	return {
		name: column_type
		for name, column_type, *_ in connection.execute(
			"DESCRIBE SELECT * FROM read_parquet(?)", [str(path)]
		).fetchall()
	}


def _covering_paths(column: dict[str, Any]) -> dict[str, list[str]] | None:
	"""Return the declared bbox covering paths, keyed by xmin/ymin/xmax/ymax."""
	covering = column.get("covering")
	bbox = covering.get("bbox") if isinstance(covering, dict) else None
	if not isinstance(bbox, dict):
		return None
	paths = {}
	for key in ("xmin", "ymin", "xmax", "ymax"):
		path = bbox.get(key)
		if not isinstance(path, list) or not path:
			return None
		paths[key] = [str(part) for part in path]
	return paths


def _is_bbox_struct(column_type: str) -> bool:
	return column_type.startswith("STRUCT") and all(
		part in column_type for part in ("xmin", "ymin", "xmax", "ymax")
	)


def _covering_expressions(paths: dict[str, list[str]]) -> dict[str, str]:
	return {
		key: ".".join(_quote_identifier(part) for part in path)
		for key, path in paths.items()
	}


def _scan_geometry(
	connection: duckdb.DuckDBPyConnection,
	path: Path,
	geometry_column: str,
	covering: dict[str, str] | None,
) -> GeometryScan:
	"""Aggregate extent, types, nulls, empties and covering checks in one scan."""
	geometry = _quote_identifier(geometry_column)
	select = [
		f"ST_GeometryType({geometry})::VARCHAR AS geometry_type",
		f"coalesce(ST_HasZ({geometry}), false) AS has_z",
		"count(*) AS row_count",
		f"count(*) FILTER (WHERE {geometry} IS NOT NULL AND ST_IsEmpty({geometry}))",
		f"min(ST_XMin({geometry}))",
		f"min(ST_YMin({geometry}))",
		f"max(ST_XMax({geometry}))",
		f"max(ST_YMax({geometry}))",
	]
	if covering is not None:

		def outside(side: str, function: str, operator: str) -> str:
			value = f"ST_{function}({geometry})"
			tolerance = f"({EXTENT_TOLERANCE} * greatest(1.0, abs({value})))"
			sign = "+" if operator == ">" else "-"
			return f"{covering[side]} {operator} {value} {sign} {tolerance}"

		select += [
			f"min({covering['xmin']})",
			f"min({covering['ymin']})",
			f"max({covering['xmax']})",
			f"max({covering['ymax']})",
			f"""count(*) FILTER (
				WHERE {geometry} IS NOT NULL AND NOT ST_IsEmpty({geometry}) AND (
					{covering['xmin']} IS NULL OR {covering['ymin']} IS NULL
					OR {covering['xmax']} IS NULL OR {covering['ymax']} IS NULL
					OR {outside('xmin', 'XMin', '>')}
					OR {outside('ymin', 'YMin', '>')}
					OR {outside('xmax', 'XMax', '<')}
					OR {outside('ymax', 'YMax', '<')}
				)
			)""",
		]
	rows = connection.execute(
		f"SELECT {', '.join(select)} FROM read_parquet(?) GROUP BY ALL",
		[str(path)],
	).fetchall()

	type_counts: dict[str, int] = {}
	extent: list[float] | None = None
	covering_extent: list[float] | None = None
	row_count = null_count = empty_count = bad_covering_rows = 0
	for row in rows:
		geometry_type, has_z, count, empty = row[0], row[1], row[2], row[3]
		row_count += count
		empty_count += empty
		if geometry_type is None:
			null_count += count
			continue
		name = GEOMETRY_TYPE_NAMES.get(geometry_type.upper(), geometry_type)
		name += " Z" if has_z else ""
		type_counts[name] = type_counts.get(name, 0) + count
		if row[4] is not None:
			extent = _merge_extent(extent, row[4:8])
		if covering is not None:
			if row[8] is not None:
				covering_extent = _merge_extent(covering_extent, row[8:12])
			bad_covering_rows += row[12]
	return GeometryScan(
		extent=tuple(extent) if extent else None,  # type: ignore[arg-type]
		covering_extent=(
			tuple(covering_extent) if covering_extent else None  # type: ignore[arg-type]
		),
		type_counts=type_counts,
		row_count=row_count,
		null_count=null_count,
		empty_count=empty_count,
		bad_covering_rows=bad_covering_rows,
	)


def _merge_extent(extent: list[float] | None, values: tuple[Any, ...]) -> list[float]:
	west, south, east, north = (float(value) for value in values)
	if extent is None:
		return [west, south, east, north]
	return [
		min(extent[0], west),
		min(extent[1], south),
		max(extent[2], east),
		max(extent[3], north),
	]


def _antimeridian_extent(
	connection: duckdb.DuckDBPyConnection,
	path: Path,
	geometry_column: str,
	extent: BBox,
) -> BBox | None:
	"""Return a ``west > east`` bbox when the data wraps the antimeridian.

	Longitudes are marked in 1-degree bins from each feature's x range. When
	the largest empty run of bins lies inside (-180, 180), the data is tighter
	as a bbox that crosses 180 degrees, such as Chatham Islands plus mainland
	New Zealand.
	"""
	geometry = _quote_identifier(geometry_column)
	pairs = connection.execute(
		f"""
		SELECT DISTINCT
			floor(ST_XMin({geometry}))::INTEGER,
			floor(ST_XMax({geometry}))::INTEGER
		FROM read_parquet(?)
		WHERE {geometry} IS NOT NULL AND NOT ST_IsEmpty({geometry})
		""",
		[str(path)],
	).fetchall()
	occupied = [False] * 360
	for low, high in pairs:
		for longitude in range(max(low, -180), min(high, 179) + 1):
			occupied[longitude + 180] = True

	best_start = best_length = 0
	start = None
	for index in range(360 + 1):
		empty = index < 360 and not occupied[index]
		if empty and start is None:
			start = index
		elif not empty and start is not None:
			if index - start > best_length:
				best_start, best_length = start, index - start
			start = None
	# The gap must be interior: data on both sides of it, none beyond 180.
	if best_length == 0 or best_start == 0 or best_start + best_length == 360:
		return None
	gap_low = best_start - 180
	gap_high = gap_low + best_length
	wrapped_width = 360 - best_length
	if wrapped_width >= (extent[2] - extent[0]) * ANTIMERIDIAN_WIDTH_RATIO:
		return None

	row = connection.execute(
		f"""
		SELECT
			min(ST_XMin({geometry})) FILTER (WHERE ST_XMin({geometry}) >= ?),
			max(ST_XMax({geometry})) FILTER (WHERE ST_XMax({geometry}) <= ?)
		FROM read_parquet(?)
		WHERE {geometry} IS NOT NULL AND NOT ST_IsEmpty({geometry})
		""",
		[float(gap_high), float(gap_low), str(path)],
	).fetchone()
	if row is None or row[0] is None or row[1] is None:
		return None
	return float(row[0]), extent[1], float(row[1]), extent[3]


def _check_row_groups(
	connection: duckdb.DuckDBPyConnection,
	path: Path,
	covering_paths: dict[str, list[str]] | None,
	geometry_column: str,
	result: FileCheck,
) -> None:
	"""Report row group sizes and how well row groups are spatially clustered."""
	groups = connection.execute(
		"""
		SELECT
			row_group_id,
			any_value(row_group_num_rows),
			any_value(row_group_compressed_bytes)
		FROM parquet_metadata(?)
		GROUP BY row_group_id
		ORDER BY row_group_id
		""",
		[str(path)],
	).fetchall()
	result.row_groups = len(groups)
	if not groups:
		return
	sizes = [size for _, _, size in groups if size is not None]
	if sizes:
		largest = max(sizes)
		if largest > LARGE_ROW_GROUP_BYTES:
			result.add(
				WARN,
				f"largest row group is {_format_bytes(largest)} compressed; "
				"remote reads fetch whole row groups, so keep them under "
				f"{_format_bytes(LARGE_ROW_GROUP_BYTES)}",
			)
		total = sum(sizes)
		median = statistics.median(sizes)
		if (
			len(sizes) > 1
			and total > SMALL_ROW_GROUP_MIN_FILE_BYTES
			and median < SMALL_ROW_GROUP_BYTES
		):
			result.add(
				WARN,
				f"{len(sizes)} row groups with a median of {_format_bytes(median)}; "
				"small row groups mean many HTTP requests for remote reads",
			)

	if len(groups) < 2:
		return
	boxes = _row_group_boxes(connection, path, covering_paths, geometry_column)
	if len(boxes) < 2:
		return
	file_box = (
		min(box[0] for box in boxes),
		min(box[1] for box in boxes),
		max(box[2] for box in boxes),
		max(box[3] for box in boxes),
	)
	file_area = (file_box[2] - file_box[0]) * (file_box[3] - file_box[1])
	if file_area <= 0:
		return
	coverage = statistics.mean(
		(box[2] - box[0]) * (box[3] - box[1]) / file_area for box in boxes
	)
	result.row_group_coverage = coverage
	if coverage > CLUSTERING_COVERAGE_LIMIT:
		result.add(
			WARN,
			f"row groups are not spatially clustered: each covers {coverage:.0%} "
			"of the file extent on average, so a bbox query reads most of the "
			"file; write the data sorted spatially (for example Hilbert order)",
		)


def _row_group_boxes(
	connection: duckdb.DuckDBPyConnection,
	path: Path,
	covering_paths: dict[str, list[str]] | None,
	geometry_column: str,
) -> list[BBox]:
	"""Return each row group's bbox from footer statistics, when available."""
	if covering_paths is not None:
		names = {key: ", ".join(parts) for key, parts in covering_paths.items()}
		rows = connection.execute(
			"""
			SELECT
				row_group_id,
				min(TRY_CAST(stats_min_value AS DOUBLE)) FILTER (WHERE path_in_schema = ?),
				min(TRY_CAST(stats_min_value AS DOUBLE)) FILTER (WHERE path_in_schema = ?),
				max(TRY_CAST(stats_max_value AS DOUBLE)) FILTER (WHERE path_in_schema = ?),
				max(TRY_CAST(stats_max_value AS DOUBLE)) FILTER (WHERE path_in_schema = ?)
			FROM parquet_metadata(?)
			GROUP BY row_group_id
			""",
			[names["xmin"], names["ymin"], names["xmax"], names["ymax"], str(path)],
		).fetchall()
	else:
		rows = connection.execute(
			"""
			SELECT row_group_id, geo_bbox.xmin, geo_bbox.ymin, geo_bbox.xmax, geo_bbox.ymax
			FROM parquet_metadata(?)
			WHERE path_in_schema = ? AND geo_bbox IS NOT NULL
			""",
			[str(path), geometry_column],
		).fetchall()
	return [
		(float(row[1]), float(row[2]), float(row[3]), float(row[4]))
		for row in rows
		if None not in row[1:5]
	]


def _id_expression(schema: dict[str, str]) -> str:
	"""Return an expression identifying rows in examples."""
	lowered = {name.lower(): name for name in schema}
	for candidate in ID_COLUMN_CANDIDATES:
		if candidate in lowered:
			return f"{_quote_identifier(lowered[candidate])}::VARCHAR"
	return "'row ' || file_row_number::VARCHAR"


def _check_deep(
	connection: duckdb.DuckDBPyConnection,
	path: Path,
	geometry_column: str,
	column: dict[str, Any],
	schema: dict[str, str],
	result: FileCheck,
) -> None:
	"""Check geometry validity and declared polygon ring orientation."""
	geometry = _quote_identifier(geometry_column)
	identifier = _id_expression(schema)
	invalid = connection.execute(
		f"""
		SELECT count(*), list({identifier}) FILTER (WHERE rank <= {EXAMPLE_LIMIT})
		FROM (
			SELECT *, row_number() OVER () AS rank
			FROM read_parquet(?, file_row_number = true)
			WHERE {geometry} IS NOT NULL AND NOT ST_IsValid({geometry})
		)
		""",
		[str(path)],
	).fetchone()
	if invalid is not None and invalid[0]:
		result.add(
			WARN,
			f"{invalid[0]} invalid geometries (for example {', '.join(invalid[1])})",
		)

	if column.get("orientation") != "counterclockwise":
		return
	if not any("Polygon" in name for name in result.geometry_types):
		return
	# Signed area (shoelace) of each exterior ring: negative means clockwise.
	wrong = connection.execute(
		f"""
		WITH rings AS (
			SELECT
				row_id,
				[ST_X(point.geom) FOR point IN ST_Dump(ST_Points(ring))] AS xs,
				[ST_Y(point.geom) FOR point IN ST_Dump(ST_Points(ring))] AS ys
			FROM (
				SELECT
					{identifier} AS row_id,
					ST_ExteriorRing(unnest(ST_Dump({geometry})).geom) AS ring
				FROM read_parquet(?, file_row_number = true)
				WHERE {geometry} IS NOT NULL
					AND ST_GeometryType({geometry})::VARCHAR IN ('POLYGON', 'MULTIPOLYGON')
			)
		)
		SELECT count(*), list(DISTINCT row_id)[1:{EXAMPLE_LIMIT}]
		FROM rings
		WHERE list_sum([
			xs[i] * ys[i + 1] - xs[i + 1] * ys[i] FOR i IN range(1, len(xs))
		]) < 0
		""",
		[str(path)],
	).fetchone()
	if wrong is not None and wrong[0]:
		result.add(
			MISMATCH,
			f"orientation is declared counterclockwise but {wrong[0]} exterior "
			f"rings are clockwise (for example {', '.join(wrong[1])})",
		)


def _area_of_use_in_crs(crs: CRS) -> BBox | None:
	"""Return the CRS area of use in the CRS's own axis units (x, y order)."""
	area = crs.area_of_use
	if area is None:
		return None
	west, south, east, north = area.west, area.south, area.east, area.north
	if crs.is_geographic:
		return west, south, east, north
	try:
		transformer = Transformer.from_crs("EPSG:4326", crs, always_xy=True)
		return transformer.transform_bounds(west, south, east, north)
	except Exception:
		return None


def _within_area_of_use(extent: BBox, area: BBox, geographic: bool) -> bool:
	"""Return whether an extent lies inside an area of use plus a margin."""
	west, south, east, north = extent
	area_west, area_south, area_east, area_north = area
	y_margin = (area_north - area_south) * AREA_OF_USE_MARGIN
	if not area_south - y_margin <= south <= north <= area_north + y_margin:
		return False
	if geographic and area_west > area_east:
		# The area crosses the antimeridian; check each longitude separately.
		width = (180.0 - area_west) + (area_east + 180.0)
		x_margin = width * AREA_OF_USE_MARGIN
		return all(
			lon >= area_west - x_margin or lon <= area_east + x_margin
			for lon in (west, east)
		)
	x_margin = (area_east - area_west) * AREA_OF_USE_MARGIN
	return area_west - x_margin <= west <= east <= area_east + x_margin


def _parse_crs(value: Any, result: FileCheck) -> CRS | None:
	"""Parse PROJJSON, falling back to its ``id`` when the PROJJSON is incomplete."""
	try:
		return CRS.from_json_dict(value)
	except (CRSError, TypeError, ValueError) as error:
		identifier = value.get("id") if isinstance(value, dict) else None
		if isinstance(identifier, dict):
			try:
				crs = CRS.from_authority(
					str(identifier["authority"]), str(identifier["code"])
				)
			except (CRSError, KeyError, TypeError, ValueError):
				pass
			else:
				result.add(
					WARN,
					"crs is incomplete PROJJSON; resolved from its id "
					f"{identifier['authority']}:{identifier['code']}",
				)
				return crs
		result.add(MISMATCH, f"crs is not valid PROJJSON: {error}")
		return None


def _resolve_crs(column: dict[str, Any], result: FileCheck) -> CRS | None:
	"""Return the declared CRS; GeoParquet treats an absent crs as OGC:CRS84."""
	crs: CRS | None = None
	if "crs" not in column:
		crs = CRS.from_user_input("OGC:CRS84")
		result.crs_label = "OGC:CRS84 (default)"
		result.add(WARN, "crs not declared; GeoParquet readers assume OGC:CRS84")
	elif column["crs"] is None:
		result.crs_label = "undefined"
		result.add(WARN, "crs is null (undefined); coordinates cannot be interpreted")
	else:
		crs = _parse_crs(column["crs"], result)
		if crs is None:
			result.crs_label = "invalid"
		else:
			authority = crs.to_authority()
			result.crs_label = (
				f"{authority[0]}:{authority[1]}" if authority else crs.name
			)
	if crs is not None:
		result.crs_kind = "geographic" if crs.is_geographic else "projected"
	return crs


def _check_format(
	metadata: dict[str, Any], column: dict[str, Any], result: FileCheck
) -> bool:
	"""Check version and encoding; return False when the file cannot be read."""
	version = metadata.get("version")
	if not isinstance(version, str):
		result.add(WARN, "'geo' metadata has no version")
	elif version.startswith("1.0"):
		result.add(
			WARN,
			f"GeoParquet {version}; 1.1.0 adds the bbox covering declaration "
			"that lets readers skip row groups",
		)
	encoding = column.get("encoding")
	if not isinstance(encoding, str) or (
		encoding.upper() != "WKB" and encoding.lower() not in GEOARROW_ENCODINGS
	):
		result.add(ERROR, f"unsupported geometry encoding {encoding!r}")
		return False
	return True


def _check_geometry_types(
	column: dict[str, Any], type_counts: dict[str, int], result: FileCheck
) -> None:
	"""Compare declared ``geometry_types`` with the types present."""
	actual = set(type_counts)
	result.geometry_types = tuple(sorted(actual))
	declared_value = column.get("geometry_types")
	if not isinstance(declared_value, list):
		result.add(MISMATCH, "'geometry_types' is missing from 'geo' metadata")
		return
	declared = {str(name) for name in declared_value}
	present = ", ".join(f"{name} ({type_counts[name]})" for name in sorted(actual))
	if not declared:
		if actual:
			result.add(WARN, f"'geometry_types' is empty (unknown); present: {present}")
		return
	undeclared = actual - declared
	if undeclared:
		result.add(
			MISMATCH,
			f"'geometry_types' declares {sorted(declared)} but the data also has "
			+ ", ".join(f"{name} ({type_counts[name]})" for name in sorted(undeclared)),
		)
	unused = declared - actual
	if unused and actual:
		result.add(
			WARN, f"'geometry_types' declares {sorted(unused)} that are not present"
		)


def _check_extent(
	crs: CRS | None,
	extent: BBox,
	connection: duckdb.DuckDBPyConnection,
	path: Path,
	geometry_column: str,
	result: FileCheck,
) -> None:
	"""Check the CRS against coordinates, and the ``geo`` bbox against data."""
	if crs is not None:
		lon_lat = _is_lon_lat(extent)
		if crs.is_geographic and not lon_lat:
			result.add(
				MISMATCH,
				f"crs {result.crs_label} is geographic but geometry coordinates "
				f"({_format_bbox(extent)}) are outside longitude/latitude ranges",
			)
		elif not crs.is_geographic and lon_lat:
			result.add(
				MISMATCH,
				f"crs {result.crs_label} is projected but geometry coordinates "
				f"({_format_bbox(extent)}) look like longitude/latitude degrees",
			)
		else:
			area = _area_of_use_in_crs(crs)
			if area is not None and not _within_area_of_use(
				extent, area, crs.is_geographic
			):
				result.add(
					MISMATCH,
					f"geometry extent ({_format_bbox(extent)}) is outside the "
					f"{result.crs_label} area of use ({_format_bbox(area)})",
				)
		if crs.is_geographic and lon_lat:
			result.antimeridian_extent = _antimeridian_extent(
				connection, path, geometry_column, extent
			)

	wrapped = result.antimeridian_extent
	metadata_bbox = result.metadata_bbox
	if metadata_bbox is None:
		result.add(WARN, "'geo' metadata has no bbox")
	elif metadata_bbox[0] > metadata_bbox[2]:
		if wrapped is None or not _extents_match(metadata_bbox, wrapped):
			result.add(
				MISMATCH,
				f"'geo' metadata bbox ({_format_bbox(metadata_bbox)}) crosses the "
				"antimeridian but does not match the geometry extent "
				f"({_format_bbox(wrapped or extent)})",
			)
	elif not _extents_match(metadata_bbox, extent):
		result.add(
			MISMATCH,
			f"'geo' metadata bbox ({_format_bbox(metadata_bbox)}) differs "
			f"from geometry extent ({_format_bbox(extent)})",
		)
	elif wrapped is not None:
		plain_width = extent[2] - extent[0]
		wrapped_width = 360.0 - (wrapped[0] - wrapped[2])
		result.add(
			WARN,
			f"'geo' bbox spans {plain_width:.0f} degrees of longitude, but the "
			f"data wraps the antimeridian; a bbox of {_format_bbox(wrapped)} "
			f"(west > east) spans only {wrapped_width:.0f} degrees",
		)


def check_file(path: Path, deep: bool = False) -> FileCheck:
	"""Check one GeoParquet file and return its findings."""
	result = FileCheck(path)
	connection = duckdb.connect()
	try:
		# Read the raw metadata with GeoParquet conversion off: DuckDB rejects
		# unsupported encodings while converting.
		connection.execute("SET enable_geoparquet_conversion = false")
		try:
			metadata = _read_geo_metadata(connection, path)
		except duckdb.Error as error:
			result.add(ERROR, f"cannot read Parquet metadata: {error}")
			return result
		finally:
			connection.execute("SET enable_geoparquet_conversion = true")
		if metadata is None:
			result.add(ERROR, "no GeoParquet 'geo' metadata")
			return result

		primary = metadata.get("primary_column", "geometry")
		column = metadata.get("columns", {}).get(primary)
		if not isinstance(column, dict):
			result.add(ERROR, f"primary column {primary!r} missing from 'geo' metadata")
			return result
		# Check the encoding first: DuckDB refuses to read unsupported encodings.
		if not _check_format(metadata, column, result):
			return result
		connection.execute("INSTALL spatial")
		connection.execute("LOAD spatial")
		try:
			schema = _read_schema(connection, path)
		except duckdb.Error as error:
			result.add(ERROR, f"cannot read Parquet schema: {error}")
			return result
		if primary not in schema:
			result.add(ERROR, f"primary column {primary!r} is not in the Parquet schema")
			return result

		crs = _resolve_crs(column, result)
		result.metadata_bbox = _bbox_from_metadata(column.get("bbox"))

		covering_paths = _covering_paths(column)
		if covering_paths is not None:
			if covering_paths["xmin"][0] not in schema:
				result.add(
					MISMATCH,
					f"covering column {covering_paths['xmin'][0]!r} is declared but "
					"not in the Parquet schema",
				)
				covering_paths = None
		elif _is_bbox_struct(schema.get("bbox", "")):
			covering_paths = {key: ["bbox", key] for key in ("xmin", "ymin", "xmax", "ymax")}
			# GeoParquet 2.0 readers skip row groups with the native GEOMETRY
			# statistics, so an undeclared bbox column only matters for 1.x.
			if not str(metadata.get("version", "")).startswith("2."):
				result.add(
					WARN,
					"'bbox' column is not declared as a covering in 'geo' metadata, "
					"so other readers cannot use it to skip data",
				)

		try:
			scan = _scan_geometry(
				connection,
				path,
				primary,
				_covering_expressions(covering_paths) if covering_paths else None,
			)
		except duckdb.Error as error:
			result.add(ERROR, f"cannot read geometry column {primary!r}: {error}")
			return result
		result.geometry_extent = scan.extent
		result.covering_extent = scan.covering_extent
		result.row_count = scan.row_count

		_check_geometry_types(column, scan.type_counts, result)
		if scan.null_count:
			result.add(WARN, f"{scan.null_count} null geometries")
		if scan.empty_count:
			result.add(WARN, f"{scan.empty_count} empty geometries")

		if scan.extent is None:
			result.add(WARN, "no non-empty geometries; CRS and bbox cannot be checked")
		else:
			_check_extent(crs, scan.extent, connection, path, primary, result)
			if scan.covering_extent is not None and not _extents_match(
				scan.covering_extent, scan.extent
			):
				result.add(
					MISMATCH,
					"bbox covering column extent "
					f"({_format_bbox(scan.covering_extent)}) differs from geometry "
					f"extent ({_format_bbox(scan.extent)})",
				)
		if scan.bad_covering_rows:
			result.add(
				MISMATCH,
				f"{scan.bad_covering_rows} rows have a bbox covering value that is "
				"missing or does not enclose the row's geometry; bbox filters "
				"would drop them",
			)

		_check_row_groups(connection, path, covering_paths, primary, result)
		if deep:
			_check_deep(connection, path, primary, column, schema, result)
	finally:
		connection.close()
	return result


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


def write_csv(results: list[FileCheck], output: Path) -> None:
	"""Write one CSV row per checked file."""
	with output.open("w", newline="", encoding="utf-8") as csv_file:
		writer = csv.writer(csv_file)
		writer.writerow(
			[
				"file",
				"status",
				"crs",
				"crs_kind",
				"rows",
				"geometry_types",
				"geometry_extent",
				"antimeridian_extent",
				"metadata_bbox",
				"covering_extent",
				"row_groups",
				"row_group_coverage",
				"issues",
			]
		)
		for result in results:
			writer.writerow(
				[
					str(result.path),
					result.status,
					result.crs_label,
					result.crs_kind,
					result.row_count,
					";".join(result.geometry_types),
					_format_bbox(result.geometry_extent),
					_format_bbox(result.antimeridian_extent),
					_format_bbox(result.metadata_bbox),
					_format_bbox(result.covering_extent),
					result.row_groups,
					""
					if result.row_group_coverage is None
					else f"{result.row_group_coverage:.3f}",
					" | ".join(result.issues),
				]
			)


def parse_arguments(argv: list[str] | None = None) -> argparse.Namespace:
	parser = argparse.ArgumentParser(
		description=(
			"Check GeoParquet 'geo' metadata (CRS, bbox, geometry types, "
			"covering) against the data, and the row group layout."
		)
	)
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
	parser.add_argument(
		"--deep",
		action="store_true",
		help="Also check geometry validity and polygon ring orientation.",
	)
	parser.add_argument(
		"--csv",
		type=Path,
		metavar="PATH",
		help="Also write the results to a CSV file.",
	)
	parser.add_argument(
		"--all",
		action="store_true",
		help="List every file, not only files with issues.",
	)
	return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
	"""Check the requested files; return 1 when any mismatch or error is found."""
	arguments = parse_arguments(argv)
	files = find_parquet_files(arguments.paths, arguments.recursive)
	if not files:
		print("No .parquet files found.", file=sys.stderr)
		return 1

	results = []
	for path in files:
		result = check_file(path, deep=arguments.deep)
		results.append(result)
		if arguments.all or result.status != OK:
			print(
				f"{result.status:<8} {path.name}  "
				f"[{result.crs_label or '-'} {result.crs_kind}]".rstrip()
			)
			for issue in result.issues:
				print(f"         {issue}")

	counts = {status: 0 for status in SEVERITY}
	for result in results:
		counts[result.status] += 1
	print(
		f"\nChecked {len(results)} file(s): "
		+ ", ".join(f"{count} {status}" for status, count in counts.items())
	)
	if arguments.csv is not None:
		write_csv(results, arguments.csv)
		print(f"Wrote {arguments.csv}")
	return 1 if counts[MISMATCH] or counts[ERROR] else 0


if __name__ == "__main__":
	sys.exit(main())
