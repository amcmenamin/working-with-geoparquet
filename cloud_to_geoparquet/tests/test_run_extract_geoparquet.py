import argparse
from pathlib import Path

import duckdb
import pytest

import src.run_extract_geoparquet as run_extract
from src.extract_geoparquet_layer import ProjectedLayerError


def test_catalog_folder_overwrite_deletes_existing_catalog(
	tmp_path: Path,
	monkeypatch: pytest.MonkeyPatch,
	capsys: pytest.CaptureFixture[str],
) -> None:
	catalog_path = tmp_path / "catalog.duckdb"
	catalog_path.write_bytes(b"existing")
	registered_catalog_paths: list[Path] = []

	class FakeCatalog:
		def __init__(self, path: Path) -> None:
			registered_catalog_paths.append(path)

		def register_folder(
			self,
			folder: Path,
			use_relative_paths: bool = False,
		) -> tuple[object, ...]:
			assert folder == tmp_path
			assert use_relative_paths
			assert not catalog_path.exists()
			return ()

	monkeypatch.setattr(run_extract, "GeoParquetCatalog", FakeCatalog)
	monkeypatch.setattr(
		"sys.argv",
		[
			"run_extract_geoparquet",
			"--catalog-folder",
			str(tmp_path),
			"--overwrite",
		],
	)

	run_extract.main()

	assert registered_catalog_paths == [catalog_path]
	assert f"Deleted existing catalog: {catalog_path}" in capsys.readouterr().out


def test_catalog_folder_uses_catalog_name(
	tmp_path: Path,
	monkeypatch: pytest.MonkeyPatch,
) -> None:
	with duckdb.connect() as connection:
		connection.execute("INSTALL spatial")
		connection.execute("LOAD spatial")
		connection.execute(
			"COPY (SELECT 1 AS id, ST_Point(174.8, -36.9) AS geometry) "
			"TO ? (FORMAT parquet)",
			[str(tmp_path / "airport.parquet")],
		)
	monkeypatch.setattr(
		"sys.argv",
		[
			"run_extract_geoparquet",
			"--catalog-folder",
			str(tmp_path),
			"--catalog-name",
			"nz_topographic_data",
		],
	)

	run_extract.main()

	catalog_path = tmp_path / "nz_topographic_data.duckdb"
	assert catalog_path.exists()
	assert not (tmp_path / "catalog.duckdb").exists()
	with duckdb.connect(str(catalog_path), read_only=True) as connection:
		views = connection.execute(
			"SELECT view_name FROM duckdb_views() WHERE NOT internal"
		).fetchall()
	assert ("airport",) in views


@pytest.mark.parametrize(
	("value", "expected"),
	[
		("nz_topographic_data.duckdb", "nz_topographic_data.duckdb"),
		("nz_topographic_data", "nz_topographic_data.duckdb"),
		("  topo.db ", "topo.db"),
	],
)
def test_parse_catalog_name(value: str, expected: str) -> None:
	assert run_extract.parse_catalog_name(value) == expected


@pytest.mark.parametrize(
	"value",
	["", " ", "..", "sub/topo.duckdb", "sub\\topo.duckdb", "C:topo.duckdb"],
)
def test_parse_catalog_name_rejects_paths_and_empty_names(value: str) -> None:
	with pytest.raises(argparse.ArgumentTypeError):
		run_extract.parse_catalog_name(value)


def test_catalog_name_requires_a_catalog_mode(
	monkeypatch: pytest.MonkeyPatch,
) -> None:
	monkeypatch.setattr(
		"sys.argv",
		["run_extract_geoparquet", "--catalog-name", "topo.duckdb"],
	)
	with pytest.raises(SystemExit):
		run_extract.parse_arguments()


def test_overwrite_is_rejected_for_duckdb_and_catalog_only(
	monkeypatch: pytest.MonkeyPatch,
) -> None:
	for extra in (
		["--export-format", "duckdb", "--database-path", "out.duckdb"],
		["--catalog-only"],
	):
		monkeypatch.setattr(
			"sys.argv",
			["run_extract_geoparquet", "--overwrite", *extra],
		)
		with pytest.raises(SystemExit):
			run_extract.parse_arguments()


def test_overwrite_is_accepted_for_geoparquet_exports(
	monkeypatch: pytest.MonkeyPatch,
) -> None:
	monkeypatch.setattr("sys.argv", ["run_extract_geoparquet", "--overwrite"])

	assert run_extract.parse_arguments().overwrite is True


def _fake_layer(
	created: list[object],
	projected: frozenset[str] = frozenset(),
	failed: frozenset[str] = frozenset(),
) -> type:
	class FakeLayer:
		NZ_BBOX_NAMES = ()
		NAMED_BBOXES: dict[str, object] = {}

		def __init__(self, url_path: str, layer_name: str, **kwargs: object) -> None:
			self.layer_name = layer_name
			self.bbox = (174.0, -42.0, 175.0, -41.0)
			self.output_table_name = layer_name
			self.parquet_url = "https://example.test/airport.parquet"
			self.written_antimeridian_bbox = None
			export_folder = Path(str(kwargs["export_folder"]))
			self.output_path = export_folder / "nztopodev" / f"{layer_name}.parquet"
			created.append(self)

		def check_geographic_source(self) -> None:
			if self.layer_name in projected:
				raise ProjectedLayerError(f"{self.layer_name} is projected")

		def export_bbox(self) -> tuple[Path, str]:
			self.output_path.parent.mkdir(parents=True, exist_ok=True)
			self.output_path.write_bytes(b"replacement")
			return self.output_path, "COPY"

		def export_all(self) -> tuple[Path, str]:
			if self.layer_name in failed:
				raise duckdb.HTTPException(
					f"HTTP GET failed for {self.layer_name}.parquet"
				)
			return self.export_bbox()

	return FakeLayer


def test_existing_export_requires_overwrite(
	tmp_path: Path,
	monkeypatch: pytest.MonkeyPatch,
) -> None:
	output_path = tmp_path / "nztopodev" / "airport.parquet"
	output_path.parent.mkdir()
	output_path.write_bytes(b"existing")
	created: list[object] = []
	monkeypatch.setattr(run_extract, "GeoParquetLayer", _fake_layer(created))
	arguments = [
		"run_extract_geoparquet",
		"--layer-names",
		"airport",
		"--extent",
		"174,-42,175,-41",
		"--export-folder",
		str(tmp_path),
	]
	monkeypatch.setattr("sys.argv", arguments)

	with pytest.raises(FileExistsError, match="Use --overwrite to replace it"):
		run_extract.main()
	assert output_path.read_bytes() == b"existing"

	monkeypatch.setattr("sys.argv", [*arguments, "--overwrite"])
	run_extract.main()
	assert output_path.read_bytes() == b"replacement"


def test_projected_layer_is_skipped_and_run_continues(
	tmp_path: Path,
	monkeypatch: pytest.MonkeyPatch,
	capsys: pytest.CaptureFixture[str],
) -> None:
	created: list[object] = []
	monkeypatch.setattr(
		run_extract,
		"GeoParquetLayer",
		_fake_layer(created, frozenset({"nz_topo50_grid"})),
	)
	monkeypatch.setattr(
		"sys.argv",
		[
			"run_extract_geoparquet",
			"--layer-names",
			"nz_topo50_grid,airport",
			"--extent",
			"174,-42,175,-41",
			"--export-folder",
			str(tmp_path),
		],
	)

	run_extract.main()

	assert not (tmp_path / "nztopodev" / "nz_topo50_grid.parquet").exists()
	assert (tmp_path / "nztopodev" / "airport.parquet").read_bytes() == b"replacement"
	captured = capsys.readouterr()
	assert "Skipped nz_topo50_grid: nz_topo50_grid is projected" in captured.err
	assert "Skipped 1 projected layer(s)" in captured.err
	assert "Exported airport" in captured.out


def test_missing_remote_layer_is_reported_and_run_continues(
	tmp_path: Path,
	monkeypatch: pytest.MonkeyPatch,
	capsys: pytest.CaptureFixture[str],
	caplog: pytest.LogCaptureFixture,
) -> None:
	created: list[object] = []
	monkeypatch.setattr(
		run_extract,
		"GeoParquetLayer",
		_fake_layer(created, failed=frozenset({"wrong_name"})),
	)
	monkeypatch.setattr(
		"sys.argv",
		[
			"run_extract_geoparquet",
			"--layer-names",
			"wrong_name,airport",
			"--export-folder",
			str(tmp_path),
		],
	)

	exit_code = run_extract.main()

	assert exit_code == 1
	assert not (tmp_path / "nztopodev" / "wrong_name.parquet").exists()
	assert (tmp_path / "nztopodev" / "airport.parquet").read_bytes() == b"replacement"
	captured = capsys.readouterr()
	assert "ERROR wrong_name: HTTP GET failed for wrong_name.parquet. Continuing." in (
		captured.err
	)
	assert "Failed 1 layer(s):" in captured.err
	assert "  - wrong_name: HTTP GET failed for wrong_name.parquet" in captured.err
	assert "Exported airport" in captured.out
	assert "Failed wrong_name: HTTP GET failed for wrong_name.parquet" in caplog.text


def test_antimeridian_bbox_is_rejected_without_geoparquet_export(
	monkeypatch: pytest.MonkeyPatch,
) -> None:
	for extra in (
		["--export-format", "duckdb", "--database-path", "out.duckdb"],
		["--catalog-only"],
		["--catalog-folder", "."],
	):
		monkeypatch.setattr(
			"sys.argv",
			["run_extract_geoparquet", "--antimeridian-bbox", *extra],
		)
		with pytest.raises(SystemExit):
			run_extract.parse_arguments()


def test_geoparquet_version_defaults_to_1_1(monkeypatch: pytest.MonkeyPatch) -> None:
	monkeypatch.setattr("sys.argv", ["run_extract_geoparquet"])
	assert run_extract.parse_arguments().geoparquet_version == "1.1"

	monkeypatch.setattr(
		"sys.argv", ["run_extract_geoparquet", "--geoparquet-version", "2.0"]
	)
	assert run_extract.parse_arguments().geoparquet_version == "2.0"


def test_geoparquet_version_is_rejected_without_geoparquet_export(
	monkeypatch: pytest.MonkeyPatch,
) -> None:
	for extra in (
		["--export-format", "duckdb", "--database-path", "out.duckdb"],
		["--catalog-only"],
		["--catalog-folder", "."],
		["--geoparquet-version", "1.2"],
	):
		arguments = ["run_extract_geoparquet", *extra]
		if "1.2" not in extra:
			arguments += ["--geoparquet-version", "1.0"]
		monkeypatch.setattr("sys.argv", arguments)
		with pytest.raises(SystemExit):
			run_extract.parse_arguments()
