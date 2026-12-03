import json
from pathlib import Path

import duckdb
import pytest

import src.create_parquet_stac as stac_module
from src.create_parquet_stac import create_stac_geoparquet


def _write_collection(
	path: Path,
	collection_id: str = "airports",
) -> dict[str, object]:
	collection: dict[str, object] = {
		"type": "Collection",
		"stac_version": "1.0.0",
		"id": collection_id,
		"description": "Airport data",
		"extent": {
			"spatial": {"bbox": [[170.0, -46.0, 178.0, -35.0]]},
			"temporal": {"interval": [["2026-01-01T00:00:00Z", None]]},
		},
		"license": "CC-BY-4.0",
		"links": [],
		"assets": {
			"parquet": {
				"href": "./airport.parquet",
				"type": "application/vnd.apache.parquet",
				"roles": ["data"],
			}
		},
	}
	path.write_text(json.dumps(collection), encoding="utf-8")
	return collection


def _metadata(connection: duckdb.DuckDBPyConnection, path: Path) -> dict[str, str]:
	return {
		bytes(key).decode("utf-8"): bytes(value).decode("utf-8")
		for key, value in connection.execute(
			"SELECT key, value FROM parquet_kv_metadata(?)",
			[str(path)],
		).fetchall()
	}


def test_creates_collection_row_with_collection_metadata(
	tmp_path: Path,
) -> None:
	collection_path = tmp_path / "collection.json"
	output_path = tmp_path / "items.parquet"
	collection = _write_collection(collection_path)

	result = create_stac_geoparquet(collection_path, output_path)

	assert result == output_path
	with duckdb.connect() as connection:
		connection.execute("LOAD spatial")
		assert connection.execute(
			"SELECT count(*) FROM read_parquet(?)",
			[str(output_path)],
		).fetchone() == (1,)
		schema = {
			name: data_type
			for name, data_type, *_ in connection.execute(
				"DESCRIBE SELECT * FROM read_parquet(?)",
				[str(output_path)],
			).fetchall()
		}
		assert schema["geometry"] == "GEOMETRY('OGC:CRS84')"
		assert schema["bbox"] == (
			"STRUCT(xmin DOUBLE, ymin DOUBLE, xmax DOUBLE, ymax DOUBLE)"
		)
		assert schema["assets"].startswith("STRUCT(parquet STRUCT(href VARCHAR")
		assert connection.execute(
			"""
			SELECT
				id,
				collection,
				bbox.xmin,
				bbox.ymin,
				bbox.xmax,
				bbox.ymax,
				assets.parquet.href,
				ST_AsText(geometry)
			FROM read_parquet(?)
			""",
			[str(output_path)],
		).fetchone() == (
			"airports",
			"airports",
			170.0,
			-46.0,
			178.0,
			-35.0,
			(tmp_path / "airport.parquet").as_uri(),
			"POLYGON ((170 -46, 178 -46, 178 -35, 170 -35, 170 -46))",
		)
		metadata = _metadata(connection, output_path)

	expected_collection = dict(collection)
	expected_collection["assets"] = {
		"parquet": {
			"href": (tmp_path / "airport.parquet").as_uri(),
			"type": "application/vnd.apache.parquet",
			"roles": ["data"],
		}
	}
	assert json.loads(metadata["stac-geoparquet"]) == {
		"version": "1.1.0",
		"collections": {"airports": expected_collection},
	}
	geo_metadata = json.loads(metadata["geo"])
	assert geo_metadata["primary_column"] == "geometry"
	assert geo_metadata["columns"]["geometry"] == {
		"encoding": "WKB",
		"geometry_types": ["Polygon"],
		"bbox": [170.0, -46.0, 178.0, -35.0],
	}


def test_rejects_non_collection_json(tmp_path: Path) -> None:
	collection_path = tmp_path / "collection.json"
	collection_path.write_text(
		json.dumps({"type": "Feature", "id": "not-a-collection"}),
		encoding="utf-8",
	)

	with pytest.raises(
		ValueError,
		match="STAC document type must be 'Collection' or 'Catalog'",
	):
		create_stac_geoparquet(collection_path, tmp_path / "items.parquet")


def test_does_not_replace_existing_output_without_overwrite(
	tmp_path: Path,
) -> None:
	collection_path = tmp_path / "collection.json"
	output_path = tmp_path / "items.parquet"
	_write_collection(collection_path)
	output_path.write_bytes(b"existing")

	with pytest.raises(FileExistsError, match="Output already exists"):
		create_stac_geoparquet(collection_path, output_path)

	assert output_path.read_bytes() == b"existing"
	log_content = output_path.with_suffix(".log").read_text(encoding="utf-8")
	assert "Use --overwrite to delete and replace it" in log_content


def test_overwrite_deletes_and_replaces_existing_output(
	tmp_path: Path,
) -> None:
	collection_path = tmp_path / "collection.json"
	output_path = tmp_path / "items.parquet"
	_write_collection(collection_path)
	output_path.write_bytes(b"existing")

	create_stac_geoparquet(collection_path, output_path, overwrite=True)

	with duckdb.connect() as connection:
		assert connection.execute(
			"SELECT count(*) FROM read_parquet(?)",
			[str(output_path)],
		).fetchone() == (1,)
	assert "Deleting existing output" in output_path.with_suffix(
		".log"
	).read_text(encoding="utf-8")


def test_reports_locked_output_without_traceback_details(
	tmp_path: Path,
	monkeypatch: pytest.MonkeyPatch,
) -> None:
	collection_path = tmp_path / "collection.json"
	output_path = tmp_path / "items.parquet"
	_write_collection(collection_path)
	output_path.write_bytes(b"existing")
	original_unlink = Path.unlink

	def unlink(path: Path, *args: object, **kwargs: object) -> None:
		if path == output_path:
			raise PermissionError(32, "file is being used", str(path))
		original_unlink(path, *args, **kwargs)

	monkeypatch.setattr(Path, "unlink", unlink)

	with pytest.raises(
		PermissionError,
		match="Cannot overwrite output because it is in use",
	):
		create_stac_geoparquet(
			collection_path,
			output_path,
			overwrite=True,
		)

	assert output_path.read_bytes() == b"existing"
	log_content = output_path.with_suffix(".log").read_text(encoding="utf-8")
	assert "Close the application using the file and try again" in log_content
	assert "WinError" not in log_content


def test_discovers_direct_collections_from_layer_catalogs(
	tmp_path: Path,
) -> None:
	top_catalog_path = tmp_path / "catalog.json"
	layer_folder = tmp_path / "airport"
	latest_folder = layer_folder / "latest"
	history_folder = layer_folder / "year=2026"
	latest_folder.mkdir(parents=True)
	history_folder.mkdir()
	top_catalog_path.write_text(
		json.dumps(
			{
				"type": "Catalog",
				"links": [
					{"rel": "child", "href": "./airport/catalog.json"},
					{"rel": "self", "href": "./catalog.json"},
				],
			}
		),
		encoding="utf-8",
	)
	(layer_folder / "catalog.json").write_text(
		json.dumps(
			{
				"type": "Catalog",
				"links": [
					{"rel": "child", "href": "./latest/collection.json"},
					{"rel": "child", "href": "./year=2026/catalog.json"},
				],
			}
		),
		encoding="utf-8",
	)
	collection = _write_collection(latest_folder / "collection.json")
	(history_folder / "catalog.json").write_text(
		json.dumps({"type": "Catalog", "links": []}),
		encoding="utf-8",
	)
	output_path = tmp_path / "items.parquet"

	create_stac_geoparquet(top_catalog_path, output_path)

	with duckdb.connect() as connection:
		metadata = _metadata(connection, output_path)
	stored_collection = json.loads(
		metadata["stac-geoparquet"]
	)["collections"]["airports"]
	assert stored_collection["assets"]["parquet"]["href"] == (
		latest_folder / "airport.parquet"
	).as_uri()
	assert collection["assets"]["parquet"]["href"] == "./airport.parquet"
	log_content = output_path.with_suffix(".log").read_text(encoding="utf-8")
	assert "Layer Catalog 1/1:" in log_content
	assert "Added Collection airports" in log_content
	assert "Created STAC GeoParquet with 1 row(s)" in log_content


def test_recursively_discovers_collections_before_child_catalogs(
	tmp_path: Path,
) -> None:
	top_catalog_path = tmp_path / "catalog.json"
	layer_folder = tmp_path / "airport"
	latest_folder = layer_folder / "latest"
	history_folder = layer_folder / "commit_prefix=a"
	commit_folder = history_folder / "commit=a123"
	latest_folder.mkdir(parents=True)
	commit_folder.mkdir(parents=True)
	top_catalog_path.write_text(
		json.dumps(
			{
				"type": "Catalog",
				"links": [
					{"rel": "child", "href": "./airport/catalog.json"}
				],
			}
		),
		encoding="utf-8",
	)
	(layer_folder / "catalog.json").write_text(
		json.dumps(
			{
				"type": "Catalog",
				"links": [
					{
						"rel": "child",
						"href": "./commit_prefix=a/catalog.json",
					},
					{"rel": "child", "href": "./latest/collection.json"},
				],
			}
		),
		encoding="utf-8",
	)
	_write_collection(latest_folder / "collection.json", "airports-latest")
	(history_folder / "catalog.json").write_text(
		json.dumps(
			{
				"type": "Catalog",
				"links": [
					{
						"rel": "child",
						"href": "./commit=a123/collection.json",
					}
				],
			}
		),
		encoding="utf-8",
	)
	_write_collection(commit_folder / "collection.json", "airports-a123")
	output_path = tmp_path / "items.parquet"

	create_stac_geoparquet(
		top_catalog_path,
		output_path,
		recursive_catalogs=True,
	)

	with duckdb.connect() as connection:
		assert connection.execute(
			"SELECT id FROM read_parquet(?) ORDER BY id",
			[str(output_path)],
		).fetchall() == [("airports-a123",), ("airports-latest",)]
	log_content = output_path.with_suffix(".log").read_text(encoding="utf-8")
	assert log_content.index("Added Collection airports-latest") < (
		log_content.index(f"Child Catalog: {history_folder / 'catalog.json'}")
	)
	assert "Created STAC GeoParquet with 2 row(s)" in log_content


def test_recursive_catalogs_reject_duplicate_collection_ids(
	tmp_path: Path,
) -> None:
	top_catalog_path = tmp_path / "catalog.json"
	latest_folder = tmp_path / "latest"
	history_folder = tmp_path / "history"
	commit_folder = history_folder / "commit"
	latest_folder.mkdir()
	commit_folder.mkdir(parents=True)
	top_catalog_path.write_text(
		json.dumps(
			{
				"type": "Catalog",
				"links": [
					{"rel": "child", "href": "./history/catalog.json"},
					{"rel": "child", "href": "./latest/collection.json"},
				],
			}
		),
		encoding="utf-8",
	)
	(history_folder / "catalog.json").write_text(
		json.dumps(
			{
				"type": "Catalog",
				"links": [
					{"rel": "child", "href": "./commit/collection.json"}
				],
			}
		),
		encoding="utf-8",
	)
	_write_collection(latest_folder / "collection.json")
	_write_collection(commit_folder / "collection.json")

	with pytest.raises(ValueError, match="Duplicate STAC Collection id: airports"):
		create_stac_geoparquet(
			top_catalog_path,
			tmp_path / "items.parquet",
			recursive_catalogs=True,
		)


def test_item_depth_follows_item_links_and_flattens_properties(
	tmp_path: Path,
) -> None:
	collection_path = tmp_path / "collection.json"
	item_path = tmp_path / "items" / "airport.json"
	item_path.parent.mkdir()
	collection = _write_collection(collection_path)
	collection["links"] = [
		{"rel": "item", "href": "./items/airport.json", "type": "application/json"}
	]
	collection_path.write_text(json.dumps(collection), encoding="utf-8")
	item_path.write_text(
		json.dumps(
			{
				"type": "Feature",
				"stac_version": "1.0.0",
				"stac_extensions": [],
				"id": "airport-1",
				"collection": "airports",
				"geometry": {
					"type": "Point",
					"coordinates": [175.0, -41.0],
				},
				"bbox": [175.0, -41.0, 175.0, -41.0],
				"properties": {
					"datetime": "2026-01-01T00:00:00Z",
					"category": "regional",
				},
				"links": [],
				"assets": {
					"data": {
						"href": "./airport.tif",
						"type": "image/tiff",
					}
				},
			}
		),
		encoding="utf-8",
	)
	output_path = tmp_path / "items.parquet"

	create_stac_geoparquet(
		collection_path,
		output_path,
		catalog_depth="item",
	)

	with duckdb.connect() as connection:
		connection.execute("LOAD spatial")
		assert connection.execute(
			"""
			SELECT
				id,
				collection,
				category,
				assets.data.href,
				ST_AsText(geometry)
			FROM read_parquet(?)
			""",
			[str(output_path)],
		).fetchone() == (
			"airport-1",
			"airports",
			"regional",
			(item_path.parent / "airport.tif").as_uri(),
			"POINT (175 -41)",
		)


def test_skips_collection_row_with_non_crs84_bbox(
	tmp_path: Path,
) -> None:
	collection_path = tmp_path / "collection.json"
	collection = _write_collection(collection_path)
	collection["extent"]["spatial"]["bbox"] = [
		[1080000.0, 4740000.0, 2090000.0, 6195000.0]
	]
	collection_path.write_text(json.dumps(collection), encoding="utf-8")
	output_path = tmp_path / "items.parquet"

	create_stac_geoparquet(collection_path, output_path)

	with duckdb.connect() as connection:
		assert connection.execute(
			"SELECT count(*) FROM read_parquet(?)",
			[str(output_path)],
		).fetchone() == (0,)
	log_content = output_path.with_suffix(".log").read_text(encoding="utf-8")
	assert "Skipping Collection row airports because its bbox is not CRS84" in (
		log_content
	)


def test_skips_inaccessible_remote_layer_catalog(
	tmp_path: Path,
	monkeypatch: pytest.MonkeyPatch,
	caplog: pytest.LogCaptureFixture,
) -> None:
	top_catalog_path = tmp_path / "catalog.json"
	layer_folder = tmp_path / "airport"
	latest_folder = layer_folder / "latest"
	latest_folder.mkdir(parents=True)
	top_catalog_path.write_text(
		json.dumps(
			{
				"type": "Catalog",
				"links": [
					{
						"rel": "child",
						"href": "https://example.test/blocked/catalog.json",
					},
					{"rel": "child", "href": "./airport/catalog.json"},
				],
			}
		),
		encoding="utf-8",
	)
	(layer_folder / "catalog.json").write_text(
		json.dumps(
			{
				"type": "Catalog",
				"links": [
					{"rel": "child", "href": "./latest/collection.json"}
				],
			}
		),
		encoding="utf-8",
	)
	_write_collection(latest_folder / "collection.json")
	original_load_document = stac_module._load_document

	def load_document(
		location: str | Path,
		connection: duckdb.DuckDBPyConnection,
	) -> dict[str, object]:
		if str(location).startswith("https://example.test/blocked/"):
			raise duckdb.HTTPException("HTTP 403 Forbidden")
		return original_load_document(location, connection)

	monkeypatch.setattr(stac_module, "_load_document", load_document)
	output_path = tmp_path / "items.parquet"

	create_stac_geoparquet(top_catalog_path, output_path)

	assert output_path.is_file()
	assert "Skipping inaccessible STAC layer Catalog" in caplog.text
