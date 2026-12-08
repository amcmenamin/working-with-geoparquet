from pathlib import Path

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

		def register_folder(self, folder: Path) -> tuple[object, ...]:
			assert folder == tmp_path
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
	created: list[object], projected: frozenset[str] = frozenset()
) -> type:
	class FakeLayer:
		NZ_BBOX_NAMES = ()
		NAMED_BBOXES: dict[str, object] = {}

		def __init__(self, url_path: str, layer_name: str, **kwargs: object) -> None:
			self.layer_name = layer_name
			self.bbox = (174.0, -42.0, 175.0, -41.0)
			self.output_table_name = layer_name
			self.parquet_url = "https://example.test/airport.parquet"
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
