import csv
import json
from pathlib import Path

import pytest

from cloud_to_geoparquet.utils.get_unique_top_catalog_names import (
	get_unique_top_catalog_names,
	load_catalog,
	top_catalog_name,
	write_names_csv,
)


def test_extracts_unique_child_names_in_catalog_order() -> None:
	catalog = {
		"links": [
			{"rel": "self", "href": "https://example.test/catalog.json"},
			{"rel": "root", "href": "./catalog.json"},
			{
				"rel": "child",
				"href": "./auckland/auckland_2024/collection.json",
			},
			{
				"rel": "child",
				"href": "./auckland/auckland_2023/collection.json",
			},
			{
				"rel": "child",
				"href": "./wellington/wellington_2023/collection.json",
			},
		]
	}

	assert get_unique_top_catalog_names(catalog) == (
		"auckland",
		"wellington",
	)


def test_extracts_first_component_from_topographic_href() -> None:
	assert (
		top_catalog_name("./nz_topo50_carto_text/catalog.json")
		== "nz_topo50_carto_text"
	)


def test_loads_local_catalog(tmp_path: Path) -> None:
	catalog_path = tmp_path / "catalog.json"
	catalog_path.write_text(
		json.dumps(
			{
				"links": [
					{"rel": "child", "href": "./auckland/catalog.json"}
				]
			}
		),
		encoding="utf-8",
	)

	assert load_catalog(str(catalog_path))["links"][0]["rel"] == "child"


def test_rejects_child_without_href() -> None:
	with pytest.raises(ValueError, match="has no valid href"):
		get_unique_top_catalog_names({"links": [{"rel": "child"}]})


def test_writes_one_column_csv(tmp_path: Path) -> None:
	output_path = tmp_path / "exports" / "names.csv"

	write_names_csv(("auckland", "wellington"), output_path)

	with output_path.open(newline="", encoding="utf-8") as output_file:
		assert list(csv.reader(output_file)) == [
			["name"],
			["auckland"],
			["wellington"],
		]
