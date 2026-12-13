"""Classify pixels by the highest score among selected VRT bands.

For every pixel, the utility compares only the requested one-based source band
numbers. The winning source band number becomes the output class value. Ties
are resolved in favor of the first tied band supplied to ``--bands``.

Output values have these meanings:

* ``1`` to ``254``: winning source band number
* ``0``: winning score is below ``--minimum-confidence``
* ``255``: at least one selected source band contains nodata value 255

The raster is processed in windows and written as a single-band ``uint8``
GeoTIFF. Its default name is ``<source>-class.tif`` beside the VRT.

Example::

    uv run classify-vrt-bands C:\\data\\source.vrt ^
      --bands 1 2 4 5 6 7 --minimum-confidence 100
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


def classify_scores(
    scores: np.ndarray,
    class_values: np.ndarray,
    minimum_confidence: float | None,
) -> np.ndarray:
    """Classify a ``(bands, rows, cols)`` score block in memory.

    ``class_values[i]`` is the class written where band ``i`` of ``scores``
    wins. Returns a ``uint8`` array using the module's class value meanings.
    """
    nodata = (scores == NODATA_VALUE).any(axis=0)
    classes = class_values[scores.argmax(axis=0)]
    if minimum_confidence is not None:
        classes[scores.max(axis=0) < minimum_confidence] = UNCERTAIN_VALUE
    classes[nodata] = NODATA_VALUE
    return classes


def classify_vrt_bands(
    source_path: str | Path,
    bands: Sequence[int],
    *,
    minimum_confidence: float | None = None,
    output_path: str | Path | None = None,
    overwrite: bool = False,
) -> ClassificationResult:
    """Write each pixel's highest-scoring selected band number as its class.

    ``minimum_confidence=None`` disables uncertain class ``0``. Existing output
    is protected unless ``overwrite`` is true.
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

            with TemporaryDirectory(
                prefix="vrt-classification-",
                dir=output.parent,
            ) as temporary_directory:
                temporary_output = Path(temporary_directory) / output.name
                with rasterio.open(temporary_output, "w", **profile) as destination:
                    for _, window in dataset.block_windows(selected_bands[0]):
                        scores = dataset.read(selected_bands, window=window)
                        classes = classify_scores(
                            scores, class_values, minimum_confidence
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
        )
    except (FileNotFoundError, FileExistsError, ValueError) as error:
        print(f"Error: {error}", file=sys.stderr)
        return 1
    print(f"Class TIFF saved to {result.output_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
