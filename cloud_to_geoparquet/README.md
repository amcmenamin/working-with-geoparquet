# Cloud To GeoParquet

Two command-line tools built on [DuckDB](https://duckdb.org/) and its **spatial**
extension:

- **GeoParquet extractor** (**src.run\_extract\_geoparquet**,
  **src.run\_extract\_stac\_geoparquet**): reads remote GeoParquet 1.1 layers (LINZ
  NZ Topo, Overture, OpenStreetMap LayerCake and others) and keeps the features
  inside one or more bounding boxes. Output is local GeoParquet files, DuckDB
  tables, or a **DuckDB catalog**: a **.duckdb** database of views.
- **STAC GeoParquet creator** (**src.run\_create\_stac**): reads a STAC Catalog or
  Collection (JSON, local or HTTP(S)) and writes a **STAC GeoParquet catalog**:
  one [stac-geoparquet](https://github.com/stac-utils/stac-geoparquet)
  **.parquet** file.

## Two Kinds Of Catalog

"Catalog" means different things in this project. The docs use these terms:

| Term | What it is | Made by | File |
| --- | --- | --- | --- |
| **STAC Catalog** | The source STAC JSON tree of Catalogs, Collections and Items, such as LINZ's **data/catalog.json** | The data publisher | **catalog.json**, **collection.json** |
| **STAC GeoParquet catalog** | A metadata index: one row per STAC Collection or Item, with its bbox, properties and asset hrefs. It holds no feature data | **src.run\_create\_stac** | One **.parquet** file |
| **DuckDB catalog** | A DuckDB database with one view per GeoParquet file or remote layer, plus **datasets**, **downloads** and **extents** metadata tables | **src.run\_extract\_geoparquet** (**--create-catalog**, **--catalog-only**, **--catalog-folder**) | **catalog.duckdb**, or the name given with **--catalog-name** |

How they fit together:

```text
STAC Catalog (JSON)
  └─ src.run_create_stac ───────────► STAC GeoParquet catalog (.parquet)
                                        └─ src.run_extract_stac_geoparquet ─► GeoParquet layer files

Remote GeoParquet layers
  └─ src.run_extract_geoparquet ────► GeoParquet layer files
                                      + DuckDB catalog (.duckdb views)
```

The two outputs are independent. A STAC GeoParquet catalog is a GeoParquet
file itself, so it can also be added as a view in a DuckDB catalog with
**--catalog-folder**; that does not turn one into the other.

Option names follow the same split: **--catalog-depth** and
**--recursive-catalogs** belong to **src.run\_create\_stac** and describe the STAC
Catalog; **--create-catalog**, **--catalog-only**, **--catalog-folder** and
**--catalog-name** belong to **src.run\_extract\_geoparquet** and describe the DuckDB
catalog.

## Documentation

This README is for developers. To run the tools, see:

| Document | Covers |
| --- | --- |
| [README_SAMPLE_WORKFLOWS.md](README_SAMPLE_WORKFLOWS.md) | Worked examples: NZ topographic data, NZ imagery and existing STAC GeoParquet catalogs |
| [USER_GUIDE.md](USER_GUIDE.md) | Every extractor option, named bboxes, Docker and example runs |
| [USER_GUIDE_CATALOG_OPTIONS.md](USER_GUIDE_CATALOG_OPTIONS.md) | DuckDB catalogs: choosing between downloaded files, remote views, existing local files and DuckDB tables |
| [USER_GUIDE_CREATE_PARQUET_STAC.md](USER_GUIDE_CREATE_PARQUET_STAC.md) | Creating a STAC GeoParquet catalog from STAC JSON |
| [README_DUCKDB_SQL.md](README_DUCKDB_SQL.md) | Example DuckDB SQL for STAC GeoParquet catalogs and DuckDB catalogs |
| [src/README_CODE.md](src/README_CODE.md) | How the modules fit together |
| [PYINSTALLER.md](PYINSTALLER.md) | Building the standalone executables (one per tool) |
| [runtime-release/README.md](runtime-release/README.md) | Using the released executables |

## Requirements

- Python 3.11 or newer
- [uv](https://docs.astral.sh/uv/)
- Network access to the data sources and the DuckDB extension repository
  (**spatial** and **httpfs** are installed on first use)

## Setup

Run every command from this folder (the one containing **pyproject.toml**):

```powershell
uv sync
uv run geoparquet-extract --help
uv run create-parquet-stac --help
uv run stac-geoparquet-extract --help
```

These uv commands have the same names as the released executables
(**geoparquet-extract.exe** and so on), so a command line works in both. See
[runtime-release/README.md](runtime-release/README.md#executables-and-uv-commands).
The longer form, such as `uv run python -m src.run_extract_geoparquet`, still
works and is what the other guides show.

Write the unique first path component from each root Catalog **child** href to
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
│   ├── geoparquet_catalog.py            DuckDB catalog (.duckdb) of Parquet-backed views
│   ├── create_parquet_stac.py           STAC JSON to a STAC GeoParquet catalog (.parquet)
│   ├── run_extract_geoparquet.py        Extractor CLI
│   ├── run_extract_stac_geoparquet.py   Extract the layers listed in a STAC GeoParquet catalog
│   └── run_create_stac.py               STAC GeoParquet catalog CLI (adds timing)
├── utils/
│   ├── check_geoparquet_files.py        Check geo metadata CRS/bbox against geometries
│   ├── print_geoparquet_crs.py          Print each file's CRS
│   └── get_unique_top_catalog_names.py  Top-level names from a STAC Catalog
├── tests/                               pytest suite
├── stac_examples/                       Sample STAC GeoParquet outputs
├── Dockerfile                           Container image for the extractor
└── geoparquet-extract.spec              PyInstaller build spec (all three tools)
```

Modules import **from src.\<module\>** first and fall back to **from \<module\>**, so
the same code runs as a package from this folder, as a script from **src/**, and
as a PyInstaller executable. See [src/README_CODE.md](src/README_CODE.md).

## Python API

**GeoParquetLayer** queries and exports one remote layer:

```python
from src.extract_geoparquet_layer import GeoParquetLayer

airports = GeoParquetLayer(
    "https://d1jzh93b1t1cv.cloudfront.net/data",
    "airport",
    "CHATHAM_ISLANDS",
)
rows = airports.query_bbox()
```

**bbox** defaults to **"NZ\_MAINLAND"**. It accepts a name from
**src/config/nz\_names\_bboxes.yml** or an explicit **(west, south, east, north)**
tuple:

```python
custom_area = GeoParquetLayer(
    "https://d1jzh93b1t1cv.cloudfront.net/data",
    "airport",
    (174.7, -41.4, 174.9, -41.2),
)
```

**query\_bbox()** first filters on the GeoParquet 1.1 **bbox** covering column with
overlap comparisons, then runs **ST\_Intersects** for the exact geometry test. The
source must provide root-level **geometry** and **bbox** columns, and **bbox** must
contain **xmin**, **ymin**, **xmax** and **ymax**.

Export with DuckDB **COPY** (Zstandard compression):

```python
output, copy_sql = airports.export_bbox()
print(output)    # exports/nztopo/airport.parquet
print(copy_sql)  # the full DuckDB COPY command

output, copy_sql = airports.export_new_zealand()      # all NZ_BBOXES in one file
split_paths = airports.split_geometry_types(output)   # one file per geometry type
```

Exports are written to a temporary file and moved into place, so a failed
export never leaves a partial file or removes the previous one.

**query\_new\_zealand()** and **export\_new\_zealand()** use the class's **NZ\_BBOXES**
set: the mainland plus the Chatham, Snares, Auckland, Campbell, Antipodes,
Bounty and Kermadec (Raoul, Macauley and Curtis) Islands. Separate bboxes keep
the dispersed islands from becoming one ocean-sized query area.

The STAC creator's entry point is **create\_stac\_geoparquet()** in
**src/create\_parquet\_stac.py**; see
[Using The Python API](USER_GUIDE_CREATE_PARQUET_STAC.md#using-the-python-api).

## Docker (exists but under review)

```powershell
docker build -t geoparquet-export .
docker run --rm -v "${PWD}/exports:/app/src/exports" geoparquet-export --layer-names airport --bbox-name CHATHAM_ISLANDS
```

The image's working folder is **/app/src**, so mount the output folder at
**/app/src/exports**. Arguments after the image name go to the extractor. See
[USER_GUIDE.md](USER_GUIDE.md#docker) for more, including WSL containers.
