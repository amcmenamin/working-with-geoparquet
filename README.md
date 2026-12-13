# Introduction

Working with Geoparquet these tools provide some open code and approach to access geoparquet files and tiff files. Also the ability to create STAC geoparquet and DuckDB catalog with https links to open data.

This code base is a set of utilities been developed to help access data. It is not used in production at this point but open to review / use.  

See tool folder for more detail readmes and user gudies.

**cloud_to_geoparquet** support methods to access new zealand and other common world geoparquet datasets and optional creating a duckdb catalogue to support SQL query against parquet files. Also creates geoparquet STAC catalog from static stac json files.

**cloud_to_tiff** downloads TIFF imagery selected spatially from an Item-depth GeoParquet STAC catalog. It supports public S3, HTTPS, and local assets.

**forest_typology** - **WORK IN PORGRESS** - Focus on forest typology open data and looking at extracting information and optionally around concept of converting multi band rasters in single bands or geoparquet. Concept code under development at this point, but does work. Includes change detection between two years of forest typology, such as where plantation forest was lost and what it became.

# Some other sites
Working with Tiff - concepts and different approaches - https://github.com/amcmenamin/concept-nzimagery-access/

GeoParquet - full set of tools - geoparquet-io - https://geoparquet.io/

GeoParquet (validation and GeoJson) - https://github.com/planetlabs/gpq

QGIS Plugin by Chris Holmes that supports downloading geoparquet via QGIS extent. See: https://github.com/cholmes/qgis_plugin_gpq_downloader/. See this file as a good collection of open data source: https://github.com/cholmes/qgis_plugin_gpq_downloader/blob/main/gpq_downloader/data/presets.json

ArcGIS Pro addin (current OVERTURE) is also now available and supports downloading geoparquet via ArcGIS Pro extent. Also additional tools.
https://cofgisonline.maps.arcgis.com/home/item.html?id=8293d1220b7848848ce316b4fa3263b5#overview

Overture also has its own download tools and library: See: https://github.com/OvertureMaps/overturemaps-py/blob/main/README.md


# Disclaimer
The tools are primarily built with AI support working under human direction and testing. Its results are tested, but check them for your own use, and please report anything that looks wrong.
