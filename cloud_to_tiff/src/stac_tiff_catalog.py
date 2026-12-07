"""Select TIFF assets from an Item-depth GeoParquet STAC catalog."""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from pathlib import Path, PurePosixPath, PureWindowsPath
from urllib.parse import unquote, urlsplit

import duckdb


DEFAULT_HREF_FIELD = "assets.visual.href"
DEFAULT_WHERE = "TRUE"
# Dotted field path. Parts may contain ":" and "-" so STAC extension fields
# such as ``linz:slug`` or ``file:checksum`` can be used; every part is quoted.
FIELD_PATH_PATTERN = re.compile(
	r"^[A-Za-z_][A-Za-z0-9_:-]*(?:\.[A-Za-z_][A-Za-z0-9_:-]*)*$"
)
CHECKSUM_FIELD = "file:checksum"
# Multihash codes (https://github.com/multiformats/multicodec) for the hash
# functions STAC ``file:checksum`` values commonly use.
MULTIHASH_ALGORITHMS = {0x11: "sha1", 0x12: "sha256", 0x13: "sha512"}
OUTPUT_COMPONENT_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
REMOTE_HREF_SCHEMES = frozenset({"https", "s3"})
TIFF_SUFFIXES = frozenset({".tif", ".tiff"})


@dataclass(frozen=True)
class StacTiffAsset:
	"""One TIFF asset selected from a STAC Item row."""

	item_id: str
	collection_id: str | None
	href: str
	checksum: str | None = None
	folder: str | None = None


@dataclass(frozen=True)
class TiffDownload:
	"""A selected TIFF asset and its validated local destination."""

	asset: StacTiffAsset
	destination: Path


def _quoted_field_path(field_path: str) -> str:
	"""Validate and quote a dotted DuckDB field path."""
	if not FIELD_PATH_PATTERN.fullmatch(field_path):
		raise ValueError(
			"href field must be a dotted field path, for example "
			"assets.visual.href"
		)
	return ".".join(f'"{part}"' for part in field_path.split("."))


def _validate_catalog_location(location: str) -> str:
	"""Validate a local path or HTTPS URL and return its DuckDB location."""
	scheme = urlsplit(location).scheme.lower()
	if scheme == "https":
		return location
	if scheme and not _is_windows_path(location):
		raise ValueError("STAC catalog location must be a local path or HTTPS URL")
	path = Path(location)
	if not path.is_file():
		raise FileNotFoundError(f"STAC GeoParquet catalog not found: {path}")
	return str(path)


def parse_multihash(value: str) -> tuple[str, bytes]:
	"""Return the hashlib name and digest of a hex multihash checksum."""
	try:
		raw = bytes.fromhex(value)
	except ValueError as error:
		raise ValueError(f"checksum is not hexadecimal: {value!r}") from error
	if len(raw) < 2:
		raise ValueError(f"checksum is too short: {value!r}")
	code, length, digest = raw[0], raw[1], raw[2:]
	algorithm = MULTIHASH_ALGORITHMS.get(code)
	if algorithm is None:
		raise ValueError(f"checksum uses an unsupported hash (code 0x{code:02x}): {value!r}")
	if len(digest) != length:
		raise ValueError(f"checksum digest length does not match: {value!r}")
	return algorithm, digest


def _checksum_field_path(href_field: str) -> str | None:
	"""Return the ``file:checksum`` field beside the href field, if any."""
	parent, separator, _ = href_field.rpartition(".")
	return f"{parent}.{CHECKSUM_FIELD}" if separator else None


def _is_windows_path(location: str) -> bool:
	return len(location) >= 2 and location[0].isalpha() and location[1] == ":"


def _is_remote(location: str) -> bool:
	return urlsplit(location).scheme.lower() == "https"


def _validate_extent(
	extent: tuple[float, float, float, float],
) -> tuple[float, float, float, float]:
	"""Validate a CRS84 ``(west, south, east, north)`` extent."""
	if not all(math.isfinite(value) for value in extent):
		raise ValueError("extent coordinates must be finite")
	west, south, east, north = extent
	if not (-180 <= west <= 180 and -180 <= east <= 180):
		raise ValueError("extent longitude must be between -180 and 180")
	if not (-90 <= south <= 90 and -90 <= north <= 90):
		raise ValueError("extent latitude must be between -90 and 90")
	if west > east or south > north:
		raise ValueError("extent must be ordered as west,south,east,north")
	return extent


def _row_id(row: tuple[object, ...]) -> int:
	"""Return a catalog row id selected by the sandboxed query."""
	if len(row) != 1 or type(row[0]) is not int:
		raise ValueError("where expression must select catalog rows only")
	return row[0]


def _select_catalog_rows(
	location: str,
	quoted_href_field: str,
	where: str,
	extent: tuple[float, float, float, float] | None,
	limit: int | None,
	quoted_checksum_field: str | None = None,
	quoted_folder_field: str | None = None,
) -> list[tuple[object, ...]]:
	"""Select catalog rows through a sandboxed catalog table.

	Rows must match ``where`` and, when ``extent`` is given, intersect it.
	Returns ``(id, collection, href, checksum, folder)`` rows. ``checksum`` is
	None when the catalog has no checksum beside the href field, and
	``folder`` is None when no folder field was requested.
	"""
	connection = duckdb.connect()
	try:
		connection.execute("INSTALL spatial")
		connection.execute("LOAD spatial")
		if _is_remote(location):
			connection.execute("INSTALL httpfs")
			connection.execute("LOAD httpfs")
		if extent is None:
			connection.execute(
				"CREATE TEMP TABLE stac_catalog AS SELECT * FROM read_parquet(?)",
				[location],
			)
		else:
			west, south, east, north = extent
			# Only rows whose bbox overlaps the extent are copied. The values
			# are bound parameters, and DuckDB can skip Parquet row groups using
			# the bbox statistics, so large or remote catalogs are not read in
			# full.
			connection.execute(
				"""
				CREATE TEMP TABLE stac_catalog AS
				SELECT *
				FROM read_parquet(?)
				WHERE bbox.xmax >= ?
					AND bbox.xmin <= ?
					AND bbox.ymax >= ?
					AND bbox.ymin <= ?
				""",
				[location, west, east, south, north],
			)
		connection.execute("SET enable_external_access = false")
		connection.execute("SET lock_configuration = true")
		spatial_test = (
			"AND ST_Intersects(geometry, ST_MakeEnvelope(?, ?, ?, ?))"
			if extent is not None
			else ""
		)
		selection_query = f"""
			SELECT rowid
			FROM stac_catalog
			WHERE ({where})
				{spatial_test}
			ORDER BY rowid
		"""
		parameters: list[object] = [*extent] if extent is not None else []
		if limit is not None:
			selection_query += " LIMIT ?"
			parameters.append(limit)
		selected = connection.execute(selection_query, parameters).fetchall()
		row_ids = sorted({_row_id(row) for row in selected})
		if not row_ids:
			return []
		folder_column = quoted_folder_field or "NULL"
		checksum_columns = [quoted_checksum_field] if quoted_checksum_field else []
		# The checksum is optional: fall back to NULL when the asset has none.
		for checksum_column in [*checksum_columns, "NULL"]:
			try:
				return connection.execute(
					f"""
					SELECT
						id,
						collection,
						{quoted_href_field} AS href,
						{checksum_column} AS checksum,
						{folder_column} AS folder
					FROM stac_catalog
					WHERE rowid IN (SELECT unnest(?::BIGINT[]))
					ORDER BY rowid
					""",
					[row_ids],
				).fetchall()
			except duckdb.BinderException:
				if checksum_column == "NULL":
					raise
		raise AssertionError("unreachable")
	finally:
		connection.close()


def _check_href(href: str, item_id: str, remote_catalog: bool) -> None:
	"""Validate a TIFF href and prevent remote catalogs from reading local files."""
	scheme = urlsplit(href).scheme.lower()
	if remote_catalog and scheme not in REMOTE_HREF_SCHEMES:
		raise ValueError(
			f"Selected catalog row {item_id!r} has an href that a remote "
			f"catalog may not use: {href!r}. Remote catalogs may only point "
			"at https:// or s3:// assets."
		)
	if scheme not in REMOTE_HREF_SCHEMES and scheme != "file":
		if scheme and not _is_windows_path(href):
			raise ValueError(
				f"Selected catalog row {item_id!r} has unsupported href "
				f"scheme: {href!r}"
			)
	if scheme in REMOTE_HREF_SCHEMES and not urlsplit(href).netloc:
		raise ValueError(
			f"Selected catalog row {item_id!r} has an invalid href: {href!r}"
		)
	suffix = PurePosixPath(unquote(urlsplit(href).path)).suffix.lower()
	if suffix not in TIFF_SUFFIXES:
		raise ValueError(
			f"Selected catalog row {item_id!r} does not reference a TIFF: {href!r}"
		)


def load_stac_tiff_assets(
	catalog_location: str,
	extent: tuple[float, float, float, float] | None = None,
	*,
	href_field: str = DEFAULT_HREF_FIELD,
	where: str = DEFAULT_WHERE,
	limit: int | None = None,
	folder_field: str | None = None,
) -> tuple[StacTiffAsset, ...]:
	"""Load TIFF assets from catalog rows matching ``where``.

	When ``extent`` is given, only Items whose geometry intersects that CRS84
	extent are returned; without it, ``where`` alone selects the rows. The
	asset's ``file:checksum`` (beside ``href_field``) is returned when the
	catalog has one. ``folder_field`` names a column, such as ``linz:slug``,
	whose value becomes the output folder instead of the Collection id.
	"""
	location = _validate_catalog_location(catalog_location)
	if extent is not None:
		extent = _validate_extent(extent)
	if limit is not None and limit < 1:
		raise ValueError("limit must be greater than zero")
	if not where.strip():
		raise ValueError("where expression must not be empty")
	if ";" in where:
		raise ValueError("where expression must not contain semicolons")
	quoted_href_field = _quoted_field_path(href_field)
	checksum_field = _checksum_field_path(href_field)
	quoted_folder_field = (
		_quoted_field_path(folder_field) if folder_field is not None else None
	)
	rows = _select_catalog_rows(
		location,
		quoted_href_field,
		where,
		extent,
		limit,
		_quoted_field_path(checksum_field) if checksum_field else None,
		quoted_folder_field,
	)
	remote_catalog = _is_remote(location)

	assets: list[StacTiffAsset] = []
	for row_number, (item_id, collection_id, href, checksum, folder) in enumerate(
		rows, start=1
	):
		if not isinstance(item_id, str) or not item_id:
			raise ValueError(f"Selected catalog row {row_number} has no valid id")
		if collection_id is not None and (
			not isinstance(collection_id, str) or not collection_id
		):
			raise ValueError(
				f"Selected catalog row {item_id!r} has an invalid collection"
			)
		if not isinstance(href, str) or not href:
			raise ValueError(
				f"Selected catalog row {item_id!r} has no href in "
				f"{href_field!r}"
			)
		_check_href(href, item_id, remote_catalog)
		if checksum is not None:
			if not isinstance(checksum, str):
				raise ValueError(
					f"Selected catalog row {item_id!r} has an invalid checksum"
				)
			try:
				parse_multihash(checksum)
			except ValueError as error:
				raise ValueError(f"Selected catalog row {item_id!r}: {error}") from error
		if folder is not None and not isinstance(folder, str):
			raise ValueError(
				f"Selected catalog row {item_id!r} has a non-text {folder_field!r} value"
			)
		assets.append(
			StacTiffAsset(item_id, collection_id, href, checksum, folder or None)
		)
	return tuple(assets)


def _safe_component(value: str, label: str) -> str:
	"""Return a safe path component or raise a descriptive error."""
	if (
		not OUTPUT_COMPONENT_PATTERN.fullmatch(value)
		or value in {".", ".."}
		or "/" in value
		or "\\" in value
	):
		raise ValueError(f"Selected catalog {label} is not a safe path name: {value!r}")
	return value


def _href_path_parts(href: str) -> tuple[str, ...]:
	"""Return safe object-key path components from a remote href."""
	parsed = urlsplit(href)
	parts = tuple(
		unquote(part)
		for part in PurePosixPath(parsed.path.lstrip("/")).parts
		if part not in {"", "."}
	)
	if not parts or ".." in parts:
		raise ValueError(f"Asset href has no safe object path: {href!r}")
	for part in parts:
		_safe_component(part, "asset path component")
	return parts


def _href_file_name(href: str) -> str:
	"""Return a safe file name from a local or remote asset href."""
	if _is_windows_path(href):
		file_name = PureWindowsPath(href).name
	else:
		file_name = PurePosixPath(unquote(urlsplit(href).path)).name
	if not file_name:
		raise ValueError(f"Asset href has no file name: {href!r}")
	return _safe_component(file_name, "asset file name")


def build_download_manifest(
	assets: tuple[StacTiffAsset, ...],
	export_folder: str | Path,
	*,
	preserve_key_path: bool = False,
) -> tuple[TiffDownload, ...]:
	"""Build and validate deterministic local destinations for selected assets."""
	root = Path(export_folder)
	downloads: list[TiffDownload] = []
	seen_destinations: set[str] = set()

	for asset in assets:
		if preserve_key_path and urlsplit(asset.href).scheme.lower() in {"s3", "https"}:
			relative_parts = _href_path_parts(asset.href)
		else:
			folder = _safe_component(
				asset.folder or asset.collection_id or asset.item_id,
				"folder, collection or Item id",
			)
			file_name = _href_file_name(asset.href)
			relative_parts = (folder, file_name)
		destination = root.joinpath(*relative_parts)
		destination_key = str(destination.absolute()).casefold()
		if destination_key in seen_destinations:
			raise ValueError(
				f"Selected catalog rows resolve to duplicate output: {destination}"
			)
		seen_destinations.add(destination_key)
		downloads.append(TiffDownload(asset, destination))
	return tuple(downloads)


def ensure_outputs_available(
	manifest: tuple[TiffDownload, ...],
	*,
	overwrite: bool,
	skip_existing: bool = False,
) -> None:
	"""Fail before transfer if any destination exists without overwrite.

	With ``skip_existing`` existing files are checked when they are reached
	instead, so an interrupted run can be resumed.
	"""
	if overwrite or skip_existing:
		return
	existing = [download.destination for download in manifest if download.destination.exists()]
	if existing:
		raise FileExistsError(
			f"Output already exists: {existing[0]}. Use --overwrite to replace it."
		)
