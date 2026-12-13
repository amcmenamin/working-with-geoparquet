"""Identify cells where one forest typology layer changes between two years.

Workflow for a pair of rasters (local VRTs or HTTPS TIFF URLs) that cover
the same tile in two years. Both rasters
are read together, one block at a time, and classified in memory with the
same bands and confidence used by ``classify-and-export``. Each class value is
mapped to its layer in ``config/forest_typology_layers.yml``; a layer's
*code* is its one-based position in that file (``primary_forest`` = 1,
``natural_regen_forest`` = 2, ``plantation_forest`` = 3, ...).

For the selected layer (default ``plantation_forest``) it writes:

* ``<tile>_<layer>_change_<year1>_<year2>.tif`` (``int8``), ``year2 - year1``
  of the layer mask: ``1`` gained, ``0`` no change, ``-1`` lost, ``-128``
  nodata.
* ``<tile>_<layer>_transition_<year1>_<year2>.tif`` (``uint8``), what changed
  into or out of the layer, as ``from_code * 10 + to_code``. With the default
  layers, ``35`` is plantation forest that became other land and ``53`` is
  other land that became plantation forest. ``0`` means the cell did not move
  into or out of the layer; ``255`` is nodata.
* ``<tile>_<layer>_transitions_<year1>_<year2>.csv``, the cell count and area
  of each transition.

Cells that are nodata, uncertain (below the minimum confidence) or in no
configured layer in either year are nodata in both rasters, so a
low-confidence year does not count as change.

``keep_intermediate`` also writes each year's class and layer-mask TIFFs
(``<tile>_<year>-class.tif``, ``<tile>_<year>_<layer>.tif``) for checking.

Both VRTs must share CRS, transform and size.

The command-line entry point, which processes every VRT pair in two year
folders, is ``src/forest_typology/run_identify_areas_of_change.py``
(``uv run identify-areas-of-change``).
"""

from __future__ import annotations

import csv
import logging
import os
from collections.abc import Iterator, Mapping, Sequence
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import urlparse

import numpy as np
import rasterio

from src.forest_typology.classify_and_export_forest_typology import (
    DEFAULT_BANDS,
    DEFAULT_LAYERS_PATH,
    DEFAULT_MINIMUM_CONFIDENCE,
    LayerExportConfig,
    band_groups_for_layers,
)
from src.raster.classify_vrt_bands import (
    NODATA_VALUE as CLASS_NODATA,
    band_group_indices,
    classify_scores,
    rasterio_options,
)
from src.raster.create_single_tiff_vrt import create_vrt


logger = logging.getLogger(__name__)

DEFAULT_LAYER = "plantation_forest"
LAYER_NODATA = 255
MASK_NODATA = 255
CHANGE_NODATA = -128
TRANSITION_NODATA = 255
NO_TRANSITION = 0
MAX_LAYERS = 9
GAINED = 1
UNCHANGED = 0
LOST = -1
# Retry transient HTTP failures when sources are read over the network.
HTTP_OPTIONS = {
    "GDAL_HTTP_MAX_RETRY": "5",
    "GDAL_HTTP_RETRY_DELAY": "2",
}
TRANSITIONS_CSV_FIELDS = (
    "code",
    "direction",
    "from_layer",
    "from_class_name",
    "to_layer",
    "to_class_name",
    "cells",
    "hectares",
)


@dataclass(frozen=True)
class ChangeSummary:
    """Cell counts from a change raster."""

    gained: int
    lost: int
    unchanged: int
    nodata: int


@dataclass(frozen=True)
class Transition:
    """Cells that moved from one layer to another between the two years."""

    code: int
    direction: str
    from_layer: str
    to_layer: str
    cells: int
    hectares: float


@dataclass(frozen=True)
class TileOutputPaths:
    """Where one tile's outputs are written."""

    change: Path
    transition: Path
    transitions_csv: Path
    class_tiffs: tuple[Path, Path]
    mask_tiffs: tuple[Path, Path]


def tile_output_paths(
    output_folder: str | Path,
    tile: str,
    layer_name: str,
    year1: int,
    year2: int,
) -> TileOutputPaths:
    """Return the output paths for one tile, layer and pair of years."""
    folder = Path(output_folder)
    stem = f"{tile}_{layer_name}"
    years = (year1, year2)
    return TileOutputPaths(
        change=folder / f"{stem}_change_{year1}_{year2}.tif",
        transition=folder / f"{stem}_transition_{year1}_{year2}.tif",
        transitions_csv=folder / f"{stem}_transitions_{year1}_{year2}.csv",
        class_tiffs=tuple(folder / f"{tile}_{year}-class.tif" for year in years),
        mask_tiffs=tuple(folder / f"{tile}_{year}_{layer_name}.tif" for year in years),
    )


@dataclass(frozen=True)
class ChangeResult:
    """Files written for one tile and layer, with their cell counts."""

    change_path: Path
    transition_path: Path
    transitions_csv_path: Path
    summary: ChangeSummary
    transitions: tuple[Transition, ...]
    intermediate_paths: tuple[Path, ...]


def layer_code_lookup(layer_configs: Sequence[LayerExportConfig]) -> np.ndarray:
    """Map every uint8 class value to its layer code, or ``LAYER_NODATA``."""
    if len(layer_configs) > MAX_LAYERS:
        raise ValueError(
            f"At most {MAX_LAYERS} layers are supported, got {len(layer_configs)}"
        )
    lookup = np.full(256, LAYER_NODATA, dtype=np.uint8)
    for code, config in enumerate(layer_configs, start=1):
        for value in config.values:
            if not float(value).is_integer() or not 0 <= value < CLASS_NODATA:
                raise ValueError(
                    f"Layer {config.name!r} value {value:g} is not a class value"
                )
            if lookup[int(value)] != LAYER_NODATA:
                raise ValueError(f"Class value {value:g} is in more than one layer")
            lookup[int(value)] = code
    return lookup


def layer_code(layer_configs: Sequence[LayerExportConfig], layer_name: str) -> int:
    """Return the one-based code of the named layer."""
    for code, config in enumerate(layer_configs, start=1):
        if config.name == layer_name:
            return code
    available = ", ".join(config.name for config in layer_configs)
    raise ValueError(f"Layer {layer_name!r} not found. Available: {available}")


def compare_layer_codes(
    before: np.ndarray,
    after: np.ndarray,
    target: int,
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Return the masks, change and transition arrays for one block.

    ``before`` and ``after`` hold layer codes, with ``LAYER_NODATA`` where a
    cell is in no layer. The returned mask array has shape ``(2, rows, cols)``.
    """
    nodata = (before == LAYER_NODATA) | (after == LAYER_NODATA)
    in_before = before == target
    in_after = after == target

    masks = np.stack([in_before, in_after]).astype(np.uint8)
    masks[0][before == LAYER_NODATA] = MASK_NODATA
    masks[1][after == LAYER_NODATA] = MASK_NODATA

    change = in_after.astype(np.int8) - in_before.astype(np.int8)
    change[nodata] = CHANGE_NODATA

    transition = np.where(
        in_before != in_after,
        before.astype(np.uint8) * 10 + after,
        NO_TRANSITION,
    ).astype(np.uint8)
    transition[nodata] = TRANSITION_NODATA
    return masks, change, transition


def identify_areas_of_change(
    year1_source: str | Path,
    year2_source: str | Path,
    year1: int,
    year2: int,
    output_folder: str | Path,
    *,
    layer_configs: Sequence[LayerExportConfig],
    layer_name: str = DEFAULT_LAYER,
    class_names: Mapping[str, str] | None = None,
    bands: Sequence[int] = DEFAULT_BANDS,
    minimum_confidence: float = DEFAULT_MINIMUM_CONFIDENCE,
    keep_intermediate: bool = False,
    tile: str | None = None,
) -> ChangeResult:
    """Classify both years in memory and write the change outputs.

    Each source is a local VRT or TIFF path, or an HTTP(S) TIFF URL that is
    read directly. ``tile`` names the outputs; it defaults to the year 1
    source's file stem. Existing outputs are replaced: they are quick to
    rebuild.
    """
    if year1 == year2:
        raise ValueError("year1 and year2 must differ")
    selected_bands = tuple(bands)
    if not selected_bands:
        raise ValueError("At least one band must be selected")
    vrts = (_source(year1_source), _source(year2_source))
    tile_name = tile or source_stem(vrts[0])
    if not tile_name:
        raise ValueError(f"Cannot determine tile name from {year1_source}")

    configs = tuple(layer_configs)
    lookup = layer_code_lookup(configs)
    target = layer_code(configs, layer_name)
    names = [config.name for config in configs]
    class_values = np.asarray(selected_bands, dtype=np.uint8)
    groups = band_group_indices(
        selected_bands, band_groups_for_layers(selected_bands, configs)
    )

    destination = Path(output_folder)
    destination.mkdir(parents=True, exist_ok=True)
    paths = tile_output_paths(destination, tile_name, layer_name, year1, year2)
    change_path = paths.change
    transition_path = paths.transition
    csv_path = paths.transitions_csv
    class_paths = paths.class_tiffs
    mask_paths = paths.mask_tiffs

    change_counts = np.zeros(3, dtype=np.int64)  # lost, unchanged, gained
    change_nodata = 0
    transition_counts = np.zeros(100, dtype=np.int64)

    with rasterio.Env(**rasterio_options(), **HTTP_OPTIONS), ExitStack() as stack:
        # GDAL reads these band-interleaved TIFFs far faster through a VRT
        # than when opened directly by URL (about 5 s against 90 s a tile),
        # so a URL source is read through a throwaway local VRT.
        if any(is_url(vrt) for vrt in vrts):
            scratch = Path(stack.enter_context(TemporaryDirectory(prefix="change-vrt-")))
            vrts = tuple(
                create_vrt(vrt, scratch / f"year{index}_{source_stem(vrt)}.vrt")
                if is_url(vrt)
                else vrt
                for index, vrt in enumerate(vrts, start=1)
            )
        sources = [stack.enter_context(rasterio.open(vrt)) for vrt in vrts]
        _require_same_grid(*sources)
        for source in sources:
            unavailable = [band for band in selected_bands if band > source.count]
            if unavailable:
                raise ValueError(
                    f"Selected bands exceed the {source.count} bands of "
                    f"{source.name}: {', '.join(map(str, unavailable))}"
                )

        grid = sources[0]
        profile = {
            "driver": "GTiff",
            "width": grid.width,
            "height": grid.height,
            "count": 1,
            "crs": grid.crs,
            "transform": grid.transform,
            "compress": "deflate",
        }

        def open_output(path: Path, dtype: str, nodata: int, description: str):
            temporary = stack.enter_context(_atomic_output(path))
            dataset = stack.enter_context(
                rasterio.open(
                    temporary, "w", **profile, dtype=dtype, nodata=nodata
                )
            )
            dataset.set_band_description(1, description)
            return dataset

        change_out = open_output(change_path, "int8", CHANGE_NODATA, "year2 - year1")
        transition_out = open_output(
            transition_path, "uint8", TRANSITION_NODATA, "from_code * 10 + to_code"
        )
        transition_out.update_tags(
            **{f"layer_code_{code}": name for code, name in enumerate(names, 1)}
        )
        class_outs = mask_outs = ()
        if keep_intermediate:
            class_outs = tuple(
                open_output(path, "uint8", CLASS_NODATA, "Highest-scoring band")
                for path in class_paths
            )
            mask_outs = tuple(
                open_output(path, "uint8", MASK_NODATA, f"In {layer_name}")
                for path in mask_paths
            )

        for _, window in grid.block_windows(1):
            classes = [
                classify_scores(
                    source.read(selected_bands, window=window),
                    class_values,
                    minimum_confidence,
                    groups,
                )
                for source in sources
            ]
            before, after = (lookup[block] for block in classes)
            masks, change, transition = compare_layer_codes(before, after, target)

            change_out.write(change, 1, window=window)
            transition_out.write(transition, 1, window=window)
            for dataset, block in zip(class_outs, classes):
                dataset.write(block, 1, window=window)
            for dataset, block in zip(mask_outs, masks):
                dataset.write(block, 1, window=window)

            valid = change != CHANGE_NODATA
            change_counts += np.bincount(
                change[valid].astype(np.int64) + 1, minlength=3
            )
            change_nodata += int(change.size - valid.sum())
            moved = (transition != NO_TRANSITION) & (
                transition != TRANSITION_NODATA
            )
            transition_counts += np.bincount(transition[moved], minlength=100)

        cell_hectares = abs(grid.transform.a * grid.transform.e) / 10_000

    transitions = tuple(
        Transition(
            code=code,
            direction="gained" if code % 10 == target else "lost",
            from_layer=names[code // 10 - 1],
            to_layer=names[code % 10 - 1],
            cells=int(cells),
            hectares=round(int(cells) * cell_hectares, 2),
        )
        for code, cells in enumerate(transition_counts)
        if cells
    )
    write_transitions_csv(csv_path, transitions, class_names or {})

    summary = ChangeSummary(
        gained=int(change_counts[2]),
        lost=int(change_counts[0]),
        unchanged=int(change_counts[1]),
        nodata=change_nodata,
    )
    return ChangeResult(
        change_path=change_path,
        transition_path=transition_path,
        transitions_csv_path=csv_path,
        summary=summary,
        transitions=transitions,
        intermediate_paths=(*class_paths, *mask_paths) if keep_intermediate else (),
    )


def write_transitions_csv(
    path: str | Path,
    transitions: Sequence[Transition],
    class_names: Mapping[str, str],
) -> Path:
    """Write one row per transition, largest first within each direction."""
    output = Path(path)
    rows = sorted(transitions, key=lambda item: (item.direction, -item.cells))
    with _atomic_output(output) as temporary:
        with temporary.open("w", newline="", encoding="utf-8") as file:
            writer = csv.writer(file)
            writer.writerow(TRANSITIONS_CSV_FIELDS)
            for item in rows:
                writer.writerow(
                    [
                        item.code,
                        item.direction,
                        item.from_layer,
                        class_names.get(item.from_layer, item.from_layer),
                        item.to_layer,
                        class_names.get(item.to_layer, item.to_layer),
                        item.cells,
                        f"{item.hectares:.2f}",
                    ]
                )
    return output


def is_url(source: str | Path) -> bool:
    """Return whether ``source`` is an HTTP(S) URL rather than a local path."""
    return isinstance(source, str) and urlparse(source).scheme.lower() in {
        "http",
        "https",
    }


def source_stem(source: str | Path) -> str:
    """File stem of a local path or URL: ``.../raster_59G_20_11_12.tif`` gives
    ``raster_59G_20_11_12``."""
    if is_url(source):
        return Path(urlparse(str(source)).path).stem
    return Path(source).stem


def _source(source: str | Path) -> str | Path:
    if is_url(source):
        return str(source)
    path = Path(source)
    if not path.is_file():
        raise FileNotFoundError(f"Raster source not found: {path}")
    return path


def _require_same_grid(first, second) -> None:
    mismatches = [
        name
        for name, a, b in (
            ("CRS", first.crs, second.crs),
            ("transform", first.transform, second.transform),
            ("size", (first.width, first.height), (second.width, second.height)),
        )
        if a != b
    ]
    if mismatches:
        raise ValueError(
            f"Rasters are not on the same grid ({', '.join(mismatches)} differ): "
            f"{first.name} and {second.name}"
        )


@contextmanager
def _atomic_output(output: Path) -> Iterator[Path]:
    """Yield a temporary path beside ``output``; move it into place on success."""
    output.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix="change-", dir=output.parent) as directory:
        temporary = Path(directory) / output.name
        yield temporary
        os.replace(temporary, output)
