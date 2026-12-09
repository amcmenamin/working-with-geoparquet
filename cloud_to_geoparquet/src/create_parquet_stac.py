"""Create metadata-only STAC GeoParquet from a Collection or root Catalog.

The converter accepts a local path or HTTP(S) URL for a STAC Collection or
root Catalog. Collection-depth output contains one row per valid Collection,
using its CRS84 spatial extent as the row geometry and flattening namespaced
Collection attributes into top-level columns. Item-depth output follows direct
``rel=item`` links from each Collection and flattens Item properties into
top-level columns.

By default, Catalog traversal reads the root's direct Collections and the
Collections directly below each child Catalog. Recursive traversal follows
every child Catalog link. At each level, direct Collections are processed
before child Catalogs.

Collection bboxes that are not CRS84 are transformed from ``source_proj_code``
or from a single ``proj:code`` declared by the Collection's assets. Rows whose
bbox still is not CRS84 are skipped.

Asset and link ``href`` values are resolved to absolute URLs before they are
written. The source Collections are preserved in the ``stac-geoparquet``
Parquet metadata key, while GeoParquet metadata is written under ``geo``.
"""

import argparse
import copy
import json
import logging
import math
import re
import threading
import time
from collections import Counter
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, TypeVar
from urllib.parse import unquote, urljoin, urlsplit

import duckdb
from pyproj import CRS, Transformer
from pyproj.exceptions import CRSError, ProjError


STAC_GEOPARQUET_VERSION = "1.1.0"
CATALOG_DEPTHS = ("collection", "item")
# Delays in seconds before each retry of a document that failed with a
# network error or a retryable HTTP status.
RETRY_DELAYS = (1.0, 3.0)
RETRYABLE_HTTP_STATUSES = frozenset({408, 429, 500, 502, 503, 504})
T = TypeVar("T")
logger = logging.getLogger(__name__)
logger.setLevel(logging.INFO)
# GeoParquet ``geo`` metadata is written by DuckDB Spatial when the geometry
# column is copied to Parquet. It must not also be supplied through
# KV_METADATA, or the file carries two conflicting ``geo`` keys.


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


def _no_collections_error(
	catalog: dict[str, Any],
	location: str | Path,
	*,
	recursive: bool,
	href_matches: tuple[str, ...] = (),
	href_excludes: tuple[str, ...] = (),
	inaccessible_layers: int = 0,
) -> ValueError:
	"""Build the error raised when no Collections are found below a Catalog.

	The message names the most likely reason: no child links, href filters
	that removed every starting child link, or child Catalogs without
	Collection links.
	"""
	child_hrefs = [
		link["href"]
		for link in catalog.get("links", [])
		if isinstance(link, dict)
		and link.get("rel") == "child"
		and isinstance(link.get("href"), str)
	]
	kept_children = sum(
		1
		for href in child_hrefs
		if all(term.casefold() in href.casefold() for term in href_matches)
		and not any(term.casefold() in href.casefold() for term in href_excludes)
	)
	heading = f"No STAC Collections found below: {location}."
	if not child_hrefs:
		return ValueError(f"{heading} Reason: the Catalog has no child links.")

	if (href_matches or href_excludes) and kept_children == 0:
		filters = [f"--href-match '{term}'" for term in href_matches]
		filters += [f"--href-exclude '{term}'" for term in href_excludes]
		examples = ", ".join(child_hrefs[:3])
		return ValueError(
			f"{heading} Reason: {' '.join(filters)} removed all "
			f"{len(child_hrefs)} child link(s) of the starting Catalog "
			f"(for example: {examples}). Href filters are only checked "
			"against the starting Catalog's own child links, not against "
			"links inside the Catalogs below it. Use a term that appears in "
			"those hrefs, or leave the filter out."
		)

	if recursive:
		return ValueError(
			f"{heading} Reason: no Catalog below it links to a Collection "
			"(a child href ending in collection.json)."
		)

	reason = (
		f"{heading} Reason: none of the {kept_children} child Catalog(s) "
		"links directly to a Collection (a child href ending in "
		"collection.json)."
	)
	if inaccessible_layers:
		reason += (
			f" {inaccessible_layers} child Catalog(s) could not be read; "
			"see the warnings above."
		)
	return ValueError(
		f"{reason} Use --recursive-catalogs to search Catalogs nested "
		"further down."
	)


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


def _http_status(error: BaseException) -> int | None:
	"""Return the HTTP status code carried by a DuckDB HTTP error, if any."""
	status = getattr(error, "status_code", None)
	if isinstance(status, int):
		return status
	match = re.search(r"\bHTTP (\d{3})\b", str(error))
	return int(match.group(1)) if match else None


def _is_retryable(error: BaseException) -> bool:
	"""Return whether a failed load may succeed if it is tried again.

	Network failures (DNS, timeouts, resets) and HTTP 429/5xx responses are
	retried. Other HTTP responses such as 403 or 404 are not.
	"""
	if isinstance(error, duckdb.HTTPException):
		return _http_status(error) in RETRYABLE_HTTP_STATUSES
	return isinstance(error, duckdb.IOException)


class _DocumentLoader:
	"""Load STAC documents serially or with a bounded worker pool.

	With one worker every document is read on the caller's connection. With
	more, each worker thread keeps one DuckDB connection for its lifetime
	instead of opening a connection per document. Results are always
	returned in input order so output stays deterministic.

	Network errors are retried with a short backoff. Documents that still
	cannot be read because of an HTTP or network error are returned as
	errors for the caller to log and skip; any other error cancels the
	queued work and is raised.
	"""

	def __init__(self, connection: duckdb.DuckDBPyConnection, workers: int) -> None:
		self.connection = connection
		self.workers = workers
		self._local = threading.local()
		self._connections: list[duckdb.DuckDBPyConnection] = []
		self._lock = threading.Lock()
		self._executor = (
			ThreadPoolExecutor(max_workers=workers) if workers > 1 else None
		)

	def _thread_connection(self, location: str | Path) -> duckdb.DuckDBPyConnection:
		if self._executor is None:
			return self.connection
		connection = getattr(self._local, "connection", None)
		if connection is None:
			connection = duckdb.connect()
			self._local.connection = connection
			self._local.httpfs_loaded = False
			with self._lock:
				self._connections.append(connection)
		if _is_http_url(str(location)) and not self._local.httpfs_loaded:
			connection.execute("INSTALL httpfs")
			connection.execute("LOAD httpfs")
			self._local.httpfs_loaded = True
		return connection

	def _call(
		self,
		function: Callable[[str | Path, duckdb.DuckDBPyConnection], T],
		location: str | Path,
	) -> T:
		attempts = len(RETRY_DELAYS) + 1
		for attempt in range(1, attempts + 1):
			try:
				return function(location, self._thread_connection(location))
			except duckdb.IOException as error:
				if attempt == attempts or not _is_retryable(error):
					raise
				delay = RETRY_DELAYS[attempt - 1]
				logger.warning(
					"Retrying %s in %.1fs after attempt %d/%d failed: %s",
					location,
					delay,
					attempt,
					attempts,
					error,
				)
				time.sleep(delay)
		raise AssertionError("unreachable")

	def map(
		self,
		function: Callable[[str | Path, duckdb.DuckDBPyConnection], T],
		locations: Sequence[str | Path],
	) -> list[T | duckdb.IOException]:
		"""Apply *function* to each location, returning results in order.

		An HTTP or network failure is returned in place of its result.
		"""
		if self._executor is None or len(locations) < 2:
			results: list[T | duckdb.IOException] = []
			for location in locations:
				try:
					results.append(self._call(function, location))
				except duckdb.IOException as error:
					results.append(error)
			return results

		futures = [
			self._executor.submit(self._call, function, location)
			for location in locations
		]
		results = []
		try:
			for future in futures:
				try:
					results.append(future.result())
				except duckdb.IOException as error:
					results.append(error)
		except BaseException:
			for future in futures:
				future.cancel()
			raise
		return results

	def close(self) -> None:
		if self._executor is not None:
			self._executor.shutdown(wait=True, cancel_futures=True)
		for connection in self._connections:
			connection.close()
		self._connections.clear()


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


def _add_collections(
	collections: dict[str, dict[str, Any]],
	collection_locations: dict[str, str | Path],
	locations: tuple[str | Path, ...],
	loader: _DocumentLoader,
) -> None:
	"""Load Collections serially or concurrently and merge in link order."""
	for location, result in zip(
		locations,
		loader.map(_read_collection, locations),
		strict=True,
	):
		if isinstance(result, duckdb.IOException):
			logger.warning(
				"Skipping inaccessible STAC Collection %s: %s",
				location,
				result,
			)
			continue
		collection_id, collection = result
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
	loader: _DocumentLoader,
	*,
	recursive: bool = False,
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
			loader,
			collections,
			collection_locations,
			{str(location)},
			href_matches,
			href_excludes,
		)
		if not collections:
			raise _no_collections_error(
				catalog,
				location,
				recursive=True,
				href_matches=href_matches,
				href_excludes=href_excludes,
			)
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
	inaccessible_layers = 0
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
			loader,
		)
	else:
		logger.info("Found %d layer Catalog(s)", len(root_children))
		found_collection_locations: list[str | Path] = []
		layer_catalogs = loader.map(_load_document, root_children)
		for index, (layer_location, layer_catalog) in enumerate(
			zip(root_children, layer_catalogs, strict=True),
			start=1,
		):
			logger.info(
				"Layer Catalog %d/%d: %s",
				index,
				len(root_children),
				layer_location,
			)
			if isinstance(layer_catalog, duckdb.IOException):
				logger.warning(
					"Skipping inaccessible STAC layer Catalog %s: %s",
					layer_location,
					layer_catalog,
				)
				inaccessible_layers += 1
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
			loader,
		)
	if not collections:
		raise _no_collections_error(
			catalog,
			location,
			recursive=False,
			href_matches=href_matches,
			href_excludes=href_excludes,
			inaccessible_layers=inaccessible_layers,
		)
	return collections, collection_locations


def _collect_catalog_recursively(
	catalog: dict[str, Any],
	location: str | Path,
	loader: _DocumentLoader,
	collections: dict[str, dict[str, Any]],
	collection_locations: dict[str, str | Path],
	visited_catalogs: set[str],
	href_matches: tuple[str, ...] = (),
	href_excludes: tuple[str, ...] = (),
) -> None:
	"""Collect direct Collections, then recursively visit child Catalogs.

	Sibling child Catalogs are loaded together through the worker pool and
	then visited in link order, so output order matches serial traversal.
	"""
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
		loader,
	)
	unvisited_catalogs: list[str | Path] = []
	for catalog_location in child_catalogs:
		catalog_key = str(catalog_location)
		if catalog_key in visited_catalogs:
			logger.warning(
				"Skipping previously visited STAC Catalog %s",
				catalog_location,
			)
			continue
		visited_catalogs.add(catalog_key)
		unvisited_catalogs.append(catalog_location)
	child_documents = loader.map(_load_document, unvisited_catalogs)
	for catalog_location, child_catalog in zip(
		unvisited_catalogs,
		child_documents,
		strict=True,
	):
		logger.info("Child Catalog: %s", catalog_location)
		if isinstance(child_catalog, duckdb.IOException):
			logger.warning(
				"Skipping inaccessible STAC child Catalog %s: %s",
				catalog_location,
				child_catalog,
			)
			continue
		if child_catalog.get("type") != "Catalog":
			raise ValueError(
				f"STAC child is not a Catalog: {catalog_location}"
			)
		_collect_catalog_recursively(
			child_catalog,
			catalog_location,
			loader,
			collections,
			collection_locations,
			visited_catalogs,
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


def _ring(xmin: float, ymin: float, xmax: float, ymax: float) -> list[list[float]]:
	"""Return a closed rectangular GeoJSON ring."""
	return [
		[xmin, ymin],
		[xmax, ymin],
		[xmax, ymax],
		[xmin, ymax],
		[xmin, ymin],
	]


def _bbox_geometry(bbox: dict[str, float]) -> dict[str, Any]:
	"""Build a GeoJSON geometry covering a named bbox.

	A bbox whose west edge is greater than its east edge crosses the
	antimeridian, as allowed by STAC. It is split into two polygons at 180°.
	"""
	xmin = bbox["xmin"]
	ymin = bbox["ymin"]
	xmax = bbox["xmax"]
	ymax = bbox["ymax"]
	if _crosses_antimeridian(bbox):
		return {
			"type": "MultiPolygon",
			"coordinates": [
				[_ring(xmin, ymin, 180.0, ymax)],
				[_ring(-180.0, ymin, xmax, ymax)],
			],
		}
	return {"type": "Polygon", "coordinates": [_ring(xmin, ymin, xmax, ymax)]}


def _crosses_antimeridian(bbox: dict[str, float]) -> bool:
	"""Return whether a CRS84 bbox wraps across 180° longitude."""
	return bbox["xmin"] > bbox["xmax"]


def _crs84_bbox_problem(bbox: dict[str, float]) -> str | None:
	"""Return why a bbox is not a usable CRS84 bbox, or ``None`` if it is."""
	if not (
		-180 <= bbox["xmin"] <= 180
		and -180 <= bbox["xmax"] <= 180
		and -90 <= bbox["ymin"] <= 90
		and -90 <= bbox["ymax"] <= 90
	):
		return "bbox is not CRS84"
	if bbox["ymin"] > bbox["ymax"]:
		return "bbox south is greater than north"
	return None


def _is_crs84_bbox(bbox: dict[str, float]) -> bool:
	"""Return whether a bbox fits CRS84 bounds; west > east crosses 180°."""
	return _crs84_bbox_problem(bbox) is None


def _collection_proj_code(collection: dict[str, Any]) -> str | None:
	"""Return a single projection code declared by the Collection's assets."""
	assets = collection.get("assets")
	if not isinstance(assets, dict):
		return None
	proj_codes = {
		asset["proj:code"]
		for asset in assets.values()
		if isinstance(asset, dict)
		and isinstance(asset.get("proj:code"), str)
		and asset["proj:code"]
	}
	if len(proj_codes) == 1:
		return next(iter(proj_codes))
	if len(proj_codes) > 1:
		logger.warning(
			"Cannot choose a source projection for Collection %s because "
			"its assets declare multiple proj:code values: %s",
			collection.get("id"),
			sorted(proj_codes),
		)
	return None


def _transform_bbox_to_crs84(
	bbox: dict[str, float],
	source_proj_code: str,
) -> dict[str, float]:
	"""Transform all bbox corners from a source CRS into CRS84."""
	transformer = Transformer.from_crs(
		CRS.from_user_input(source_proj_code),
		"OGC:CRS84",
		always_xy=True,
	)
	corners = (
		(bbox["xmin"], bbox["ymin"]),
		(bbox["xmin"], bbox["ymax"]),
		(bbox["xmax"], bbox["ymin"]),
		(bbox["xmax"], bbox["ymax"]),
	)
	transformed = tuple(transformer.transform(x, y) for x, y in corners)
	if not all(
		math.isfinite(value)
		for corner in transformed
		for value in corner
	):
		raise ValueError("projection returned non-finite coordinates")
	longitudes, latitudes = zip(*transformed)
	return {
		"xmin": min(longitudes),
		"ymin": min(latitudes),
		"xmax": max(longitudes),
		"ymax": max(latitudes),
	}


def _collection_row(
	collection: dict[str, Any],
	location: str | Path,
	source_proj_code: str | None = None,
) -> dict[str, Any] | None:
	"""Create one Feature row from a Collection."""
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
	problem = _crs84_bbox_problem(bbox)
	if problem is not None and problem != "bbox is not CRS84":
		logger.warning(
			"Skipping Collection row %s because its %s: %s",
			collection["id"],
			problem,
			list(bbox.values()),
		)
		return None
	if problem is not None:
		proj_code = source_proj_code or _collection_proj_code(collection)
		if proj_code is not None:
			try:
				transformed_bbox = _transform_bbox_to_crs84(bbox, proj_code)
			except (CRSError, ProjError, ValueError) as error:
				logger.warning(
					"Skipping Collection row %s because its bbox could not "
					"be transformed from %s to CRS84: %s",
					collection["id"],
					proj_code,
					error,
				)
				return None
			else:
				if _is_crs84_bbox(transformed_bbox):
					logger.info(
						"Transformed Collection row %s bbox from %s to CRS84",
						collection["id"],
						proj_code,
					)
					bbox = transformed_bbox
				else:
					logger.warning(
						"Skipping Collection row %s because its transformed "
						"bbox is not CRS84: %s",
						collection["id"],
						list(transformed_bbox.values()),
					)
					return None
		else:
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
	problem = _crs84_bbox_problem(bbox)
	if problem is not None:
		logger.warning(
			"Skipping Item row %s because its %s: %s",
			item_id,
			problem,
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


def _rows_for_depth(
	collections: dict[str, dict[str, Any]],
	collection_locations: dict[str, str | Path],
	catalog_depth: str,
	loader: _DocumentLoader,
	inherit_collection_fields: bool,
	source_proj_code: str | None,
) -> tuple[list[dict[str, Any]], int]:
	"""Build output rows at Collection depth or by following Item links.

	Returns the rows and the number of documents skipped because their bbox
	could not be written as CRS84 geometry.
	"""
	skipped = 0
	rows: list[dict[str, Any]] = []
	if catalog_depth == "collection":
		for collection_id, collection in collections.items():
			row = _collection_row(
				collection,
				collection_locations[collection_id],
				source_proj_code,
			)
			if row is None:
				skipped += 1
			else:
				rows.append(row)
		return rows, skipped

	item_locations: list[str | Path] = []
	item_inherited: list[dict[str, Any]] = []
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
		item_locations.extend(collection_item_locations)
		item_inherited.extend(
			inherited_properties for _ in collection_item_locations
		)

	items = loader.map(_load_document, item_locations)
	for item_location, inherited_properties, item in zip(
		item_locations,
		item_inherited,
		items,
		strict=True,
	):
		if isinstance(item, duckdb.IOException):
			logger.warning(
				"Skipping inaccessible STAC Item %s: %s",
				item_location,
				item,
			)
			continue
		row = _item_row(item, item_location, inherited_properties)
		if row is None:
			skipped += 1
		else:
			rows.append(row)
			logger.info("Added Item %s from %s", item["id"], item_location)
	return rows, skipped


def _collection_metadata(collection: dict[str, Any]) -> dict[str, Any]:
	"""Return a Collection for file metadata without its ``rel=item`` links.

	Imagery Collections can link to tens of thousands of Items. Those links
	are already represented by the Item rows, and keeping them would make the
	Parquet footer, which every reader loads, many megabytes in size.
	"""
	links = collection.get("links")
	if not isinstance(links, list):
		return collection
	metadata = dict(collection)
	metadata["links"] = [
		link
		for link in links
		if not (isinstance(link, dict) and link.get("rel") == "item")
	]
	return metadata


def _log_duplicate_item_ids(rows: list[dict[str, Any]]) -> None:
	"""Report Item ids that do not identify a single row on their own."""
	pair_counts = Counter((row.get("collection"), row["id"]) for row in rows)
	duplicate_pairs = sum(1 for count in pair_counts.values() if count > 1)
	if duplicate_pairs:
		logger.warning(
			"%d (collection, id) pair(s) occur in more than one row",
			duplicate_pairs,
		)
	id_counts = Counter(row["id"] for row in rows)
	shared_ids = sum(1 for count in id_counts.values() if count > 1)
	if shared_ids:
		logger.info(
			"%d Item id(s) are used by more than one Collection; identify "
			"rows by (collection, id), not id alone",
			shared_ids,
		)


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
	inherit_collection_fields: bool = True,
	source_proj_code: str | None = None,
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
			fields plus ``gsd``, ``created``, and ``updated`` into each row
			(default: True). Item properties take precedence.
		source_proj_code: Optional CRS for non-CRS84 Collection bboxes. When
			omitted, a single ``proj:code`` declared by the Collection's
			assets is used when available.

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
	if source_proj_code is not None:
		CRS.from_user_input(source_proj_code)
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
		# The existing file is only replaced once the new output has been
		# written, so a failed run leaves the previous output intact.
		logger.info("Existing output will be replaced: %s", output)
	temporary_output = output.with_name(f".{output.name}.tmp")
	rows_path = output.with_name(f".{output.name}.rows.json")
	if temporary_output.exists():
		temporary_output.unlink()
	if rows_path.exists():
		rows_path.unlink()

	connection = duckdb.connect()
	loader = _DocumentLoader(connection, workers)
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
				loader,
				recursive=recursive_catalogs,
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
				"collections": {
					collection_id: _collection_metadata(collection)
					for collection_id, collection in collections.items()
				},
			},
			ensure_ascii=False,
			separators=(",", ":"),
		)
		logger.info(
			"Creating rows at catalog depth '%s'",
			catalog_depth,
		)
		rows, skipped_rows = _rows_for_depth(
			collections,
			collection_locations,
			catalog_depth,
			loader,
			inherit_collection_fields,
			source_proj_code,
		)
		if skipped_rows:
			hint = (
				" Collections with projected bboxes (for example NZTM "
				"metres) can be kept with --source-proj-code EPSG:2193."
				if catalog_depth == "collection" and source_proj_code is None
				else ""
			)
			logger.warning(
				"Skipped %d %s row(s) whose bbox could not be written as "
				"CRS84 geometry; see %s for each one.%s",
				skipped_rows,
				"Collection" if catalog_depth == "collection" else "Item",
				log_path,
				hint,
			)
		if catalog_depth == "item":
			_log_duplicate_item_ids(rows)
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
					'stac-geoparquet': {_sql_string(stac_metadata_json)}
				}}
			)
			"""
		)
		try:
			temporary_output.replace(output)
		except PermissionError:
			message = (
				f"Cannot overwrite output because it is in use: {output}. "
				"Close the application using the file and try again."
			)
			logger.error(message)
			raise PermissionError(message) from None
		logger.info(
			"Created STAC GeoParquet with %d row(s): %s",
			len(rows),
			output,
		)
	finally:
		loader.close()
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
		"--source-proj-code",
		metavar="CRS",
		help=(
			"CRS for non-CRS84 Collection bboxes, such as EPSG:2193. "
			"When omitted, use a single asset proj:code when available."
		),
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
		"--no-inherit-collection-fields",
		action="store_false",
		dest="inherit_collection_fields",
		help=(
			"At Item depth, do not inherit Collection fields. "
			"By default, namespaced Collection fields plus gsd, created, "
			"and updated are inherited; Item properties take precedence."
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
			source_proj_code=arguments.source_proj_code,
		)
	except (FileExistsError, PermissionError):
		raise SystemExit(1) from None
	except ValueError as error:
		logger.error("%s", error)
		raise SystemExit(1) from None
	print(output)


if __name__ == "__main__":
	main()