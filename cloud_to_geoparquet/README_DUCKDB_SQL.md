# DuckDB SQL examples

Useful SQL statements for exploring what these tools produce. Run them in the
DuckDB CLI or any DuckDB client. The tools make two different kinds of
catalog (see [Two Kinds Of Catalog](README.md#two-kinds-of-catalog)):

- **STAC GeoParquet catalog**: a **.parquet** file from **src.run\_create\_stac**.
  Query it by path, for example **FROM 'nz\_imagery\_rgbnir.parquet'**, from any
  DuckDB session.
- **DuckDB catalog**: a **.duckdb** database of views from
  **src.run\_extract\_geoparquet**. Open it with **duckdb my\_catalog.duckdb** (from
  its own folder, if it uses relative paths) and query views by name, for
  example **FROM nz\_imagery\_rgbnir**.

The examples use **nz\_imagery\_rgbnir**: a STAC GeoParquet catalog
(**nz\_imagery\_rgbnir.parquet**) added as a view to a DuckDB catalog with
**--catalog-folder**. Without a DuckDB catalog, use
**'nz\_imagery\_rgbnir.parquet'** in place of **nz\_imagery\_rgbnir**.

## Explore a STAC GeoParquet catalog

Describe the columns of a table or view:

```sql
DESC nz_imagery_rgbnir;
```

Preview some LINZ STAC properties. Column names that contain a colon, such as
**linz:region**, must be in double quotes:

```sql
SELECT "linz:geospatial_category", "linz:region", "linz:slug", "linz:geographic_description"
FROM nz_imagery_rgbnir
LIMIT 10;
```

### Filter

By region:

```sql
SELECT "linz:geospatial_category", "linz:region", "linz:slug", "linz:geographic_description"
FROM nz_imagery_rgbnir
WHERE "linz:region" = 'auckland';
```

By part of the slug, for example every dataset from 2024:

```sql
SELECT "linz:geospatial_category", "linz:region", "linz:slug", "linz:geographic_description"
FROM nz_imagery_rgbnir
WHERE contains("linz:slug", '2024');
```

### Query nested asset fields

STAC assets are stored as nested structs. Use dot notation to reach a field,
for example the **href** of the **visual** asset for tiles in map sheet **BQ35**:

```sql
SELECT assets.visual.href
FROM nz_imagery_rgbnir
WHERE contains(assets.visual.href, 'BQ35');
```

### Find each layer's projection (EPSG code)

STAC assets can record their CRS in the **proj:code** field of the
[projection extension](https://github.com/stac-extensions/projection). The
field name contains a colon, so quote it. This example uses
**nz\_topographic\_data**, a STAC GeoParquet catalog of the LINZ topographic
layers, whose data file is the **parquet** asset:

```sql
SELECT title, assets.parquet."proj:code"
FROM nz_topographic_data
WHERE assets.parquet."proj:code" IS NOT NULL;
```

```text
┌────────────────┬──────────────┐
│     title      │  proj:code   │
├────────────────┼──────────────┤
│ airport        │ EPSG:4167    │
│ bridge_line    │ EPSG:4167    │
│ building       │ EPSG:4167    │
│ ...            │ ...          │
└────────────────┴──────────────┘
```

Count the layers in each projection, including those with no **proj:code**
(shown as **NULL**):

```sql
SELECT assets.parquet."proj:code" AS epsg, count(*) AS layers
FROM nz_topographic_data
GROUP BY ALL
ORDER BY layers DESC;
```

Asset names depend on the source: use **assets.visual** for LINZ imagery, for
example. Run **DESC nz\_topographic\_data;** to see them.

### List key fields from topographic data

List each layer's id, title, data URL, projection and row count:

```sql
SELECT id, title, assets.parquet.href, assets.parquet."proj:code",
       assets.parquet."table:row_count"
FROM nz_topographic_data;
```

A struct field can also be read with brackets and a single-quoted name, such
as **assets.parquet['proj:code']**. It returns the same values and needs no
double quotes, which makes it easier to use on the command line (see
[Field names with a colon on the command line](#field-names-with-a-colon-on-the-command-line)).
Add **AS** names so the columns have no colons:

```sql
SELECT id, title, assets.parquet.href,
       assets.parquet['proj:code'] AS proj_code,
       assets.parquet['table:row_count'] AS row_count
FROM nz_topographic_data;
```

The catalog has two rows per layer: the **latest** version, with an **id**
such as **data\_airport\_latest**, and a dated version. Keep only the latest
with **contains(id, 'latest')**, which gives 51 of the 102 rows:

```sql
SELECT id, title, assets.parquet.href,
       assets.parquet['proj:code'] AS proj_code,
       assets.parquet['table:row_count'] AS row_count
FROM nz_topographic_data
WHERE contains(id, 'latest')
ORDER BY title;
```

**'latest'** needs single quotes: it is a string. In double quotes,
**"latest"** is read as a column name and fails with *Referenced column
"latest" not found*.

### List distinct values

```sql
SELECT "linz:geographic_description"
FROM nz_imagery_rgbnir
GROUP BY "linz:geographic_description";
```

## Create a view over many Parquet files

A view reads the files each time it is queried, so nothing is copied into the
database. **filename = true** adds a **filename** column showing which file each
row came from:

```sql
CREATE VIEW nz_imagery AS
SELECT *
FROM read_parquet(
  'imagery_*.parquet',
  filename = true
);
```

## List tables and views in a DuckDB catalog

All tables and views in every attached database:

```sql
SHOW ALL TABLES;
```

Views in the **main** schema, from the standard **information\_schema**:

```sql
SELECT table_schema, table_name
FROM information_schema.views
WHERE table_schema = 'main'
ORDER BY table_name;
```

All columns of **information\_schema.views**:

```sql
SELECT *
FROM information_schema.views;
```

The same information from DuckDB's own **duckdb\_views()** function:

```sql
SELECT schema_name, view_name
FROM duckdb_views();

SELECT view_name
FROM duckdb_views()
WHERE schema_name = 'main';
```

Include the SQL that defines each view, useful for checking which Parquet
files a catalog view points to:

```sql
SELECT schema_name, view_name, sql
FROM duckdb_views();
```

## Inspect GeoParquet metadata

A GeoParquet file stores its geometry column, encoding, geometry types, bbox
and CRS as JSON under the **geo** key of the Parquet file metadata.
**parquet\_kv\_metadata()** returns keys and values as **BLOB**; **decode()** turns
the value into text.

Show the metadata:

```sql
SELECT json_pretty(decode(value)::JSON) AS geo_json
FROM parquet_kv_metadata('airport.parquet')
WHERE key = 'geo';
```

Pick out single fields:

```sql
SELECT
  decode(value)::JSON ->> '$.version'                       AS geoparquet_version,
  decode(value)::JSON ->> '$.primary_column'                AS geometry_column,
  decode(value)::JSON -> '$.columns.geometry.geometry_types' AS geometry_types,
  decode(value)::JSON -> '$.columns.geometry.bbox'           AS bbox,
  decode(value)::JSON ->> '$.columns.geometry.crs.id.code'  AS epsg
FROM parquet_kv_metadata('airport.parquet')
WHERE key = 'geo';
```

Save the formatted metadata to a text file:

```sql
COPY (
  SELECT json_pretty(decode(value)::JSON)
  FROM parquet_kv_metadata('airport.parquet')
  WHERE key = 'geo'
)
TO 'airport_geo.txt'
(HEADER false, QUOTE '', ESCAPE '');
```

**COPY** writes a **.txt** file as CSV. These options make it write the text
exactly as it is. Without them the file starts with a header row (the whole
SQL expression), and the JSON is put in quotes with every quote inside it
doubled. The file content is valid JSON, so you can name it **.json**, but keep
**FORMAT csv** in the options: a **.json** name on its own makes **COPY** write
JSON format, which rejects **HEADER**.

**CAST(value AS VARCHAR)** does not work in place of **decode(value)**: it shows
each **"** as **\\x22**, so the result is not valid JSON.

## Run queries from the command line

**duckdb** can run a query and exit without opening the interactive shell. Pass
the database file (optional) and the SQL with **-c**.

### Print or redirect the result

Add an output format flag such as **-csv**, **-json** or **-markdown**, then redirect
the output to a file:

```bash
duckdb my_catalog.duckdb -csv -c "SELECT * FROM nz_imagery_rgbnir;" > result.csv
```

Leave out the database file to query Parquet or CSV files directly with an
in-memory database:

```bash
duckdb -json -c "SELECT * FROM 'imagery_2024.parquet' LIMIT 100;" > result.json
```

Column names such as **"linz:region"** need double quotes inside a
double-quoted command, which each shell escapes differently. Put longer
queries in a **.sql** file and run **duckdb my\_catalog.duckdb -f query.sql**
instead.

Leave out **\> result.csv** to print the result in the terminal.

> **Windows PowerShell 5.1:** **\>** writes UTF-16 files, which many tools cannot
> read. Use **| Out-File -Encoding utf8 result.csv** instead, or use **COPY** (below).

### Write a file with **COPY ... TO**

**COPY** writes the file itself, so the result does not pass through the
terminal. Use it for large results and for Parquet output:

```bash
# CSV with a header row
duckdb my_catalog.duckdb -c "COPY (SELECT * FROM nz_imagery_rgbnir) TO 'result.csv' (HEADER, DELIMITER ',');"

# Parquet
duckdb my_catalog.duckdb -c "COPY (SELECT * FROM nz_imagery_rgbnir) TO 'result.parquet' (FORMAT parquet);"

# JSON, one object per line (newline-delimited JSON)
duckdb my_catalog.duckdb -c "COPY (SELECT * FROM nz_imagery_rgbnir) TO 'result.json' (FORMAT json);"
```

Notes:

- **-json** prints a single JSON array; **COPY ... (FORMAT json)** writes one
  object per line. Add **ARRAY true** to the **COPY** options for a single array.
- CSV cannot hold nested STAC fields or geometry well. Select the fields you
  need, for example **assets.visual.href**, and convert geometry to text with
  **ST\_AsText(geometry)** (needs **LOAD spatial;**).

### Field names with a colon on the command line

The **List key fields** query above works in the interactive shell, but fails
when pasted into a PowerShell command:

```powershell
# Fails: the " before proj:code ends the PowerShell string
duckdb nz_topographic_data.duckdb -csv "select id, title, assets.parquet.href, assets.parquet."proj:code",assets.parquet."table:row_count" from nz_topographic_data;" > layers_info.csv
```

The double quotes around **proj:code** close the PowerShell string early, so
DuckDB receives broken SQL. Any of these work. Run them from the folder that
holds the database, here **C:\Data\toposource\nz\_latest**: the
**nz\_topographic\_data** view reads **nz\_topographic\_data.parquet** by a
relative path, and from another folder fails with *No files found that match
the pattern*.

**Use brackets instead of double quotes.** Single quotes sit inside a
double-quoted PowerShell string without any escaping:

```powershell
duckdb nz_topographic_data.duckdb -csv "select id, title, assets.parquet.href, assets.parquet['proj:code'] as proj_code, assets.parquet['table:row_count'] as row_count from nz_topographic_data;"
```

**Or keep the double quotes and escape them.** Wrap the SQL in single quotes
and write each inner double quote as **\\"**. Windows PowerShell 5.1 strips
plain embedded double quotes when it passes arguments to a program; **\\"**
gets them through:

```powershell
duckdb nz_topographic_data.duckdb -csv 'select id, assets.parquet.\"proj:code\" from nz_topographic_data;'
```

**Write the file with COPY rather than >.** **COPY** writes clean UTF-8 and
avoids the PowerShell 5.1 encoding problem described above:

```powershell
# CSV with a header row
duckdb nz_topographic_data.duckdb -c "COPY (select id, title, assets.parquet.href, assets.parquet['proj:code'] as proj_code, assets.parquet['table:row_count'] as row_count from nz_topographic_data) TO 'layers_info.csv' (HEADER);"

# CSV of the latest version of each layer only
duckdb nz_topographic_data.duckdb -c "COPY (select id, title, assets.parquet.href, assets.parquet['proj:code'] as proj_code, assets.parquet['table:row_count'] as row_count from nz_topographic_data where contains(id, 'latest') order by title) TO 'layers_latest.csv' (HEADER);"

# JSON: one array of objects. Leave out ARRAY true for one object per line.
duckdb nz_topographic_data.duckdb -c "COPY (select id, title, assets.parquet.href, assets.parquet['proj:code'] as proj_code, assets.parquet['table:row_count'] as row_count from nz_topographic_data) TO 'layers_info.json' (FORMAT json, ARRAY true);"
```

The CSV starts:

```text
id,title,href,proj_code,row_count
data_contour_latest,contour,https://d1jzh93b1t1cv.cloudfront.net/data/contour/latest/contour.parquet,EPSG:4167,486964
```

and the JSON:

```json
[
  {"id":"data_contour_latest","title":"contour","href":"https://d1jzh93b1t1cv.cloudfront.net/data/contour/latest/contour.parquet","proj_code":"EPSG:4167","row_count":486964},
  ...
]
```

- Use **AS** names such as **proj\_code**. Without them the column is called
  **proj:code**, and colons in column names are awkward in other tools.
- To print JSON in the terminal instead, use **-json** in place of **-csv**.
- **Or avoid quoting altogether with a .sql file.** Save the query, with its
  double quotes, in **layers\_info.sql** and run
  **duckdb nz\_topographic\_data.duckdb -f layers\_info.sql**.

### Save output from the interactive shell

Inside an interactive session, two dot commands control where results go and
how they look:

- ****.mode FORMAT**** sets how the shell formats query results. The default,
  **duckbox**, draws a table sized to fit the terminal and hides rows and
  columns that do not fit. Other modes include **csv**, **json**, **markdown**,
  **line** (one value per line) and **list** (values separated by **|**). The mode
  stays in effect until you change it.
- ****.once FILE**** writes the output of the next query only to **FILE**, not to
  the screen. Later queries print to the terminal again. To send every
  following query to a file, use **.output FILE**, then **.output** on its own to
  return to the terminal.

Use them together to save one result as CSV:

```sql
.mode csv
.once result.csv
SELECT * FROM nz_imagery_rgbnir;
.mode duckbox
```

The last line sets the display back to the default table.

**COPY ... TO** also works inside the shell.

## DuckDB CLI dot commands

These are commands for the DuckDB command-line shell, not SQL. Type them at
the **D** prompt without a trailing semicolon.

| Command | What it does |
| --- | --- |
| **.help** | List all dot commands |
| **.schema** | Show the **CREATE** statements for every table and view |
| **.last** | Show the full result of the last query, when **SELECT \*** did not show every column or row |
| **.mode line** | Show one value per line, which helps with wide rows |
| **.mode csv** | Show results as CSV (also **json**, **markdown**, **duckbox** for the default) |
| **.once FILE** | Send the next query's output to **FILE** |
| **.output FILE** | Send all following output to **FILE**; **.output** on its own goes back to the terminal |
| **.quit** | Exit the shell |
