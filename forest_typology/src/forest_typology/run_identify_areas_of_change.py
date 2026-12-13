"""Find where a forest typology layer changed between two years, tile by tile.

Pairs the VRT files in ``--year1-folder`` and ``--year2-folder`` by file name
and, for each pair, writes a change raster, a transition raster and a
transitions CSV for one layer (default ``plantation_forest``). A combined
``all_tiles_<layer>_transitions_<year1>_<year2>.csv`` lists every tile's
transitions, and the log ends with totals across all tiles.

Tiles whose outputs already exist are skipped unless ``--overwrite`` is
given, so an interrupted run can be restarted. A tile that fails is logged
and the run moves on; the exit code is 1 if any tile failed.

Example::

    uv run identify-areas-of-change ^
      --year1-folder C:\\Data\\forests\\forest-typology-2017 ^
      --year2-folder C:\\Data\\forests\\forest-typology-2025 ^
      --year1 2017 --year2 2025 ^
      --output-folder C:\\Data\\forests\\change-2017-2025
"""

from __future__ import annotations

import argparse
import csv
import os
import sys
from collections import defaultdict
from collections.abc import Sequence
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import NamedTemporaryFile
from time import perf_counter

from src.common.logging_utils import close_logging, configure_logging
from src.forest_typology.add_forest_class_name import (
    DEFAULT_CLASSES_PATH,
    load_class_names,
)
from src.forest_typology.classify_and_export_forest_typology import (
    DEFAULT_BANDS,
    DEFAULT_LAYERS_PATH,
    DEFAULT_MINIMUM_CONFIDENCE,
    load_layer_configs,
)
from src.forest_typology.identify_areas_of_change import (
    DEFAULT_LAYER,
    TRANSITIONS_CSV_FIELDS,
    identify_areas_of_change,
    layer_code,
    layer_code_lookup,
    logger,
    tile_output_paths,
)


DEFAULT_PATTERN = "*.vrt"


def pair_vrts(
    year1_folder: str | Path,
    year2_folder: str | Path,
    pattern: str = DEFAULT_PATTERN,
) -> tuple[list[tuple[Path, Path]], list[Path], list[Path]]:
    """Pair VRTs with the same name in both folders.

    Returns the pairs sorted by name, then the VRTs found only in year 1 and
    only in year 2.
    """
    folders = (Path(year1_folder), Path(year2_folder))
    for folder in folders:
        if not folder.is_dir():
            raise FileNotFoundError(f"Folder not found: {folder}")
    found = [
        {path.name: path for path in folder.glob(pattern) if path.suffix.lower() == ".vrt"}
        for folder in folders
    ]
    shared = sorted(found[0].keys() & found[1].keys())
    pairs = [(found[0][name], found[1][name]) for name in shared]
    only1 = [found[0][name] for name in sorted(found[0].keys() - found[1].keys())]
    only2 = [found[1][name] for name in sorted(found[1].keys() - found[0].keys())]
    return pairs, only1, only2


def write_combined_csv(
    path: str | Path,
    tile_csvs: Sequence[tuple[str, Path]],
) -> list[dict[str, str]]:
    """Concatenate tile transition CSVs with a leading ``tile`` column."""
    output = Path(path)
    rows: list[dict[str, str]] = []
    for tile, tile_csv in tile_csvs:
        with tile_csv.open(newline="", encoding="utf-8") as file:
            rows.extend({"tile": tile, **row} for row in csv.DictReader(file))

    with NamedTemporaryFile(
        "w",
        newline="",
        encoding="utf-8",
        dir=output.parent,
        prefix=f"{output.stem}-",
        suffix=".csv",
        delete=False,
    ) as file:
        writer = csv.DictWriter(file, fieldnames=("tile", *TRANSITIONS_CSV_FIELDS))
        writer.writeheader()
        writer.writerows(rows)
    os.replace(file.name, output)
    return rows


def log_totals(rows: Sequence[dict[str, str]]) -> None:
    """Log cells and hectares per transition code summed across tiles."""
    totals: dict[tuple[str, str, str, str], list[float]] = defaultdict(
        lambda: [0, 0.0]
    )
    for row in rows:
        key = (row["direction"], row["code"], row["from_layer"], row["to_layer"])
        totals[key][0] += int(row["cells"])
        totals[key][1] += float(row["hectares"])
    logger.info("Totals across tiles:")
    for (direction, code, from_layer, to_layer), (cells, hectares) in sorted(
        totals.items(), key=lambda item: (item[0][0], -item[1][0])
    ):
        logger.info(
            "  %-6s %2s %s -> %s: %s cells, %.2f ha",
            direction,
            code,
            from_layer,
            to_layer,
            int(cells),
            hectares,
        )


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "--year1-folder",
        type=Path,
        required=True,
        help="Folder of VRTs for the earlier year.",
    )
    parser.add_argument(
        "--year2-folder",
        type=Path,
        required=True,
        help="Folder of VRTs for the later year.",
    )
    parser.add_argument("--year1", type=int, required=True, help="Earlier year.")
    parser.add_argument("--year2", type=int, required=True, help="Later year.")
    parser.add_argument(
        "--output-folder",
        type=Path,
        required=True,
        help="Folder for the change outputs and log.",
    )
    parser.add_argument(
        "--pattern",
        default=DEFAULT_PATTERN,
        help=(
            "File name pattern for the VRTs to process, such as "
            f"raster_59G_*.vrt (default: {DEFAULT_PATTERN})."
        ),
    )
    parser.add_argument(
        "--layer",
        default=DEFAULT_LAYER,
        help=f"Layer name from the layers YAML (default: {DEFAULT_LAYER}).",
    )
    parser.add_argument(
        "--layers-path",
        type=Path,
        default=DEFAULT_LAYERS_PATH,
        help=f"Layers YAML (default: {DEFAULT_LAYERS_PATH}).",
    )
    parser.add_argument(
        "--classes-path",
        type=Path,
        default=DEFAULT_CLASSES_PATH,
        help=f"Class names YAML for the CSVs (default: {DEFAULT_CLASSES_PATH}).",
    )
    parser.add_argument(
        "--bands",
        type=int,
        nargs="+",
        default=list(DEFAULT_BANDS),
        help="One-based bands to classify (default: 1 2 4 5 6 7).",
    )
    parser.add_argument(
        "--minimum-confidence",
        type=float,
        default=DEFAULT_MINIMUM_CONFIDENCE,
        help="Minimum winning score (default: 130).",
    )
    parser.add_argument(
        "--keep-intermediate",
        action="store_true",
        help="Also write each year's class and layer-mask TIFFs.",
    )
    parser.add_argument(
        "--overwrite",
        action="store_true",
        help="Rebuild tiles whose outputs already exist; they are skipped by default.",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = _parser()
    arguments = parser.parse_args(argv)
    year1, year2, layer_name = arguments.year1, arguments.year2, arguments.layer
    output_folder = arguments.output_folder
    log_path = configure_logging(
        logger,
        output_folder / f"identify_areas_of_change_{year1}_{year2}.log",
        stdout=True,
    )
    start_counter = perf_counter()
    logger.info("Start time: %s", datetime.now().astimezone().isoformat(timespec="seconds"))
    try:
        try:
            if year1 == year2:
                raise ValueError("--year1 and --year2 must differ")
            layer_configs = load_layer_configs(arguments.layers_path)
            layer_code(layer_configs, layer_name)
            layer_code_lookup(layer_configs)
            class_names = load_class_names(arguments.classes_path)
            pairs, only1, only2 = pair_vrts(
                arguments.year1_folder, arguments.year2_folder, arguments.pattern
            )
            if not pairs:
                raise ValueError(
                    f"No VRTs matching {arguments.pattern!r} are in both "
                    f"{arguments.year1_folder} and {arguments.year2_folder}"
                )
        except (FileNotFoundError, ValueError) as error:
            logger.error("%s", error)
            parser.error(str(error))

        logger.info("Log file: %s", log_path)
        logger.info("Year 1: %s (%s)", year1, arguments.year1_folder)
        logger.info("Year 2: %s (%s)", year2, arguments.year2_folder)
        logger.info("Layer: %s", layer_name)
        logger.info("Tile pairs: %s", len(pairs))
        for path in only1:
            logger.warning("No %s VRT for %s; skipped", year2, path.name)
        for path in only2:
            logger.warning("No %s VRT for %s; skipped", year1, path.name)

        tile_csvs: list[tuple[str, Path]] = []
        processed = skipped = failed = 0
        for index, (vrt1, vrt2) in enumerate(pairs, start=1):
            tile = vrt1.stem
            prefix = f"[{index}/{len(pairs)}] {tile}"
            paths = tile_output_paths(output_folder, tile, layer_name, year1, year2)
            done = all(
                path.is_file()
                for path in (paths.change, paths.transition, paths.transitions_csv)
            )
            if done and not arguments.overwrite:
                logger.info("%s: outputs exist; skipped", prefix)
                tile_csvs.append((tile, paths.transitions_csv))
                skipped += 1
                continue
            try:
                result = identify_areas_of_change(
                    vrt1,
                    vrt2,
                    year1,
                    year2,
                    output_folder,
                    layer_configs=layer_configs,
                    layer_name=layer_name,
                    class_names=class_names,
                    bands=arguments.bands,
                    minimum_confidence=arguments.minimum_confidence,
                    keep_intermediate=arguments.keep_intermediate,
                )
            except Exception as error:  # keep going: one bad tile is not the run
                logger.error("%s: failed: %s", prefix, error)
                failed += 1
                continue
            summary = result.summary
            logger.info(
                "%s: gained %s, lost %s, unchanged %s, nodata %s cells",
                prefix,
                summary.gained,
                summary.lost,
                summary.unchanged,
                summary.nodata,
            )
            tile_csvs.append((tile, result.transitions_csv_path))
            processed += 1

        combined_path = (
            output_folder / f"all_tiles_{layer_name}_transitions_{year1}_{year2}.csv"
        )
        rows = write_combined_csv(combined_path, tile_csvs)
        logger.info("Combined CSV: %s", combined_path)
        log_totals(rows)
        logger.info(
            "Tiles processed: %s, skipped: %s, failed: %s",
            processed,
            skipped,
            failed,
        )
        return 1 if failed else 0
    finally:
        logger.info("End time: %s", datetime.now().astimezone().isoformat(timespec="seconds"))
        logger.info("Elapsed time: %s", timedelta(seconds=perf_counter() - start_counter))
        close_logging(logger)


if __name__ == "__main__":
    sys.exit(main())
