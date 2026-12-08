import json
from pathlib import Path

import duckdb
import pytest
from pyproj import CRS

import utils.check_geoparquet_files as checker
from utils.check_geoparquet_files import (
	ERROR,
	MISMATCH,
	OK,
	WARN,
	check_file,
	main,
)

EPSG_4167 = CRS.from_epsg(4167).to_json_dict()
EPSG_2193 = CRS.from_epsg(2193).to_json_dict()
NZTM_POINTS = ((1500000.0, 5000000.0), (1600000.0, 5200000.0))
LON_LAT_POINTS = ((174.0, -41.0), (175.0, -40.0))
COVERING = {
	"bbox": {
		"xmin": ["bbox", "xmin"],
		"ymin": ["bbox", "ymin"],
		"xmax": ["bbox", "xmax"],
		"ymax": ["bbox", "ymax"],
	}
}

Box = tuple[float, float, float, float]


def _points(points: tuple[tuple[float, float], ...]) -> list[str]:
	return [f"POINT ({x} {y})" for x, y in points]


def _write_wkt(
	path: Path,
	wkts: list[str | None],
	column_metadata: dict[str, object] | None,
	covering: list[Box] | None = None,
	version: str = "1.1.0",
	bbox_column: bool = True,
) -> Path:
	"""Write WKT geometries with a bbox column and hand-written ``geo`` metadata.

	The bbox column is computed from each geometry unless ``covering`` gives
	explicit per-row values.
	"""
	rows = []
	for index, wkt in enumerate(wkts):
		geometry = "NULL" if wkt is None else f"'{wkt}'"
		if covering is not None:
			box = ", ".join(str(value) for value in covering[index])
		else:
			box = "NULL, NULL, NULL, NULL"
		rows.append(f"({index}, {geometry}, {box})")
	options = "FORMAT PARQUET"
	if column_metadata is not None:
		geo = {
			"version": version,
			"primary_column": "geometry",
			"columns": {"geometry": {"encoding": "WKB", **column_metadata}},
		}
		escaped = json.dumps(geo).replace("'", "''")
		options += f", KV_METADATA {{geo: '{escaped}'}}"
	bbox_select = ""
	if bbox_column:
		bbox_select = """,
			{
				'xmin': coalesce(bx1, ST_XMin(g)), 'ymin': coalesce(by1, ST_YMin(g)),
				'xmax': coalesce(bx2, ST_XMax(g)), 'ymax': coalesce(by2, ST_YMax(g))
			} AS bbox"""
	with duckdb.connect() as connection:
		connection.execute("INSTALL spatial")
		connection.execute("LOAD spatial")
		connection.execute(
			f"""
			COPY (
				SELECT id, ST_AsWKB(g) AS geometry{bbox_select}
				FROM (
					SELECT id, ST_GeomFromText(wkt) AS g, bx1, by1, bx2, by2
					FROM (VALUES {", ".join(rows)})
						AS v(id, wkt, bx1, by1, bx2, by2)
				)
				ORDER BY id
			) TO '{path}' ({options})
			"""
		)
	return path


def _write(
	path: Path,
	points: tuple[tuple[float, float], ...],
	column_metadata: dict[str, object] | None,
	covering: tuple[tuple[float, float], ...] | None = None,
) -> Path:
	"""Write points with a declared covering and ``Point`` geometry type."""
	if column_metadata is not None:
		column_metadata = {
			"geometry_types": ["Point"],
			"covering": COVERING,
			**column_metadata,
		}
	boxes = None if covering is None else [(x, y, x, y) for x, y in covering]
	return _write_wkt(path, _points(points), column_metadata, boxes)


def _extent(points: tuple[tuple[float, float], ...]) -> list[float]:
	xs = [x for x, _ in points]
	ys = [y for _, y in points]
	return [min(xs), min(ys), max(xs), max(ys)]


def _issues(result: checker.FileCheck, text: str) -> list[str]:
	return [issue for issue in result.issues if text in issue]


def test_matching_geographic_file_is_ok(tmp_path: Path) -> None:
	path = _write(
		tmp_path / "ok.parquet",
		LON_LAT_POINTS,
		{"crs": EPSG_4167, "bbox": _extent(LON_LAT_POINTS)},
	)

	result = check_file(path, deep=True)

	assert result.status == OK, result.issues
	assert result.crs_label == "EPSG:4167"
	assert result.crs_kind == "geographic"
	assert result.geometry_types == ("Point",)


def test_matching_projected_file_is_ok(tmp_path: Path) -> None:
	path = _write(
		tmp_path / "ok.parquet",
		NZTM_POINTS,
		{"crs": EPSG_2193, "bbox": _extent(NZTM_POINTS)},
	)

	result = check_file(path)

	assert result.status == OK, result.issues
	assert result.crs_kind == "projected"


def test_geographic_crs_with_projected_coordinates_is_a_mismatch(
	tmp_path: Path,
) -> None:
	path = _write(
		tmp_path / "grid.parquet",
		NZTM_POINTS,
		{"crs": EPSG_4167, "bbox": _extent(NZTM_POINTS)},
	)

	result = check_file(path)

	assert result.status == MISMATCH
	assert _issues(result, "outside longitude/latitude ranges")


def test_projected_crs_with_degree_coordinates_is_a_mismatch(tmp_path: Path) -> None:
	path = _write(
		tmp_path / "points.parquet",
		LON_LAT_POINTS,
		{"crs": EPSG_2193, "bbox": _extent(LON_LAT_POINTS)},
	)

	result = check_file(path)

	assert result.status == MISMATCH
	assert _issues(result, "look like longitude/latitude")


def test_coordinates_outside_crs_area_of_use_are_a_mismatch(tmp_path: Path) -> None:
	# Valid lon/lat, but in Europe rather than within NZGD2000's area of use.
	points = ((2.0, 48.0), (3.0, 49.0))
	path = _write(
		tmp_path / "paris.parquet", points, {"crs": EPSG_4167, "bbox": _extent(points)}
	)

	result = check_file(path)

	assert result.status == MISMATCH
	assert _issues(result, "area of use")


def test_metadata_bbox_that_differs_from_geometry_is_a_mismatch(
	tmp_path: Path,
) -> None:
	path = _write(
		tmp_path / "stale.parquet",
		LON_LAT_POINTS,
		{"crs": EPSG_4167, "bbox": [170.0, -45.0, 171.0, -44.0]},
	)

	result = check_file(path)

	assert result.status == MISMATCH
	assert _issues(result, "'geo' metadata bbox")


def test_covering_column_in_another_crs_is_a_mismatch(tmp_path: Path) -> None:
	path = _write(
		tmp_path / "covering.parquet",
		LON_LAT_POINTS,
		{"crs": EPSG_4167, "bbox": _extent(LON_LAT_POINTS)},
		covering=NZTM_POINTS,
	)

	result = check_file(path)

	assert result.status == MISMATCH
	assert _issues(result, "bbox covering column extent")


def test_per_row_covering_that_misses_its_geometry_is_a_mismatch(
	tmp_path: Path,
) -> None:
	# Swapped per-row boxes keep the overall extent identical.
	path = _write(
		tmp_path / "swapped.parquet",
		LON_LAT_POINTS,
		{"crs": EPSG_4167, "bbox": _extent(LON_LAT_POINTS)},
		covering=tuple(reversed(LON_LAT_POINTS)),
	)

	result = check_file(path)

	assert result.status == MISMATCH
	assert _issues(result, "2 rows have a bbox covering value")
	assert not _issues(result, "bbox covering column extent")


def test_undeclared_bbox_covering_is_a_warning(tmp_path: Path) -> None:
	path = _write_wkt(
		tmp_path / "undeclared.parquet",
		_points(LON_LAT_POINTS),
		{
			"crs": EPSG_4167,
			"bbox": _extent(LON_LAT_POINTS),
			"geometry_types": ["Point"],
		},
	)

	result = check_file(path)

	assert result.status == WARN
	assert _issues(result, "not declared as a covering")


def test_declared_covering_column_missing_from_schema_is_a_mismatch(
	tmp_path: Path,
) -> None:
	path = _write_wkt(
		tmp_path / "no_bbox.parquet",
		_points(LON_LAT_POINTS),
		{
			"crs": EPSG_4167,
			"bbox": _extent(LON_LAT_POINTS),
			"geometry_types": ["Point"],
			"covering": COVERING,
		},
		bbox_column=False,
	)

	result = check_file(path)

	assert result.status == MISMATCH
	assert _issues(result, "not in the Parquet schema")


def test_undeclared_geometry_type_is_a_mismatch(tmp_path: Path) -> None:
	wkts = ["POINT (174 -41)", "MULTIPOINT ((175 -40), (175.1 -40.1))"]
	path = _write_wkt(
		tmp_path / "mixed.parquet",
		wkts,
		{
			"crs": EPSG_4167,
			"bbox": [174.0, -41.0, 175.1, -40.0],
			"geometry_types": ["Point"],
			"covering": COVERING,
		},
	)

	result = check_file(path)

	assert result.status == MISMATCH
	assert _issues(result, "also has MultiPoint (1)")
	assert result.geometry_types == ("MultiPoint", "Point")


def test_undeclared_z_dimension_is_a_mismatch(tmp_path: Path) -> None:
	path = _write_wkt(
		tmp_path / "z.parquet",
		["POINT Z (174 -41 10)", "POINT Z (175 -40 20)"],
		{
			"crs": EPSG_4167,
			"bbox": _extent(LON_LAT_POINTS),
			"geometry_types": ["Point"],
			"covering": COVERING,
		},
	)

	result = check_file(path)

	assert result.status == MISMATCH
	assert _issues(result, "Point Z (2)")


def test_declared_but_absent_geometry_type_is_a_warning(tmp_path: Path) -> None:
	path = _write(
		tmp_path / "extra.parquet",
		LON_LAT_POINTS,
		{
			"crs": EPSG_4167,
			"bbox": _extent(LON_LAT_POINTS),
			"geometry_types": ["Point", "Polygon"],
		},
	)

	result = check_file(path)

	assert result.status == WARN
	assert _issues(result, "['Polygon'] that are not present")


def test_null_and_empty_geometries_are_warnings(tmp_path: Path) -> None:
	path = _write_wkt(
		tmp_path / "nulls.parquet",
		["POINT (174 -41)", "POINT (175 -40)", None, "POINT EMPTY"],
		{
			"crs": EPSG_4167,
			"bbox": _extent(LON_LAT_POINTS),
			"geometry_types": ["Point"],
			"covering": COVERING,
		},
	)

	result = check_file(path)

	assert result.status == WARN, result.issues
	assert _issues(result, "1 null geometries")
	assert _issues(result, "1 empty geometries")


def test_antimeridian_data_with_plain_bbox_suggests_wrapped_bbox(
	tmp_path: Path,
) -> None:
	# Mainland plus Chatham Islands, which sit east of 180 degrees.
	points = ((172.0, -41.0), (174.0, -43.0), (-176.5, -44.0))
	path = _write(
		tmp_path / "chathams.parquet",
		points,
		{"crs": EPSG_4167, "bbox": _extent(points)},
	)

	result = check_file(path)

	assert result.status == WARN, result.issues
	assert result.antimeridian_extent == (172.0, -44.0, -176.5, -41.0)
	assert _issues(result, "wraps the antimeridian")


def test_antimeridian_bbox_matching_data_is_ok(tmp_path: Path) -> None:
	points = ((172.0, -41.0), (174.0, -43.0), (-176.5, -44.0))
	path = _write(
		tmp_path / "chathams.parquet",
		points,
		{"crs": EPSG_4167, "bbox": [172.0, -44.0, -176.5, -41.0]},
	)

	result = check_file(path)

	assert result.status == OK, result.issues


def test_antimeridian_bbox_that_does_not_match_is_a_mismatch(tmp_path: Path) -> None:
	path = _write(
		tmp_path / "wrong_wrap.parquet",
		LON_LAT_POINTS,
		{"crs": EPSG_4167, "bbox": [172.0, -44.0, -176.5, -41.0]},
	)

	result = check_file(path)

	assert result.status == MISMATCH
	assert _issues(result, "crosses the antimeridian")


def test_geoparquet_1_0_is_a_warning(tmp_path: Path) -> None:
	path = _write_wkt(
		tmp_path / "v1_0.parquet",
		_points(LON_LAT_POINTS),
		{
			"crs": EPSG_4167,
			"bbox": _extent(LON_LAT_POINTS),
			"geometry_types": ["Point"],
			"covering": COVERING,
		},
		version="1.0.0",
	)

	result = check_file(path)

	assert result.status == WARN
	assert _issues(result, "GeoParquet 1.0.0")


def test_unsupported_encoding_is_an_error(tmp_path: Path) -> None:
	path = _write_wkt(
		tmp_path / "wkt.parquet",
		_points(LON_LAT_POINTS),
		{"crs": EPSG_4167, "geometry_types": ["Point"], "encoding": "WKT"},
	)

	result = check_file(path)

	assert result.status == ERROR
	assert _issues(result, "unsupported geometry encoding 'WKT'")


def test_missing_crs_defaults_to_crs84_with_warning(tmp_path: Path) -> None:
	path = _write(
		tmp_path / "no_crs.parquet",
		LON_LAT_POINTS,
		{"bbox": _extent(LON_LAT_POINTS)},
	)

	result = check_file(path)

	assert result.status == WARN
	assert result.crs_label == "OGC:CRS84 (default)"


def test_id_only_crs_is_resolved_with_warning(tmp_path: Path) -> None:
	path = _write(
		tmp_path / "id_only.parquet",
		NZTM_POINTS,
		{
			"crs": {"id": {"authority": "EPSG", "code": 4167}},
			"bbox": _extent(NZTM_POINTS),
		},
	)

	result = check_file(path)

	assert result.crs_label == "EPSG:4167"
	assert result.status == MISMATCH
	assert _issues(result, "incomplete PROJJSON")


def test_file_without_geo_metadata_is_an_error(tmp_path: Path) -> None:
	path = _write(tmp_path / "plain.parquet", LON_LAT_POINTS, None)

	assert check_file(path).status == ERROR


def test_deep_reports_invalid_geometries(tmp_path: Path) -> None:
	bowtie = "POLYGON ((174 -41, 175 -40, 175 -41, 174 -40, 174 -41))"
	square = "POLYGON ((174 -41, 175 -41, 175 -40, 174 -40, 174 -41))"
	path = _write_wkt(
		tmp_path / "invalid.parquet",
		[square, bowtie],
		{
			"crs": EPSG_4167,
			"bbox": [174.0, -41.0, 175.0, -40.0],
			"geometry_types": ["Polygon"],
			"covering": COVERING,
		},
	)

	assert check_file(path).status == OK
	result = check_file(path, deep=True)

	assert result.status == WARN
	assert _issues(result, "1 invalid geometries (for example 1)")


def test_deep_reports_clockwise_rings_when_counterclockwise_is_declared(
	tmp_path: Path,
) -> None:
	counterclockwise = "POLYGON ((174 -41, 175 -41, 175 -40, 174 -40, 174 -41))"
	clockwise = "POLYGON ((174 -41, 174 -40, 175 -40, 175 -41, 174 -41))"
	metadata = {
		"crs": EPSG_4167,
		"bbox": [174.0, -41.0, 175.0, -40.0],
		"geometry_types": ["Polygon"],
		"covering": COVERING,
		"orientation": "counterclockwise",
	}
	good = _write_wkt(tmp_path / "ccw.parquet", [counterclockwise], metadata)
	bad = _write_wkt(tmp_path / "cw.parquet", [counterclockwise, clockwise], metadata)

	assert check_file(good, deep=True).status == OK
	result = check_file(bad, deep=True)

	assert result.status == MISMATCH
	assert _issues(result, "1 exterior rings are clockwise (for example 1)")


def _write_grid(path: Path, clustered: bool) -> Path:
	"""Write 3 row groups of points, sorted spatially or interleaved."""
	order = "x" if clustered else "i % 3, x"
	geo = {
		"version": "1.1.0",
		"primary_column": "geometry",
		"columns": {
			"geometry": {
				"encoding": "WKB",
				"crs": EPSG_4167,
				"bbox": [170.0, -41.0, 178.0, -40.0],
				"geometry_types": ["Point"],
				"covering": COVERING,
			}
		},
	}
	escaped = json.dumps(geo).replace("'", "''")
	with duckdb.connect() as connection:
		connection.execute("INSTALL spatial")
		connection.execute("LOAD spatial")
		connection.execute(
			f"""
			COPY (
				SELECT
					ST_AsWKB(ST_Point(x, y)) AS geometry,
					{{'xmin': x, 'ymin': y, 'xmax': x, 'ymax': y}} AS bbox
				FROM (
					SELECT i, 170.0 + 8.0 * i / 6143 AS x, -41.0 + (i % 2) AS y
					FROM range(6144) AS r(i)
				)
				ORDER BY {order}
			) TO '{path}' (
				FORMAT PARQUET, ROW_GROUP_SIZE 2048, KV_METADATA {{geo: '{escaped}'}}
			)
			"""
		)
	return path


def test_unclustered_row_groups_are_a_warning(tmp_path: Path) -> None:
	clustered = check_file(_write_grid(tmp_path / "sorted.parquet", clustered=True))
	shuffled = check_file(_write_grid(tmp_path / "shuffled.parquet", clustered=False))

	assert clustered.row_groups == 3
	assert clustered.status == OK, clustered.issues
	assert clustered.row_group_coverage is not None
	assert clustered.row_group_coverage < 0.5
	assert shuffled.status == WARN
	assert _issues(shuffled, "not spatially clustered")


def test_large_row_group_is_a_warning(
	tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
	monkeypatch.setattr(checker, "LARGE_ROW_GROUP_BYTES", 1)
	path = _write(
		tmp_path / "large.parquet",
		LON_LAT_POINTS,
		{"crs": EPSG_4167, "bbox": _extent(LON_LAT_POINTS)},
	)

	result = check_file(path)

	assert result.status == WARN
	assert _issues(result, "largest row group")


def test_main_returns_1_and_writes_csv_when_a_file_mismatches(
	tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
	_write(
		tmp_path / "good.parquet",
		LON_LAT_POINTS,
		{"crs": EPSG_4167, "bbox": _extent(LON_LAT_POINTS)},
	)
	_write(
		tmp_path / "bad.parquet",
		NZTM_POINTS,
		{"crs": EPSG_4167, "bbox": _extent(NZTM_POINTS)},
	)
	csv_path = tmp_path / "report.csv"

	exit_code = main([str(tmp_path), "--csv", str(csv_path), "--deep"])

	output = capsys.readouterr().out
	assert exit_code == 1
	assert "MISMATCH bad.parquet" in output
	assert "good.parquet" not in output
	assert "1 OK" in output and "1 MISMATCH" in output
	assert csv_path.read_text(encoding="utf-8").count("\n") == 3


def test_geoparquet_2_0_without_covering_is_ok(tmp_path: Path) -> None:
	path = _write_wkt(
		tmp_path / "v2.parquet",
		_points(LON_LAT_POINTS),
		{
			"crs": EPSG_4167,
			"bbox": _extent(LON_LAT_POINTS),
			"geometry_types": ["Point"],
		},
		version="2.0.0",
	)

	result = check_file(path)

	assert result.status == OK, result.issues
	assert result.covering_extent is not None
