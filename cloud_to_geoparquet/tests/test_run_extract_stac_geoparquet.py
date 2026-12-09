from pathlib import Path

import duckdb
import pytest

import src.run_extract_stac_geoparquet as run_extract_stac


def _write_catalog(path: Path) -> None:
	with duckdb.connect() as connection:
		connection.execute(
			"""
			CREATE TABLE catalog AS
			SELECT
				'data_land_cover_line_latest' AS id,
				'land_cover_line' AS title,
				{
					'parquet': {'href': 'https://example.test/land.parquet'},
					'visual': {'href': 'https://example.test/land.tif'}
				} AS assets
			UNION ALL
			SELECT
				'data_airport_2025' AS id,
				'airport' AS title,
				{
					'parquet': {'href': 'https://example.test/airport.parquet'},
					'visual': {'href': 'https://example.test/airport.tif'}
				} AS assets
			"""
		)
		connection.execute("COPY catalog TO ? (FORMAT PARQUET)", [str(path)])


def test_loads_latest_layers_from_default_href_field(tmp_path: Path) -> None:
	catalog_path = tmp_path / "catalog.parquet"
	_write_catalog(catalog_path)

	layers = run_extract_stac.load_stac_layers(str(catalog_path))

	assert layers == (
		run_extract_stac.StacLayer(
			"data_land_cover_line_latest",
			"land_cover_line",
			"https://example.test/land.parquet",
		),
	)


def test_supports_custom_where_and_href_field(tmp_path: Path) -> None:
	catalog_path = tmp_path / "catalog.parquet"
	_write_catalog(catalog_path)

	layers = run_extract_stac.load_stac_layers(
		str(catalog_path),
		href_field="assets.visual.href",
		where="title = 'airport'",
	)

	assert layers[0].href == "https://example.test/airport.tif"


def test_accepts_https_catalog_location() -> None:
	assert run_extract_stac._validate_catalog_location(
		"https://example.test/catalog.parquet"
	) == "https://example.test/catalog.parquet"


def test_rejects_multiple_where_statements(tmp_path: Path) -> None:
	catalog_path = tmp_path / "catalog.parquet"
	_write_catalog(catalog_path)

	with pytest.raises(ValueError, match="must not contain semicolons"):
		run_extract_stac.load_stac_layers(
			str(catalog_path),
			where="TRUE; DROP TABLE catalog",
		)


def test_where_cannot_read_local_files(tmp_path: Path) -> None:
	catalog_path = tmp_path / "catalog.parquet"
	_write_catalog(catalog_path)
	secret_path = tmp_path / "secret.txt"
	secret_path.write_text("top-secret", encoding="utf-8")
	secret = secret_path.as_posix()

	with pytest.raises(duckdb.PermissionException):
		run_extract_stac.load_stac_layers(
			str(catalog_path),
			where=f"(SELECT content FROM read_text('{secret}')) = 'top-secret'",
		)


def test_where_cannot_read_urls(tmp_path: Path) -> None:
	catalog_path = tmp_path / "catalog.parquet"
	_write_catalog(catalog_path)

	with pytest.raises(duckdb.PermissionException):
		run_extract_stac.load_stac_layers(
			str(catalog_path),
			where="(SELECT count(*) FROM read_text('https://example.test/x')) > 0",
		)


def test_where_runs_with_external_access_off_and_locked(tmp_path: Path) -> None:
	catalog_path = tmp_path / "catalog.parquet"
	_write_catalog(catalog_path)

	# Each row is selected only if, while the expression runs, external access
	# is off and the configuration is locked (so it cannot be turned back on).
	layers = run_extract_stac.load_stac_layers(
		str(catalog_path),
		where="NOT current_setting('enable_external_access') "
		"AND current_setting('lock_configuration')",
	)

	assert len(layers) == 2


def test_where_union_cannot_invent_rows(tmp_path: Path) -> None:
	catalog_path = tmp_path / "catalog.parquet"
	_write_catalog(catalog_path)

	# Closing the bracket only lets the expression choose row ids. Invented
	# values come back as an error, and real ids return the real rows.
	with pytest.raises(ValueError, match="must select catalog rows only"):
		run_extract_stac.load_stac_layers(
			str(catalog_path),
			where="false) UNION ALL SELECT 'https://evil.test/x.parquet' --",
		)

	layers = run_extract_stac.load_stac_layers(
		str(catalog_path),
		where="false) UNION ALL SELECT 1 --",
	)
	assert layers == (
		run_extract_stac.StacLayer(
			"data_airport_2025",
			"airport",
			"https://example.test/airport.parquet",
		),
	)


def test_where_keeps_catalog_row_order(tmp_path: Path) -> None:
	catalog_path = tmp_path / "catalog.parquet"
	_write_catalog(catalog_path)

	layers = run_extract_stac.load_stac_layers(str(catalog_path), where="TRUE")

	assert [layer.title for layer in layers] == ["land_cover_line", "airport"]


@pytest.mark.parametrize(
	"href",
	[
		"C:/Users/someone/secret.parquet",
		"/etc/secret.parquet",
		"file:///C:/secret.parquet",
		"http://example.test/a.parquet",
		"relative/a.parquet",
	],
)
def test_remote_catalog_rejects_non_remote_hrefs(href: str) -> None:
	with pytest.raises(ValueError, match="may only point at https:// or s3://"):
		run_extract_stac._check_href(href, "layer", remote=True)


@pytest.mark.parametrize(
	"href",
	["https://example.test/a.parquet", "S3://bucket/a.parquet"],
)
def test_remote_catalog_accepts_https_and_s3_hrefs(href: str) -> None:
	run_extract_stac._check_href(href, "layer", remote=True)


def test_local_catalog_accepts_local_hrefs() -> None:
	run_extract_stac._check_href("C:/data/a.parquet", "layer", remote=False)


def test_remote_catalog_href_check_applies_to_loaded_rows(
	tmp_path: Path,
	monkeypatch: pytest.MonkeyPatch,
) -> None:
	catalog_path = tmp_path / "catalog.parquet"
	with duckdb.connect() as connection:
		connection.execute(
			"COPY (SELECT 'data_a_latest' AS id, 'a' AS title, "
			"{'parquet': {'href': 'C:/secret.parquet'}} AS assets) "
			"TO ? (FORMAT PARQUET)",
			[str(catalog_path)],
		)
	monkeypatch.setattr(run_extract_stac, "_is_remote", lambda location: True)

	with pytest.raises(ValueError, match="'data_a_latest'"):
		run_extract_stac.load_stac_layers(str(catalog_path))


def test_main_exports_explicit_extent_and_replaces_output(
	tmp_path: Path,
	monkeypatch: pytest.MonkeyPatch,
) -> None:
	catalog_path = tmp_path / "catalog.parquet"
	export_folder = tmp_path / "exports"
	_write_catalog(catalog_path)
	export_folder.mkdir()
	output_path = export_folder / "land_cover_line.parquet"
	output_path.write_bytes(b"existing")
	created_layers: list[object] = []

	class FakeLayer:
		NAMED_BBOXES = {"NZ_MAINLAND": (160.0, -48.0, 180.0, -33.0)}

		def __init__(
			self,
			url_path: str,
			layer_name: str,
			**kwargs: object,
		) -> None:
			assert url_path == ""
			assert layer_name == "land_cover_line"
			assert kwargs["bbox"] == (174.0, -42.0, 175.0, -41.0)
			assert kwargs["parquet_url"] == "https://example.test/land.parquet"
			self.output_path = export_folder / f"{layer_name}.parquet"
			created_layers.append(self)

		def check_geographic_source(self) -> None:
			pass

		def export_bbox(self) -> tuple[Path, str]:
			self.output_path.write_bytes(b"replacement")
			return self.output_path, "COPY explicit extent"

		def export_new_zealand(self) -> tuple[Path, str]:
			raise AssertionError("explicit extent must use export_bbox")

	monkeypatch.setattr(run_extract_stac, "GeoParquetLayer", FakeLayer)
	monkeypatch.setattr(
		"sys.argv",
		[
			"run_extract_stac_geoparquet",
			str(catalog_path),
			"--export-folder",
			str(export_folder),
			"--extent",
			"174,-42,175,-41",
			"--overwrite",
		],
	)

	run_extract_stac.main()

	assert len(created_layers) == 1
	assert output_path.read_bytes() == b"replacement"


def test_main_writes_named_bbox_exports_to_bbox_subfolder(
	tmp_path: Path,
	monkeypatch: pytest.MonkeyPatch,
) -> None:
	catalog_path = tmp_path / "catalog.parquet"
	_write_catalog(catalog_path)
	export_folders: list[Path] = []

	class FakeLayer:
		NAMED_BBOXES = run_extract_stac.GeoParquetLayer.NAMED_BBOXES

		def __init__(self, url_path: str, layer_name: str, **kwargs: object) -> None:
			export_folders.append(Path(str(kwargs["export_folder"])))
			self.output_path = export_folders[-1] / f"{layer_name}.parquet"

		def check_geographic_source(self) -> None:
			pass

		def export_bbox(self) -> tuple[Path, str]:
			return self.output_path, "COPY"

	monkeypatch.setattr(run_extract_stac, "GeoParquetLayer", FakeLayer)
	monkeypatch.setattr(
		"sys.argv",
		[
			"run_extract_stac_geoparquet",
			str(catalog_path),
			"--export-folder",
			str(tmp_path / "exports"),
			"--bbox-name",
			"CHATHAM_ISLANDS",
		],
	)

	run_extract_stac.main()

	assert export_folders == [tmp_path / "exports" / "chatham_islands"]
	assert (tmp_path / "exports" / "chatham_islands").is_dir()


def test_main_skips_projected_layers_and_exports_the_rest(
	tmp_path: Path,
	monkeypatch: pytest.MonkeyPatch,
	capsys: pytest.CaptureFixture[str],
) -> None:
	catalog_path = tmp_path / "catalog.parquet"
	export_folder = tmp_path / "exports"
	_write_catalog(catalog_path)
	exported: list[str] = []

	class FakeLayer:
		NAMED_BBOXES = run_extract_stac.GeoParquetLayer.NAMED_BBOXES

		def __init__(self, url_path: str, layer_name: str, **kwargs: object) -> None:
			self.layer_name = layer_name
			self.output_path = export_folder / f"{layer_name}.parquet"

		def check_geographic_source(self) -> None:
			if self.layer_name == "land_cover_line":
				raise run_extract_stac.ProjectedLayerError("projected")

		def export_bbox(self) -> tuple[Path, str]:
			exported.append(self.layer_name)
			return self.output_path, "COPY"

	monkeypatch.setattr(run_extract_stac, "GeoParquetLayer", FakeLayer)
	monkeypatch.setattr(
		"sys.argv",
		[
			"run_extract_stac_geoparquet",
			str(catalog_path),
			"--export-folder",
			str(export_folder),
			"--where",
			"true",
			"--extent",
			"174,-42,175,-41",
		],
	)

	run_extract_stac.main()

	assert exported == ["airport"]
	errors = capsys.readouterr().err
	assert "Skipped land_cover_line: its source uses projected coordinates" in errors
	assert "Skipped 1 projected layer(s) that cannot use a bbox filter: land_cover_line" in errors
