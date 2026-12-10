"""Create a local multi-band VRT from a local or HTTP(S) TIFF.

Every source TIFF band remains an individual VRT band. A local source defaults
to the same folder and stem with a ``.vrt`` extension. An HTTP(S) source
requires ``--output`` because its VRT must be stored locally.

A VRT references the source raster instead of copying its pixel data. VRTs
created from HTTP(S) sources therefore require continued network access when
they are opened.

Examples::

    uv run create-single-tiff-vrt C:\\data\\source.tiff

    uv run create-single-tiff-vrt ^
      https://example.com/source.tif --output C:\\data\\source.vrt
"""

from __future__ import annotations

import argparse
import os
import sys
from collections.abc import Sequence
from pathlib import Path
from urllib.parse import urlparse

from rasterio.shutil import copy as copy_raster


TIFF_EXTENSIONS = {".tif", ".tiff"}


def create_vrt(
    source_path: str | Path,
    output_path: str | Path | None = None,
    *,
    overwrite: bool = False,
) -> Path:
    """Create a local VRT whose bands correspond to the source TIFF bands.

    ``output_path`` is required for HTTP(S) sources and optional for local
    sources. Existing output is protected unless ``overwrite`` is true.
    """
    source_value = str(source_path)
    parsed_source = urlparse(source_value)
    is_http = parsed_source.scheme.lower() in {"http", "https"}

    if is_http:
        source: str | Path = source_value
        source_suffix = Path(parsed_source.path).suffix.lower()
        if output_path is None:
            raise ValueError("An output path is required for an HTTP(S) source")
    else:
        source = Path(source_path)
        if not source.is_file():
            raise FileNotFoundError(f"TIFF file not found: {source}")
        source_suffix = source.suffix.lower()

    if source_suffix not in TIFF_EXTENSIONS:
        raise ValueError(f"Source must be a .tif or .tiff file: {source}")

    output = (
        Path(output_path)
        if output_path is not None
        else Path(source).with_suffix(".vrt")
    )
    if output.suffix.lower() != ".vrt":
        raise ValueError(f"Output must be a .vrt file: {output}")
    if output.exists() and not overwrite:
        raise FileExistsError(f"Output file already exists: {output}")

    output.parent.mkdir(parents=True, exist_ok=True)
    temporary_output = output.with_name(f".{output.name}.tmp")
    temporary_output.unlink(missing_ok=True)
    try:
        copy_raster(source, temporary_output, driver="VRT", strict=True)
        os.replace(temporary_output, output)
    finally:
        temporary_output.unlink(missing_ok=True)

    return output


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("tiff", help="Source local or HTTP(S) .tif/.tiff file")
    parser.add_argument(
        "--output",
        type=Path,
        help="Local output .vrt path; required for an HTTP(S) source.",
    )
    parser.add_argument(
        "--overwrite",
        action="store_true",
        help="Replace an existing VRT file.",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    arguments = _parser().parse_args(argv)
    try:
        output = create_vrt(
            arguments.tiff,
            arguments.output,
            overwrite=arguments.overwrite,
        )
    except (FileNotFoundError, FileExistsError, ValueError) as error:
        print(f"Error: {error}", file=sys.stderr)
        return 1
    print(f"VRT saved to {output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
