Working with Geoparquet these tools provide some open code and approach to access geoparquet files and tiff files. Also the ability to create STAC geoparquet and DuckDB catalog with https links to open data.

This code base has been developed to help access data. It is not used in production at this point but open to review / use.

**cloud_to_geoparquet** support methods to access new zealand and other common world geoparquet datasets and optional creating a duckdb catalogue to support SQL query against parquet files. Also creates geoparquet STAC catalog from static stac json files.

**cloud_to_tiff** downloads TIFF imagery selected spatially from an Item-depth GeoParquet STAC catalog. It supports public S3, HTTPS, and local assets.

**rasterbands_to_geoparquet** - **WORK IN PORGRESS** - Focus on forest typology open data and looking at extracting information and optionally around concept of converting multi band rasters in single bands or geoparquet. Concept code under development at this point, but does work.

# Disclaimer
The tools are primarily built with AI support working under human direction and testing. Its results are tested, but check them for your own use, and please report anything that looks wrong.
