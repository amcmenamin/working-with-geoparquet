"""Combine an ``--each-year`` run's CSVs into tables and bar charts.

Reads every ``change-<year1>-<year2>`` subfolder that
``identify-areas-of-change --each-year`` wrote, and saves in the top folder:

* ``<layer>_each_year_<first>_<last>_summary.csv``: one row per year pair:
  gained, lost, net, cumulative net and turnover hectares, plus the tile sums.
* ``..._transitions.csv``: every transition code for every pair.
* ``..._by_tile.csv``: gained, lost and net hectares per tile and pair.
* ``..._by_tile_transitions.csv``: every tile CSV row, stacked.
* ``..._<first>_<last>.xlsx``: the four tables as sheets.
* Bar charts (PNG): gained and lost, net, cumulative net, and by tile.

Hectares come from the merge summaries (``--merge``: true area, overlaps
counted once). If any pair has no merge summary, the tile CSV sums are used
for every pair instead, and the charts say so.

Example::

    uv run report-each-year-change ^
      --input-folder C:\\Data\\forests\\gisborne-change-each-year ^
      --layer plantation_forest --area-name Gisborne
"""

from __future__ import annotations

import argparse
import logging
import re
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from time import perf_counter

import pandas as pd

from src.common.logging_utils import close_logging, configure_logging
from src.forest_typology.identify_areas_of_change import DEFAULT_LAYER


logger = logging.getLogger(__name__)

PAIR_FOLDER = re.compile(r"change-(\d{4})-(\d{4})")
MERGED = "merged"
TILE_SUMS = "tile sums"
DIRECTIONS = ("gained", "lost")
MAX_TILE_SERIES = 4

# Reference data-viz palette: blue/red diverging pair, categorical order, chrome.
GAINED_COLOUR, LOST_COLOUR = "#257de0", "#ec4647"
SERIES_COLOURS = ("#257de0", "#f47230", "#00b894", "#f2a600")
INK, INK_SECONDARY, GRID, AXIS = "#191919", "#666666", "#e7e7e7", "#c2c2c2"


@dataclass(frozen=True)
class YearPairFolder:
    year1: int
    year2: int
    path: Path

    @property
    def pair(self) -> str:
        return f"{self.year1}-{self.year2}"


@dataclass(frozen=True)
class EachYearTables:
    """The combined tables, and whether hectares are merged or tile sums."""

    summary: pd.DataFrame
    transitions: pd.DataFrame
    by_tile: pd.DataFrame
    by_tile_transitions: pd.DataFrame
    basis: str
    first_year: int
    last_year: int


def find_year_pair_folders(folder: str | Path) -> list[YearPairFolder]:
    """The ``change-<year1>-<year2>`` subfolders, in year order."""
    root = Path(folder)
    if not root.is_dir():
        raise FileNotFoundError(f"Input folder not found: {root}")
    found = []
    for path in root.iterdir():
        match = PAIR_FOLDER.fullmatch(path.name)
        if path.is_dir() and match:
            found.append(YearPairFolder(int(match.group(1)), int(match.group(2)), path))
    if not found:
        raise ValueError(
            f"No change-<year1>-<year2> folders in {root}; is it an "
            "identify-areas-of-change --each-year output folder?"
        )
    return sorted(found, key=lambda item: (item.year1, item.year2))


def _with_pair(frame: pd.DataFrame, item: YearPairFolder) -> pd.DataFrame:
    frame = frame.assign(pair=item.pair, year1=item.year1, year2=item.year2)
    front = ["pair", "year1", "year2"]
    return frame[front + [column for column in frame.columns if column not in front]]


def _totals(frame: pd.DataFrame, value: str) -> pd.DataFrame:
    """Gained and lost ``value`` per pair."""
    table = frame.pivot_table(
        index="pair", columns="direction", values=value, aggfunc="sum", fill_value=0
    )
    return table.reindex(columns=list(DIRECTIONS), fill_value=0)


def combine_each_year(folder: str | Path, layer_name: str = DEFAULT_LAYER) -> EachYearTables:
    """Read every pair's merge summary and tile CSV into combined tables."""
    items = find_year_pair_folders(folder)
    merged_parts, tile_parts, missing_merge = [], [], []
    for item in items:
        stem = f"{layer_name}_{item.year1}_{item.year2}"
        tile_csv = item.path / f"all_tiles_{layer_name}_transitions_{item.year1}_{item.year2}.csv"
        if not tile_csv.is_file():
            raise FileNotFoundError(
                f"No {tile_csv.name} in {item.path}; was the run made with --layer {layer_name}?"
            )
        tile_parts.append(_with_pair(pd.read_csv(tile_csv), item))
        summary_csv = item.path / f"forest_change_{stem}_summary.csv"
        if summary_csv.is_file():
            merged_parts.append(_with_pair(pd.read_csv(summary_csv), item))
        else:
            missing_merge.append(item.pair)

    by_tile_transitions = pd.concat(tile_parts, ignore_index=True)
    pairs = [item.pair for item in items]
    if missing_merge:
        logger.warning(
            "No merge summary for %s; using tile CSV sums for every pair "
            "(rerun identify-areas-of-change with --merge for merged areas)",
            ", ".join(missing_merge),
        )
        basis = TILE_SUMS
        transitions = (
            by_tile_transitions.groupby(
                ["pair", "year1", "year2", "code", "direction", "from_layer",
                 "from_class_name", "to_layer", "to_class_name"],
                as_index=False,
            )
            .agg(tiles=("tile", "nunique"), tile_sum_cells=("cells", "sum"), tile_sum_ha=("hectares", "sum"))
        )
        hectares = _totals(transitions, "tile_sum_ha")
    else:
        basis = MERGED
        transitions = pd.concat(merged_parts, ignore_index=True)
        hectares = _totals(transitions, "merged_ha")

    tile_sums = _totals(by_tile_transitions, "hectares")
    summary = pd.DataFrame(index=pd.Index(pairs, name="pair"))
    summary["year1"] = [item.year1 for item in items]
    summary["year2"] = [item.year2 for item in items]
    summary["tiles"] = by_tile_transitions.groupby("pair")["tile"].nunique().reindex(pairs).fillna(0).astype(int)
    summary["gained_ha"] = hectares["gained"].reindex(pairs).fillna(0)
    summary["lost_ha"] = hectares["lost"].reindex(pairs).fillna(0)
    summary["net_ha"] = summary["gained_ha"] - summary["lost_ha"]
    summary["cumulative_net_ha"] = summary["net_ha"].cumsum()
    summary["turnover_ha"] = summary["gained_ha"] + summary["lost_ha"]
    summary["tile_sum_gained_ha"] = tile_sums["gained"].reindex(pairs).fillna(0)
    summary["tile_sum_lost_ha"] = tile_sums["lost"].reindex(pairs).fillna(0)
    summary["basis"] = basis
    summary = summary.reset_index().round(2)

    by_tile = by_tile_transitions.pivot_table(
        index=["pair", "year1", "year2", "tile"], columns="direction",
        values="hectares", aggfunc="sum", fill_value=0,
    ).reindex(columns=list(DIRECTIONS), fill_value=0)
    by_tile.columns = ["gained_ha", "lost_ha"]
    by_tile["net_ha"] = by_tile["gained_ha"] - by_tile["lost_ha"]
    by_tile = by_tile.reset_index().round(2)

    return EachYearTables(
        summary=summary,
        transitions=transitions.round(2),
        by_tile=by_tile,
        by_tile_transitions=by_tile_transitions,
        basis=basis,
        first_year=items[0].year1,
        last_year=items[-1].year2,
    )


def output_stem(layer_name: str, tables: EachYearTables) -> str:
    return f"{layer_name}_each_year_{tables.first_year}_{tables.last_year}"


def write_tables(tables: EachYearTables, folder: str | Path, stem: str) -> list[Path]:
    """Write the four CSVs and a workbook with one sheet per table."""
    root = Path(folder)
    named = {
        "summary": tables.summary,
        "transitions": tables.transitions,
        "by_tile": tables.by_tile,
        "by_tile_transitions": tables.by_tile_transitions,
    }
    paths = []
    for name, frame in named.items():
        path = root / f"{stem}_{name}.csv"
        frame.to_csv(path, index=False)
        paths.append(path)
    workbook = root / f"{stem}.xlsx"
    with pd.ExcelWriter(workbook) as writer:
        for name, frame in named.items():
            frame.to_excel(writer, sheet_name=name, index=False)
    paths.append(workbook)
    return paths


def draw_charts(
    tables: EachYearTables,
    folder: str | Path,
    stem: str,
    *,
    layer_name: str = DEFAULT_LAYER,
    area_name: str | None = None,
) -> list[Path]:
    """Draw the bar charts as PNGs and return their paths."""
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from matplotlib.ticker import FuncFormatter

    logging.getLogger("matplotlib.font_manager").setLevel(logging.ERROR)
    root = Path(folder)
    summary = tables.summary
    pairs = summary["pair"].tolist()
    x = list(range(len(pairs)))
    first, last = tables.first_year, tables.last_year
    layer_label = layer_name.replace("_", " ")
    place = f"{area_name}: " if area_name else ""
    source = (
        "Source: ForTy v2_beta, identify-areas-of-change --each-year --merge. "
        "Merged true area, overlaps counted once."
        if tables.basis == MERGED
        else "Source: ForTy v2_beta, identify-areas-of-change --each-year. "
        "Tile CSV sums (no --merge): overlapping tiles are counted twice."
    )
    hectares = FuncFormatter(lambda value, _: f"{value:,.0f}")
    style = {
        "font.family": ["Segoe UI", "DejaVu Sans"], "font.size": 11, "text.color": INK,
        "axes.edgecolor": AXIS, "axes.labelcolor": INK_SECONDARY,
        "xtick.color": INK_SECONDARY, "ytick.color": INK_SECONDARY,
        "axes.spines.top": False, "axes.spines.right": False, "axes.spines.left": False,
        "axes.grid": True, "axes.grid.axis": "y", "grid.color": GRID, "grid.linewidth": 0.8,
        "axes.axisbelow": True, "legend.frameon": False,
    }
    written: list[Path] = []

    def finish(fig, ax, title: str, subtitle: str, name: str, note: str = source) -> None:
        if ax is not None:
            ax.set_title(title, loc="left", fontsize=15, fontweight="bold", color=INK, pad=26)
            ax.text(0, 1.02, subtitle, transform=ax.transAxes, fontsize=11,
                    color=INK_SECONDARY, va="bottom")
        fig.text(0.01, 0.01, note, fontsize=8.5, color=INK_SECONDARY)
        fig.tight_layout(rect=(0, 0.03, 1, 0.97 if ax is None else 1))
        path = root / f"{stem}_{name}.png"
        fig.savefig(path, dpi=160)
        plt.close(fig)
        written.append(path)

    def axes_style(ax) -> None:
        ax.yaxis.set_major_formatter(hectares)
        ax.tick_params(axis="both", length=0)

    def signed_bars(ax, values: pd.Series) -> None:
        bars = ax.bar(x, values, 0.6, color=[GAINED_COLOUR if v >= 0 else LOST_COLOUR for v in values])
        ax.axhline(0, color=AXIS, linewidth=1)
        for bar, value in zip(bars, values):
            ax.annotate(
                f"{value:+,.0f}", (bar.get_x() + bar.get_width() / 2, value),
                xytext=(0, 4 if value >= 0 else -4), textcoords="offset points",
                ha="center", va="bottom" if value >= 0 else "top", fontsize=10, color=INK,
            )
        low, high = min(0.0, values.min()), max(0.0, values.max())
        span = (high - low) or 1.0
        ax.set_ylim(low - span * 0.12, high + span * 0.12)

    with plt.rc_context(style):
        # Gained and lost per pair.
        fig, ax = plt.subplots(figsize=(10, 5.2))
        width = 0.38
        ax.bar([i - width / 2 - 0.01 for i in x], summary["gained_ha"], width, color=GAINED_COLOUR, label="Gained")
        ax.bar([i + width / 2 + 0.01 for i in x], summary["lost_ha"], width, color=LOST_COLOUR, label="Lost")
        ax.set_xticks(x, pairs)
        ax.set_ylabel("Hectares")
        ax.legend(loc="upper right", ncols=2)
        axes_style(ax)
        finish(fig, ax, f"{place}{layer_label} gained and lost each year",
               f"Hectares by year pair, {first} to {last}", "gained_lost")

        # Net per pair.
        fig, ax = plt.subplots(figsize=(10, 5.2))
        signed_bars(ax, summary["net_ha"])
        ax.set_xticks(x, pairs)
        ax.set_ylabel("Hectares")
        axes_style(ax)
        finish(fig, ax, f"{place}net {layer_label} change each year",
               f"Gained minus lost. Net over {first} to {last}: {summary['net_ha'].sum():+,.0f} ha",
               "net")

        # Cumulative net.
        fig, ax = plt.subplots(figsize=(10, 5.2))
        signed_bars(ax, summary["cumulative_net_ha"])
        ax.set_xticks(x, [f"to {year}" for year in summary["year2"]])
        ax.set_ylabel("Hectares")
        axes_style(ax)
        finish(fig, ax, f"{place}cumulative net {layer_label} change since {first}",
               "Running total of the yearly net change", "cumulative_net")

        # Gained and lost by tile, two panels on one scale.
        tiles = sorted(tables.by_tile["tile"].unique())
        if len(tiles) > MAX_TILE_SERIES:
            logger.info(
                "%s tiles: more than %s, so no by-tile chart; see the by_tile CSV",
                len(tiles), MAX_TILE_SERIES,
            )
        elif tiles:
            fig, axes = plt.subplots(1, 2, figsize=(14, 5.2), sharey=True)
            width = 0.8 / len(tiles)
            for ax, column, heading in zip(axes, ("gained_ha", "lost_ha"), ("Gained", "Lost")):
                for index, tile in enumerate(tiles):
                    values = (
                        tables.by_tile[tables.by_tile["tile"] == tile]
                        .set_index("pair")[column].reindex(pairs).fillna(0)
                    )
                    offset = (index - (len(tiles) - 1) / 2) * width
                    ax.bar([i + offset for i in x], values, width * 0.95,
                           color=SERIES_COLOURS[index], label=tile.removeprefix("raster_"))
                ax.set_xticks(x, pairs, fontsize=9)
                ax.set_title(heading, loc="left", fontsize=12, fontweight="bold", color=INK)
                axes_style(ax)
            axes[0].set_ylabel("Hectares")
            axes[1].legend(loc="upper right")
            fig.suptitle(f"{place}{layer_label} gained and lost by tile", x=0.01, ha="left",
                         fontsize=15, fontweight="bold", color=INK)
            finish(fig, None, "", "", "by_tile",
                   note="Source: tile CSVs (tile grid area, before merging).")
    return written


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument(
        "--input-folder",
        type=Path,
        required=True,
        help="The --output-folder of an identify-areas-of-change --each-year run.",
    )
    parser.add_argument(
        "--layer",
        default=DEFAULT_LAYER,
        help=f"Layer the run tracked (default: {DEFAULT_LAYER}).",
    )
    parser.add_argument(
        "--area-name",
        help="Name shown at the start of chart titles, such as Gisborne (default: none).",
    )
    parser.add_argument(
        "--no-charts", action="store_true", help="Write the tables only."
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = _parser()
    arguments = parser.parse_args(argv)
    if not arguments.input_folder.is_dir():
        parser.error(f"Input folder not found: {arguments.input_folder}")
    log_path = configure_logging(
        logger,
        arguments.input_folder / f"report_each_year_change_{arguments.layer}.log",
        stdout=True,
    )
    start = perf_counter()
    logger.info("Start time: %s", datetime.now().astimezone().isoformat(timespec="seconds"))
    try:
        try:
            tables = combine_each_year(arguments.input_folder, arguments.layer)
        except (FileNotFoundError, ValueError) as error:
            logger.error("%s", error)
            parser.error(str(error))
        stem = output_stem(arguments.layer, tables)
        logger.info("Log file: %s", log_path)
        logger.info(
            "Year pairs: %s (%s to %s); hectares: %s",
            len(tables.summary), tables.first_year, tables.last_year, tables.basis,
        )
        for path in write_tables(tables, arguments.input_folder, stem):
            logger.info("Table: %s", path)
        if not arguments.no_charts:
            for path in draw_charts(
                tables, arguments.input_folder, stem,
                layer_name=arguments.layer, area_name=arguments.area_name,
            ):
                logger.info("Chart: %s", path)
        for row in tables.summary.itertuples():
            logger.info(
                "  %s: gained %.2f ha, lost %.2f ha, net %+.2f ha, cumulative %+.2f ha",
                row.pair, row.gained_ha, row.lost_ha, row.net_ha, row.cumulative_net_ha,
            )
        return 0
    finally:
        logger.info("End time: %s", datetime.now().astimezone().isoformat(timespec="seconds"))
        logger.info("Elapsed time: %s", timedelta(seconds=perf_counter() - start))
        close_logging(logger)


if __name__ == "__main__":
    sys.exit(main())
