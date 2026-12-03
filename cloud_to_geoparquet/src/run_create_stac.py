"""Run the STAC Collection or Catalog to GeoParquet converter."""

try:
	from src.create_parquet_stac import main as create_stac_main
except ModuleNotFoundError:
	from create_parquet_stac import main as create_stac_main


def main() -> None:
	"""Run the create-STAC command-line interface."""
	create_stac_main()


if __name__ == "__main__":
	main()
