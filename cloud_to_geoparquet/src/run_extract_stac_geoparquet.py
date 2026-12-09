"""Export GeoParquet layers selected from a STAC GeoParquet catalog."""

import argparse
import logging
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

import duckdb

try:
	from src.extract_geoparquet_layer import (
		DEFAULT_GEOPARQUET_VERSION,
		GEOPARQUET_VERSIONS,
		GeoParquetLayer,
		ProjectedLayerError,
	)
	from src.run_extract_geoparquet import parse_extent
except ModuleNotFoundError:
	from extract_geoparquet_layer import (
		DEFAULT_GEOPARQUET_VERSION,
		GEOPARQUET_VERSIONS,
		GeoParquetLayer,
		ProjectedLayerError,
	)
	from run_extract_geoparquet import parse_extent


DEFAULT_HREF_FIELD = "assets.parquet.href"
DEFAULT_WHERE = "contains(id, 'latest')"
FIELD_PATH_PATTERN = re.compile(
	r"^[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)*$"
)
OUTPUT_NAME_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
# Asset hrefs a remote catalog may point at. Local paths and other schemes are
# refused so a remote catalog cannot make the tool read local files.
REMOTE_HREF_SCHEMES = frozenset({"https", "s3"})
logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class StacLayer:
	"""One selected layer and its GeoParquet asset."""

	id: str
	title: str
	href: str


def _quoted_field_path(field_path: str) -> str:
	"""Validate and quote a dotted DuckDB field path."""
	if not FIELD_PATH_PATTERN.fullmatch(field_path):
		raise ValueError(
			"href field must be a dotted field path, for example "
			"assets.parquet.href"
		)
	return ".".join(f'"{part}"' for part in field_path.split("."))


def _validate_catalog_location(location: str) -> str:
	"""Validate a local path or HTTPS URL and return its DuckDB location."""
	scheme = urlsplit(location).scheme.lower()
	if scheme == "https":
		return location
	if scheme and not (len(scheme) == 1 and location[1:2] == ":"):
		raise ValueError("STAC catalog location must be a local path or HTTPS URL")
	path = Path(location)
	if not path.is_file():
		raise FileNotFoundError(f"STAC GeoParquet catalog not found: {path}")
	return str(path)


def _is_remote(location: str) -> bool:
	"""Return whether a validated catalog location is an HTTPS URL."""
	return urlsplit(location).scheme.lower() == "https"


def _select_catalog_rows(
	location: str,
	quoted_href_field: str,
	where: str,
) -> list[tuple[object, ...]]:
	"""Run the user's WHERE expression on a sandboxed copy of the catalog.

	The catalog is copied into a temporary table first. File and network
	access are then switched off and the settings locked, so the expression
	can only see that table: it cannot read local files, call URLs, write
	files, or turn access back on.

	The expression only selects row ids. The rows themselves are then read by
	a fixed query, so an expression that closes the bracket and adds a
	``UNION`` can choose catalog rows but cannot invent new ones.
	"""
	connection = duckdb.connect()
	try:
		if urlsplit(location).scheme.lower() == "https":
			connection.execute("INSTALL httpfs")
			connection.execute("LOAD httpfs")
		connection.execute(
			"CREATE TEMP TABLE stac_catalog AS SELECT * FROM read_parquet(?)",
			[location],
		)
		connection.execute("SET enable_external_access = false")
		connection.execute("SET lock_configuration = true")
		selected = connection.execute(
			f"SELECT rowid FROM stac_catalog WHERE ({where})"
		).fetchall()
		row_ids = sorted({_row_id(row) for row in selected})
		return connection.execute(
			f"SELECT id, title, {quoted_href_field} AS href "
			"FROM stac_catalog WHERE rowid IN (SELECT unnest(?::BIGINT[])) "
			"ORDER BY rowid",
			[row_ids],
		).fetchall()
	finally:
		connection.close()


def _row_id(row: tuple[object, ...]) -> int:
	"""Return the row id selected by the WHERE query."""
	if len(row) != 1 or type(row[0]) is not int:
		raise ValueError("where expression must select catalog rows only")
	return row[0]


def _check_href(href: str, layer_id: str, remote: bool) -> None:
	"""Refuse asset hrefs from a remote catalog that are not HTTPS or S3."""
	if not remote:
		return
	scheme = urlsplit(href).scheme.lower()
	if scheme not in REMOTE_HREF_SCHEMES:
		raise ValueError(
			f"Selected catalog row {layer_id!r} has an href that a remote "
			f"catalog may not use: {href!r}. Remote catalogs may only "
			"point at https:// or s3:// assets."
		)


def load_stac_layers(
	catalog_location: str,
	*,
	href_field: str = DEFAULT_HREF_FIELD,
	where: str = DEFAULT_WHERE,
) -> tuple[StacLayer, ...]:
	"""Select layer ids, titles, and asset hrefs from a STAC GeoParquet catalog."""
	location = _validate_catalog_location(catalog_location)
	if not where.strip():
		raise ValueError("where expression must not be empty")
	if ";" in where:
		raise ValueError("where expression must not contain semicolons")
	quoted_href_field = _quoted_field_path(href_field)
	rows = _select_catalog_rows(location, quoted_href_field, where)
	remote = _is_remote(location)

	layers: list[StacLayer] = []
	for row_number, (layer_id, title, href) in enumerate(rows, start=1):
		if not isinstance(layer_id, str) or not layer_id:
			raise ValueError(f"Selected catalog row {row_number} has no valid id")
		if not isinstance(title, str) or not title:
			raise ValueError(
				f"Selected catalog row {layer_id!r} has no valid title"
			)
		if (
			not OUTPUT_NAME_PATTERN.fullmatch(title)
			or title in {".", ".."}
		):
			raise ValueError(
				f"Selected catalog title is not a safe output name: {title!r}"
			)
		if not isinstance(href, str) or not href:
			raise ValueError(
				f"Selected catalog row {layer_id!r} has no href in "
				f"{href_field!r}"
			)
		_check_href(href, layer_id, remote)
		layers.append(StacLayer(layer_id, title, href))

	titles = [layer.title.casefold() for layer in layers]
	if len(set(titles)) != len(titles):
		raise ValueError(
			"Selected catalog rows contain duplicate titles; narrow --where "
			"so each output title is unique"
		)
	return tuple(layers)


def parse_arguments() -> argparse.Namespace:
	"""Parse STAC GeoParquet extraction options."""
	parser = argparse.ArgumentParser(description=__doc__)
	parser.add_argument(
		"catalog",
		help="Local path or HTTPS URL of the STAC GeoParquet catalog.",
	)
	parser.add_argument(
		"--export-folder",
		type=Path,
		required=True,
		help="Folder for extracted GeoParquet layers and the extraction log.",
	)
	parser.add_argument(
		"--href-field",
		default=DEFAULT_HREF_FIELD,
		metavar="FIELD",
		help="Dotted asset href field (default: %(default)s).",
	)
	parser.add_argument(
		"--where",
		default=DEFAULT_WHERE,
		metavar="SQL",
		help="DuckDB WHERE expression used to select catalog rows.",
	)
	extent_group = parser.add_mutually_exclusive_group()
	extent_group.add_argument(
		"--bbox-name",
		choices=sorted(GeoParquetLayer.NAMED_BBOXES),
		help="Named bbox to export instead of all configured New Zealand regions.",
	)
	extent_group.add_argument(
		"--extent",
		type=parse_extent,
		metavar="WEST,SOUTH,EAST,NORTH",
		help="Explicit CRS84 bbox to export.",
	)
	parser.add_argument(
		"--geoparquet-version",
		choices=GEOPARQUET_VERSIONS,
		default=DEFAULT_GEOPARQUET_VERSION,
		help="GeoParquet version to write (default: %(default)s).",
	)
	parser.add_argument(
		"--antimeridian-bbox",
		action="store_true",
		help="Write the 'geo' bbox as west > east when the data wraps 180 degrees.",
	)
	parser.add_argument(
		"--overwrite",
		action="store_true",
		help=(
			"Replace existing layer outputs. Each file is replaced only once "
			"its new export is complete."
		),
	)
	return parser.parse_args()


def main() -> None:
	"""Select STAC catalog layers and export their intersecting features."""
	arguments = parse_arguments()
	layers = load_stac_layers(
		arguments.catalog,
		href_field=arguments.href_field,
		where=arguments.where,
	)
	if not layers:
		raise ValueError("STAC catalog query selected no layers")

	# Match run_extract_geoparquet: a named bbox gets its own subfolder.
	export_folder = (
		arguments.export_folder / arguments.bbox_name.lower()
		if arguments.bbox_name is not None
		else arguments.export_folder
	)
	export_folder.mkdir(parents=True, exist_ok=True)
	logging.basicConfig(
		filename=export_folder / "extract_stac_geoparquet.log",
		level=logging.INFO,
		format="%(asctime)s %(levelname)s %(message)s",
	)
	logger.info("STAC catalog: %s", arguments.catalog)
	logger.info("Catalog WHERE: %s", arguments.where)
	logger.info("Selected layer count: %d", len(layers))

	use_new_zealand = arguments.bbox_name is None and arguments.extent is None
	bbox = arguments.bbox_name or arguments.extent or "NZ_MAINLAND"
	skipped_layers: list[str] = []
	for selected_layer in layers:
		layer = GeoParquetLayer(
			"",
			selected_layer.title,
			bbox=bbox,
			export_folder=export_folder,
			url_data_path="",
			parquet_url=selected_layer.href,
			antimeridian_bbox=arguments.antimeridian_bbox,
			geoparquet_version=arguments.geoparquet_version,
		)
		# Every export here is bbox-filtered, and bboxes are lon/lat degrees,
		# so a projected source (for example NZTM metres) would match no rows.
		try:
			layer.check_geographic_source()
		except ProjectedLayerError:
			message = (
				f"Skipped {selected_layer.title}: its source uses projected "
				"coordinates, so a longitude/latitude bbox would match no rows "
				f"({selected_layer.href})"
			)
			print(message, file=sys.stderr)
			logger.warning(message)
			skipped_layers.append(selected_layer.title)
			continue
		if layer.output_path.exists() and not arguments.overwrite:
			raise FileExistsError(
				f"Output already exists: {layer.output_path}. "
				"Use --overwrite to replace it."
			)

		if use_new_zealand:
			output_path, copy_query = layer.export_new_zealand()
		else:
			output_path, copy_query = layer.export_bbox()
		print(
			f"Exported {selected_layer.id} ({selected_layer.title}) "
			f"to {output_path}"
		)
		logger.info(
			"Exported %s from %s to %s",
			selected_layer.id,
			selected_layer.href,
			output_path,
		)
		logger.info("Export SQL for %s:\n%s", selected_layer.title, copy_query)
	if skipped_layers:
		message = (
			f"Skipped {len(skipped_layers)} projected layer(s) that cannot use a "
			f"bbox filter: {', '.join(skipped_layers)}. This tool always filters "
			"by bbox; export them with src.run_extract_geoparquet without "
			"--bbox-name, --extent or --extent-geopackage, or download the "
			"source file directly."
		)
		print(message, file=sys.stderr)
		logger.warning(message)


if __name__ == "__main__":
	main()
