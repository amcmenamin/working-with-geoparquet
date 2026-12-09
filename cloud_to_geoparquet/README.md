# Cloud To GeoParquet

Two command-line tools built on [DuckDB](https://duckdb.org/) and its `spatial`
extension:

- **GeoParquet extractor** (`src.run_extract_geoparquet`,
  `src.run_extract_stac_geoparquet`): reads remote GeoParquet 1.1 layers (LINZ
  NZ Topo, Overture, OpenStreetMap LayerCake and others) and keeps the features
  inside one or more bounding boxes. Output is local GeoParquet files, DuckDB
  tables, or a DuckDB catalog of views.
- **STAC GeoParquet creator** (`src.run_create_stac`): reads a STAC Catalog or
  Collection (JSON, local or HTTP(S)) and writes one
  [stac-geoparquet](https://github.com/stac-utils/stac-geoparquet) file.

This README is for developers. To run the tools, see:

| Document | Covers |
| --- | --- |
| [USER_GUIDE.md](USER_GUIDE.md) | Every extractor option, named bboxes, Docker and example runs |
| [USER_GUIDE_CATALOG_OPTIONS.md](USER_GUIDE_CATALOG_OPTIONS.md) | Choosing between downloaded files, remote catalogs, local catalogs and DuckDB tables |
| [USER_GUIDE_CREATE_PARQUET_STAC.md](USER_GUIDE_CREATE_PARQUET_STAC.md) | Creating STAC GeoParquet and extracting layers from it |
| [README_DUCKDB_SQL.md](README_DUCKDB_SQL.md) | Example DuckDB SQL for querying STAC tables, views and catalogs |
| [src/README_CODE.md](src/README_CODE.md) | How the modules fit together |
| [PYINSTALLER.md](PYINSTALLER.md) | Building the standalone executable |
| [runtime-release/README.md](runtime-release/README.md) | Using the released executable |

## Requirements

- Python 3.11 or newer
- [uv](https://docs.astral.sh/uv/)
- Network access to the data sources and the DuckDB extension repository
  (`spatial` and `httpfs` are installed on first use)

## Setup

Run every command from this folder (the one containing `pyproject.toml`):

```powershell
uv sync
uv run python -m src.run_extract_geoparquet --help
uv run python -m src.run_create_stac --help
uv run python -m src.run_extract_stac_geoparquet --help
```

Write the unique first path component from each root Catalog `child` href to
a CSV file:

```powershell
uv run python -m utils.get_unique_top_catalog_names `
  https://nz-imagery.s3.ap-southeast-2.amazonaws.com/catalog.json `
  exports\nz_imagery_top_catalog_names.csv
```

## Tests

```powershell
uv run python -m pytest -q
```

## Project Layout

```text
cloud_to_geoparquet/
├── src/
│   ├── config/                          YAML sources, layers and named bboxes
│   ├── configuration.py                 Config loader
│   ├── named_bboxes.py                  Named bbox loader
│   ├── read_aoi.py                      GeoPackage extents
│   ├── extract_geoparquet_layer.py      GeoParquetLayer: query and export one layer
│   ├── geoparquet_catalog.py            DuckDB catalog of Parquet-backed views
│   ├── create_parquet_stac.py           STAC JSON to STAC GeoParquet
│   ├── run_extract_geoparquet.py        Extractor CLI
│   ├── run_extract_stac_geoparquet.py   Extract the layers listed in a STAC GeoParquet file
│   └── run_create_stac.py               STAC creator CLI (adds timing)
├── utils/
│   ├── check_geoparquet_files.py        Check geo metadata CRS/bbox against geometries
│   ├── print_geoparquet_crs.py          Print each file's CRS
│   └── get_unique_top_catalog_names.py  Top-level names from a STAC Catalog
├── tests/                               pytest suite
├── stac_examples/                       Sample STAC GeoParquet outputs
├── Dockerfile                           Container image for the extractor
└── geoparquet-extract.spec              PyInstaller build spec
```

Modules import `from src.<module>` first and fall back to `from <module>`, so
the same code runs as a package from this folder, as a script from `src/`, and
as a PyInstaller executable. See [src/README_CODE.md](src/README_CODE.md).

## Python API

`GeoParquetLayer` queries and exports one remote layer:

```python
from src.extract_geoparquet_layer import GeoParquetLayer

airports = GeoParquetLayer(
    "https://d1jzh93b1t1cv.cloudfront.net/data",
    "airport",
    "CHATHAM_ISLANDS",
)
rows = airports.query_bbox()
```

`bbox` defaults to `"NZ_MAINLAND"`. It accepts a name from
`src/config/nz_names_bboxes.yml` or an explicit `(west, south, east, north)`
tuple:

```python
custom_area = GeoParquetLayer(
    "https://d1jzh93b1t1cv.cloudfront.net/data",
    "airport",
    (174.7, -41.4, 174.9, -41.2),
)
```

`query_bbox()` first filters on the GeoParquet 1.1 `bbox` covering column with
overlap comparisons, then runs `ST_Intersects` for the exact geometry test. The
source must provide root-level `geometry` and `bbox` columns, and `bbox` must
contain `xmin`, `ymin`, `xmax` and `ymax`.

Export with DuckDB `COPY` (Zstandard compression):

```python
output, copy_sql = airports.export_bbox()
print(output)    # exports/nztopo/airport.parquet
print(copy_sql)  # the full DuckDB COPY command

output, copy_sql = airports.export_new_zealand()      # all NZ_BBOXES in one file
split_paths = airports.split_geometry_types(output)   # one file per geometry type
```

Exports are written to a temporary file and moved into place, so a failed
export never leaves a partial file or removes the previous one.

`query_new_zealand()` and `export_new_zealand()` use the class's `NZ_BBOXES`
set: the mainland plus the Chatham, Snares, Auckland, Campbell, Antipodes,
Bounty and Kermadec (Raoul, Macauley and Curtis) Islands. Separate bboxes keep
the dispersed islands from becoming one ocean-sized query area.

The STAC creator's entry point is `create_stac_geoparquet()` in
`src/create_parquet_stac.py`; see
[Using The Python API](USER_GUIDE_CREATE_PARQUET_STAC.md#using-the-python-api).

## Docker

```powershell
docker build -t geoparquet-export .
docker run --rm -v "${PWD}/exports:/app/src/exports" geoparquet-export --layer-names airport --bbox-name CHATHAM_ISLANDS
```

The image's working folder is `/app/src`, so mount the output folder at
`/app/src/exports`. Arguments after the image name go to the extractor. See
[USER_GUIDE.md](USER_GUIDE.md#docker) for more, including WSL containers.
