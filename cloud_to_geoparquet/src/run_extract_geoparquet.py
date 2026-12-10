"""Command-line extractor for remote GeoParquet layers.

Exports the selected layers (default: airport and building_point) for a named
bbox, an explicit extent, each feature of a GeoPackage layer, or all rows. The
exports go to GeoParquet files or DuckDB tables, with an optional local DuckDB
catalog. ``--catalog-only`` catalogs remote views without exporting, and
``--catalog-folder`` catalogs existing files. **--catalog-name** specifies the name of the DuckDB catalog file.

Projected layers are skipped when a bbox is given. DuckDB errors fail only the
layer they occur in; the run continues and exits with status 1.
"""

import argparse
import ast
import logging
import sys
from pathlib import Path

import duckdb

try:
	from src.configuration import Config
	from src.extract_geoparquet_layer import (
		DEFAULT_GEOPARQUET_VERSION,
		GEOPARQUET_VERSIONS,
		WORLD_BBOX,
		GeoParquetLayer,
		ProjectedLayerError,
	)
	from src.geoparquet_catalog import CatalogExtent, GeoParquetCatalog
	from src.read_aoi import ReadAoi
except ModuleNotFoundError:
	from configuration import Config
	from extract_geoparquet_layer import (
		DEFAULT_GEOPARQUET_VERSION,
		GEOPARQUET_VERSIONS,
		WORLD_BBOX,
		GeoParquetLayer,
		ProjectedLayerError,
	)
	from geoparquet_catalog import CatalogExtent, GeoParquetCatalog
	from read_aoi import ReadAoi


CONFIG = Config()
LAYER_NAMES = ("airport", "building_point")
EXPORT_FOLDER = Path("exports")
DEFAULT_CATALOG_NAME = "catalog.duckdb"
logger = logging.getLogger(__name__)


def parse_catalog_name(value: str) -> str:
	"""Parse a catalog file name, adding ``.duckdb`` when it has no extension.

	Only a file name is accepted, not a path: the catalog always sits in the
	folder that holds its GeoParquet files, so relative view paths resolve.
	"""
	name = value.strip()
	if not name or name in {".", ".."}:
		raise argparse.ArgumentTypeError("catalog name must not be empty")
	if "/" in name or "\\" in name or ":" in name:
		raise argparse.ArgumentTypeError(
			"catalog name must be a file name, not a path; the catalog is "
			"written in the folder that holds the GeoParquet files"
		)
	if not Path(name).suffix:
		name += ".duckdb"
	return name


def parse_layer_names(value: str) -> tuple[str, ...]:
	"""Parse a comma-separated list of layer names."""
	layer_names = tuple(name.strip() for name in value.split(",") if name.strip())
	if not layer_names:
		raise argparse.ArgumentTypeError("provide at least one layer name")
	return layer_names


def parse_extent(value: str) -> tuple[float, float, float, float]:
	"""Parse ``west,south,east,north`` bbox coordinates."""
	coordinates = [coordinate.strip() for coordinate in value.split(",")]
	if len(coordinates) != 4:
		raise argparse.ArgumentTypeError(
			"extent must contain west,south,east,north"
		)
	try:
		return tuple(float(coordinate) for coordinate in coordinates)  # type: ignore[return-value]
	except ValueError as error:
		raise argparse.ArgumentTypeError(
			"extent coordinates must be numbers"
		) from error


def parse_query(value: str) -> tuple[str, object]:
	"""Parse a ``field=value`` filter for the DuckDB query.

	The field may be wrapped in double quotes, as in ``"forty:cell"=59G``,
	for column names that contain characters such as ``:``. The quotes are
	removed; the column is quoted again when the SQL is built. Unquoted names
	such as ``forty:cell=59G`` are accepted too, because some shells
	(Windows PowerShell 5.1) strip embedded double quotes.
	"""
	text = value.strip()
	if text.startswith('"'):
		closing = text.find('"', 1)
		if closing == -1:
			raise argparse.ArgumentTypeError(
				'query field has no closing double quote: use "field"=value'
			)
		field = text[1:closing]
		remainder = text[closing + 1 :].lstrip()
		separator, raw_value = remainder[:1], remainder[1:]
		if separator != "=":
			raise argparse.ArgumentTypeError("query must use field=value")
	else:
		field, separator, raw_value = text.partition("=")
		field = field.strip()
	if not separator or not field.strip() or not raw_value.strip():
		raise argparse.ArgumentTypeError("query must use field=value")
	try:
		parsed_value = ast.literal_eval(raw_value.strip())
	except (ValueError, SyntaxError):
		parsed_value = raw_value.strip()
	if parsed_value is not None and not isinstance(
		parsed_value, (str, int, float, bool)
	):
		raise argparse.ArgumentTypeError(
			"query value must be a string, number, boolean, or None"
		)
	return field, parsed_value


def parse_arguments() -> argparse.Namespace:
	"""Parse command-line options for GeoParquet exports."""
	parser = argparse.ArgumentParser(
		description="Export remote GeoParquet layers with DuckDB Spatial."
	)
	layer_group = parser.add_mutually_exclusive_group()
	layer_group.add_argument(
		"--layer-names",
		type=parse_layer_names,
		metavar="LAYER[,LAYER...]",
		help="Comma-separated layer names (default: airport,building_point).",
	)
	layer_group.add_argument(
		"--layer-config",
		type=Path,
		metavar="PATH",
		help="Path to a YAML layer configuration file.",
	)
	parser.add_argument(
		"--url-data-path",
		default=CONFIG.url_data_path,
		metavar="NAME",
		help="URL data path key from the URL config (default: %(default)s).",
	)
	parser.add_argument(
		"--theme",
		metavar="THEME",
		help=(
			"Source theme for --layer-names, or export all configured layers "
			"with this theme when --layer-names is omitted."
		),
	)
	parser.add_argument(
		"--url-path-config",
		type=Path,
		default=CONFIG.url_path_config,
		metavar="PATH",
		help="Path to the URL data path YAML file.",
	)
	parser.add_argument(
		"--release-date",
		metavar="DATE",
		help="Release date used by data paths containing {date}, such as Overture.",
	)
	parser.add_argument(
		"--export-folder",
		type=Path,
		default=EXPORT_FOLDER,
		help="Folder for exports and extract_geoparquet.log (default: %(default)s).",
	)
	parser.add_argument(
		"--export-format",
		choices=("parquet", "duckdb"),
		default="parquet",
		help="Export each layer to GeoParquet or a DuckDB table (default: %(default)s).",
	)
	parser.add_argument(
		"--database-path",
		type=Path,
		metavar="PATH",
		help="DuckDB database path; required with --export-format duckdb.",
	)
	parser.add_argument(
		"--split-geometry-types",
		action="store_true",
		help="Split each exported file into one additional file per geometry type.",
	)
	parser.add_argument(
		"--geoparquet-version",
		choices=GEOPARQUET_VERSIONS,
		help=(
			"GeoParquet version to write (default: "
			f"{DEFAULT_GEOPARQUET_VERSION}). 1.0 is DuckDB's own output. 1.1 "
			"upgrades it with a bbox covering declaration so other readers can "
			"skip row groups. 2.0 stores the CRS and row group bbox statistics "
			"in the native Parquet GEOMETRY type; the bbox column is kept."
		),
	)
	parser.add_argument(
		"--antimeridian-bbox",
		action="store_true",
		help=(
			"Write the GeoParquet 'geo' bbox as west > east when the data wraps "
			"the antimeridian, such as mainland New Zealand plus the Chatham "
			"Islands. Only the file-level bbox changes."
		),
	)
	parser.add_argument(
		"--create-catalog",
		"--catalog",
		action="store_true",
		dest="create_catalog",
		help=(
			"Create or update a DuckDB catalog (default catalog.duckdb, see "
			"--catalog-name) beside each GeoParquet export."
		),
	)
	parser.add_argument(
		"--catalog-name",
		type=parse_catalog_name,
		default=DEFAULT_CATALOG_NAME,
		metavar="NAME",
		help=(
			"File name of the DuckDB catalog, for example "
			"nz_topographic_data.duckdb (default: %(default)s). The catalog "
			"is always written in the folder that holds the GeoParquet files; "
			".duckdb is added when NAME has no extension. Requires "
			"--create-catalog, --catalog-only or --catalog-folder."
		),
	)
	parser.add_argument(
		"--use-relative-paths",
		action="store_true",
		help=(
			"Use relative filenames in catalog views when parquet files are "
			"co-located with the catalog. Views must then be queried from the "
			"catalog's directory. Makes catalogs portable. Requires --create-catalog "
			"or --catalog-only."
		),
	)
	parser.add_argument(
		"--catalog-only",
		action="store_true",
		help="Create filtered remote-backed catalog views without exporting files.",
	)
	parser.add_argument(
		"--catalog-folder",
		type=Path,
		metavar="PATH",
		help="Catalog existing top-level *.parquet files in a local folder.",
	)
	parser.add_argument(
		"--overwrite",
		action="store_true",
		help=(
			"Replace existing GeoParquet exports, or delete an existing "
			"catalog (see --catalog-name) before rebuilding it with "
			"--catalog-folder. "
			"Without it, an existing export stops the run."
		),
	)
	parser.add_argument(
		"--query",
		dest="query",
		type=parse_query,
		action="append",
		metavar="FIELD=VALUE",
		help=(
			"Filter rows with a field=value condition; may be repeated. Column "
			'names with characters such as ":" are accepted as is or in double '
			'quotes, for example forty:cell=59G or "linz:region"=auckland.'
		),
	)
	bbox_group = parser.add_mutually_exclusive_group()
	bbox_group.add_argument(
		"--bbox-name",
		choices=sorted(GeoParquetLayer.NAMED_BBOXES),
		help="Named bbox to export instead of selecting all rows.",
	)
	bbox_group.add_argument(
		"--extent",
		type=parse_extent,
		metavar="WEST,SOUTH,EAST,NORTH",
		help="Comma-separated bbox to export instead of selecting all rows.",
	)
	bbox_group.add_argument(
		"--extent-geopackage",
		"--extent-gpkg",
		dest="extent_geopackage",
		type=Path,
		metavar="PATH",
		help="GeoPackage containing one export geometry per feature.",
	)
	parser.add_argument(
		"--extent-layer",
		metavar="LAYER",
		help="Layer to read from --extent-geopackage.",
	)
	arguments = parser.parse_args()
	if (arguments.extent_geopackage is None) != (arguments.extent_layer is None):
		parser.error("--extent-geopackage and --extent-layer must be used together")
	if arguments.export_format == "duckdb" and arguments.database_path is None:
		parser.error("--database-path is required with --export-format duckdb")
	if arguments.export_format == "parquet" and arguments.database_path is not None:
		parser.error("--database-path requires --export-format duckdb")
	if arguments.export_format == "duckdb" and arguments.split_geometry_types:
		parser.error("--split-geometry-types requires --export-format parquet")
	if arguments.export_format == "duckdb" and arguments.create_catalog:
		parser.error("--create-catalog requires --export-format parquet")
	if arguments.export_format == "duckdb" and arguments.catalog_only:
		parser.error("--catalog-only requires --export-format parquet")
	if arguments.catalog_name != DEFAULT_CATALOG_NAME and not (
		arguments.create_catalog
		or arguments.catalog_only
		or arguments.catalog_folder is not None
	):
		parser.error(
			"--catalog-name requires --create-catalog, --catalog-only or "
			"--catalog-folder"
		)
	if arguments.catalog_only and arguments.create_catalog:
		parser.error("--catalog-only cannot be combined with --create-catalog")
	if arguments.antimeridian_bbox and (
		arguments.export_format == "duckdb"
		or arguments.catalog_only
		or arguments.catalog_folder is not None
	):
		parser.error("--antimeridian-bbox applies to GeoParquet exports only")
	if arguments.geoparquet_version is not None and (
		arguments.export_format == "duckdb"
		or arguments.catalog_only
		or arguments.catalog_folder is not None
	):
		parser.error("--geoparquet-version applies to GeoParquet exports only")
	if arguments.geoparquet_version is None:
		arguments.geoparquet_version = DEFAULT_GEOPARQUET_VERSION
	if arguments.catalog_only and arguments.split_geometry_types:
		parser.error("--catalog-only cannot be combined with --split-geometry-types")
	if arguments.catalog_folder is not None:
		if arguments.create_catalog or arguments.catalog_only:
			parser.error(
				"--catalog-folder cannot be combined with other catalog modes"
			)
		if arguments.export_format != "parquet" or arguments.database_path is not None:
			parser.error("--catalog-folder cannot be combined with DuckDB export")
		if arguments.split_geometry_types:
			parser.error("--catalog-folder cannot split geometry types")
		if (
			arguments.layer_names is not None
			or arguments.layer_config is not None
			or arguments.theme is not None
			or arguments.release_date is not None
			or arguments.query is not None
			or arguments.bbox_name is not None
			or arguments.extent is not None
			or arguments.extent_geopackage is not None
		):
			parser.error(
				"--catalog-folder cannot be combined with source or extent options"
			)
	elif arguments.overwrite and (
		arguments.export_format == "duckdb" or arguments.catalog_only
	):
		parser.error(
			"--overwrite applies to GeoParquet exports and --catalog-folder"
		)
	
	# When using --catalog-folder, default to relative paths unless explicitly overridden
	if arguments.catalog_folder is not None and not arguments.use_relative_paths:
		arguments.use_relative_paths = True
	
	return arguments


def main() -> int:
	"""Export the selected layers using the requested spatial coverage."""
	arguments = parse_arguments()
	if arguments.catalog_folder is not None:
		catalog_path = arguments.catalog_folder / arguments.catalog_name
		if arguments.overwrite and catalog_path.exists():
			try:
				catalog_path.unlink()
			except PermissionError:
				raise PermissionError(
					f"Cannot overwrite catalog because it is in use: "
					f"{catalog_path}. Close the application using the file "
					"and try again."
				) from None
			print(f"Deleted existing catalog: {catalog_path}")
		entries = GeoParquetCatalog(catalog_path).register_folder(
			arguments.catalog_folder, use_relative_paths=arguments.use_relative_paths
		)
		for entry in entries:
			print(
				f"Cataloged local {entry.view_name}.parquet as "
				f"{entry.view_name} in {entry.catalog_path}"
			)
		return 0
	export_folder = (
		arguments.export_folder / arguments.bbox_name.lower()
		if arguments.bbox_name is not None
		else arguments.export_folder
	)
	if not arguments.catalog_only:
		export_folder.mkdir(parents=True, exist_ok=True)
		logging.basicConfig(
			filename=export_folder / "extract_geoparquet.log",
			level=logging.INFO,
			format="%(asctime)s %(levelname)s %(message)s",
		)
	layer_config = (
		Config(layer_file=arguments.layer_config)
		if arguments.layer_config is not None
		else CONFIG
	)
	if arguments.layer_names is not None:
		selected_layers = arguments.layer_names
	elif arguments.theme is not None:
		selected_layers = tuple(
			layer_name
			for layer_name, layer_theme in layer_config.layers.items()
			if layer_theme == arguments.theme
		)
		if not selected_layers:
			raise ValueError(
				f"No layers found with theme {arguments.theme!r}"
			)
	elif arguments.layer_config is not None:
		selected_layers = tuple(layer_config.layers)
	else:
		selected_layers = LAYER_NAMES
	url_config = Config(
		url_data_path=arguments.url_data_path,
		url_path_config=arguments.url_path_config,
		layer_file=arguments.layer_config,
	)
	if arguments.extent_geopackage is not None:
		geopackage_extents = ReadAoi(
			arguments.extent_geopackage, arguments.extent_layer
		).read_geopackage_extents()
		if not geopackage_extents:
			raise ValueError(
				f"Layer {arguments.extent_layer!r} contains no non-null geometries"
			)
		extent_exports = tuple(
			(bbox, f"_{index}")
			for index, bbox in enumerate(geopackage_extents, start=1)
		)
	else:
		bbox = arguments.bbox_name or arguments.extent
		extent_exports = ((bbox, ""),)
	skipped_layers: list[str] = []
	failed_layers: list[tuple[str, str]] = []

	def report_layer_failure(name: str, error: duckdb.Error) -> None:
		"""Print and log a layer's DuckDB error, then record it for the summary."""
		message = str(error).splitlines()[0] or error.__class__.__name__
		print(f"ERROR {name}: {message}. Continuing.", file=sys.stderr)
		logger.error("Failed %s: %s", name, error)
		failed_layers.append((name, message))

	for layer_name in selected_layers:
		for bbox, output_suffix in extent_exports:
			layer_theme = (
				arguments.theme
				if arguments.layer_names is not None and arguments.theme is not None
				else url_config.get_layer_theme(layer_name)
			)
			layer = GeoParquetLayer(
				url_config.url_path,
				layer_name,
				bbox=bbox,
				export_folder=export_folder,
				data_path=url_config.data_path,
				date=arguments.release_date,
				theme=layer_theme,
				url_data_path=url_config.url_data_path,
				query=tuple(arguments.query or ()),
				output_suffix=output_suffix,
				export_format=arguments.export_format,
				database_path=arguments.database_path,
				antimeridian_bbox=arguments.antimeridian_bbox,
				geoparquet_version=arguments.geoparquet_version,
			)
			if bbox is None:
				catalog_extents = (CatalogExtent("ALL", WORLD_BBOX),)
			elif isinstance(bbox, str):
				catalog_extents = (CatalogExtent(bbox, layer.bbox),)
			elif arguments.extent_geopackage is not None:
				extent_index = output_suffix.removeprefix("_")
				catalog_extents = (
					CatalogExtent(
						f"{arguments.extent_layer}_{extent_index}",
						layer.bbox,
					),
				)
			else:
				catalog_extents = (
					CatalogExtent("EXPLICIT_EXTENT", layer.bbox),
				)
			if bbox is not None:
				try:
					layer.check_geographic_source()
				except ProjectedLayerError as error:
					print(f"Skipped {layer_name}: {error}", file=sys.stderr)
					logger.info("Skipped %s: %s", layer_name, error)
					skipped_layers.append(layer_name)
					break
				except duckdb.Error as error:
					report_layer_failure(layer.output_table_name, error)
					break
			if arguments.catalog_only:
				catalog = GeoParquetCatalog(
					layer.output_path.parent / arguments.catalog_name
				)
				try:
					entry = catalog.register_remote(
						layer.build_select_query(
							None
							if bbox is None
							else [extent.bbox for extent in catalog_extents]
						),
						layer.output_table_name,
						layer.layer_name,
						layer.parquet_url,
						catalog_extents,
					)
				except duckdb.Error as error:
					report_layer_failure(layer.output_table_name, error)
					break
				print(
					f"Cataloged remote {layer_name} as {entry.view_name} "
					f"in {entry.catalog_path}"
				)
				continue
			if (
				arguments.export_format == "parquet"
				and layer.output_path.exists()
				and not arguments.overwrite
			):
				raise FileExistsError(
					f"Output already exists: {layer.output_path}. "
					"Use --overwrite to replace it."
				)
			try:
				if bbox is None:
					output_path, copy_query = layer.export_all()
				else:
					output_path, copy_query = layer.export_bbox()
			except duckdb.Error as error:
				report_layer_failure(layer.output_table_name, error)
				break
			if arguments.export_format == "duckdb":
				print(
					f"Exported {layer_name} to table "
					f"{layer.output_table_name} in {output_path}"
				)
			else:
				print(f"Exported {layer_name} to {output_path}")
			if layer.written_antimeridian_bbox is not None:
				print(
					f"Wrote antimeridian bbox for {layer_name}: "
					+ ",".join(f"{value:.10g}" for value in layer.written_antimeridian_bbox)
				)
			logger.info("Export SQL for %s:\n%s", layer_name, copy_query)
			catalog = (
				GeoParquetCatalog(output_path.parent / arguments.catalog_name)
				if arguments.create_catalog
				else None
			)
			if catalog is not None:
				try:
					entry = catalog.register(
						output_path,
						layer.output_table_name,
						layer.layer_name,
						layer.parquet_url,
						catalog_extents,
						use_relative_paths=arguments.use_relative_paths,
					)
				except duckdb.Error as error:
					report_layer_failure(layer.output_table_name, error)
					break
				print(
					f"Cataloged {output_path.name} as {entry.view_name} "
					f"in {entry.catalog_path}"
				)
			if arguments.split_geometry_types:
				try:
					split_output_paths = layer.split_geometry_types(output_path)
				except duckdb.Error as error:
					report_layer_failure(layer.output_table_name, error)
					break
				for split_output_path in split_output_paths:
					print(f"Exported {layer_name} geometry type to {split_output_path}")
					logger.info(
						"Split %s by geometry type to %s",
						layer_name,
						split_output_path,
					)
					if catalog is not None:
						entry = catalog.register(
							split_output_path,
							split_output_path.stem,
							layer.layer_name,
							layer.parquet_url,
							catalog_extents,
							use_relative_paths=arguments.use_relative_paths,
						)
						print(
							f"Cataloged {split_output_path.name} as "
							f"{entry.view_name} in {entry.catalog_path}"
						)
	if skipped_layers:
		print(
			f"Skipped {len(skipped_layers)} projected layer(s) that cannot use a "
			f"bbox filter: {', '.join(skipped_layers)}. Run them without "
			"--bbox-name, --extent or --extent-geopackage.",
			file=sys.stderr,
		)
	if failed_layers:
		print(
			f"Failed {len(failed_layers)} layer(s):",
			file=sys.stderr,
		)
		for name, message in failed_layers:
			print(f"  - {name}: {message}", file=sys.stderr)
		return 1
	return 0


if __name__ == "__main__":
	sys.exit(main())