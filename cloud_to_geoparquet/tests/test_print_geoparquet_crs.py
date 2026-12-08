import json
from pathlib import Path

import duckdb
import pytest
from pyproj import CRS

from utils.print_geoparquet_crs import main, read_spatial_reference


def _write(path: Path, column_metadata: dict[str, object]) -> Path:
	geo = {
		"version": "1.1.0",
		"primary_column": "geometry",
		"columns": {"geometry": {"encoding": "WKB", **column_metadata}},
	}
	escaped = json.dumps(geo).replace("'", "''")
	with duckdb.connect() as connection:
		connection.execute(
			f"""
			COPY (SELECT 1 AS id, NULL::BLOB AS geometry)
			TO '{path}' (FORMAT PARQUET, KV_METADATA {{geo: '{escaped}'}})
			"""
		)
	return path


def test_read_spatial_reference_formats_authority_and_name(tmp_path: Path) -> None:
	path = _write(
		tmp_path / "roads.parquet",
		{"crs": CRS.from_epsg(2193).to_json_dict()},
	)

	assert read_spatial_reference(path) == "EPSG:2193 (NZGD2000 / New Zealand Transverse Mercator 2000)"


def test_read_spatial_reference_handles_default_and_undefined_crs(
	tmp_path: Path,
) -> None:
	assert read_spatial_reference(_write(tmp_path / "default.parquet", {})) == (
		"OGC:CRS84 (default)"
	)
	assert read_spatial_reference(
		_write(tmp_path / "undefined.parquet", {"crs": None})
	) == "undefined"


def test_main_prints_sorted_layers_and_reports_invalid_files(
	tmp_path: Path,
	capsys: pytest.CaptureFixture[str],
) -> None:
	_write(tmp_path / "b.parquet", {"crs": CRS.from_epsg(4167).to_json_dict()})
	_write(tmp_path / "a.parquet", {})
	with duckdb.connect() as connection:
		connection.execute(
			f"COPY (SELECT 1 AS id) TO '{tmp_path / 'not_geo.parquet'}' "
			"(FORMAT PARQUET)"
		)

	exit_code = main([str(tmp_path)])

	captured = capsys.readouterr()
	assert exit_code == 1
	assert captured.out.splitlines() == [
		"layer\tspatial_reference",
		"a\tOGC:CRS84 (default)",
		"b\tEPSG:4167 (NZGD2000)",
	]
	assert "not_geo.parquet" in captured.err
	assert "GeoParquet 'geo' metadata not found" in captured.err
