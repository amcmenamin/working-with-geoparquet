Working with Geoparquet provides some open code to play with geoparquet files.

This code base has been developed to help access data. It is not considered production code.

**cloud_to_geoparquet** support methods to access new zealand and other common geoparquet datasets and optional creating a duckdb catalogue to support SQL query against parquet files. Also creates geoparquet STAC catalog from static stac json files.

**cloud_to_tiff** downloads TIFF imagery selected spatially from an Item-depth GeoParquet STAC catalog. It supports public S3, HTTPS, and local assets.

**rasterbands_to_geoparquet** - **WORK IN PORGRESS** - mainly around concept of converting multi band rasters in single bands or geoparquet. May be deleted as concept at this point.

# Disclaimer
The tools are primarily built with AI support working under human direction and testing. Its results are tested, but check them for your own use, and please report anything that looks wrong.
