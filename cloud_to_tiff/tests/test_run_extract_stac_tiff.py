import threading
from pathlib import Path

import pytest

import src.run_extract_stac_tiff as runner
from src.stac_tiff_catalog import StacTiffAsset, TiffDownload


def test_main_downloads_selected_assets(
	tmp_path: Path,
	monkeypatch,
	capsys,
) -> None:
	export_folder = tmp_path / "exports"
	asset = StacTiffAsset(
		"item-1",
		"collection",
		"s3://nz-imagery/path/image.tiff",
	)
	destination = export_folder / "collection" / "image.tiff"
	calls: list[tuple[Path, bool, str]] = []
	load_options: list[dict[str, object]] = []

	def fake_load(*args, **kwargs):
		load_options.append(kwargs)
		return (asset,)

	monkeypatch.setattr(runner, "load_stac_tiff_assets", fake_load)
	monkeypatch.setattr(
		runner,
		"build_download_manifest",
		lambda *args, **kwargs: (TiffDownload(asset, destination),),
	)
	monkeypatch.setattr(runner, "ensure_outputs_available", lambda *args, **kwargs: None)

	def fake_download(
		selected_asset: StacTiffAsset,
		output: Path,
		*,
		overwrite: bool,
		s3_region: str,
	) -> int:
		assert selected_asset == asset
		calls.append((output, overwrite, s3_region))
		return 12

	monkeypatch.setattr(runner, "download_tiff", fake_download)
	monkeypatch.setattr(
		"sys.argv",
		[
			"run_extract_stac_tiff",
			"catalog.parquet",
			"--export-folder",
			str(export_folder),
			"--extent",
			"174,-42,175,-41",
			"--limit",
			"1",
			"--overwrite",
		],
	)

	runner.main()

	assert calls == [(destination, True, "ap-southeast-2")]
	assert load_options[0]["limit"] == 1
	assert "where_limit" not in load_options[0]
	assert "Downloaded 1 TIFF file(s), 12 bytes in total." in capsys.readouterr().out


def test_main_reports_no_matching_assets(
	tmp_path: Path,
	monkeypatch,
	capsys,
) -> None:
	monkeypatch.setattr(
		runner,
		"load_stac_tiff_assets",
		lambda *args, **kwargs: (),
	)
	monkeypatch.setattr(
		"sys.argv",
		[
			"run_extract_stac_tiff",
			"catalog.parquet",
			"--export-folder",
			str(tmp_path / "exports"),
			"--extent",
			"174,-42,175,-41",
		],
	)

	runner.main()

	assert "No TIFF assets match the requested selection." in capsys.readouterr().out


TIFF = bytes.fromhex("49492a00") + b" tiff data"


def _assets(count: int) -> tuple[StacTiffAsset, ...]:
	return tuple(
		StacTiffAsset(
			f"item-{index}",
			"collection",
			f"https://example.test/tiles/image_{index}.tiff",
		)
		for index in range(count)
	)


def _run(
	monkeypatch: pytest.MonkeyPatch,
	export_folder: Path,
	assets: tuple[StacTiffAsset, ...],
	*options: str,
	fail_items: frozenset[str] = frozenset(),
) -> list[str]:
	"""Run main() with a fake catalog and downloader; return downloaded ids."""
	downloaded: list[str] = []
	lock = threading.Lock()
	monkeypatch.setattr(runner, "load_stac_tiff_assets", lambda *a, **k: assets)

	def fake_download(asset: StacTiffAsset, output: Path, **kwargs: object) -> int:
		if asset.item_id in fail_items:
			raise OSError(f"network failed for {asset.item_id}")
		output.parent.mkdir(parents=True, exist_ok=True)
		output.write_bytes(TIFF)
		with lock:
			downloaded.append(asset.item_id)
		return len(TIFF)

	monkeypatch.setattr(runner, "download_tiff", fake_download)
	monkeypatch.setattr(
		"sys.argv",
		[
			"run_extract_stac_tiff",
			"catalog.parquet",
			"--export-folder",
			str(export_folder),
			"--extent",
			"174,-42,175,-41",
			*options,
		],
	)
	runner.main()
	return downloaded


def test_dry_run_lists_files_without_downloading(
	tmp_path: Path,
	monkeypatch: pytest.MonkeyPatch,
	capsys: pytest.CaptureFixture[str],
) -> None:
	export_folder = tmp_path / "exports"

	downloaded = _run(monkeypatch, export_folder, _assets(3), "--dry-run")

	output = capsys.readouterr().out
	assert downloaded == []
	assert "https://example.test/tiles/image_0.tiff ->" in output
	assert "Selected 3 TIFF file(s) in 1 folder(s):" in output
	assert "  collection: 3" in output
	assert "Dry run" in output
	assert not export_folder.exists()


def test_large_selection_needs_yes(
	tmp_path: Path,
	monkeypatch: pytest.MonkeyPatch,
	capsys: pytest.CaptureFixture[str],
) -> None:
	monkeypatch.setattr(runner, "CONFIRM_THRESHOLD", 2)
	export_folder = tmp_path / "exports"

	with pytest.raises(SystemExit, match="3 TIFF files were selected.*--yes"):
		_run(monkeypatch, export_folder, _assets(3))
	assert not export_folder.exists()

	downloaded = _run(monkeypatch, export_folder, _assets(3), "--yes")
	assert sorted(downloaded) == ["item-0", "item-1", "item-2"]


def test_skip_existing_keeps_valid_files_and_replaces_invalid_ones(
	tmp_path: Path,
	monkeypatch: pytest.MonkeyPatch,
	capsys: pytest.CaptureFixture[str],
) -> None:
	export_folder = tmp_path / "exports"
	folder = export_folder / "collection"
	folder.mkdir(parents=True)
	(folder / "image_0.tiff").write_bytes(TIFF)
	(folder / "image_1.tiff").write_bytes(b"<html>not a tiff</html>")

	downloaded = _run(monkeypatch, export_folder, _assets(3), "--skip-existing")

	assert sorted(downloaded) == ["item-1", "item-2"]
	output = capsys.readouterr().out
	assert "Kept 1 existing file(s)." in output


def test_existing_output_without_option_stops_before_downloading(
	tmp_path: Path,
	monkeypatch: pytest.MonkeyPatch,
) -> None:
	export_folder = tmp_path / "exports"
	(export_folder / "collection").mkdir(parents=True)
	(export_folder / "collection" / "image_1.tiff").write_bytes(TIFF)

	with pytest.raises(FileExistsError, match="--overwrite"):
		_run(monkeypatch, export_folder, _assets(3))


def test_where_limit_option_is_removed(monkeypatch: pytest.MonkeyPatch) -> None:
	monkeypatch.setattr(
		"sys.argv",
		[
			"run_extract_stac_tiff",
			"catalog.parquet",
			"--export-folder",
			"out",
			"--extent",
			"174,-42,175,-41",
			"--where-limit",
			"10",
		],
	)

	with pytest.raises(SystemExit):
		runner.parse_arguments()


def test_overwrite_and_skip_existing_are_exclusive(
	monkeypatch: pytest.MonkeyPatch,
) -> None:
	monkeypatch.setattr(
		"sys.argv",
		[
			"run_extract_stac_tiff",
			"catalog.parquet",
			"--export-folder",
			"out",
			"--extent",
			"174,-42,175,-41",
			"--overwrite",
			"--skip-existing",
		],
	)

	with pytest.raises(SystemExit):
		runner.parse_arguments()


def test_failed_file_does_not_stop_the_batch(
	tmp_path: Path,
	monkeypatch: pytest.MonkeyPatch,
	capsys: pytest.CaptureFixture[str],
) -> None:
	export_folder = tmp_path / "exports"

	with pytest.raises(SystemExit, match="1 of 3 TIFF file\\(s\\) failed.*--skip-existing"):
		_run(
			monkeypatch,
			export_folder,
			_assets(3),
			fail_items=frozenset({"item-1"}),
		)

	output = capsys.readouterr().out
	assert "Failed item-1: network failed for item-1" in output
	assert "Downloaded 2 TIFF file(s)" in output
	assert "1 file(s) failed." in output
	assert sorted(path.name for path in (export_folder / "collection").iterdir()) == [
		"image_0.tiff",
		"image_2.tiff",
	]


def test_workers_download_every_file(
	tmp_path: Path,
	monkeypatch: pytest.MonkeyPatch,
) -> None:
	downloaded = _run(
		monkeypatch,
		tmp_path / "exports",
		_assets(8),
		"--workers",
		"4",
	)

	assert sorted(downloaded) == [f"item-{index}" for index in range(8)]


def test_folder_field_is_passed_to_catalog_loader(
	tmp_path: Path,
	monkeypatch: pytest.MonkeyPatch,
) -> None:
	options: list[dict[str, object]] = []

	def fake_load(*args: object, **kwargs: object) -> tuple[()]:
		options.append(kwargs)
		return ()

	monkeypatch.setattr(runner, "load_stac_tiff_assets", fake_load)
	monkeypatch.setattr(
		"sys.argv",
		[
			"run_extract_stac_tiff",
			"catalog.parquet",
			"--export-folder",
			str(tmp_path),
			"--extent",
			"174,-42,175,-41",
			"--folder-field",
			"linz:slug",
		],
	)

	runner.main()

	assert options[0]["folder_field"] == "linz:slug"


def _arguments(*options: str) -> list[str]:
	return [
		"run_extract_stac_tiff",
		"catalog.parquet",
		"--export-folder",
		"out",
		*options,
	]


def test_extent_or_where_is_required(monkeypatch: pytest.MonkeyPatch) -> None:
	monkeypatch.setattr("sys.argv", _arguments())

	with pytest.raises(SystemExit):
		runner.parse_arguments()


def test_where_alone_selects_without_extent(
	tmp_path: Path,
	monkeypatch: pytest.MonkeyPatch,
) -> None:
	calls: list[tuple[object, dict[str, object]]] = []

	def fake_load(catalog: str, extent: object, **kwargs: object) -> tuple[()]:
		calls.append((extent, kwargs))
		return ()

	monkeypatch.setattr(runner, "load_stac_tiff_assets", fake_load)
	monkeypatch.setattr(
		"sys.argv",
		_arguments("--where", "\"linz:slug\" = 'auckland_2024_0.075m'"),
	)

	runner.main()

	assert calls == [
		(None, {
			"href_field": "assets.visual.href",
			"where": "\"linz:slug\" = 'auckland_2024_0.075m'",
			"limit": None,
			"folder_field": None,
		})
	]


def test_extent_alone_uses_default_where(monkeypatch: pytest.MonkeyPatch) -> None:
	monkeypatch.setattr("sys.argv", _arguments("--extent", "174,-42,175,-41"))

	arguments = runner.parse_arguments()

	assert arguments.extent == (174.0, -42.0, 175.0, -41.0)
	assert arguments.where == "TRUE"
