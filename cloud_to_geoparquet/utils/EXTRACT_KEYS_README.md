# extract_keys_from_stac_parquet.py

Extract specified fields from a STAC GeoParquet file and write them to a new GeoParquet file.

## Usage

```bash
uv run python utils/extract_keys_from_stac_parquet.py INPUT OUTPUT [OPTIONS]
```

## Examples

### Extract default fields
Extracts: `collection`, `id`, `assets.visual.href`, `linz:region`, `linz:slug`, `gsd`, `start_datetime`, `end_datetime`, `geometry`

```bash
uv run python utils/extract_keys_from_stac_parquet.py \
  input.parquet \
  output.parquet
```

### Extract custom fields
```bash
uv run python utils/extract_keys_from_stac_parquet.py \
  input.parquet \
  output.parquet \
  --fields "id,collection,gsd"
```

### Extract fields with special characters (colons, dots)
Quote fields that contain colons or dots:

```bash
uv run python utils/extract_keys_from_stac_parquet.py \
  input.parquet \
  output.parquet \
  --fields 'id,"linz:region","linz:slug","assets.visual.href",geometry'
```

### Overwrite existing output file
```bash
uv run python utils/extract_keys_from_stac_parquet.py \
  input.parquet \
  output.parquet \
  --overwrite
```

## Options

| Option | Description |
| --- | --- |
| `--fields TEXT` | Comma-separated list of fields to extract. Fields with colons or dots should be quoted. Default: `collection,id,assets.visual.href,linz:region,linz:slug,gsd,start_datetime,end_datetime,geometry` |
| `--overwrite` | Replace output file if it already exists. |
| `--help` | Show help message. |

## Field Names

- Simple fields: `id`, `collection`, `gsd`
- Namespaced fields: `"linz:region"`, `"linz:slug"` (must be quoted)
- Nested fields: `"assets.visual.href"` (must be quoted)
- Geometry column: `geometry`

The script automatically handles field quoting and validation, skipping fields that don't exist in the input file and reporting warnings.

## Notes

- If a field doesn't exist in the input file, it is skipped with a warning
- Field names with special characters (colons, dots) must be quoted in the `--fields` argument
- The output file is a valid GeoParquet file compatible with all GeoParquet tools
- Uses DuckDB's SNAPPY compression for efficient storage
