"""Classify pixels by the highest score among selected VRT bands.

For every pixel, the utility compares only the requested one-based source band
numbers. The winning source band number becomes the output class value. Ties
are resolved in favor of the first tied band supplied to ``--bands``.

Bands that describe one class can be grouped with ``--group``, such as
``--group 1 7``. A group competes with the sum of its bands' scores, and the
minimum confidence applies to that sum; where the group wins, the output is
its highest-scoring band. Scores that are class probabilities, as in the
Forest Typology rasters, add up correctly this way.

Output values have these meanings:

* ``1`` to ``254``: winning source band number
* ``0``: winning score is below ``--minimum-confidence``
* ``255``: at least one selected source band contains nodata value 255

The raster is processed in windows and written as a single-band ``uint8``
GeoTIFF. Its default name is ``<source>-class.tif`` beside the VRT.

Example::

    uv run classify-vrt-bands C:\\data\\source.vrt ^
      --bands 1 2 4 5 6 7 --group 1 7 --minimum-confidence 130
"""

from __future__ import annotations

import argparse
import os
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np
import rasterio


NODATA_VALUE = 255
UNCERTAIN_VALUE = 0


@dataclass(frozen=True)
class ClassificationResult:
    source_path: Path
    output_path: Path
    bands: tuple[int, ...]
    minimum_confidence: float | None


def rasterio_options() -> dict[str, str]:
    """GDAL settings for reading VRTs: no directory scans, no VRT Python."""
    options = {
        "GDAL_DISABLE_READDIR_ON_OPEN": "EMPTY_DIR",
        "GDAL_VRT_ENABLE_PYTHON": "NO",
    }
    bundled_proj_data = Path(rasterio.__file__).parent / "proj_data"
    if bundled_proj_data.is_dir():
        options["PROJ_DATA"] = str(bundled_proj_data)
    return options


def band_group_indices(
    bands: Sequence[int],
    band_groups: Sequence[Sequence[int]],
) -> tuple[np.ndarray, ...]:
    """Positions in ``bands`` of each group's bands, for ``classify_scores``.

    Selected bands that are in no group form a group of their own.
    """
    positions = {band: index for index, band in enumerate(bands)}
    grouped: set[int] = set()
    groups: list[np.ndarray] = []
    for group in band_groups:
        members = tuple(dict.fromkeys(group))
        if not members:
            continue
        unknown = [band for band in members if band not in positions]
        if unknown:
            raise ValueError(
                f"Grouped bands are not selected: {', '.join(map(str, unknown))}"
            )
        repeated = [band for band in members if band in grouped]
        if repeated:
            raise ValueError(
                f"Bands are in more than one group: {', '.join(map(str, repeated))}"
            )
        grouped.update(members)
        groups.append(np.array([positions[band] for band in members]))
    groups.extend(
        np.array([positions[band]]) for band in bands if band not in grouped
    )
    return tuple(groups)


def classify_scores(
    scores: np.ndarray,
    class_values: np.ndarray,
    minimum_confidence: float | None,
    groups: Sequence[np.ndarray] | None = None,
) -> np.ndarray:
    """Classify a ``(bands, rows, cols)`` score block in memory.

    ``class_values[i]`` is the class written where band ``i`` of ``scores``
    wins. With ``groups`` (from ``band_group_indices``), each group competes
    with the sum of its scores and the winning group's highest-scoring band is
    written; the minimum confidence applies to the group sum. Returns a
    ``uint8`` array using the module's class value meanings.
    """
    nodata = (scores == NODATA_VALUE).any(axis=0)
    if groups is None:
        winner = scores.argmax(axis=0)
        top = scores.max(axis=0)
    else:
        band_scores = scores.astype(np.int32)
        group_scores = np.empty_like(band_scores)
        for group in groups:
            group_scores[group] = band_scores[group].sum(axis=0)
        # Highest group sum first, then the highest band within that group.
        winner = (group_scores * 256 + band_scores).argmax(axis=0)
        top = np.take_along_axis(group_scores, winner[np.newaxis], axis=0)[0]
    classes = class_values[winner]
    if minimum_confidence is not None:
        classes[top < minimum_confidence] = UNCERTAIN_VALUE
    classes[nodata] = NODATA_VALUE
    return classes


def classify_vrt_bands(
    source_path: str | Path,
    bands: Sequence[int],
    *,
    minimum_confidence: float | None = None,
    output_path: str | Path | None = None,
    overwrite: bool = False,
    band_groups: Sequence[Sequence[int]] | None = None,
) -> ClassificationResult:
    """Write each pixel's highest-scoring selected band number as its class.

    ``band_groups`` lists bands whose scores are added together before the
    winner is chosen, such as ``[(1, 7)]``. ``minimum_confidence=None``
    disables uncertain class ``0``. Existing output is protected unless
    ``overwrite`` is true.
    """
    source = Path(source_path)
    if not source.is_file():
        raise FileNotFoundError(f"VRT file not found: {source}")
    if source.suffix.lower() != ".vrt":
        raise ValueError(f"Source must be a .vrt file: {source}")

    selected_bands = tuple(bands)
    if not selected_bands:
        raise ValueError("At least one band must be selected")
    if len(set(selected_bands)) != len(selected_bands):
        raise ValueError("Selected bands must not contain duplicates")
    if any(band < 1 or band >= NODATA_VALUE for band in selected_bands):
        raise ValueError("Selected bands must be between 1 and 254")
    if minimum_confidence is not None and minimum_confidence < 0:
        raise ValueError("minimum_confidence must be at least 0")

    output = (
        Path(output_path)
        if output_path is not None
        else source.with_name(f"{source.stem}-class.tif")
    )
    if output.suffix.lower() not in {".tif", ".tiff"}:
        raise ValueError(f"Output must be a .tif or .tiff file: {output}")
    if output.exists() and not overwrite:
        raise FileExistsError(f"Output file already exists: {output}")
    output.parent.mkdir(parents=True, exist_ok=True)

    with rasterio.Env(**rasterio_options()):
        with rasterio.open(source) as dataset:
            unavailable = [
                band for band in selected_bands if band > dataset.count
            ]
            if unavailable:
                values = ", ".join(str(band) for band in unavailable)
                raise ValueError(
                    f"Selected bands exceed the VRT's {dataset.count} bands: "
                    f"{values}"
                )

            profile = {
                "driver": "GTiff",
                "width": dataset.width,
                "height": dataset.height,
                "count": 1,
                "dtype": "uint8",
                "crs": dataset.crs,
                "transform": dataset.transform,
                "nodata": NODATA_VALUE,
                "compress": "deflate",
            }
            class_values = np.asarray(selected_bands, dtype=np.uint8)
            groups = (
                band_group_indices(selected_bands, band_groups)
                if band_groups
                else None
            )

            with TemporaryDirectory(
                prefix="vrt-classification-",
                dir=output.parent,
            ) as temporary_directory:
                temporary_output = Path(temporary_directory) / output.name
                with rasterio.open(temporary_output, "w", **profile) as destination:
                    for _, window in dataset.block_windows(selected_bands[0]):
                        scores = dataset.read(selected_bands, window=window)
                        classes = classify_scores(
                            scores, class_values, minimum_confidence, groups
                        )
                        destination.write(classes, 1, window=window)

                    destination.set_band_description(
                        1,
                        "Highest-scoring source band",
                    )
                    destination.update_tags(
                        selected_bands=",".join(
                            str(band) for band in selected_bands
                        ),
                        uncertain_value=UNCERTAIN_VALUE,
                        band_groups=(
                            " ".join(
                                "+".join(str(band) for band in group)
                                for group in band_groups
                            )
                            if band_groups
                            else "none"
                        ),
                        minimum_confidence=(
                            minimum_confidence
                            if minimum_confidence is not None
                            else "disabled"
                        ),
                    )
                os.replace(temporary_output, output)

    return ClassificationResult(
        source_path=source,
        output_path=output,
        bands=selected_bands,
        minimum_confidence=minimum_confidence,
    )


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("vrt", type=Path, help="Source VRT file")
    parser.add_argument(
        "--bands",
        type=int,
        nargs="+",
        required=True,
        help="One-based source band numbers to compare",
    )
    parser.add_argument(
        "--minimum-confidence",
        type=float,
        help="Write class 0 when the highest selected score is below this value.",
    )
    parser.add_argument(
        "--output",
        type=Path,
        help="Output TIFF; defaults to <source>-class.tif.",
    )
    parser.add_argument(
        "--group",
        dest="groups",
        type=int,
        nargs="+",
        action="append",
        metavar="BAND",
        help=(
            "Bands whose scores are added together before the winner is "
            "chosen, such as --group 1 7. Repeat for more groups."
        ),
    )
    parser.add_argument(
        "--overwrite",
        action="store_true",
        help="Replace an existing output TIFF.",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    arguments = _parser().parse_args(argv)
    try:
        result = classify_vrt_bands(
            arguments.vrt,
            arguments.bands,
            minimum_confidence=arguments.minimum_confidence,
            output_path=arguments.output,
            overwrite=arguments.overwrite,
            band_groups=arguments.groups,
        )
    except (FileNotFoundError, FileExistsError, ValueError) as error:
        print(f"Error: {error}", file=sys.stderr)
        return 1
    print(f"Class TIFF saved to {result.output_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
