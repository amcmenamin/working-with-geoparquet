import argparse
from pathlib import Path

import duckdb
import pytest

import src.run_extract_geoparquet as run_extract
from src.extract_geoparquet_layer import GeoParquetLayer, ProjectedLayerError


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
