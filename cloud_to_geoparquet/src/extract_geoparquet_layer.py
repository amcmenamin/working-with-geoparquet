"""Query and export one remote GeoParquet layer with DuckDB Spatial.

``GeoParquetLayer`` filters a remote layer by bbox and attribute values and
writes the result to a local GeoParquet file (1.0, 1.1 or 2.0) or a DuckDB
table. ``finalize_geoparquet()`` edits the ``geo`` metadata that DuckDB cannot
write itself: the 1.1 upgrade and the optional antimeridian bbox.
"""

import duckdb
import json
import logging
import math
import re
from datetime import datetime
from functools import lru_cache
from pathlib import Path

from pyproj import CRS
from pyproj.exceptions import CRSError

try:
	from src.configuration import Config
	from src.named_bboxes import NamedBBoxes
except ModuleNotFoundError:
	from configuration import Config
	from named_bboxes import NamedBBoxes


config = Config()
url_path = config.url_path
data_path = config.data_path
layer_name = "airport"
export_folder = Path("exports")

NZ_BBOX_NAMES = (
	"NZ_MAINLAND",
	"CHATHAM_ISLANDS",
	"SNARES_ISLANDS",
	"AUCKLAND_ISLANDS",
	"CAMPBELL_ISLAND",
	"ANTIPODES_ISLANDS",
	"BOUNTY_ISLANDS",
	"RAOUL_ISLAND",
	"MACAULEY_CURTIS_ISLANDS",
)
WORLD_BBOX = (-180.0, -90.0, 180.0, 90.0)
NAMED_BBOX_CONFIG = NamedBBoxes()
QUERY_FIELD_PATTERN = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
# Write a west > east bbox only when it is under this fraction of the width
# of the plain west-to-east bbox.
ANTIMERIDIAN_WIDTH_RATIO = 0.5
# GeoParquet versions an export can write. DuckDB writes 1.0 (V1) and 2.0
# (V2) itself; 1.1 is DuckDB's 1.0 output with its 'geo' metadata upgraded.
GEOPARQUET_VERSIONS = ("1.0", "1.1", "2.0")
DEFAULT_GEOPARQUET_VERSION = "1.1"
logger = logging.getLogger(__name__)


class ProjectedLayerError(ValueError):
	"""Raised when a longitude/latitude bbox is applied to projected coordinates."""


def _is_geographic_extent(extent: tuple[float, float, float, float]) -> bool:
	"""Return whether an extent fits within longitude/latitude ranges."""
	west, south, east, north = extent
	return (
		-180.0 <= west <= 180.0
		and -180.0 <= east <= 180.0
		and -90.0 <= south <= 90.0
		and -90.0 <= north <= 90.0
	)


@lru_cache(maxsize=128)
def _read_source_geo_column(parquet_url: str) -> dict[str, object] | None:
	"""Return the primary column's ``geo`` metadata from the first source file.

	Returns None when the metadata cannot be read.
	"""
	connection = duckdb.connect()
	try:
		connection.execute("SET allow_asterisks_in_http_paths = true")
		connection.execute("SET enable_geoparquet_conversion = false")
		row = connection.execute(
			"""
			SELECT decode(value)
			FROM parquet_kv_metadata(?)
			WHERE decode(key) = 'geo'
			LIMIT 1
			""",
			[parquet_url],
		).fetchone()
	except duckdb.Error:
		return None
	finally:
		connection.close()
	if row is None:
		return None
	try:
		metadata = json.loads(row[0])
		column = metadata["columns"][metadata.get("primary_column", "geometry")]
	except (KeyError, TypeError, ValueError):
		return None
	return column if isinstance(column, dict) else None


def _read_source_extent(parquet_url: str) -> tuple[float, float, float, float] | None:
	"""Return the GeoParquet ``geo`` metadata bbox of the first source file.

	The bbox is read from coordinates as written, so it detects projected data
	even when the declared CRS is wrong. Returns None when the metadata cannot
	be read or has no bbox; the caller then skips the check.
	"""
	column = _read_source_geo_column(parquet_url)
	if column is None:
		return None
	try:
		bbox = column["bbox"]
		if len(bbox) == 6:  # type: ignore[arg-type]
			bbox = (bbox[0], bbox[1], bbox[3], bbox[4])  # type: ignore[index]
		west, south, east, north = (float(value) for value in bbox)  # type: ignore[union-attr]
	except (KeyError, TypeError, ValueError):
		return None
	return west, south, east, north


def _quote_identifier(name: str) -> str:
	"""Return a double-quoted DuckDB identifier."""
	return '"' + name.replace('"', '""') + '"'


def _query_column(field: str) -> str:
	"""Return a query field as SQL: bare when simple, otherwise quoted.

	Column names such as ``forty:cell`` or ``linz:region`` contain characters
	that are only valid inside a quoted identifier.
	"""
	if QUERY_FIELD_PATTERN.fullmatch(field):
		return field
	return _quote_identifier(field)


def _is_geographic_crs(column: dict[str, object]) -> bool:
	"""Return whether GeoParquet column metadata declares a geographic CRS.

	An absent ``crs`` means OGC:CRS84; an explicit null means unknown.
	"""
	if "crs" not in column:
		return True
	value = column["crs"]
	if value is None:
		return False
	try:
		return CRS.from_json_dict(value).is_geographic  # type: ignore[arg-type]
	except (CRSError, TypeError, ValueError):
		identifier = value.get("id") if isinstance(value, dict) else None
		if not isinstance(identifier, dict):
			return False
		try:
			return CRS.from_authority(
				str(identifier["authority"]), str(identifier["code"])
			).is_geographic
		except (CRSError, KeyError, TypeError, ValueError):
			return False


def find_antimeridian_extent(
	connection: duckdb.DuckDBPyConnection,
	parquet_path: str,
	geometry_column: str = "geometry",
) -> tuple[float, float, float, float] | None:
	"""Return a ``west > east`` bbox when the data wraps the antimeridian.

	Longitudes are marked in 1-degree bins from each feature's x range. When
	the largest empty run of bins lies inside (-180, 180) and the wrapped bbox
	is much narrower than the plain one, as for mainland New Zealand plus the
	Chatham Islands, the wrapped bbox is returned. Otherwise returns None.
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
		[parquet_path],
	).fetchall()
	if not pairs:
		return None
	occupied = [False] * 360
	for low, high in pairs:
		for longitude in range(max(low, -180), min(high, 179) + 1):
			occupied[longitude + 180] = True

	best_start = best_length = 0
	start = None
	for index in range(361):
		empty = index < 360 and not occupied[index]
		if empty and start is None:
			start = index
		elif not empty and start is not None:
			if index - start > best_length:
				best_start, best_length = start, index - start
			start = None
	# The gap must be interior: data on both sides, none beyond +/-180.
	if best_length == 0 or best_start == 0 or best_start + best_length == 360:
		return None
	plain_width = max(high for _, high in pairs) + 1 - min(low for low, _ in pairs)
	if 360 - best_length >= plain_width * ANTIMERIDIAN_WIDTH_RATIO:
		return None

	gap_low = float(best_start - 180)
	gap_high = gap_low + best_length
	row = connection.execute(
		f"""
		SELECT
			min(ST_XMin({geometry})) FILTER (WHERE ST_XMin({geometry}) >= ?),
			min(ST_YMin({geometry})),
			max(ST_XMax({geometry})) FILTER (WHERE ST_XMax({geometry}) <= ?),
			max(ST_YMax({geometry}))
		FROM read_parquet(?)
		WHERE {geometry} IS NOT NULL AND NOT ST_IsEmpty({geometry})
		""",
		[gap_high, gap_low, parquet_path],
	).fetchone()
	if row is None or None in row:
		return None
	west, south, east, north = (float(value) for value in row)
	return west, south, east, north


def finalize_geoparquet(
	path: Path,
	geoparquet_version: str,
	antimeridian_bbox: bool = False,
	source_column: dict[str, object] | None = None,
) -> tuple[float, float, float, float] | None:
	"""Rewrite DuckDB's ``geo`` metadata where DuckDB cannot write it itself.

	- ``1.1``: sets version 1.1.0, declares the per-row ``bbox`` struct column
	  as a covering, and carries ``orientation`` and ``edges`` over from the
	  source metadata, because DuckDB only writes GeoParquet 1.0.0 and 2.0.0.
	- ``antimeridian_bbox``: writes the file-level bbox as ``west > east`` when
	  the data wraps 180 degrees in a geographic CRS.

	``1.0`` and ``2.0`` files without an antimeridian bbox are left as DuckDB
	wrote them. Geometries and the per-row bbox column are never changed.
	Returns the antimeridian bbox written, if any.
	"""
	if geoparquet_version not in GEOPARQUET_VERSIONS:
		raise ValueError(
			f"geoparquet_version must be one of {', '.join(GEOPARQUET_VERSIONS)}"
		)
	if geoparquet_version != "1.1" and not antimeridian_bbox:
		return None
	connection = duckdb.connect()
	try:
		connection.execute("INSTALL spatial")
		connection.execute("LOAD spatial")
		row = connection.execute(
			"""
			SELECT decode(value)
			FROM parquet_kv_metadata(?)
			WHERE decode(key) = 'geo'
			""",
			[str(path)],
		).fetchone()
		if row is None:
			return None
		metadata = json.loads(row[0])
		primary = metadata.get("primary_column", "geometry")
		column = metadata.get("columns", {}).get(primary)
		if not isinstance(column, dict):
			return None

		extent = None
		if antimeridian_bbox and _is_geographic_crs(column):
			extent = find_antimeridian_extent(connection, str(path), primary)
			if extent is not None:
				west, south, east, north = extent
				bbox = column.get("bbox")
				if isinstance(bbox, list) and len(bbox) == 6:
					column["bbox"] = [west, south, bbox[2], east, north, bbox[5]]
				else:
					column["bbox"] = [west, south, east, north]

		if geoparquet_version == "1.1":
			metadata["version"] = "1.1.0"
			schema = dict(
				connection.execute(
					"SELECT column_name, column_type "
					"FROM (DESCRIBE SELECT * FROM read_parquet(?))",
					[str(path)],
				).fetchall()
			)
			bbox_type = str(schema.get("bbox", ""))
			if bbox_type.startswith("STRUCT") and all(
				part in bbox_type for part in ("xmin", "ymin", "xmax", "ymax")
			):
				column["covering"] = {
					"bbox": {
						key: ["bbox", key] for key in ("xmin", "ymin", "xmax", "ymax")
					}
				}
			for key in ("orientation", "edges"):
				if source_column is not None and key in source_column:
					column[key] = source_column[key]
		elif extent is None:
			return None

		# GEOPARQUET_VERSION 'NONE' stops DuckDB writing its own 'geo' key.
		# GeoParquet 1.x keeps WKB in a plain BYTE_ARRAY column; 2.0 keeps
		# DuckDB's native Parquet GEOMETRY type and its row group statistics.
		native_geometry = str(metadata.get("version", "")).startswith("2.")
		quoted_primary = _quote_identifier(primary)
		select = (
			"SELECT *"
			if native_geometry
			else f"SELECT * REPLACE (ST_AsWKB({quoted_primary}) AS {quoted_primary})"
		)
		temporary_path = path.with_name(f".{path.name}.geo.tmp")
		escaped_path = str(path).replace("'", "''")
		escaped_temporary_path = str(temporary_path).replace("'", "''")
		escaped_geo = json.dumps(metadata).replace("'", "''")
		try:
			connection.execute(
				f"""
				COPY (
					{select} FROM read_parquet('{escaped_path}')
				) TO '{escaped_temporary_path}' (
					FORMAT PARQUET,
					COMPRESSION ZSTD,
					GEOPARQUET_VERSION 'NONE',
					KV_METADATA {{geo: '{escaped_geo}'}}
				)
				"""
			)
			temporary_path.replace(path)
		finally:
			temporary_path.unlink(missing_ok=True)
	finally:
		connection.close()
	if extent is not None:
		logger.info("Wrote antimeridian bbox %s to %s", extent, path)
	return extent


def write_antimeridian_bbox(path: Path) -> tuple[float, float, float, float] | None:
	"""Rewrite only the ``geo`` bbox as ``west > east`` when the data wraps.

	The file keeps its GeoParquet version and other metadata. Returns the bbox
	written, if any.
	"""
	version = "2.0" if _read_geo_version(path).startswith("2.") else "1.0"
	return finalize_geoparquet(path, version, antimeridian_bbox=True)


def _read_geo_version(path: Path) -> str:
	"""Return the ``geo`` metadata version of a local file, or ``""``."""
	connection = duckdb.connect()
	try:
		connection.execute("SET enable_geoparquet_conversion = false")
		row = connection.execute(
			"SELECT decode(value) FROM parquet_kv_metadata(?) WHERE decode(key) = 'geo'",
			[str(path)],
		).fetchone()
	finally:
		connection.close()
	return "" if row is None else str(json.loads(row[0]).get("version", ""))


def _sql_literal(value: object) -> str:
	"""Return a DuckDB SQL literal for a string, boolean, or finite number.

	Literals are written directly into the SQL text, so a value containing
	``?`` or quotes cannot change the structure of the query.
	"""
	if isinstance(value, bool):
		return "TRUE" if value else "FALSE"
	if isinstance(value, str):
		return "'" + value.replace("'", "''") + "'"
	if isinstance(value, (int, float)):
		if not math.isfinite(value):
			raise ValueError(f"query value must be finite: {value!r}")
		return repr(value)
	raise ValueError(
		f"query value must be a string, number, boolean, or None: {value!r}"
	)


class GeoParquetLayer:
	"""Query and export a remote GeoParquet layer with DuckDB Spatial.

	Bbox filters need the source to have a ``geometry`` column, a per-row
	``bbox`` struct with ``xmin``, ``ymin``, ``xmax`` and ``ymax`` fields, and
	longitude/latitude coordinates (see ``check_geographic_source()``).
	Without a bbox every row is selected and only attribute filters apply.
	Parquet exports are written as ``geoparquet_version`` (1.1 by default).
	"""

	BBOXES = NAMED_BBOX_CONFIG
	NZ_BBOX_NAMES = NZ_BBOX_NAMES
	NZ_BBOXES = {NAMED_BBOX_CONFIG.get_bbox(name) for name in NZ_BBOX_NAMES}
	NAMED_BBOXES = NAMED_BBOX_CONFIG.as_mapping()

	def __init__(
		self,
		url_path: str,
		layer_name: str,
		bbox: str | tuple[float, float, float, float] | None = "NZ_MAINLAND",
		export_folder: str | Path = export_folder,
		data_path: str = "{layer_name}/latest/",
		date: str | None = None,
		theme: str | None = None,
		url_data_path: str = "nztopodev",
		query: tuple[tuple[str, object], ...] = (),
		output_suffix: str = "",
		export_format: str = "parquet",
		database_path: str | Path | None = None,
		parquet_url: str | None = None,
		antimeridian_bbox: bool = False,
		geoparquet_version: str = DEFAULT_GEOPARQUET_VERSION,
	) -> None:
		self.url_path = url_path.rstrip("/")
		self.layer_name = layer_name
		self.data_path = data_path
		self.date = date
		self.theme = theme
		self.url_data_path = url_data_path
		self._parquet_url = parquet_url
		self.antimeridian_bbox = antimeridian_bbox
		if geoparquet_version not in GEOPARQUET_VERSIONS:
			raise ValueError(
				f"geoparquet_version must be one of {', '.join(GEOPARQUET_VERSIONS)}"
			)
		self.geoparquet_version = geoparquet_version
		self.written_antimeridian_bbox: tuple[float, float, float, float] | None = None
		for field, _ in query:
			if (
				not isinstance(field, str)
				or not field.strip()
				or any(ord(character) < 32 for character in field)
			):
				raise ValueError(f"query field must be a column name: {field!r}")
		self.query = query
		self.bbox = bbox
		self.export_folder = Path(export_folder)
		self.output_suffix = output_suffix
		if export_format not in {"parquet", "duckdb"}:
			raise ValueError("export_format must be 'parquet' or 'duckdb'")
		if export_format == "duckdb" and database_path is None:
			raise ValueError("database_path is required for DuckDB export")
		self.export_format = export_format
		self.database_path = Path(database_path) if database_path is not None else None

	@property
	def bbox(self) -> tuple[float, float, float, float] | None:
		"""Return the default bbox for ``query_bbox()`` and ``export_bbox()``.

		``None`` means no spatial filter: every row is selected.
		"""
		return self._bbox

	@bbox.setter
	def bbox(
		self, value: str | tuple[float, float, float, float] | None
	) -> None:
		"""Set a named bbox, explicit extent, or no spatial restriction."""
		if value is None:
			self._bbox = None
			return
		if isinstance(value, str):
			self._bbox = self.BBOXES.get_bbox(value)
			return

		west, south, east, north = value
		if west > east or south > north:
			raise ValueError("bbox must be ordered as (west, south, east, north)")
		self._bbox = value

	@property
	def parquet_url(self) -> str:
		"""Return the configured remote GeoParquet path for this layer."""
		if self._parquet_url is not None:
			return self._parquet_url
		try:
			path = self.data_path.format(
				layer_name=self.layer_name,
				date=self.date,
				theme=self.theme,
			)
		except KeyError as error:
			raise ValueError(
				f"Unsupported placeholder {error.args[0]!r} in data_path"
			) from error
		if "{date}" in self.data_path and self.date is None:
			raise ValueError("date is required by data_path")
		if "{theme}" in self.data_path and self.theme is None:
			raise ValueError("theme is required by data_path")
		if path.endswith("/"):
			path += "*.parquet"
		return f"{self.url_path}/{path.lstrip('/')}"

	@property
	def output_path(self) -> Path:
		"""Return the configured export artifact path for this layer."""
		if self.export_format == "duckdb":
			assert self.database_path is not None
			return self.database_path
		return (
			self.export_folder
			/ self.url_data_path
			/ f"{self.layer_name}{self.output_suffix}.parquet"
		)

	@property
	def output_table_name(self) -> str:
		"""Return the DuckDB table name for this layer export."""
		return f"{self.layer_name}{self.output_suffix}"

	def query_bbox(
		self, bbox: tuple[float, float, float, float] | None = None
	) -> list[tuple[object, ...]]:
		"""Return rows that intersect an explicit or configured default bbox.

		With neither, returns all rows (``query_all()``).
		"""
		if bbox is None and self.bbox is None:
			return self.query_all()
		selected_bbox = self.bbox if bbox is None else bbox
		assert selected_bbox is not None
		return self.query_bboxes((selected_bbox,))

	def query_all(self) -> list[tuple[object, ...]]:
		"""Return all rows that match the configured attribute filters."""
		connection = duckdb.connect()
		try:
			self._configure_connection(connection)
			return connection.execute(self.build_select_query(None)).fetchall()
		finally:
			connection.close()

	def query_new_zealand(self) -> list[tuple[object, ...]]:
		"""Return rows from mainland New Zealand and selected offshore islands."""
		return self.query_bboxes(self.NZ_BBOXES)

	def query_bboxes(
		self, bboxes: set[tuple[float, float, float, float]]
		| tuple[tuple[float, float, float, float], ...],
	) -> list[tuple[object, ...]]:
		"""Return rows that intersect one or more ``(west, south, east, north)`` bboxes.

		The bbox covering predicate is evaluated before the exact geometry
		intersection, allowing DuckDB to prune non-overlapping data.
		"""
		if not bboxes:
			return []
		self.check_geographic_source()
		connection = duckdb.connect()
		try:
			self._configure_connection(connection)
			return connection.execute(self.build_select_query(bboxes)).fetchall()
		finally:
			connection.close()

	def export_bbox(
		self, bbox: tuple[float, float, float, float] | None = None
	) -> tuple[Path, str]:
		"""Export the configured or explicit bbox and return its path and SQL.

		With neither, exports all rows (``export_all()``).
		"""
		if bbox is None and self.bbox is None:
			return self.export_all()
		return self.export_bboxes((self.bbox if bbox is None else bbox,))

	def export_all(self) -> tuple[Path, str]:
		"""Export all rows that match the configured attribute filters."""
		return self._export_select_query(self.build_select_query(None))

	def export_new_zealand(self) -> tuple[Path, str]:
		"""Export mainland New Zealand and selected offshore islands with COPY."""
		return self.export_bboxes(self.NZ_BBOXES)

	def export_bboxes(
		self, bboxes: set[tuple[float, float, float, float]]
		| tuple[tuple[float, float, float, float], ...],
	) -> tuple[Path, str]:
		"""Export rows and return the artifact path and executed SQL."""
		self.check_geographic_source()
		return self._export_select_query(self.build_select_query(bboxes))

	def check_geographic_source(self) -> None:
		"""Reject bbox filtering when the source coordinates are not lon/lat.

		Bbox filters are WGS84 degrees, so against projected coordinates such
		as NZTM metres they silently match no rows.
		"""
		extent = _read_source_extent(self.parquet_url)
		if extent is None or _is_geographic_extent(extent):
			return
		west, south, east, north = extent
		raise ProjectedLayerError(
			f"Layer {self.layer_name!r} uses projected coordinates "
			f"(source extent {west:.0f},{south:.0f},{east:.0f},{north:.0f}), but bbox "
			"filters are longitude/latitude degrees and would match no rows. "
			"Run without --bbox-name, --extent or --extent-geopackage to "
			"select all rows."
		)

	def build_select_query(
		self, bboxes: set[tuple[float, float, float, float]]
		| tuple[tuple[float, float, float, float], ...]
		| list[tuple[float, float, float, float]]
		| None,
	) -> str:
		"""Build the filtered SELECT used by exports and remote catalog views.

		``None`` builds a SELECT with no spatial filter; an empty collection
		of bboxes is rejected.
		"""
		if bboxes is not None and not bboxes:
			raise ValueError("at least one bbox is required for export")

		conditions = []
		if bboxes is not None:
			for west, south, east, north in bboxes:
				west, south, east, north = (
					_sql_literal(value) for value in (west, south, east, north)
				)
				conditions.append(f"""
					(bbox.xmax >= {west}
						AND bbox.xmin <= {east}
						AND bbox.ymax >= {south}
						AND bbox.ymin <= {north}
						AND ST_Intersects(
							geometry,
							ST_MakeEnvelope({west}, {south}, {east}, {north})
						)
					)
				""")

		select_query = (
			f"SELECT * FROM read_parquet({_sql_literal(self.parquet_url)}) "
		)
		if conditions:
			select_query += "WHERE (" + " OR ".join(conditions) + ")"
		for index, (field, value) in enumerate(self.query):
			joiner = " AND" if conditions or index else " WHERE"
			column = _query_column(field)
			if value is None:
				select_query += f"{joiner} {column} IS NULL"
			else:
				select_query += f"{joiner} {column} = {_sql_literal(value)}"
		return select_query

	def _export_select_query(self, select_query: str) -> tuple[Path, str]:
		"""Export a complete SELECT query to the configured destination."""
		self.output_path.parent.mkdir(parents=True, exist_ok=True)
		if self.export_format == "parquet":
			# Write beside the output and then replace it, so an existing
			# export is only replaced by a complete new file.
			temporary_path = self.output_path.with_name(
				f".{self.output_path.name}.tmp"
			)
			escaped_temporary_path = str(temporary_path).replace("'", "''")
			export_query = (
				f"COPY ({select_query}) TO '{escaped_temporary_path}' "
				f"(FORMAT PARQUET, COMPRESSION ZSTD{self._geoparquet_copy_option()})"
			)
			connection = duckdb.connect()
			try:
				self._configure_connection(connection)
				connection.execute(export_query)
				connection.close()
				self.written_antimeridian_bbox = finalize_geoparquet(
					temporary_path,
					self.geoparquet_version,
					self.antimeridian_bbox,
					self._source_geo_column(),
				)
				try:
					temporary_path.replace(self.output_path)
				except PermissionError:
					raise PermissionError(
						f"Cannot overwrite output because it is in use: "
						f"{self.output_path}. Close the application using the "
						"file and try again."
					) from None
			finally:
				connection.close()
				temporary_path.unlink(missing_ok=True)
			return self.output_path, export_query

		quoted_table_name = (
			'"' + self.output_table_name.replace('"', '""') + '"'
		)
		connection = duckdb.connect(str(self.output_path))
		try:
			self._configure_connection(connection)
			existing_table = connection.execute(
				"""
				SELECT 1
				FROM information_schema.tables
				WHERE table_schema = 'main' AND table_name = ?
				""",
				[self.output_table_name],
			).fetchone()
			if existing_table is not None:
				raise FileExistsError(
					f"DuckDB table already exists: {self.output_table_name}"
				)
			export_query = f"CREATE TABLE {quoted_table_name} AS {select_query}"
			connection.execute(export_query)
		finally:
			connection.close()
		return self.output_path, export_query

	def _geoparquet_copy_option(self) -> str:
		"""Return the COPY option for the GeoParquet version DuckDB writes.

		1.0 and 1.1 both use DuckDB's default V1 writer (1.1 is upgraded by
		``finalize_geoparquet``). 2.0 uses the V2 writer, which stores the
		CRS and per-row-group bbox statistics in the native Parquet GEOMETRY
		type. The per-row ``bbox`` column is kept, as it is selected.
		"""
		return ", GEOPARQUET_VERSION 'V2'" if self.geoparquet_version == "2.0" else ""

	def _source_geo_column(self) -> dict[str, object] | None:
		"""Return the source ``geo`` column metadata, when a 1.1 upgrade needs it."""
		if self.geoparquet_version != "1.1":
			return None
		try:
			return _read_source_geo_column(self.parquet_url)
		except ValueError:
			return None

	@staticmethod
	def _configure_connection(connection: duckdb.DuckDBPyConnection) -> None:
		"""Configure DuckDB for remote GeoParquet and spatial queries."""
		connection.execute("SET allow_asterisks_in_http_paths = true")
		connection.execute("INSTALL spatial")
		connection.execute("LOAD spatial")

	def split_geometry_types(self, input_path: str | Path | None = None) -> tuple[Path, ...]:
		"""Split an exported GeoParquet file into one file per geometry type.

		Files are named ``<stem>_<type>.parquet`` (``_null`` for null
		geometries) and get the same GeoParquet version and antimeridian
		handling as the export.
		"""
		if self.export_format != "parquet":
			raise ValueError("geometry type splitting requires Parquet export")
		source_path = Path(input_path) if input_path is not None else self.output_path
		if not source_path.is_file():
			raise FileNotFoundError(f"GeoParquet export not found: {source_path}")

		connection = duckdb.connect()
		try:
			connection.execute("INSTALL spatial")
			connection.execute("LOAD spatial")
			geometry_types = connection.execute(
				"""
				SELECT DISTINCT ST_GeometryType(geometry)::VARCHAR AS geometry_type
				FROM read_parquet(?)
				ORDER BY geometry_type NULLS LAST
				""",
				[str(source_path)],
			).fetchall()
			escaped_source_path = str(source_path).replace("'", "''")
			output_paths = []
			for (geometry_type,) in geometry_types:
				geometry_label = "null" if geometry_type is None else geometry_type.lower()
				geometry_output_path = source_path.with_name(
					f"{source_path.stem}_{geometry_label}{source_path.suffix}"
				)
				escaped_output_path = str(geometry_output_path).replace("'", "''")
				if geometry_type is None:
					where_clause = "geometry IS NULL"
				else:
					escaped_geometry_type = geometry_type.replace("'", "''")
					where_clause = (
						f"ST_GeometryType(geometry) = '{escaped_geometry_type}'"
					)
				copy_query = (
					f"COPY (SELECT * FROM read_parquet('{escaped_source_path}') "
					f"WHERE {where_clause}) TO '{escaped_output_path}' "
					f"(FORMAT PARQUET, COMPRESSION ZSTD{self._geoparquet_copy_option()})"
				)
				connection.execute(copy_query)
				finalize_geoparquet(
					geometry_output_path,
					self.geoparquet_version,
					self.antimeridian_bbox,
					self._source_geo_column(),
				)
				output_paths.append(geometry_output_path)
			return tuple(output_paths)
		finally:
			connection.close()


def main() -> None:
	"""Export airports in mainland New Zealand and selected offshore islands."""
	starttime = datetime.now()
	print(f"Running Process: {starttime}")
	geoparquet_layer = GeoParquetLayer(
		url_path,
		layer_name,
		export_folder=export_folder,
		data_path=data_path,
		url_data_path=config.url_data_path,
	)
	geoparquet_layer.export_folder.mkdir(parents=True, exist_ok=True)
	logging.basicConfig(
		filename=geoparquet_layer.export_folder / "extract_geoparquet.log",
		level=logging.INFO,
		format="%(asctime)s %(levelname)s %(message)s",
	)
	output_path, copy_query = geoparquet_layer.export_new_zealand()
	endtime = datetime.now()
	delta = endtime - starttime
	print(f"Exported airports to {output_path}")
	print(f"Start time: {starttime}")
	print(f"End time: {endtime}")
	print(f"Elapsed time: {delta}")
	logging.info("COPY SQL for %s:\n%s", layer_name, copy_query)
	logging.info("Start time: %s", starttime)
	logging.info("End time: %s", endtime)
	logging.info("Elapsed time: %s", delta)


if __name__ == "__main__":
	main()

