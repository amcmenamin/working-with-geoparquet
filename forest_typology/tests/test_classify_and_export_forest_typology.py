from pathlib import Path

import pytest
import pandas as pd

from src.forest_typology.classify_and_export_forest_typology import (
    LayerExportConfig,
    classify_references_for_year,
    create_vrts_for_year,
    geopackage_path_for_raster,
    load_hrefs_from_catalog,
    load_hrefs_for_year,
    load_layer_configs,
    validate_references,
)
from src.forest_typology.run_classify_and_export import main


def test_validate_references_accepts_default_host() -> None:
    validate_references(
        ["https://data.source.coop/epoch/forest-typology-2020/v2_beta/a.tif"]
    )


@pytest.mark.parametrize(
    "reference",
    [
        "http://data.source.coop/a.tif",
        "https://evil.example.com/a.tif",
        "https://data.source.coop.evil.example.com/a.tif",
        "C:\\data\\a.tif",
        "/etc/a.tif",
        "/vsicurl/https://data.source.coop/a.tif",
        "file:///C:/data/a.tif",
    ],
)
def test_validate_references_rejects_unexpected_sources(reference: str) -> None:
    with pytest.raises(ValueError):
        validate_references([reference])


def test_validate_references_accepts_extra_allowed_host() -> None:
    validate_references(
        ["https://Example.com/a.tif"],
        allowed_hosts=["example.com"],
    )


def _write_hrefs(path: Path) -> None:
    path.write_text(
        "\n".join(
            [
                "2024:",
                "  - https://example.com/2024/raster_59H_20_1_1.tif",
                "2025:",
                "  - https://example.com/2025/raster_60H_20_1_1.tif",
                "  - https://example.com/2025/raster_60H_20_1_2.tif",
            ]
        ),
        encoding="utf-8",
    )


def _write_layers(path: Path) -> None:
    path.write_text(
        "\n".join(
            [
                "layers:",
                "  - name: primary_forest",
                "    values: [1, 7]",
                "  - name: natural_regen_forest",
                "    values: [2]",
                "  - name: plantation_forest",
                "    values: [4]",
                "  - name: crops_agroforestry",
                "    values: [5]",
            ]
        ),
        encoding="utf-8",
    )


def test_load_hrefs_for_year_selects_only_requested_year(
    tmp_path: Path,
) -> None:
    hrefs_path = tmp_path / "hrefs.yml"
    _write_hrefs(hrefs_path)

    references = load_hrefs_for_year(hrefs_path, 2025)

    assert references == (
        "https://example.com/2025/raster_60H_20_1_1.tif",
        "https://example.com/2025/raster_60H_20_1_2.tif",
    )


def test_load_hrefs_for_year_reports_available_years(tmp_path: Path) -> None:
    hrefs_path = tmp_path / "hrefs.yml"
    _write_hrefs(hrefs_path)

    with pytest.raises(
        ValueError,
        match="Available years: 2024, 2025",
    ):
        load_hrefs_for_year(hrefs_path, 2023)


def test_load_hrefs_from_catalog_selects_year_and_data_asset_href(
    tmp_path: Path,
) -> None:
    catalog_path = tmp_path / "items.parquet"
    pd.DataFrame(
        {
            "forty:year": [2024, 2025, 2025, 2025],
            "assets": [
                {
                    "data": {
                        "href": "https://example.com/2024/raster_old.tif",
                    }
                },
                {
                    "data": {
                        "href": "https://example.com/2025/raster_first.tif",
                    }
                },
                {
                    "data": {
                        "href": (
                            "https://example.com/2025/"
                            "raster_second.tiff?generation=1"
                        ),
                    }
                },
                {
                    "data": {
                        "href": "https://example.com/2025/raster_third.tif",
                    }
                },
            ],
        }
    ).to_parquet(catalog_path)

    references = load_hrefs_from_catalog(catalog_path, 2025)

    assert references == (
        "https://example.com/2025/raster_first.tif",
        "https://example.com/2025/raster_second.tiff?generation=1",
        "https://example.com/2025/raster_third.tif",
    )


def test_load_layer_configs_reads_all_value_combinations(tmp_path: Path) -> None:
    layers_path = tmp_path / "layers.yml"
    _write_layers(layers_path)

    configs = load_layer_configs(layers_path)

    assert configs == (
        LayerExportConfig("primary_forest", (1.0, 7.0)),
        LayerExportConfig("natural_regen_forest", (2.0,)),
        LayerExportConfig("plantation_forest", (4.0,)),
        LayerExportConfig("crops_agroforestry", (5.0,)),
    )


def test_main_reports_each_selected_reference(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    hrefs_path = tmp_path / "hrefs.yml"
    layers_path = tmp_path / "layers.yml"
    output_folder = tmp_path / "vrts"
    _write_hrefs(hrefs_path)
    _write_layers(layers_path)

    def fake_create_vrt(
        source_path: str,
        output_path: str | Path,
        *,
        overwrite: bool,
    ) -> Path:
        assert source_path.startswith("https://example.com/2025/")
        assert overwrite is False
        path = Path(output_path)
        path.write_text(source_path, encoding="utf-8")
        return path

    monkeypatch.setattr(
        "src.forest_typology.classify_and_export_forest_typology.create_vrt",
        fake_create_vrt,
    )

    def fake_classify_vrt_bands(
        source_path: str | Path,
        bands: tuple[int, ...],
        *,
        minimum_confidence: float,
        output_path: str | Path,
        overwrite: bool,
        band_groups=None,
    ) -> None:
        assert Path(source_path).suffix == ".vrt"
        assert bands == (1, 2, 4, 5, 6, 7)
        assert minimum_confidence == 130
        assert overwrite is False
        assert band_groups[0] == (1, 7)  # primary forest scored together
        Path(output_path).write_text("classified", encoding="utf-8")

    monkeypatch.setattr(
        "src.forest_typology.classify_and_export_forest_typology.classify_vrt_bands",
        fake_classify_vrt_bands,
    )

    export_calls: list[tuple[str, tuple[float, ...], bool]] = []

    def fake_export_classified_raster(
        class_tiff_path: str | Path,
        gpkg_path: str | Path,
        *,
        output_layer_name: str,
        values: tuple[float, ...],
        append: bool,
        overwrite: bool,
    ) -> bool:
        export_calls.append((output_layer_name, tuple(values), append))
        return True

    monkeypatch.setattr(
        "src.forest_typology.classify_and_export_forest_typology.export_classified_raster",
        fake_export_classified_raster,
    )

    exit_code = main(
        [
            "--year",
            "2025",
            "--hrefs-path",
            str(hrefs_path),
            "--layers-path",
            str(layers_path),
            "--output-folder",
            str(output_folder),
            "--allowed-host",
            "example.com",
        ]
    )

    assert exit_code == 0
    output = capsys.readouterr().out
    assert "Selected year: 2025" in output
    assert "Reference count: 2" in output
    assert "Layer count: 4" in output
    assert "Start time: " in output
    assert (
        "[1/2] Source: https://example.com/2025/raster_60H_20_1_1.tif"
        in output
    )
    assert (
        "[2/2] Source: https://example.com/2025/raster_60H_20_1_2.tif"
        in output
    )
    assert "Created VRT count: 2" in output
    assert "Created class TIFF count: 2" in output
    assert "GeoPackage count: 1" in output
    assert "End time: " in output
    assert "Elapsed time: " in output
    assert "https://example.com/2024/raster_59H_20_1_1.tif" not in output
    assert sorted(path.name for path in output_folder.iterdir()) == [
        "classify_and_export_forest_typology_2025.log",
        "raster_60H_20_1_1.vrt",
        "raster_60H_20_1_2.vrt",
    ]
    log_content = (
        output_folder / "classify_and_export_forest_typology_2025.log"
    ).read_text(encoding="utf-8")
    assert "Selected year: 2025" in log_content
    assert "Layer count: 4" in log_content
    assert "Created VRT count: 2" in log_content
    assert "Start time: " in log_content
    assert "End time: " in log_content
    assert "Elapsed time: " in log_content
    assert export_calls == [
        ("primary_forest", (1.0, 7.0), False),
        ("natural_regen_forest", (2.0,), False),
        ("plantation_forest", (4.0,), False),
        ("crops_agroforestry", (5.0,), False),
        ("primary_forest", (1.0, 7.0), True),
        ("natural_regen_forest", (2.0,), True),
        ("plantation_forest", (4.0,), True),
        ("crops_agroforestry", (5.0,), True),
    ]


def test_create_vrts_for_year_uses_tiff_stems(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[tuple[str, Path, bool]] = []

    def fake_create_vrt(
        source_path: str,
        output_path: str | Path,
        *,
        overwrite: bool,
    ) -> Path:
        path = Path(output_path)
        calls.append((source_path, path, overwrite))
        return path

    monkeypatch.setattr(
        "src.forest_typology.classify_and_export_forest_typology.create_vrt",
        fake_create_vrt,
    )

    result = create_vrts_for_year(
        [
            "https://example.com/2025/raster_first.tif",
            "https://example.com/2025/raster_second.tiff",
        ],
        2025,
        tmp_path,
        overwrite=True,
    )

    assert result.output_paths == (
        tmp_path / "raster_first.vrt",
        tmp_path / "raster_second.vrt",
    )
    assert calls == [
        (
            "https://example.com/2025/raster_first.tif",
            tmp_path / "raster_first.vrt",
            True,
        ),
        (
            "https://example.com/2025/raster_second.tiff",
            tmp_path / "raster_second.vrt",
            True,
        ),
    ]


def test_create_vrts_for_year_reuses_existing_vrt(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    existing = tmp_path / "raster_60H_20_1_1.vrt"
    existing.write_text("existing", encoding="utf-8")

    def fail_create_vrt(*args: object, **kwargs: object) -> Path:
        raise AssertionError("Existing VRT should not be rebuilt")

    monkeypatch.setattr(
        "src.forest_typology.classify_and_export_forest_typology.create_vrt",
        fail_create_vrt,
    )

    result = create_vrts_for_year(
        ["https://example.com/2025/raster_60H_20_1_1.tif"],
        2025,
        tmp_path,
        overwrite=True,
    )

    assert result.output_paths == (existing,)
    assert existing.read_text(encoding="utf-8") == "existing"


def test_classify_references_processes_each_file_in_sequence(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    events: list[tuple[str, str]] = []

    def fake_create_vrt(
        source_path: str,
        output_path: str | Path,
        *,
        overwrite: bool,
    ) -> Path:
        path = Path(output_path)
        events.append(("vrt", path.name))
        return path

    def fake_classify_vrt_bands(
        source_path: str | Path,
        bands: tuple[int, ...],
        *,
        minimum_confidence: float,
        output_path: str | Path,
        overwrite: bool,
        band_groups=None,
    ) -> None:
        events.append(("class", Path(output_path).name))
        assert bands == (1, 2, 4, 5, 6, 7)
        assert minimum_confidence == 130
        Path(output_path).write_text("classified", encoding="utf-8")

    def fake_export_classified_raster(
        class_tiff_path: str | Path,
        gpkg_path: str | Path,
        *,
        output_layer_name: str,
        values: tuple[float, ...],
        append: bool,
        overwrite: bool,
    ) -> bool:
        events.append(
            (
                "gpkg",
                f"{Path(gpkg_path).name}:{output_layer_name}:{append}",
            )
        )
        return True

    monkeypatch.setattr(
        "src.forest_typology.classify_and_export_forest_typology.create_vrt",
        fake_create_vrt,
    )
    monkeypatch.setattr(
        "src.forest_typology.classify_and_export_forest_typology.classify_vrt_bands",
        fake_classify_vrt_bands,
    )
    monkeypatch.setattr(
        "src.forest_typology.classify_and_export_forest_typology.export_classified_raster",
        fake_export_classified_raster,
    )

    result = classify_references_for_year(
        [
            "https://example.com/raster_60H_20_1_1.tif",
            "https://example.com/raster_60H_20_1_2.tif",
        ],
        2025,
        tmp_path,
        layer_configs=(
            LayerExportConfig("primary_forest", (1.0, 7.0)),
            LayerExportConfig("plantation_forest", (4.0,)),
        ),
    )

    assert events == [
        ("vrt", "raster_60H_20_1_1.vrt"),
        ("class", "raster_60H_20_1_1-class.tif"),
        ("gpkg", "raster_60H_2025.gpkg:primary_forest:False"),
        ("gpkg", "raster_60H_2025.gpkg:plantation_forest:False"),
        ("vrt", "raster_60H_20_1_2.vrt"),
        ("class", "raster_60H_20_1_2-class.tif"),
        ("gpkg", "raster_60H_2025.gpkg:primary_forest:True"),
        ("gpkg", "raster_60H_2025.gpkg:plantation_forest:True"),
    ]
    assert result.class_tiff_paths == (
        tmp_path / "raster_60H_20_1_1-class.tif",
        tmp_path / "raster_60H_20_1_2-class.tif",
    )
    assert result.gpkg_paths == (tmp_path / "raster_60H_2025.gpkg",)
    assert not any(path.exists() for path in result.class_tiff_paths)


def test_geopackage_path_includes_map_sheet_and_year(tmp_path: Path) -> None:
    result = geopackage_path_for_raster(
        tmp_path / "raster_60H_20_1_9-class.tif",
        2025,
        tmp_path,
    )

    assert result == tmp_path / "raster_60H_2025.gpkg"


def test_classify_references_skips_preexisting_layer(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    exported_layers: list[tuple[str, bool]] = []

    def fake_create_vrt(
        source_path: str,
        output_path: str | Path,
        *,
        overwrite: bool,
    ) -> Path:
        return Path(output_path)

    def fake_classify_vrt_bands(
        source_path: str | Path,
        bands: tuple[int, ...],
        *,
        minimum_confidence: float,
        output_path: str | Path,
        overwrite: bool,
        band_groups=None,
    ) -> None:
        Path(output_path).write_text("classified", encoding="utf-8")

    def fake_export_classified_raster(
        class_tiff_path: str | Path,
        gpkg_path: str | Path,
        *,
        output_layer_name: str,
        values: tuple[float, ...],
        append: bool,
        overwrite: bool,
    ) -> bool:
        exported_layers.append((output_layer_name, append))
        return True

    monkeypatch.setattr(
        "src.forest_typology.classify_and_export_forest_typology.create_vrt",
        fake_create_vrt,
    )
    monkeypatch.setattr(
        "src.forest_typology.classify_and_export_forest_typology.classify_vrt_bands",
        fake_classify_vrt_bands,
    )
    monkeypatch.setattr(
        "src.forest_typology.classify_and_export_forest_typology.export_classified_raster",
        fake_export_classified_raster,
    )
    monkeypatch.setattr(
        "src.forest_typology.classify_and_export_forest_typology.geopackage_layer_exists",
        lambda path, name: name == "primary_forest",
    )

    classify_references_for_year(
        [
            "https://example.com/raster_60H_20_1_1.tif",
            "https://example.com/raster_60H_20_1_2.tif",
        ],
        2025,
        tmp_path,
        layer_configs=(
            LayerExportConfig("primary_forest", (1.0, 7.0)),
            LayerExportConfig("plantation_forest", (4.0,)),
        ),
    )

    assert exported_layers == [
        ("plantation_forest", False),
        ("plantation_forest", True),
    ]


def test_classify_references_reuses_existing_class_tiff(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    vrt_path = tmp_path / "raster_60H_20_1_1.vrt"
    class_tiff_path = tmp_path / "raster_60H_20_1_1-class.tif"
    vrt_path.write_text("existing VRT", encoding="utf-8")
    class_tiff_path.write_text("existing classification", encoding="utf-8")

    def fail(*args: object, **kwargs: object) -> None:
        raise AssertionError("Existing intermediate should be reused")

    monkeypatch.setattr(
        "src.forest_typology.classify_and_export_forest_typology.create_vrt",
        fail,
    )
    monkeypatch.setattr(
        "src.forest_typology.classify_and_export_forest_typology.classify_vrt_bands",
        fail,
    )
    monkeypatch.setattr(
        "src.forest_typology.classify_and_export_forest_typology.geopackage_layer_exists",
        lambda path, name: True,
    )

    result = classify_references_for_year(
        ["https://example.com/raster_60H_20_1_1.tif"],
        2025,
        tmp_path,
        layer_configs=(LayerExportConfig("primary_forest", (1.0, 7.0)),),
        delete_class_tiffs=False,
    )

    assert result.vrt_paths == (vrt_path,)
    assert result.class_tiff_paths == (class_tiff_path,)
    assert class_tiff_path.read_text(encoding="utf-8") == (
        "existing classification"
    )


def test_classify_references_overwrite_replaces_existing_layer(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class_tiff_path = tmp_path / "raster_60H_20_1_1-class.tif"
    (tmp_path / "raster_60H_20_1_1.vrt").write_text("vrt", encoding="utf-8")
    class_tiff_path.write_text("stale classification", encoding="utf-8")
    classify_calls: list[bool] = []
    exports: list[tuple[str, bool, bool]] = []

    def fake_classify_vrt_bands(
        source_path: str | Path,
        bands: tuple[int, ...],
        *,
        minimum_confidence: float,
        output_path: str | Path,
        overwrite: bool,
        band_groups=None,
    ) -> None:
        classify_calls.append(overwrite)
        Path(output_path).write_text("new classification", encoding="utf-8")

    def fake_export_classified_raster(
        class_tiff_path: str | Path,
        gpkg_path: str | Path,
        *,
        output_layer_name: str,
        values: tuple[float, ...],
        append: bool,
        overwrite: bool,
    ) -> bool:
        exports.append((output_layer_name, append, overwrite))
        return True

    monkeypatch.setattr(
        "src.forest_typology.classify_and_export_forest_typology.create_vrt",
        lambda source, output, *, overwrite: Path(output),
    )
    monkeypatch.setattr(
        "src.forest_typology.classify_and_export_forest_typology.classify_vrt_bands",
        fake_classify_vrt_bands,
    )
    monkeypatch.setattr(
        "src.forest_typology.classify_and_export_forest_typology.export_classified_raster",
        fake_export_classified_raster,
    )
    monkeypatch.setattr(
        "src.forest_typology.classify_and_export_forest_typology.geopackage_layer_exists",
        lambda path, name: name == "primary_forest",
    )

    classify_references_for_year(
        [
            "https://example.com/raster_60H_20_1_1.tif",
            "https://example.com/raster_60H_20_1_2.tif",
        ],
        2025,
        tmp_path,
        layer_configs=(
            LayerExportConfig("primary_forest", (1.0, 7.0)),
            LayerExportConfig("plantation_forest", (4.0,)),
        ),
        delete_class_tiffs=False,
        overwrite=True,
    )

    assert classify_calls == [True, True]
    assert class_tiff_path.read_text(encoding="utf-8") == "new classification"
    assert exports == [
        ("primary_forest", False, True),
        ("plantation_forest", False, False),
        ("primary_forest", True, False),
        ("plantation_forest", True, False),
    ]


def test_main_requires_catalog_or_hrefs_path(tmp_path: Path) -> None:
    with pytest.raises(SystemExit) as error:
        main(["--year", "2025", "--output-folder", str(tmp_path)])

    assert error.value.code == 2
