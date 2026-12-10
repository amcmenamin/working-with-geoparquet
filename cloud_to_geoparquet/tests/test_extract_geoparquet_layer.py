import argparse
import json
from pathlib import Path

import duckdb
import pytest

import src.run_extract_geoparquet as run_extract
from src.extract_geoparquet_layer import (
	GeoParquetLayer,
	ProjectedLayerError,
	finalize_geoparquet,
)


def _write_layer(path: Path) -> None:
	"""Write a small GeoParquet-style layer with a bbox covering column."""
	with duckdb.connect() as connection:
		connection.execute("INSTALL spatial")
		connection.execute("LOAD spatial")
		connection.execute(
			"""
			COPY (
				SELECT
					name,
					kind,
					ST_Point(x, y) AS geometry,
					{'xmin': x, 'ymin': y, 'xmax': x, 'ymax': y} AS bbox
				FROM (VALUES
					('what?', 'a', 175.0, -41.0),
					('what?', 'b', 175.1, -41.1),
					('plain', 'b', 175.2, -41.2),
					(NULL, 'c', 175.3, -41.3)
				) AS rows(name, kind, x, y)
			) TO ? (FORMAT PARQUET)
			""",
			[str(path)],
		)


def _layer(path: Path, query: tuple[tuple[str, object], ...]) -> GeoParquetLayer:
	return GeoParquetLayer(
		"",
		"points",
		bbox=(174.0, -42.0, 176.0, -40.0),
		parquet_url=str(path),
		query=query,
	)


def test_query_values_containing_question_marks_are_matched_literally(
	tmp_path: Path,
) -> None:
	path = tmp_path / "points.parquet"
	_write_layer(path)
	layer = _layer(path, (("name", "what?"), ("kind", "b")))

	rows = layer.query_bbox()

	assert [(row[0], row[1]) for row in rows] == [("what?", "b")]


def test_query_all_does_not_apply_a_spatial_filter(tmp_path: Path) -> None:
	path = tmp_path / "points.parquet"
	_write_layer(path)
	layer = GeoParquetLayer(
		"",
		"points",
		bbox=None,
		parquet_url=str(path),
	)

	select_query = layer.build_select_query(None)

	assert "ST_MakeEnvelope" not in select_query
	assert len(layer.query_all()) == 4


def test_parquet_url_containing_question_mark_is_quoted_once() -> None:
	layer = GeoParquetLayer(
		"",
		"roads",
		bbox=(170.0, -46.0, 171.0, -45.0),
		parquet_url="https://example.test/roads.parquet?sig=a'b",
		query=(("class", "primary"),),
	)

	select_query = layer.build_select_query([layer.bbox])

	assert (
		"read_parquet('https://example.test/roads.parquet?sig=a''b')"
		in select_query
	)
	assert "ST_MakeEnvelope(170.0, -46.0, 171.0, -45.0)" in select_query
	assert select_query.endswith("AND class = 'primary'")


def test_none_query_value_filters_with_is_null(tmp_path: Path) -> None:
	path = tmp_path / "points.parquet"
	_write_layer(path)
	layer = _layer(path, (("name", None),))

	assert "AND name IS NULL" in layer.build_select_query([layer.bbox])
	assert [row[1] for row in layer.query_bbox()] == ["c"]


def test_boolean_and_numeric_query_values_use_sql_literals() -> None:
	layer = GeoParquetLayer(
		"",
		"roads",
		parquet_url="roads.parquet",
		query=(("open", True), ("lanes", 2), ("speed", 50.5)),
	)

	select_query = layer.build_select_query([layer.bbox])

	assert "AND open = TRUE AND lanes = 2 AND speed = 50.5" in select_query


def test_unsupported_query_value_type_is_rejected() -> None:
	layer = GeoParquetLayer(
		"",
		"roads",
		parquet_url="roads.parquet",
		query=(("class", [1, 2]),),
	)

	with pytest.raises(ValueError, match="query value must be"):
		layer.build_select_query([layer.bbox])


def test_parse_query_rejects_unsupported_literal_types() -> None:
	assert run_extract.parse_query("name=what?") == ("name", "what?")
	assert run_extract.parse_query("lanes=2") == ("lanes", 2)
	assert run_extract.parse_query("name=None") == ("name", None)
	with pytest.raises(argparse.ArgumentTypeError, match="query value"):
		run_extract.parse_query("lanes=[1, 2]")


def test_failed_export_keeps_existing_output(tmp_path: Path) -> None:
	layer = GeoParquetLayer(
		"",
		"points",
		bbox=(174.0, -42.0, 176.0, -40.0),
		export_folder=tmp_path,
		url_data_path="local",
		parquet_url=str(tmp_path / "missing.parquet"),
	)
	layer.output_path.parent.mkdir(parents=True)
	layer.output_path.write_bytes(b"previous export")

	with pytest.raises(duckdb.Error):
		layer.export_bbox()

	assert layer.output_path.read_bytes() == b"previous export"
	assert sorted(path.name for path in layer.output_path.parent.iterdir()) == [
		"points.parquet"
	]


def test_export_replaces_existing_output(tmp_path: Path) -> None:
	source_path = tmp_path / "source.parquet"
	_write_layer(source_path)
	layer = GeoParquetLayer(
		"",
		"points",
		bbox=(174.0, -42.0, 176.0, -40.0),
		export_folder=tmp_path,
		url_data_path="local",
		parquet_url=str(source_path),
	)
	layer.output_path.parent.mkdir(parents=True)
	layer.output_path.write_bytes(b"previous export")

	output_path, _ = layer.export_bbox()

	with duckdb.connect() as connection:
		assert connection.execute(
			"SELECT count(*) FROM read_parquet(?)",
			[str(output_path)],
		).fetchone() == (4,)


def _write_projected_layer(path: Path) -> None:
	"""Write NZTM-style metre coordinates, as used by nz_topo50_grid."""
	with duckdb.connect() as connection:
		connection.execute("INSTALL spatial")
		connection.execute("LOAD spatial")
		connection.execute(
			"""
			COPY (
				SELECT
					ST_Point(x, y) AS geometry,
					{'xmin': x, 'ymin': y, 'xmax': x, 'ymax': y} AS bbox
				FROM (VALUES (1080000.0, 4740000.0), (2090000.0, 6195000.0))
					AS rows(x, y)
			) TO ? (FORMAT PARQUET)
			""",
			[str(path)],
		)


def test_bbox_filter_on_projected_layer_is_rejected(tmp_path: Path) -> None:
	source_path = tmp_path / "projected.parquet"
	_write_projected_layer(source_path)
	layer = GeoParquetLayer(
		"",
		"grid",
		bbox="NZ_MAINLAND",
		export_folder=tmp_path,
		url_data_path="local",
		parquet_url=str(source_path),
	)

	with pytest.raises(ProjectedLayerError, match="projected coordinates"):
		layer.query_bbox()
	with pytest.raises(ProjectedLayerError, match="projected coordinates"):
		layer.export_bbox()
	assert not layer.output_path.exists()


def test_projected_layer_exports_without_bbox(tmp_path: Path) -> None:
	source_path = tmp_path / "projected.parquet"
	_write_projected_layer(source_path)
	layer = GeoParquetLayer(
		"",
		"grid",
		bbox=None,
		export_folder=tmp_path,
		url_data_path="local",
		parquet_url=str(source_path),
	)

	output_path, _ = layer.export_bbox()

	with duckdb.connect() as connection:
		assert connection.execute(
			"SELECT count(*) FROM read_parquet(?)", [str(output_path)]
		).fetchone() == (2,)


def test_geographic_layer_passes_projection_check(tmp_path: Path) -> None:
	source_path = tmp_path / "points.parquet"
	_write_layer(source_path)

	_layer(source_path, ()).check_geographic_source()


def _write_points(path: Path, points: tuple[tuple[float, float], ...]) -> None:
	"""Write lon/lat points with a bbox column; DuckDB writes the 'geo' key."""
	values = ", ".join(f"({x}, {y})" for x, y in points)
	with duckdb.connect() as connection:
		connection.execute("INSTALL spatial")
		connection.execute("LOAD spatial")
		connection.execute(
			f"""
			COPY (
				SELECT
					ST_Point(x, y) AS geometry,
					{{'xmin': x, 'ymin': y, 'xmax': x, 'ymax': y}} AS bbox
				FROM (VALUES {values}) AS rows(x, y)
			) TO ? (FORMAT PARQUET)
			""",
			[str(path)],
		)


def _geo_bbox(path: Path) -> list[float]:
	with duckdb.connect() as connection:
		rows = connection.execute(
			"""
			SELECT decode(value) FROM parquet_kv_metadata(?)
			WHERE decode(key) = 'geo'
			""",
			[str(path)],
		).fetchall()
	assert len(rows) == 1, "expected exactly one 'geo' key"
	metadata = json.loads(rows[0][0])
	return metadata["columns"]["geometry"]["bbox"]


# Mainland New Zealand plus the Chatham Islands, east of 180 degrees.
CHATHAMS_POINTS = ((172.0, -41.0), (174.0, -43.0), (-176.5, -44.0))


def _export(
	tmp_path: Path,
	points: tuple[tuple[float, float], ...],
	antimeridian_bbox: bool,
	geoparquet_version: str = "1.1",
) -> GeoParquetLayer:
	source_path = tmp_path / "source.parquet"
	_write_points(source_path, points)
	layer = GeoParquetLayer(
		"",
		"points",
		bbox=None,
		export_folder=tmp_path,
		url_data_path="local",
		parquet_url=str(source_path),
		antimeridian_bbox=antimeridian_bbox,
		geoparquet_version=geoparquet_version,
	)
	layer.export_bbox()
	return layer


def test_antimeridian_bbox_is_written_when_requested(tmp_path: Path) -> None:
	layer = _export(tmp_path, CHATHAMS_POINTS, antimeridian_bbox=True)

	assert layer.written_antimeridian_bbox == (172.0, -44.0, -176.5, -41.0)
	assert _geo_bbox(layer.output_path) == [172.0, -44.0, -176.5, -41.0]
	with duckdb.connect() as connection:
		connection.execute("LOAD spatial")
		assert connection.execute(
			"SELECT count(*), min(bbox.xmin), max(bbox.xmax) FROM read_parquet(?)",
			[str(layer.output_path)],
		).fetchone() == (3, -176.5, 174.0)
		assert connection.execute(
			"SELECT type, logical_type FROM parquet_schema(?) WHERE name = 'geometry'",
			[str(layer.output_path)],
		).fetchone() == ("BYTE_ARRAY", None)
	assert sorted(path.name for path in layer.output_path.parent.iterdir()) == [
		"points.parquet"
	]


def test_antimeridian_bbox_is_not_written_by_default(tmp_path: Path) -> None:
	layer = _export(tmp_path, CHATHAMS_POINTS, antimeridian_bbox=False)

	assert layer.written_antimeridian_bbox is None
	assert _geo_bbox(layer.output_path) == [-176.5, -44.0, 174.0, -41.0]


def test_antimeridian_bbox_leaves_data_that_does_not_wrap(tmp_path: Path) -> None:
	points = ((172.0, -41.0), (174.0, -43.0))
	layer = _export(tmp_path, points, antimeridian_bbox=True)

	assert layer.written_antimeridian_bbox is None
	assert _geo_bbox(layer.output_path) == [172.0, -43.0, 174.0, -41.0]


def test_antimeridian_bbox_is_written_to_split_geometry_files(tmp_path: Path) -> None:
	layer = _export(tmp_path, CHATHAMS_POINTS, antimeridian_bbox=True)

	(split_path,) = layer.split_geometry_types()

	assert split_path.name == "points_point.parquet"
	assert _geo_bbox(split_path) == [172.0, -44.0, -176.5, -41.0]


def _geo_metadata(path: Path) -> dict:
	with duckdb.connect() as connection:
		connection.execute("SET enable_geoparquet_conversion = false")
		rows = connection.execute(
			"SELECT decode(value) FROM parquet_kv_metadata(?) WHERE decode(key) = 'geo'",
			[str(path)],
		).fetchall()
	assert len(rows) == 1, "expected exactly one 'geo' key"
	return json.loads(rows[0][0])


def _geometry_layout(path: Path) -> tuple[str, int, bool]:
	"""Return the geometry logical type, row groups with geo stats, bbox column."""
	with duckdb.connect() as connection:
		logical_type = connection.execute(
			"SELECT logical_type FROM parquet_schema(?) WHERE name = 'geometry'",
			[str(path)],
		).fetchone()[0]
		geo_stats = connection.execute(
			"""
			SELECT count(*) FROM parquet_metadata(?)
			WHERE path_in_schema = 'geometry' AND geo_bbox IS NOT NULL
			""",
			[str(path)],
		).fetchone()[0]
		bbox_column = connection.execute(
			"SELECT count(*) FROM parquet_schema(?) WHERE name = 'bbox'",
			[str(path)],
		).fetchone()[0]
	return str(logical_type), geo_stats, bool(bbox_column)


def test_geoparquet_1_0_export_is_duckdb_output(tmp_path: Path) -> None:
	layer = _export(tmp_path, CHATHAMS_POINTS, False, geoparquet_version="1.0")

	metadata = _geo_metadata(layer.output_path)
	assert metadata["version"] == "1.0.0"
	assert "covering" not in metadata["columns"]["geometry"]


def test_default_export_is_geoparquet_1_1_with_covering(tmp_path: Path) -> None:
	layer = _export(tmp_path, CHATHAMS_POINTS, False)

	column = _geo_metadata(layer.output_path)["columns"]["geometry"]
	assert layer.geoparquet_version == "1.1"
	assert _geo_metadata(layer.output_path)["version"] == "1.1.0"
	assert column["covering"] == {
		"bbox": {key: ["bbox", key] for key in ("xmin", "ymin", "xmax", "ymax")}
	}
	assert column["bbox"] == [-176.5, -44.0, 174.0, -41.0]
	assert _geometry_layout(layer.output_path) == ("None", 0, True)


def test_geoparquet_1_1_carries_orientation_and_edges_from_source(
	tmp_path: Path,
) -> None:
	path = tmp_path / "points.parquet"
	_write_points(path, CHATHAMS_POINTS)

	finalize_geoparquet(
		path,
		"1.1",
		source_column={"orientation": "counterclockwise", "edges": "planar", "x": 1},
	)

	column = _geo_metadata(path)["columns"]["geometry"]
	assert column["orientation"] == "counterclockwise"
	assert column["edges"] == "planar"
	assert "x" not in column


def test_geoparquet_1_1_without_bbox_column_has_no_covering(tmp_path: Path) -> None:
	path = tmp_path / "points.parquet"
	with duckdb.connect() as connection:
		connection.execute("INSTALL spatial")
		connection.execute("LOAD spatial")
		connection.execute(
			"COPY (SELECT ST_Point(174, -41) AS geometry) TO ? (FORMAT PARQUET)",
			[str(path)],
		)

	finalize_geoparquet(path, "1.1")

	metadata = _geo_metadata(path)
	assert metadata["version"] == "1.1.0"
	assert "covering" not in metadata["columns"]["geometry"]


def test_geoparquet_2_0_export_keeps_bbox_column_and_native_statistics(
	tmp_path: Path,
) -> None:
	layer = _export(tmp_path, CHATHAMS_POINTS, False, geoparquet_version="2.0")

	assert _geo_metadata(layer.output_path)["version"] == "2.0.0"
	logical_type, geo_stats, bbox_column = _geometry_layout(layer.output_path)
	assert logical_type.startswith("GeometryType")
	assert geo_stats == 1
	assert bbox_column


def test_geoparquet_2_0_antimeridian_bbox_keeps_native_geometry(
	tmp_path: Path,
) -> None:
	layer = _export(tmp_path, CHATHAMS_POINTS, True, geoparquet_version="2.0")

	metadata = _geo_metadata(layer.output_path)
	assert metadata["version"] == "2.0.0"
	assert metadata["columns"]["geometry"]["bbox"] == [172.0, -44.0, -176.5, -41.0]
	logical_type, geo_stats, _ = _geometry_layout(layer.output_path)
	assert logical_type.startswith("GeometryType")
	assert geo_stats == 1


def test_split_geometry_files_use_the_layer_geoparquet_version(
	tmp_path: Path,
) -> None:
	layer = _export(tmp_path, CHATHAMS_POINTS, False)

	(split_path,) = layer.split_geometry_types()

	metadata = _geo_metadata(split_path)
	assert metadata["version"] == "1.1.0"
	assert "covering" in metadata["columns"]["geometry"]


def test_unknown_geoparquet_version_is_rejected() -> None:
	with pytest.raises(ValueError, match="geoparquet_version"):
		GeoParquetLayer("", "points", geoparquet_version="1.2")


@pytest.mark.parametrize(
	("value", "expected"),
	[
		('"forty:cell"=59G', ("forty:cell", "59G")),
		("forty:cell=59G", ("forty:cell", "59G")),
		('"linz:region" = auckland', ("linz:region", "auckland")),
		('"a=b"=1', ("a=b", 1)),
		("year=2025", ("year", 2025)),
	],
)
def test_parse_query_accepts_quoted_and_colon_column_names(
	value: str,
	expected: tuple[str, object],
) -> None:
	assert run_extract.parse_query(value) == expected


@pytest.mark.parametrize("value", ['"forty:cell=59G', '"forty:cell" 59G', '""=1'])
def test_parse_query_rejects_malformed_quoted_names(value: str) -> None:
	with pytest.raises(argparse.ArgumentTypeError):
		run_extract.parse_query(value)


def test_query_quotes_column_names_that_need_it() -> None:
	layer = GeoParquetLayer(
		"",
		"items",
		parquet_url="items.parquet",
		query=(("forty:cell", "59G"), ("year", 2025), ('x" OR 1=1 --', None)),
	)

	select_query = layer.build_select_query(None)

	assert select_query.endswith(
		' WHERE "forty:cell" = \'59G\' AND year = 2025 '
		'AND "x"" OR 1=1 --" IS NULL'
	)


def test_query_filters_on_a_column_name_with_a_colon(tmp_path: Path) -> None:
	path = tmp_path / "items.parquet"
	with duckdb.connect() as connection:
		connection.execute(
			"""
			COPY (
				SELECT * FROM (VALUES ('59G', 1), ('58G', 2), ('59G', 3))
				AS rows("forty:cell", id)
			) TO ? (FORMAT PARQUET)
			""",
			[str(path)],
		)
	layer = GeoParquetLayer(
		"",
		"items",
		parquet_url=str(path),
		query=(run_extract.parse_query("forty:cell=59G"),),
	)

	with duckdb.connect() as connection:
		rows = connection.execute(
			f"SELECT id FROM ({layer.build_select_query(None)}) ORDER BY id"
		).fetchall()

	assert rows == [(1,), (3,)]


@pytest.mark.parametrize("field", ["", "  ", "bad\nname"])
def test_query_field_must_be_a_column_name(field: str) -> None:
	with pytest.raises(ValueError, match="query field must be a column name"):
		GeoParquetLayer("", "items", parquet_url="items.parquet", query=((field, 1),))
