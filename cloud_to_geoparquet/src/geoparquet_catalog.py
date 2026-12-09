"""Maintain a local DuckDB catalog of GeoParquet-backed views."""

import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

import duckdb


BBox = tuple[float, float, float, float]


@dataclass(frozen=True)
class CatalogEntry:
	"""The catalog file and view name of one registered dataset."""

	catalog_path: Path
	view_name: str


@dataclass(frozen=True)
class CatalogExtent:
	"""A named ``(west, south, east, north)`` extent recorded for a view."""

	extent_name: str
	bbox: BBox


class GeoParquetCatalog:
	"""Register local GeoParquet files or filtered remote queries as DuckDB views.

	Each view is recorded in the ``datasets`` table, its extents in
	``extents``, and local exports in ``downloads``.
	"""

	def __init__(self, catalog_path: str | Path) -> None:
		self.catalog_path = Path(catalog_path)

	def register(
		self,
		parquet_path: str | Path,
		view_name: str,
		layer_name: str,
		source_url: str,
		extents: Iterable[CatalogExtent],
		use_relative_paths: bool = False,
	) -> CatalogEntry:
		"""Create or replace a view and record metadata for a Parquet export.
		
		If use_relative_paths is True and files are co-located with the catalog,
		use just the filename. Views must then be queried from the catalog's directory.
		"""
		source_path = Path(parquet_path).resolve()
		if not source_path.is_file():
			raise FileNotFoundError(f"GeoParquet export not found: {source_path}")
		catalog_dir = self.catalog_path.resolve().parent
		# If files are co-located and relative paths are requested, use just the filename.
		if use_relative_paths and source_path.parent == catalog_dir:
			read_path = source_path.name
		else:
			read_path = str(source_path)
		escaped_read_path = read_path.replace("'", "''")
		select_query = (
			f"SELECT * FROM read_parquet('{escaped_read_path}')"
		)
		return self._register(
			select_query,
			view_name,
			layer_name,
			source_url,
			str(source_path),
			"local",
			extents,
			record_download=True,
			file_size_bytes=source_path.stat().st_size,
			catalog_dir=catalog_dir if use_relative_paths and source_path.parent == catalog_dir else None,
		)

	def register_remote(
		self,
		select_query: str,
		view_name: str,
		layer_name: str,
		source_url: str,
		extents: Iterable[CatalogExtent],
	) -> CatalogEntry:
		"""Register a filtered remote GeoParquet query without downloading it."""
		return self._register(
			select_query,
			view_name,
			layer_name,
			source_url,
			source_url,
			"remote",
			extents,
			record_download=False,
		)

	def register_existing(self, parquet_path: str | Path, use_relative_paths: bool = False) -> CatalogEntry:
		"""Register an existing local GeoParquet file without a download row.
		
		If use_relative_paths is True and files are co-located with the catalog,
		use just the filename. Views must then be queried from the catalog's directory.
		"""
		source_path = Path(parquet_path).resolve()
		if not source_path.is_file():
			raise FileNotFoundError(f"GeoParquet file not found: {source_path}")
		view_name = source_path.stem
		catalog_dir = self.catalog_path.resolve().parent
		# If files are co-located and relative paths are requested, use just the filename.
		if use_relative_paths and source_path.parent == catalog_dir:
			read_path = source_path.name
		else:
			read_path = str(source_path)
		escaped_read_path = read_path.replace("'", "''")
		select_query = (
			f"SELECT * FROM read_parquet('{escaped_read_path}')"
		)
		extent = CatalogExtent(
			f"{view_name.upper()}_EXTENT",
			self._read_geoparquet_bbox(source_path),
		)
		return self._register(
			select_query,
			view_name,
			view_name,
			source_path.as_uri(),
			str(source_path),
			"local",
			(extent,),
			record_download=False,
			catalog_dir=catalog_dir if use_relative_paths and source_path.parent == catalog_dir else None,
		)

	def register_folder(self, folder: str | Path, use_relative_paths: bool = False) -> tuple[CatalogEntry, ...]:
		"""Register every top-level ``*.parquet`` file in a local folder."""
		folder_path = Path(folder).resolve()
		if not folder_path.is_dir():
			raise NotADirectoryError(f"Catalog folder not found: {folder_path}")
		parquet_paths = tuple(
			sorted(
				folder_path.glob("*.parquet"),
				key=lambda path: path.name.casefold(),
			)
		)
		if not parquet_paths:
			raise FileNotFoundError(
				f"No .parquet files found in catalog folder: {folder_path}"
			)
		return tuple(self.register_existing(path, use_relative_paths=use_relative_paths) for path in parquet_paths)

	def _register(
		self,
		select_query: str,
		view_name: str,
		layer_name: str,
		source_url: str,
		source_location: str,
		source_kind: str,
		extents: Iterable[CatalogExtent],
		*,
		record_download: bool,
		file_size_bytes: int | None = None,
		catalog_dir: Path | None = None,
	) -> CatalogEntry:
		if not view_name:
			raise ValueError("view_name must not be empty")
		if record_download and file_size_bytes is None:
			raise ValueError("file_size_bytes is required for download metadata")
		normalized_extents = tuple(extents)
		if not normalized_extents:
			raise ValueError("at least one extent is required")
		for extent in normalized_extents:
			if not extent.extent_name:
				raise ValueError("extent_name must not be empty")
			west, south, east, north = extent.bbox
			if west > east or south > north:
				raise ValueError(
					"extent must be ordered as (west, south, east, north)"
				)

		self.catalog_path.parent.mkdir(parents=True, exist_ok=True)
		
		# If using relative paths, do all operations in the catalog directory
		if catalog_dir is not None:
			original_dir = Path.cwd()
			try:
				os.chdir(str(catalog_dir))
				connection = duckdb.connect(str(self.catalog_path))
				try:
					self._execute_register_operations(
						connection, select_query, view_name, layer_name,
						source_url, source_location, source_kind, record_download,
						file_size_bytes, normalized_extents
					)
				finally:
					connection.close()
			finally:
				os.chdir(str(original_dir))
		else:
			connection = duckdb.connect(str(self.catalog_path))
			try:
				self._execute_register_operations(
					connection, select_query, view_name, layer_name,
					source_url, source_location, source_kind, record_download,
					file_size_bytes, normalized_extents
				)
			finally:
				connection.close()

		return CatalogEntry(self.catalog_path, view_name)

	def _execute_register_operations(
		self,
		connection: duckdb.DuckDBPyConnection,
		select_query: str,
		view_name: str,
		layer_name: str,
		source_url: str,
		source_location: str,
		source_kind: str,
		record_download: bool,
		file_size_bytes: int | None,
		normalized_extents: tuple,
	) -> None:
		"""Execute all registration operations on the connection."""
		connection.execute("SET allow_asterisks_in_http_paths = true")
		if source_kind == "remote":
			connection.execute("INSTALL httpfs")
			connection.execute("LOAD httpfs")
		connection.execute("INSTALL spatial")
		connection.execute("LOAD spatial")
		connection.execute("BEGIN TRANSACTION")
		self._create_metadata_tables(connection)
		self._create_view(connection, select_query, view_name)
		self._upsert_dataset(
			connection,
			view_name,
			layer_name,
			source_url,
			source_location,
			source_kind,
		)
		if record_download:
			quoted_view_name = self._quote_identifier(view_name)
			row_count = connection.execute(
				f"SELECT count(*) FROM {quoted_view_name}"
			).fetchone()[0]
			connection.execute(
				"""
				INSERT INTO downloads (
					view_name,
					parquet_path,
					file_size_bytes,
					row_count
				)
				VALUES (?, ?, ?, ?)
				""",
				[
					view_name,
					source_location,
					file_size_bytes,
					row_count,
				],
			)
		connection.execute(
			"DELETE FROM extents WHERE view_name = ?",
			[view_name],
		)
		connection.executemany(
			"""
			INSERT INTO extents (
				view_name,
				extent_index,
				extent_name,
				west,
				south,
				east,
				north
			)
			VALUES (?, ?, ?, ?, ?, ?, ?)
			""",
			[
				[
					view_name,
					index,
					extent.extent_name,
					*extent.bbox,
				]
				for index, extent in enumerate(
					normalized_extents,
					start=1,
				)
			],
		)
		connection.execute("COMMIT")

	@staticmethod
	def _create_metadata_tables(connection: duckdb.DuckDBPyConnection) -> None:
		connection.execute(
			"""
			CREATE TABLE IF NOT EXISTS datasets (
				view_name VARCHAR PRIMARY KEY,
				layer_name VARCHAR NOT NULL,
				source_url VARCHAR NOT NULL,
				parquet_path VARCHAR NOT NULL,
				source_kind VARCHAR NOT NULL DEFAULT 'local',
				created_at TIMESTAMP NOT NULL DEFAULT current_timestamp,
				updated_at TIMESTAMP NOT NULL DEFAULT current_timestamp
			)
			"""
		)
		connection.execute(
			"""
			ALTER TABLE datasets
			ADD COLUMN IF NOT EXISTS source_kind VARCHAR DEFAULT 'local'
			"""
		)
		connection.execute(
			"""
			CREATE TABLE IF NOT EXISTS downloads (
				view_name VARCHAR NOT NULL,
				downloaded_at TIMESTAMP NOT NULL DEFAULT current_timestamp,
				parquet_path VARCHAR NOT NULL,
				file_size_bytes BIGINT NOT NULL,
				row_count BIGINT NOT NULL
			)
			"""
		)
		connection.execute(
			"""
			CREATE TABLE IF NOT EXISTS extents (
				view_name VARCHAR NOT NULL,
				extent_index INTEGER NOT NULL,
				extent_name VARCHAR NOT NULL,
				west DOUBLE NOT NULL,
				south DOUBLE NOT NULL,
				east DOUBLE NOT NULL,
				north DOUBLE NOT NULL,
				PRIMARY KEY (view_name, extent_index)
			)
			"""
		)
		connection.execute(
			"""
			ALTER TABLE extents
			ADD COLUMN IF NOT EXISTS extent_name VARCHAR
			"""
		)

	@staticmethod
	def _create_view(
		connection: duckdb.DuckDBPyConnection,
		select_query: str,
		view_name: str,
	) -> None:
		quoted_view_name = GeoParquetCatalog._quote_identifier(view_name)
		connection.execute(
			f"CREATE OR REPLACE VIEW {quoted_view_name} AS {select_query}"
		)


	@staticmethod
	def _quote_identifier(identifier: str) -> str:
		return '"' + identifier.replace('"', '""') + '"'

	@staticmethod
	def _read_geoparquet_bbox(parquet_path: Path) -> BBox:
		"""Return the file's ``geo`` bbox, or its geometry extent as a fallback.

		The extent is calculated when the bbox is missing or crosses the
		antimeridian (``west > east``).
		"""
		connection = duckdb.connect()
		try:
			metadata_rows = connection.execute(
				"SELECT key, value FROM parquet_kv_metadata(?)",
				[str(parquet_path)],
			).fetchall()
			geo_value = next(
				(value for key, value in metadata_rows if bytes(key) == b"geo"),
				None,
			)
			if geo_value is None:
				raise ValueError(
					f"GeoParquet metadata not found: {parquet_path}"
				)
			try:
				geo_metadata = json.loads(bytes(geo_value).decode("utf-8"))
			except (UnicodeDecodeError, json.JSONDecodeError) as error:
				raise ValueError(
					f"Invalid GeoParquet metadata: {parquet_path}"
				) from error
			primary_column = geo_metadata.get("primary_column")
			geometry_metadata = geo_metadata.get("columns", {}).get(
				primary_column,
				{},
			)
			bbox = geometry_metadata.get("bbox")
			if bbox is not None:
				if len(bbox) == 4:
					extent = tuple(float(value) for value in bbox)
				elif len(bbox) == 6:
					extent = (
						float(bbox[0]),
						float(bbox[1]),
						float(bbox[3]),
						float(bbox[4]),
					)
				else:
					raise ValueError(
						f"Unsupported GeoParquet bbox: {parquet_path}"
					)
				# A west > east bbox crosses the antimeridian. The extents
				# table stores plain west <= east boxes, so fall through and
				# calculate the plain extent from the geometries instead.
				if extent[0] <= extent[2]:
					return extent
			if not isinstance(primary_column, str) or not primary_column:
				raise ValueError(
					f"GeoParquet primary geometry column not found: {parquet_path}"
				)
			connection.execute("INSTALL spatial")
			connection.execute("LOAD spatial")
			quoted_geometry = GeoParquetCatalog._quote_identifier(primary_column)
			extent = connection.execute(
				f"""
				SELECT ST_XMin(extent), ST_YMin(extent),
				       ST_XMax(extent), ST_YMax(extent)
				FROM (
					SELECT ST_Extent_Agg({quoted_geometry}) AS extent
					FROM read_parquet(?)
				)
				""",
				[str(parquet_path)],
			).fetchone()
			if extent is None or any(value is None for value in extent):
				raise ValueError(
					f"Unable to derive GeoParquet extent: {parquet_path}"
				)
			return tuple(float(value) for value in extent)
		finally:
			connection.close()

	@staticmethod
	def _upsert_dataset(
		connection: duckdb.DuckDBPyConnection,
		view_name: str,
		layer_name: str,
		source_url: str,
		source_location: str,
		source_kind: str,
	) -> None:
		connection.execute(
			"""
			INSERT INTO datasets (
				view_name,
				layer_name,
				source_url,
				parquet_path,
				source_kind
			)
			VALUES (?, ?, ?, ?, ?)
			ON CONFLICT (view_name) DO UPDATE SET
				layer_name = excluded.layer_name,
				source_url = excluded.source_url,
				parquet_path = excluded.parquet_path,
				source_kind = excluded.source_kind,
				updated_at = now()
			""",
			[
				view_name,
				layer_name,
				source_url,
				source_location,
				source_kind,
			],
		)
