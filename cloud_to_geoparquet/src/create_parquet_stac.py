"""Create metadata-only STAC GeoParquet from a Collection or root Catalog.

The converter accepts a local path or HTTP(S) URL for a STAC Collection or
root Catalog. Collection-depth output contains one row per valid Collection,
using its CRS84 spatial extent as the row geometry and flattening namespaced
Collection attributes into top-level columns. Item-depth output follows direct
``rel=item`` links from each Collection and flattens Item properties into
top-level columns.

Catalog traversal reads direct Collections by default. Recursive traversal is
available for catalogs that expose both Collection and child Catalog links.
At each level, direct Collections are processed before child Catalogs.

Asset and link ``href`` values are resolved to absolute URLs before they are
written. The source Collections are preserved in the ``stac-geoparquet``
Parquet metadata key, while GeoParquet metadata is written under ``geo``.
"""

import argparse
import copy
import json
import logging
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urljoin, urlsplit

import duckdb


STAC_GEOPARQUET_VERSION = "1.1.0"
CATALOG_DEPTHS = ("collection", "item")
logger = logging.getLogger(__name__)
logger.setLevel(logging.INFO)
GEOPARQUET_METADATA = {
	"version": "1.1.0",
	"primary_column": "geometry",
	"columns": {
		"geometry": {
			"encoding": "WKB",
			"geometry_types": [],
		}
	},
}


def _is_http_url(location: str) -> bool:
	"""Return whether *location* uses HTTP or HTTPS."""
	return urlsplit(location).scheme.lower() in {"http", "https"}


def _is_absolute_uri(location: str) -> bool:
	"""Return whether *location* has a URI scheme rather than a drive letter."""
	scheme = urlsplit(location).scheme
	return bool(scheme) and not (len(scheme) == 1 and location[1:2] == ":")


def _load_document(
	location: str | Path,
	connection: duckdb.DuckDBPyConnection,
) -> dict[str, Any]:
	"""Load and validate a STAC JSON object from a path or HTTP(S) URL."""
	location_text = str(location)
	try:
		if _is_http_url(location_text):
			row = connection.execute(
				"SELECT content FROM read_text(?)",
				[location_text],
			).fetchone()
			if row is None:
				raise ValueError(f"Empty STAC document response: {location}")
			content = row[0]
		else:
			path = Path(location)
			if not path.is_file():
				raise FileNotFoundError(f"STAC document not found: {path}")
			content = path.read_text(encoding="utf-8")
		document = json.loads(content)
	except json.JSONDecodeError as error:
		raise ValueError(f"Invalid JSON in STAC document: {location}") from error
	if not isinstance(document, dict):
		raise ValueError(f"STAC document must be a JSON object: {location}")
	return document


def _validate_collection(
	collection: dict[str, Any],
	location: str | Path,
) -> str:
	"""Validate a Collection document and return its non-empty identifier."""
	if collection.get("type") != "Collection":
		raise ValueError(f"STAC document is not a Collection: {location}")
	collection_id = collection.get("id")
	if not isinstance(collection_id, str) or not collection_id:
		raise ValueError("STAC Collection id must be a non-empty string")
	return collection_id


def _resolve_location(base: str | Path, href: str) -> str | Path:
	"""Resolve a relative href against a local or remote STAC document."""
	base_text = str(base)
	if _is_http_url(base_text):
		return urljoin(base_text, href)
	if _is_absolute_uri(href):
		return href
	return (Path(base).parent / unquote(href)).resolve()


def _absolute_href(base: str | Path, href: str) -> str:
	"""Resolve an href and return it in the string form stored in output."""
	resolved = _resolve_location(base, href)
	if isinstance(resolved, Path):
		return resolved.as_uri()
	return resolved


def _href_terms(
	value: str | Sequence[str] | None,
	name: str,
) -> tuple[str, ...]:
	"""Normalize one or more href filter terms."""
	if value is None:
		return ()
	terms = (value,) if isinstance(value, str) else tuple(value)
	if any(not isinstance(term, str) or not term for term in terms):
		raise ValueError(f"{name} must contain non-empty strings")
	return terms


def _child_locations(
	document: dict[str, Any],
	location: str | Path,
	*,
	href_matches: tuple[str, ...] = (),
	href_excludes: tuple[str, ...] = (),
) -> tuple[str | Path, ...]:
	"""Return unique locations from matching direct ``child`` links."""
	links = document.get("links")
	if not isinstance(links, list):
		raise ValueError(f"STAC document links must be an array: {location}")
	children: list[str | Path] = []
	for link in links:
		if not isinstance(link, dict) or link.get("rel") != "child":
			continue
		href = link.get("href")
		if not isinstance(href, str) or not href:
			raise ValueError(f"STAC child link must have an href: {location}")
		folded_href = href.casefold()
		missing_matches = tuple(
			term
			for term in href_matches
			if term.casefold() not in folded_href
		)
		if missing_matches:
			if len(href_matches) == 1:
				logger.info(
					"Skipping child href that does not match '%s': %s",
					href_matches[0],
					href,
				)
			else:
				logger.info(
					"Skipping child href that does not contain all required "
					"terms %s: %s",
					href_matches,
					href,
				)
			continue
		excluded_by = next(
			(
				term
				for term in href_excludes
				if term.casefold() in folded_href
			),
			None,
		)
		if excluded_by is not None:
			logger.info(
				"Skipping child href matching excluded term '%s': %s",
				excluded_by,
				href,
			)
			continue
		children.append(_resolve_location(location, href))
	return tuple(dict.fromkeys(children))


def _is_collection_location(location: str | Path) -> bool:
	"""Return whether a location points to a conventional collection.json."""
	path = urlsplit(str(location)).path
	return Path(unquote(path)).name.casefold() == "collection.json"


def _make_asset_hrefs_absolute(
	collection: dict[str, Any],
	location: str | Path,
) -> dict[str, Any]:
	"""Copy a STAC document and make every asset href absolute."""
	normalized = copy.deepcopy(collection)
	assets = normalized.get("assets")
	if assets is None:
		return normalized
	if not isinstance(assets, dict):
		raise ValueError(f"STAC Collection assets must be an object: {location}")
	for asset_name, asset in assets.items():
		if not isinstance(asset, dict):
			raise ValueError(
				f"STAC Collection asset '{asset_name}' must be an object: "
				f"{location}"
			)
		href = asset.get("href")
		if not isinstance(href, str) or not href:
			raise ValueError(
				f"STAC Collection asset '{asset_name}' must have an href: "
				f"{location}"
			)
		asset["href"] = _absolute_href(location, href)
	return normalized


def _make_link_hrefs_absolute(
	document: dict[str, Any],
	location: str | Path,
) -> list[dict[str, Any]]:
	"""Copy links and make every link href absolute."""
	links = document.get("links", [])
	if not isinstance(links, list):
		raise ValueError(f"STAC document links must be an array: {location}")
	normalized_links: list[dict[str, Any]] = []
	for link in links:
		if not isinstance(link, dict):
			raise ValueError(f"STAC link must be an object: {location}")
		normalized_link = copy.deepcopy(link)
		href = normalized_link.get("href")
		if not isinstance(href, str) or not href:
			raise ValueError(f"STAC link must have an href: {location}")
		normalized_link["href"] = _absolute_href(location, href)
		normalized_links.append(normalized_link)
	return normalized_links


def _add_collection(
	collections: dict[str, dict[str, Any]],
	collection_locations: dict[str, str | Path],
	location: str | Path,
	connection: duckdb.DuckDBPyConnection,
) -> None:
	"""Load one Collection, normalize its assets, and add it to the result."""
	collection_id, collection = _read_collection(location, connection)
	_store_collection(
		collections,
		collection_locations,
		location,
		collection_id,
		collection,
	)


def _read_collection(
	location: str | Path,
	connection: duckdb.DuckDBPyConnection,
) -> tuple[str, dict[str, Any]]:
	"""Load and normalize one Collection without mutating shared results."""
	collection = _load_document(location, connection)
	collection_id = _validate_collection(collection, location)
	return (
		collection_id,
		_make_asset_hrefs_absolute(collection, location),
	)


def _store_collection(
	collections: dict[str, dict[str, Any]],
	collection_locations: dict[str, str | Path],
	location: str | Path,
	collection_id: str,
	collection: dict[str, Any],
) -> None:
	"""Store one loaded Collection after checking its identifier."""
	if collection_id in collections:
		raise ValueError(f"Duplicate STAC Collection id: {collection_id}")
	collections[collection_id] = collection
	collection_locations[collection_id] = location
	logger.info("Added Collection %s from %s", collection_id, location)


def _load_document_independently(location: str | Path) -> dict[str, Any]:
	"""Load a document with a connection owned by the current worker."""
	with duckdb.connect() as connection:
		if _is_http_url(str(location)):
			connection.execute("LOAD httpfs")
		return _load_document(location, connection)


def _read_collection_independently(
	location: str | Path,
) -> tuple[str, dict[str, Any]]:
	"""Load a Collection using a worker-owned DuckDB connection."""
	with duckdb.connect() as connection:
		if _is_http_url(str(location)):
			connection.execute("LOAD httpfs")
		return _read_collection(location, connection)


def _add_collections(
	collections: dict[str, dict[str, Any]],
	collection_locations: dict[str, str | Path],
	locations: tuple[str | Path, ...],
	connection: duckdb.DuckDBPyConnection,
	workers: int,
) -> None:
	"""Load Collections serially or concurrently and merge in link order."""
	if workers == 1 or len(locations) < 2:
		for location in locations:
			try:
				_add_collection(
					collections,
					collection_locations,
					location,
					connection,
				)
			except duckdb.HTTPException as error:
				logger.warning(
					"Skipping inaccessible STAC Collection %s: %s",
					location,
					error,
				)
		return

	with ThreadPoolExecutor(max_workers=workers) as executor:
		futures = [
			executor.submit(_read_collection_independently, location)
			for location in locations
		]
		for location, future in zip(locations, futures, strict=True):
			try:
				collection_id, collection = future.result()
			except duckdb.HTTPException as error:
				logger.warning(
					"Skipping inaccessible STAC Collection %s: %s",
					location,
					error,
				)
				continue
			_store_collection(
				collections,
				collection_locations,
				location,
				collection_id,
				collection,
			)


def _collections_from_catalog(
	catalog: dict[str, Any],
	location: str | Path,
	connection: duckdb.DuckDBPyConnection,
	*,
	recursive: bool = False,
	workers: int = 1,
	href_matches: tuple[str, ...] = (),
	href_excludes: tuple[str, ...] = (),
) -> tuple[dict[str, dict[str, Any]], dict[str, str | Path]]:
	"""Discover direct Collections below a root Catalog.

	Only direct Collection children or Collections directly below each root
	child layer Catalog are visited by default. Recursive mode follows all
	child Catalog links, processing direct Collections before nested Catalogs.
	Href filters apply only to the root Catalog's child hrefs.
	Inaccessible remote children are logged and skipped; accessible malformed
	documents raise an error.
	"""
	if catalog.get("type") != "Catalog":
		raise ValueError(f"STAC document is not a Catalog: {location}")
	collections: dict[str, dict[str, Any]] = {}
	collection_locations: dict[str, str | Path] = {}
	if recursive:
		_collect_catalog_recursively(
			catalog,
			location,
			connection,
			collections,
			collection_locations,
			{str(location)},
			workers,
			href_matches,
			href_excludes,
		)
		if not collections:
			raise ValueError(f"No STAC Collections found below: {location}")
		return collections, collection_locations

	root_children = _child_locations(
		catalog,
		location,
		href_matches=href_matches,
		href_excludes=href_excludes,
	)
	direct_collections = tuple(
		child for child in root_children if _is_collection_location(child)
	)
	if direct_collections:
		logger.info("Found %d direct Collection(s)", len(direct_collections))
		for index, collection_location in enumerate(
			direct_collections,
			start=1,
		):
			logger.info(
				"Collection %d/%d: %s",
				index,
				len(direct_collections),
				collection_location,
			)
		_add_collections(
			collections,
			collection_locations,
			direct_collections,
			connection,
			workers,
		)
	else:
		logger.info("Found %d layer Catalog(s)", len(root_children))
		found_collection_locations: list[str | Path] = []
		for index, layer_location in enumerate(root_children, start=1):
			logger.info(
				"Layer Catalog %d/%d: %s",
				index,
				len(root_children),
				layer_location,
			)
			try:
				layer_catalog = _load_document(layer_location, connection)
			except duckdb.HTTPException as error:
				logger.warning(
					"Skipping inaccessible STAC layer Catalog %s: %s",
					layer_location,
					error,
				)
				continue
			if layer_catalog.get("type") != "Catalog":
				raise ValueError(
					f"Top-level Catalog child is not a Catalog: "
					f"{layer_location}"
				)
			layer_collection_locations = tuple(
				child
				for child in _child_locations(layer_catalog, layer_location)
				if _is_collection_location(child)
			)
			for collection_location in layer_collection_locations:
				logger.info("Collection: %s", collection_location)
			found_collection_locations.extend(layer_collection_locations)
		_add_collections(
			collections,
			collection_locations,
			tuple(found_collection_locations),
			connection,
			workers,
		)
	if not collections:
		raise ValueError(f"No direct STAC Collections found below: {location}")
	return collections, collection_locations


def _collect_catalog_recursively(
	catalog: dict[str, Any],
	location: str | Path,
	connection: duckdb.DuckDBPyConnection,
	collections: dict[str, dict[str, Any]],
	collection_locations: dict[str, str | Path],
	visited_catalogs: set[str],
	workers: int,
	href_matches: tuple[str, ...] = (),
	href_excludes: tuple[str, ...] = (),
) -> None:
	"""Collect direct Collections, then recursively visit child Catalogs."""
	children = _child_locations(
		catalog,
		location,
		href_matches=href_matches,
		href_excludes=href_excludes,
	)
	direct_collections = tuple(
		child for child in children if _is_collection_location(child)
	)
	child_catalogs = tuple(
		child for child in children if not _is_collection_location(child)
	)
	logger.info(
		"Catalog %s has %d direct Collection(s) and %d child Catalog(s)",
		location,
		len(direct_collections),
		len(child_catalogs),
	)
	for collection_location in direct_collections:
		logger.info("Collection: %s", collection_location)
	_add_collections(
		collections,
		collection_locations,
		direct_collections,
		connection,
		workers,
	)
	for catalog_location in child_catalogs:
		catalog_key = str(catalog_location)
		if catalog_key in visited_catalogs:
			logger.warning(
				"Skipping previously visited STAC Catalog %s",
				catalog_location,
			)
			continue
		visited_catalogs.add(catalog_key)
		logger.info("Child Catalog: %s", catalog_location)
		try:
			child_catalog = _load_document(catalog_location, connection)
		except duckdb.HTTPException as error:
			logger.warning(
				"Skipping inaccessible STAC child Catalog %s: %s",
				catalog_location,
				error,
			)
			continue
		if child_catalog.get("type") != "Catalog":
			raise ValueError(
				f"STAC child is not a Catalog: {catalog_location}"
			)
		_collect_catalog_recursively(
			child_catalog,
			catalog_location,
			connection,
			collections,
			collection_locations,
			visited_catalogs,
			workers,
		)


def _bbox_struct(bbox: Any, location: str | Path) -> dict[str, float]:
	"""Validate a four-coordinate bbox and return named numeric coordinates."""
	if not isinstance(bbox, list) or len(bbox) != 4:
		raise ValueError(f"STAC bbox must contain four coordinates: {location}")
	try:
		xmin, ymin, xmax, ymax = (float(value) for value in bbox)
	except (TypeError, ValueError) as error:
		raise ValueError(f"STAC bbox coordinates must be numbers: {location}") from error
	return {"xmin": xmin, "ymin": ymin, "xmax": xmax, "ymax": ymax}


def _bbox_geometry(bbox: dict[str, float]) -> dict[str, Any]:
	"""Build a GeoJSON polygon covering a named bbox."""
	xmin = bbox["xmin"]
	ymin = bbox["ymin"]
	xmax = bbox["xmax"]
	ymax = bbox["ymax"]
	return {
		"type": "Polygon",
		"coordinates": [
			[
				[xmin, ymin],
				[xmax, ymin],
				[xmax, ymax],
				[xmin, ymax],
				[xmin, ymin],
			]
		],
	}


def _is_crs84_bbox(bbox: dict[str, float]) -> bool:
	"""Return whether a bbox is ordered and fits the CRS84 coordinate bounds."""
	return (
		-180 <= bbox["xmin"] <= 180
		and -180 <= bbox["xmax"] <= 180
		and -90 <= bbox["ymin"] <= 90
		and -90 <= bbox["ymax"] <= 90
		and bbox["xmin"] <= bbox["xmax"]
		and bbox["ymin"] <= bbox["ymax"]
	)


def _collection_row(
	collection: dict[str, Any],
	location: str | Path,
) -> dict[str, Any] | None:
	"""Create one Feature row from a Collection, or skip non-CRS84 extents."""
	extent = collection.get("extent")
	if not isinstance(extent, dict):
		raise ValueError(f"STAC Collection extent must be an object: {location}")
	spatial = extent.get("spatial")
	if not isinstance(spatial, dict):
		raise ValueError(f"STAC Collection spatial extent is required: {location}")
	bboxes = spatial.get("bbox")
	if not isinstance(bboxes, list) or not bboxes:
		raise ValueError(f"STAC Collection bbox is required: {location}")
	bbox = _bbox_struct(bboxes[0], location)
	if not _is_crs84_bbox(bbox):
		logger.warning(
			"Skipping Collection row %s because its bbox is not CRS84: %s",
			collection["id"],
			list(bbox.values()),
		)
		return None
	temporal = extent.get("temporal")
	interval = (
		temporal.get("interval", [[]])[0]
		if isinstance(temporal, dict)
		else []
	)
	start_datetime = interval[0] if len(interval) > 0 else None
	end_datetime = interval[1] if len(interval) > 1 else None
	datetime = (
		collection.get("updated")
		or collection.get("created")
		or start_datetime
	)
	row = {
		"type": "Feature",
		"stac_version": collection.get("stac_version"),
		"stac_extensions": collection.get("stac_extensions", []),
		"id": collection["id"],
		"collection": collection["id"],
		"geometry": _bbox_geometry(bbox),
		"bbox": bbox,
		"links": _make_link_hrefs_absolute(collection, location),
		"assets": collection.get("assets", {}),
		"title": collection.get("title"),
		"description": collection.get("description"),
		"license": collection.get("license"),
		"providers": collection.get("providers"),
		"datetime": datetime,
	}
	for name, value in collection.items():
		if ":" not in name:
			continue
		if name in row:
			raise ValueError(
				f"Namespaced STAC Collection attribute collides with "
				f"top-level field '{name}': {location}"
			)
		row[name] = value
	if start_datetime is not None and end_datetime is not None:
		row["start_datetime"] = start_datetime
		row["end_datetime"] = end_datetime
	return row


def _item_row(
	item: dict[str, Any],
	location: str | Path,
	inherited_properties: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
	"""Create one Feature row from an Item, or skip a non-CRS84 bbox."""
	if item.get("type") != "Feature":
		raise ValueError(f"STAC Item type must be 'Feature': {location}")
	item_id = item.get("id")
	if not isinstance(item_id, str) or not item_id:
		raise ValueError(f"STAC Item id must be a non-empty string: {location}")
	bbox = _bbox_struct(item.get("bbox"), location)
	if not _is_crs84_bbox(bbox):
		logger.warning(
			"Skipping Item row %s because its bbox is not CRS84: %s",
			item_id,
			list(bbox.values()),
		)
		return None
	properties = item.get("properties")
	if not isinstance(properties, dict):
		raise ValueError(f"STAC Item properties must be an object: {location}")
	row = {
		"type": "Feature",
		"stac_version": item.get("stac_version"),
		"stac_extensions": item.get("stac_extensions", []),
		"id": item_id,
		"collection": item.get("collection"),
		"geometry": item.get("geometry"),
		"bbox": bbox,
		"links": _make_link_hrefs_absolute(item, location),
		"assets": _make_asset_hrefs_absolute(item, location).get("assets", {}),
	}
	reserved_fields = frozenset(row)
	if inherited_properties is not None:
		row.update(inherited_properties)
	for name, value in properties.items():
		if name in reserved_fields:
			raise ValueError(
				f"STAC Item property collides with top-level field '{name}': "
				f"{location}"
			)
		row[name] = value
	return row


def _inherited_collection_properties(
	collection: dict[str, Any],
) -> dict[str, Any]:
	"""Return Collection fields that can be inherited by Item rows."""
	return {
		name: value
		for name, value in collection.items()
		if ":" in name or name in {"gsd", "created", "updated"}
	}


def _read_item_independently(
	location: str | Path,
	inherited_properties: dict[str, Any],
) -> tuple[dict[str, Any], dict[str, Any] | None]:
	"""Load and convert one Item using a worker-owned connection."""
	item = _load_document_independently(location)
	return item, _item_row(item, location, inherited_properties)


def _rows_for_depth(
	collections: dict[str, dict[str, Any]],
	collection_locations: dict[str, str | Path],
	catalog_depth: str,
	connection: duckdb.DuckDBPyConnection,
	workers: int,
	inherit_collection_fields: bool,
) -> list[dict[str, Any]]:
	"""Build output rows at Collection depth or by following Item links."""
	if catalog_depth == "collection":
		rows: list[dict[str, Any]] = []
		for collection_id, collection in collections.items():
			row = _collection_row(
				collection,
				collection_locations[collection_id],
			)
			if row is not None:
				rows.append(row)
		return rows

	item_sources: list[tuple[str | Path, dict[str, Any]]] = []
	for collection_id, collection in collections.items():
		location = collection_locations[collection_id]
		inherited_properties = (
			_inherited_collection_properties(collection)
			if inherit_collection_fields
			else {}
		)
		collection_item_locations = tuple(
			_resolve_location(location, link["href"])
			for link in collection.get("links", [])
			if isinstance(link, dict)
			and link.get("rel") == "item"
			and isinstance(link.get("href"), str)
		)
		logger.info(
			"Collection %s has %d Item link(s)",
			collection_id,
			len(collection_item_locations),
		)
		item_sources.extend(
			(item_location, inherited_properties)
			for item_location in collection_item_locations
		)

	rows: list[dict[str, Any]] = []
	if workers == 1 or len(item_sources) < 2:
		for item_location, inherited_properties in item_sources:
			try:
				item = _load_document(item_location, connection)
			except duckdb.HTTPException as error:
				logger.warning(
					"Skipping inaccessible STAC Item %s: %s",
					item_location,
					error,
				)
				continue
			row = _item_row(item, item_location, inherited_properties)
			if row is not None:
				rows.append(row)
				logger.info("Added Item %s from %s", item["id"], item_location)
		return rows

	with ThreadPoolExecutor(max_workers=workers) as executor:
		futures = [
			executor.submit(
				_read_item_independently,
				item_location,
				inherited_properties,
			)
			for item_location, inherited_properties in item_sources
		]
		for (item_location, _), future in zip(
			item_sources,
			futures,
			strict=True,
		):
			try:
				item, row = future.result()
			except duckdb.HTTPException as error:
				logger.warning(
					"Skipping inaccessible STAC Item %s: %s",
					item_location,
					error,
				)
				continue
			if row is not None:
				rows.append(row)
				logger.info("Added Item %s from %s", item["id"], item_location)
	return rows


def _sql_string(value: str) -> str:
	"""Quote a string for use as a DuckDB SQL string literal."""
	return "'" + value.replace("'", "''") + "'"


def _quote_identifier(value: str) -> str:
	"""Quote an identifier for use in a DuckDB SQL statement."""
	return '"' + value.replace('"', '""') + '"'


def _asset_struct_type(collections: dict[str, dict[str, Any]]) -> str:
	"""Build the DuckDB STRUCT type needed for the discovered asset names."""
	asset_names = sorted(
		{
			asset_name
			for collection in collections.values()
			for asset_name in (
				collection.get("assets", {})
				if isinstance(collection.get("assets"), dict)
				else {}
			)
		}
	) or ["data"]
	asset_type = (
		"STRUCT(href VARCHAR, title VARCHAR, description VARCHAR, "
		"type VARCHAR, roles VARCHAR[])"
	)
	fields = ", ".join(
		f"{_quote_identifier(asset_name)} {asset_type}"
		for asset_name in asset_names
	)
	return f"STRUCT({fields})"


def create_stac_geoparquet(
	source_location: str | Path,
	output_path: str | Path,
	*,
	overwrite: bool = False,
	catalog_depth: str = "collection",
	recursive_catalogs: bool = False,
	workers: int = 1,
	href_match: str | Sequence[str] | None = None,
	href_exclude: str | Sequence[str] | None = None,
	inherit_collection_fields: bool = False,
) -> Path:
	"""Write STAC Collection-derived or linked Item rows to GeoParquet.

	Args:
		source_location: Local path or HTTP(S) URL for a Collection or root
			Catalog JSON document.
		output_path: Destination Parquet path. A sibling ``.log`` file records
			processing progress and errors.
		overwrite: Replace an existing output file when true. Existing output
			is preserved and ``FileExistsError`` is raised when false.
		catalog_depth: ``"collection"`` writes one row per Collection;
			``"item"`` follows direct Collection ``rel=item`` links.
		recursive_catalogs: Follow child Catalog links recursively, processing
			each Catalog's direct Collections before its child Catalogs.
		workers: Maximum concurrent Collection or Item JSON loads. The default
			of one preserves serial processing.
		href_match: Case-insensitive substring or sequence of required
			substrings for starting Catalog child hrefs. Every term must match.
		href_exclude: Case-insensitive substring or sequence of substrings that
			reject starting Catalog child hrefs when any term matches.
		inherit_collection_fields: At Item depth, copy namespaced Collection
			fields plus ``gsd``, ``created``, and ``updated`` into each row.
			Item properties take precedence.

	Returns:
		The destination path as a ``Path``.

	Raises:
		ValueError: If the source or its required STAC fields are invalid.
		FileExistsError: If output exists and overwrite is false.
		PermissionError: If an existing output cannot be replaced.
	"""
	if catalog_depth not in CATALOG_DEPTHS:
		raise ValueError(
			f"catalog_depth must be one of: {', '.join(CATALOG_DEPTHS)}"
		)
	if workers < 1:
		raise ValueError("workers must be at least 1")
	href_matches = _href_terms(href_match, "href_match")
	href_excludes = _href_terms(href_exclude, "href_exclude")
	output = Path(output_path)
	output.parent.mkdir(parents=True, exist_ok=True)
	log_path = output.with_suffix(".log")
	file_handler = logging.FileHandler(
		log_path,
		mode="w",
		encoding="utf-8",
	)
	file_handler.setFormatter(
		logging.Formatter("%(asctime)s %(levelname)s %(message)s")
	)
	logger.addHandler(file_handler)
	if output.exists() and not overwrite:
		message = (
			f"Output already exists: {output}. "
			"Use --overwrite to delete and replace it."
		)
		logger.error(message)
		logger.removeHandler(file_handler)
		file_handler.close()
		raise FileExistsError(message)
	if output.exists():
		logger.info("Deleting existing output: %s", output)
		try:
			output.unlink()
		except PermissionError:
			message = (
				f"Cannot overwrite output because it is in use: {output}. "
				"Close the application using the file and try again."
			)
			logger.error(message)
			logger.removeHandler(file_handler)
			file_handler.close()
			raise PermissionError(message) from None
	temporary_output = output.with_name(f".{output.name}.tmp")
	rows_path = output.with_name(f".{output.name}.rows.json")
	if temporary_output.exists():
		temporary_output.unlink()
	if rows_path.exists():
		rows_path.unlink()

	connection = duckdb.connect()
	try:
		logger.info("Reading STAC source: %s", source_location)
		if _is_http_url(str(source_location)):
			connection.execute("INSTALL httpfs")
			connection.execute("LOAD httpfs")
		logger.info("Using %d JSON worker(s)", workers)
		if href_matches:
			logger.info(
				"Requiring starting Catalog child href terms: %s",
				href_matches,
			)
		if href_excludes:
			logger.info(
				"Excluding starting Catalog child href terms: %s",
				href_excludes,
			)
		document = _load_document(source_location, connection)
		document_type = document.get("type")
		if document_type == "Collection":
			collection_id = _validate_collection(document, source_location)
			collections = {
				collection_id: _make_asset_hrefs_absolute(
					document,
					source_location,
				)
			}
			collection_locations = {collection_id: source_location}
		elif document_type == "Catalog":
			collections, collection_locations = _collections_from_catalog(
				document,
				source_location,
				connection,
				recursive=recursive_catalogs,
				workers=workers,
				href_matches=href_matches,
				href_excludes=href_excludes,
			)
		else:
			raise ValueError(
				f"STAC document type must be 'Collection' or 'Catalog': "
				f"{source_location}"
			)
		stac_metadata_json = json.dumps(
			{
				"version": STAC_GEOPARQUET_VERSION,
				"collections": collections,
			},
			ensure_ascii=False,
			separators=(",", ":"),
		)
		geo_metadata_json = json.dumps(
			GEOPARQUET_METADATA,
			separators=(",", ":"),
		)
		logger.info(
			"Creating rows at catalog depth '%s'",
			catalog_depth,
		)
		rows = _rows_for_depth(
			collections,
			collection_locations,
			catalog_depth,
			connection,
			workers,
			inherit_collection_fields,
		)
		logger.info(
			"Writing %d row(s) from %d Collection(s) to %s",
			len(rows),
			len(collections),
			output,
		)
		connection.execute("INSTALL spatial")
		connection.execute("LOAD spatial")
		if rows:
			rows_path.write_text(
				"".join(
					json.dumps(row, ensure_ascii=False, separators=(",", ":"))
					+ "\n"
					for row in rows
				),
				encoding="utf-8",
			)
			connection.execute(
				f"""
				CREATE TEMP TABLE stac_items AS
				SELECT
					* EXCLUDE (geometry),
					ST_GeomFromGeoJSON(to_json(geometry)) AS geometry
				FROM read_json_auto(
					{_sql_string(str(rows_path))},
					format = 'newline_delimited',
					union_by_name = true,
					maximum_depth = -1
				)
				"""
			)
		else:
			connection.execute(
				f"""
				CREATE TEMP TABLE stac_items AS
				SELECT
					CAST(NULL AS VARCHAR) AS stac_version,
					CAST([] AS VARCHAR[]) AS stac_extensions,
					CAST(NULL AS VARCHAR) AS id,
					CAST(NULL AS GEOMETRY) AS geometry,
					CAST(
						NULL AS STRUCT(
							xmin DOUBLE,
							ymin DOUBLE,
							xmax DOUBLE,
							ymax DOUBLE
						)
					) AS bbox,
					CAST(
						[] AS STRUCT(
							href VARCHAR,
							rel VARCHAR,
							type VARCHAR,
							title VARCHAR
						)[]
					) AS links,
					CAST(NULL AS {_asset_struct_type(collections)}) AS assets,
					CAST(NULL AS VARCHAR) AS collection
				WHERE FALSE
				"""
			)
		connection.execute(
			f"""
			COPY stac_items TO {_sql_string(str(temporary_output))}
			(
				FORMAT PARQUET,
				COMPRESSION ZSTD,
				KV_METADATA {{
					'geo': {_sql_string(geo_metadata_json)},
					'stac-geoparquet': {_sql_string(stac_metadata_json)}
				}}
			)
			"""
		)
		temporary_output.replace(output)
		logger.info(
			"Created STAC GeoParquet with %d row(s): %s",
			len(rows),
			output,
		)
	finally:
		connection.close()
		if temporary_output.exists():
			temporary_output.unlink()
		if rows_path.exists():
			rows_path.unlink()
		logger.removeHandler(file_handler)
		file_handler.close()

	return output


def _positive_int(value: str) -> int:
	"""Parse a positive command-line integer."""
	try:
		parsed = int(value)
	except ValueError as error:
		raise argparse.ArgumentTypeError("must be an integer") from error
	if parsed < 1:
		raise argparse.ArgumentTypeError("must be at least 1")
	return parsed


def parse_arguments() -> argparse.Namespace:
	"""Parse command-line arguments for the STAC GeoParquet converter."""
	parser = argparse.ArgumentParser(
		description=(
			"Create STAC GeoParquet rows from a Collection JSON or root "
			"Catalog JSON."
		)
	)
	parser.add_argument(
		"source",
		help="Input collection.json/catalog.json path or HTTP(S) URL.",
	)
	parser.add_argument("output", type=Path, help="Output .parquet path.")
	parser.add_argument(
		"--overwrite",
		action="store_true",
		help="Delete and replace the output file if it already exists.",
	)
	parser.add_argument(
		"--catalog-depth",
		choices=CATALOG_DEPTHS,
		default="collection",
		help=(
			"Write one generated row per Collection or follow rel=item links "
			"(default: %(default)s)."
		),
	)
	parser.add_argument(
		"--recursive-catalogs",
		action="store_true",
		help=(
			"Follow child Catalog links recursively after processing direct "
			"Collections."
		),
	)
	parser.add_argument(
		"--href-match",
		action="append",
		metavar="TEXT",
		help=(
			"Require TEXT in starting Catalog child hrefs; repeat to require "
			"all terms (case-insensitive)."
		),
	)
	parser.add_argument(
		"--href-exclude",
		action="append",
		metavar="TEXT",
		help=(
			"Reject starting Catalog child hrefs containing TEXT; repeat to "
			"exclude any matching term (case-insensitive)."
		),
	)
	parser.add_argument(
		"--inherit-collection-fields",
		action="store_true",
		help=(
			"At Item depth, inherit namespaced Collection fields plus gsd, "
			"created, and updated; Item properties take precedence."
		),
	)
	parser.add_argument(
		"--workers",
		type=_positive_int,
		default=1,
		metavar="N",
		help=(
			"Load independent Collection and Item JSON documents with up to "
			"N workers (default: %(default)s)."
		),
	)
	return parser.parse_args()


def main() -> None:
	"""Run the command-line STAC Collection to GeoParquet converter."""
	logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")
	arguments = parse_arguments()
	try:
		output = create_stac_geoparquet(
			arguments.source,
			arguments.output,
			overwrite=arguments.overwrite,
			catalog_depth=arguments.catalog_depth,
			recursive_catalogs=arguments.recursive_catalogs,
			workers=arguments.workers,
			href_match=arguments.href_match,
			href_exclude=arguments.href_exclude,
			inherit_collection_fields=arguments.inherit_collection_fields,
		)
	except (FileExistsError, PermissionError):
		raise SystemExit(1) from None
	print(output)


if __name__ == "__main__":
	main()