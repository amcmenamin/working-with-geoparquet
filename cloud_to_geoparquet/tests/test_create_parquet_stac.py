import json
import time
from pathlib import Path

import duckdb
import pytest
from pyproj import Transformer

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


def test_transforms_non_crs84_collection_bbox_using_asset_proj_code(
	tmp_path: Path,
) -> None:
	collection_path = tmp_path / "collection.json"
	collection = _write_collection(collection_path)
	transformer = Transformer.from_crs(
		"OGC:CRS84",
		"EPSG:2193",
		always_xy=True,
	)
	xmin, ymin = transformer.transform(174.0, -37.0)
	xmax, ymax = transformer.transform(175.0, -36.0)
	collection["extent"] = {
		"spatial": {"bbox": [[xmin, ymin, xmax, ymax]]},
		"temporal": {"interval": [["2026-01-01T00:00:00Z", None]]},
	}
	collection["assets"]["parquet"]["proj:code"] = "EPSG:2193"  # type: ignore[index]
	collection_path.write_text(json.dumps(collection), encoding="utf-8")

	result = stac_module._collection_row(collection, collection_path)

	assert result is not None
	assert result["bbox"]["xmin"] < 174.0
	assert result["bbox"]["ymin"] <= -37.0 + 1e-12
	assert result["bbox"]["xmax"] > 175.0
	assert result["bbox"]["ymax"] > -36.0


def test_transforms_non_crs84_collection_bbox_using_explicit_proj_code(
	tmp_path: Path,
) -> None:
	collection_path = tmp_path / "collection.json"
	collection = _write_collection(collection_path)
	transformer = Transformer.from_crs(
		"OGC:CRS84",
		"EPSG:2193",
		always_xy=True,
	)
	xmin, ymin = transformer.transform(174.0, -37.0)
	xmax, ymax = transformer.transform(175.0, -36.0)
	collection["extent"] = {
		"spatial": {"bbox": [[xmin, ymin, xmax, ymax]]},
		"temporal": {"interval": [["2026-01-01T00:00:00Z", None]]},
	}
	collection_path.write_text(json.dumps(collection), encoding="utf-8")

	result = stac_module._collection_row(
		collection,
		collection_path,
		source_proj_code="EPSG:2193",
	)

	assert result is not None
	assert result["bbox"]["xmin"] < 174.0
	assert result["bbox"]["ymin"] <= -37.0 + 1e-12
	assert result["bbox"]["xmax"] > 175.0
	assert result["bbox"]["ymax"] > -36.0


def test_flattens_namespaced_collection_attributes(
	tmp_path: Path,
) -> None:
	collection_path = tmp_path / "collection.json"
	output_path = tmp_path / "items.parquet"
	collection = _write_collection(collection_path)
	collection["linz:lifecycle"] = "completed"
	collection["linz:region"] = "auckland"
	collection["provider_note"] = "not namespaced"
	collection_path.write_text(json.dumps(collection), encoding="utf-8")

	create_stac_geoparquet(collection_path, output_path)

	with duckdb.connect() as connection:
		assert connection.execute(
			"""
			SELECT "linz:lifecycle", "linz:region"
			FROM read_parquet(?)
			""",
			[str(output_path)],
		).fetchone() == ("completed", "auckland")
		column_names = {
			row[0]
			for row in connection.execute(
				"DESCRIBE SELECT * FROM read_parquet(?)",
				[str(output_path)],
			).fetchall()
		}
	assert "provider_note" not in column_names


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
	assert "Existing output will be replaced" in output_path.with_suffix(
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
	original_replace = Path.replace

	def replace(path: Path, target: Path) -> Path:
		if Path(target) == output_path:
			raise PermissionError(32, "file is being used", str(target))
		return original_replace(path, target)

	monkeypatch.setattr(Path, "replace", replace)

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


def test_href_match_filters_starting_catalog_collection_links(
	tmp_path: Path,
) -> None:
	catalog_path = tmp_path / "catalog.json"
	auckland_folder = tmp_path / "auckland"
	auckland_folder.mkdir()
	catalog_path.write_text(
		json.dumps(
			{
				"type": "Catalog",
				"links": [
					{
						"rel": "child",
						"href": "./auckland/collection.json",
					},
					{
						"rel": "child",
						"href": "./wellington/collection.json",
					},
				],
			}
		),
		encoding="utf-8",
	)
	_write_collection(auckland_folder / "collection.json", "auckland")
	output_path = tmp_path / "items.parquet"

	create_stac_geoparquet(
		catalog_path,
		output_path,
		href_match="AUCKLAND",
	)

	with duckdb.connect() as connection:
		assert connection.execute(
			"SELECT id FROM read_parquet(?)",
			[str(output_path)],
		).fetchall() == [("auckland",)]
	log_content = output_path.with_suffix(".log").read_text(encoding="utf-8")
	assert "Skipping child href that does not match 'AUCKLAND'" in log_content


def test_href_filters_require_all_matches_and_apply_exclusions(
	tmp_path: Path,
) -> None:
	catalog_path = tmp_path / "catalog.json"
	rgb_folder = (
		tmp_path
		/ "west-coast"
		/ "west-coast_snc30003_2002_0.75m"
		/ "rgb"
		/ "2193"
	)
	rgb_folder.mkdir(parents=True)
	catalog_path.write_text(
		json.dumps(
			{
				"type": "Catalog",
				"links": [
					{
						"rel": "child",
						"href": (
							"./west-coast/"
							"west-coast_snc30003_2002_0.75m/"
							"rgbnir/2193/collection.json"
						),
					},
					{
						"rel": "child",
						"href": (
							"./west-coast/"
							"west-coast_snc30003_2002_0.75m/"
							"rgb/2193/collection.json"
						),
					},
					{
						"rel": "child",
						"href": (
							"./west-coast/"
							"west-coast_snc30003_2023_0.3m/"
							"rgb/2193/collection.json"
						),
					},
				],
			}
		),
		encoding="utf-8",
	)
	_write_collection(rgb_folder / "collection.json", "west-coast-rgb")
	output_path = tmp_path / "items.parquet"

	create_stac_geoparquet(
		catalog_path,
		output_path,
		href_match=("west-coast", "2002"),
		href_exclude="rgbnir",
	)

	with duckdb.connect() as connection:
		assert connection.execute(
			"SELECT id FROM read_parquet(?)",
			[str(output_path)],
		).fetchall() == [("west-coast-rgb",)]
	log_content = output_path.with_suffix(".log").read_text(encoding="utf-8")
	assert "matching excluded term 'rgbnir'" in log_content
	assert "does not contain all required terms" in log_content


def test_href_match_does_not_filter_descendant_catalog_links(
	tmp_path: Path,
) -> None:
	root_catalog_path = tmp_path / "catalog.json"
	layer_folder = tmp_path / "nz_topo50_carto_text"
	year_folder = layer_folder / "year=2026"
	collection_folder = year_folder / "latest"
	collection_folder.mkdir(parents=True)
	root_catalog_path.write_text(
		json.dumps(
			{
				"type": "Catalog",
				"links": [
					{
						"rel": "child",
						"href": "./nz_topo50_carto_text/catalog.json",
					},
					{"rel": "child", "href": "./other/catalog.json"},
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
					{"rel": "child", "href": "./year=2026/catalog.json"}
				],
			}
		),
		encoding="utf-8",
	)
	(year_folder / "catalog.json").write_text(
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
	_write_collection(
		collection_folder / "collection.json",
		"nz_topo50_carto_text",
	)
	output_path = tmp_path / "items.parquet"

	create_stac_geoparquet(
		root_catalog_path,
		output_path,
		recursive_catalogs=True,
		href_match="nz_topo50_carto_text",
	)

	with duckdb.connect() as connection:
		assert connection.execute(
			"SELECT id FROM read_parquet(?)",
			[str(output_path)],
		).fetchall() == [("nz_topo50_carto_text",)]


def test_no_collections_error_explains_href_match_removed_all_children(
	tmp_path: Path,
) -> None:
	root_catalog_path = tmp_path / "catalog.json"
	_write_catalog(
		root_catalog_path,
		("./airport/catalog.json", "./relief/catalog.json"),
	)

	with pytest.raises(
		ValueError,
		match=(
			r"--href-match 'latest' removed all 2 child link\(s\) of the "
			r"starting Catalog \(for example: \./airport/catalog\.json"
		),
	):
		create_stac_geoparquet(
			root_catalog_path,
			tmp_path / "items.parquet",
			href_match="latest",
		)


def test_no_collections_error_explains_layer_catalogs_without_collections(
	tmp_path: Path,
) -> None:
	root_catalog_path = tmp_path / "catalog.json"
	_write_catalog(root_catalog_path, ("./airport/catalog.json",))
	(tmp_path / "airport").mkdir()
	_write_catalog(
		tmp_path / "airport" / "catalog.json",
		("./year=2026/catalog.json",),
	)

	with pytest.raises(
		ValueError,
		match=(
			r"none of the 1 child Catalog\(s\) links directly to a "
			r"Collection.*--recursive-catalogs"
		),
	):
		create_stac_geoparquet(root_catalog_path, tmp_path / "items.parquet")


def test_main_reports_value_error_without_traceback(
	monkeypatch: pytest.MonkeyPatch,
	caplog: pytest.LogCaptureFixture,
	tmp_path: Path,
) -> None:
	root_catalog_path = tmp_path / "catalog.json"
	_write_catalog(root_catalog_path, ("./airport/catalog.json",))
	monkeypatch.setattr(
		"sys.argv",
		[
			"create_parquet_stac.py",
			str(root_catalog_path),
			str(tmp_path / "items.parquet"),
			"--href-match",
			"latest",
		],
	)

	with pytest.raises(SystemExit) as exit_info:
		stac_module.main()

	assert exit_info.value.code == 1
	assert "--href-match 'latest' removed all 1 child link(s)" in caplog.text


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


def test_parallel_collection_loading_preserves_link_order(
	tmp_path: Path,
) -> None:
	catalog_path = tmp_path / "catalog.json"
	first_folder = tmp_path / "first"
	second_folder = tmp_path / "second"
	first_folder.mkdir()
	second_folder.mkdir()
	catalog_path.write_text(
		json.dumps(
			{
				"type": "Catalog",
				"links": [
					{"rel": "child", "href": "./second/collection.json"},
					{"rel": "child", "href": "./first/collection.json"},
				],
			}
		),
		encoding="utf-8",
	)
	_write_collection(first_folder / "collection.json", "first")
	_write_collection(second_folder / "collection.json", "second")
	output_path = tmp_path / "items.parquet"

	create_stac_geoparquet(catalog_path, output_path, workers=2)

	with duckdb.connect() as connection:
		assert connection.execute(
			"SELECT id FROM read_parquet(?)",
			[str(output_path)],
		).fetchall() == [("second",), ("first",)]


def test_rejects_non_positive_worker_count(tmp_path: Path) -> None:
	collection_path = tmp_path / "collection.json"
	_write_collection(collection_path)

	with pytest.raises(ValueError, match="workers must be at least 1"):
		create_stac_geoparquet(
			collection_path,
			tmp_path / "items.parquet",
			workers=0,
		)


def test_parse_arguments_accepts_href_match(
	monkeypatch: pytest.MonkeyPatch,
) -> None:
	monkeypatch.setattr(
		"sys.argv",
		[
			"run_create_stac",
			"catalog.json",
			"items.parquet",
			"--href-match",
			"west-coast",
			"--href-match",
			"2002",
			"--href-exclude",
			"rgbnir",
			"--source-proj-code",
			"EPSG:2193",
		],
	)

	arguments = stac_module.parse_arguments()

	assert arguments.href_match == ["west-coast", "2002"]
	assert arguments.href_exclude == ["rgbnir"]
	assert arguments.inherit_collection_fields is True
	assert arguments.source_proj_code == "EPSG:2193"


def test_parse_arguments_disables_inherit_collection_fields(
	monkeypatch: pytest.MonkeyPatch,
) -> None:
	monkeypatch.setattr(
		"sys.argv",
		[
			"run_create_stac",
			"catalog.json",
			"items.parquet",
			"--no-inherit-collection-fields",
		],
	)

	arguments = stac_module.parse_arguments()

	assert arguments.inherit_collection_fields is False


def test_item_depth_follows_item_links_and_flattens_properties(
	tmp_path: Path,
) -> None:
	collection_path = tmp_path / "collection.json"
	item_path = tmp_path / "items" / "airport.json"
	second_item_path = tmp_path / "items" / "airport-2.json"
	item_path.parent.mkdir()
	collection = _write_collection(collection_path)
	collection["linz:lifecycle"] = "completed"
	collection["linz:region"] = "wellington"
	collection["gsd"] = 0.075
	collection["created"] = "2026-01-28T21:21:21Z"
	collection["updated"] = "2026-05-21T23:37:14Z"
	collection["links"] = [
		{
			"rel": "item",
			"href": "./items/airport.json",
			"type": "application/json",
		},
		{
			"rel": "item",
			"href": "./items/airport-2.json",
			"type": "application/json",
		},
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
					"gsd": 0.1,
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
	second_item = json.loads(item_path.read_text(encoding="utf-8"))
	second_item["id"] = "airport-2"
	second_item_path.write_text(json.dumps(second_item), encoding="utf-8")
	output_path = tmp_path / "items.parquet"

	create_stac_geoparquet(
		collection_path,
		output_path,
		catalog_depth="item",
		workers=2,
		inherit_collection_fields=True,
	)

	with duckdb.connect() as connection:
		connection.execute("LOAD spatial")
		assert connection.execute(
			"SELECT id FROM read_parquet(?)",
			[str(output_path)],
		).fetchall() == [("airport-1",), ("airport-2",)]
		assert connection.execute(
			"""
			SELECT
				id,
				collection,
				category,
				"linz:lifecycle",
				"linz:region",
				gsd,
				created = TIMESTAMPTZ '2026-01-28T21:21:21Z',
				updated = TIMESTAMPTZ '2026-05-21T23:37:14Z',
				assets.data.href,
				ST_AsText(geometry)
			FROM read_parquet(?)
			""",
			[str(output_path)],
		).fetchone() == (
			"airport-1",
			"airports",
			"regional",
			"completed",
			"wellington",
			0.1,
			True,
			True,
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


def test_output_has_exactly_one_geo_metadata_key(tmp_path: Path) -> None:
	collection_path = tmp_path / "collection.json"
	output_path = tmp_path / "items.parquet"
	_write_collection(collection_path)

	create_stac_geoparquet(collection_path, output_path)

	with duckdb.connect() as connection:
		keys = [
			bytes(key)
			for (key,) in connection.execute(
				"SELECT key FROM parquet_kv_metadata(?)",
				[str(output_path)],
			).fetchall()
		]
	assert keys.count(b"geo") == 1
	assert keys.count(b"stac-geoparquet") == 1


def test_failed_overwrite_keeps_previous_output(tmp_path: Path) -> None:
	collection_path = tmp_path / "collection.json"
	output_path = tmp_path / "items.parquet"
	output_path.write_bytes(b"previous good output")
	collection_path.write_text(
		json.dumps({"type": "Collection", "id": "broken", "links": []}),
		encoding="utf-8",
	)

	with pytest.raises(ValueError, match="extent"):
		create_stac_geoparquet(collection_path, output_path, overwrite=True)

	assert output_path.read_bytes() == b"previous good output"
	assert not any(path.name.startswith(".items") for path in tmp_path.iterdir())


def test_keeps_collection_bbox_crossing_antimeridian(tmp_path: Path) -> None:
	collection_path = tmp_path / "collection.json"
	collection = _write_collection(collection_path)
	collection["extent"]["spatial"]["bbox"] = [[166.0, -48.0, -176.0, -34.0]]
	collection_path.write_text(json.dumps(collection), encoding="utf-8")
	output_path = tmp_path / "items.parquet"

	create_stac_geoparquet(collection_path, output_path)

	with duckdb.connect() as connection:
		connection.execute("LOAD spatial")
		assert connection.execute(
			"""
			SELECT bbox.xmin, bbox.xmax, ST_GeometryType(geometry)::VARCHAR,
				ST_Contains(geometry, ST_Point(178.0, -40.0)),
				ST_Contains(geometry, ST_Point(-176.5, -44.0)),
				ST_Contains(geometry, ST_Point(0.0, -40.0))
			FROM read_parquet(?)
			""",
			[str(output_path)],
		).fetchone() == (166.0, -176.0, "MULTIPOLYGON", True, True, False)


def test_skips_swapped_bbox_with_reason_and_summary(
	tmp_path: Path,
	caplog: pytest.LogCaptureFixture,
) -> None:
	collection_path = tmp_path / "collection.json"
	collection = _write_collection(collection_path)
	collection["extent"]["spatial"]["bbox"] = [[176.0, -43.6, 176.5, -44.4]]
	collection_path.write_text(json.dumps(collection), encoding="utf-8")
	output_path = tmp_path / "items.parquet"

	create_stac_geoparquet(collection_path, output_path)

	assert (
		"Skipping Collection row airports because its bbox south is greater "
		"than north"
	) in caplog.text
	assert "Skipped 1 Collection row(s)" in caplog.text
	assert "--source-proj-code EPSG:2193" in caplog.text


def _write_item_collection(
	folder: Path,
	collection_id: str,
	item_ids: tuple[str, ...],
) -> Path:
	"""Write a Collection in *folder* that links to one Item per id."""
	folder.mkdir(parents=True, exist_ok=True)
	collection_path = folder / "collection.json"
	collection = _write_collection(collection_path, collection_id)
	collection["links"] = [
		{"rel": "self", "href": "./collection.json"},
		*(
			{"rel": "item", "href": f"./{item_id}.json"}
			for item_id in item_ids
		),
	]
	collection_path.write_text(json.dumps(collection), encoding="utf-8")
	for item_id in item_ids:
		(folder / f"{item_id}.json").write_text(
			json.dumps(
				{
					"type": "Feature",
					"stac_version": "1.0.0",
					"id": item_id,
					"collection": collection_id,
					"geometry": {"type": "Point", "coordinates": [175.0, -41.0]},
					"bbox": [175.0, -41.0, 175.0, -41.0],
					"properties": {"datetime": "2026-01-01T00:00:00Z"},
					"links": [],
					"assets": {"data": {"href": f"./{item_id}.tif"}},
				}
			),
			encoding="utf-8",
		)
	return collection_path


def _write_catalog(path: Path, child_hrefs: tuple[str, ...]) -> None:
	path.parent.mkdir(parents=True, exist_ok=True)
	path.write_text(
		json.dumps(
			{
				"type": "Catalog",
				"id": path.parent.name or "root",
				"links": [{"rel": "child", "href": href} for href in child_hrefs],
			}
		),
		encoding="utf-8",
	)


def test_reports_item_ids_shared_between_collections(
	tmp_path: Path,
	caplog: pytest.LogCaptureFixture,
) -> None:
	_write_item_collection(tmp_path / "a", "survey-a", ("BA31", "BA32"))
	_write_item_collection(tmp_path / "b", "survey-b", ("BA31",))
	_write_catalog(
		tmp_path / "catalog.json",
		("./a/collection.json", "./b/collection.json"),
	)
	output_path = tmp_path / "items.parquet"

	create_stac_geoparquet(
		tmp_path / "catalog.json",
		output_path,
		catalog_depth="item",
	)

	assert "1 Item id(s) are used by more than one Collection" in caplog.text
	assert "occur in more than one row" not in caplog.text
	with duckdb.connect() as connection:
		assert connection.execute(
			"SELECT collection, id FROM read_parquet(?)",
			[str(output_path)],
		).fetchall() == [
			("survey-a", "BA31"),
			("survey-a", "BA32"),
			("survey-b", "BA31"),
		]


def test_collection_metadata_omits_item_links(tmp_path: Path) -> None:
	collection_path = _write_item_collection(
		tmp_path / "survey",
		"survey",
		("tile-1", "tile-2"),
	)
	output_path = tmp_path / "items.parquet"

	create_stac_geoparquet(collection_path, output_path, catalog_depth="item")

	with duckdb.connect() as connection:
		metadata = _metadata(connection, output_path)
	links = json.loads(metadata["stac-geoparquet"])["collections"]["survey"][
		"links"
	]
	assert links == [{"rel": "self", "href": "./collection.json"}]


def test_parallel_recursive_traversal_matches_serial_order(
	tmp_path: Path,
) -> None:
	_write_catalog(
		tmp_path / "catalog.json",
		("./b/catalog.json", "./a/catalog.json"),
	)
	for layer in ("a", "b"):
		_write_catalog(
			tmp_path / layer / "catalog.json",
			("./old/catalog.json", "./latest/collection.json"),
		)
		_write_collection(
			_mkdir(tmp_path / layer / "latest") / "collection.json",
			f"{layer}-latest",
		)
		_write_catalog(
			tmp_path / layer / "old" / "catalog.json",
			("./v1/collection.json", "./v2/collection.json"),
		)
		for version in ("v1", "v2"):
			_write_collection(
				_mkdir(tmp_path / layer / "old" / version) / "collection.json",
				f"{layer}-{version}",
			)

	def ids(workers: int) -> list[str]:
		output_path = tmp_path / f"out-{workers}.parquet"
		create_stac_geoparquet(
			tmp_path / "catalog.json",
			output_path,
			recursive_catalogs=True,
			workers=workers,
		)
		with duckdb.connect() as connection:
			return [
				row[0]
				for row in connection.execute(
					"SELECT id FROM read_parquet(?)",
					[str(output_path)],
				).fetchall()
			]

	expected = ["b-latest", "b-v1", "b-v2", "a-latest", "a-v1", "a-v2"]
	assert ids(1) == expected
	assert ids(4) == expected


def _mkdir(path: Path) -> Path:
	path.mkdir(parents=True, exist_ok=True)
	return path


def test_loader_reuses_one_connection_per_worker_thread() -> None:
	seen: list[int] = []

	def record(location: str | Path, connection: duckdb.DuckDBPyConnection) -> str:
		seen.append(id(connection))
		return str(location)

	with duckdb.connect() as connection:
		loader = stac_module._DocumentLoader(connection, workers=2)
		try:
			locations = [f"doc-{index}" for index in range(20)]
			assert loader.map(record, locations) == locations
		finally:
			loader.close()

	assert 1 <= len(set(seen)) <= 2


def test_loader_retries_network_errors(
	monkeypatch: pytest.MonkeyPatch,
) -> None:
	monkeypatch.setattr(stac_module, "RETRY_DELAYS", (0.0, 0.0))
	attempts: dict[str, int] = {}

	def flaky(location: str | Path, connection: duckdb.DuckDBPyConnection) -> str:
		attempts[str(location)] = attempts.get(str(location), 0) + 1
		if location == "timeout" and attempts["timeout"] < 3:
			raise duckdb.IOException("Could not resolve hostname")
		if location == "missing":
			raise duckdb.HTTPException("HTTP 404 Not Found")
		if location == "down":
			raise duckdb.HTTPException("HTTP 503 Service Unavailable")
		return f"ok {location}"

	with duckdb.connect() as connection:
		loader = stac_module._DocumentLoader(connection, workers=1)
		results = loader.map(flaky, ["timeout", "missing", "down"])

	assert results[0] == "ok timeout"
	assert isinstance(results[1], duckdb.HTTPException)
	assert isinstance(results[2], duckdb.HTTPException)
	assert attempts == {"timeout": 3, "missing": 1, "down": 3}


def test_loader_raises_and_cancels_on_non_network_error() -> None:
	started: list[str] = []

	def load(location: str | Path, connection: duckdb.DuckDBPyConnection) -> str:
		started.append(str(location))
		if location == "doc-0":
			raise ValueError("malformed STAC document")
		time.sleep(0.01)
		return str(location)

	with duckdb.connect() as connection:
		loader = stac_module._DocumentLoader(connection, workers=2)
		try:
			with pytest.raises(ValueError, match="malformed"):
				loader.map(load, [f"doc-{index}" for index in range(500)])
		finally:
			loader.close()

	assert len(started) < 500


def test_skips_item_after_network_error(
	tmp_path: Path,
	monkeypatch: pytest.MonkeyPatch,
	caplog: pytest.LogCaptureFixture,
) -> None:
	monkeypatch.setattr(stac_module, "RETRY_DELAYS", (0.0,))
	collection_path = _write_item_collection(
		tmp_path / "survey",
		"survey",
		("tile-1", "tile-2"),
	)
	original_load_document = stac_module._load_document

	def load_document(
		location: str | Path,
		connection: duckdb.DuckDBPyConnection,
	) -> dict[str, object]:
		if str(location).endswith("tile-1.json"):
			raise duckdb.IOException("Connection reset by peer")
		return original_load_document(location, connection)

	monkeypatch.setattr(stac_module, "_load_document", load_document)
	output_path = tmp_path / "items.parquet"

	create_stac_geoparquet(collection_path, output_path, catalog_depth="item")

	assert "Skipping inaccessible STAC Item" in caplog.text
	with duckdb.connect() as connection:
		assert connection.execute(
			"SELECT id FROM read_parquet(?)",
			[str(output_path)],
		).fetchall() == [("tile-2",)]
