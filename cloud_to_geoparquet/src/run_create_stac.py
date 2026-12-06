"""Run the STAC Collection or Catalog to GeoParquet converter."""

import logging
from datetime import datetime

try:
	from src.create_parquet_stac import main as create_stac_main
except ModuleNotFoundError:
	from create_parquet_stac import main as create_stac_main


logger = logging.getLogger(__name__)


def main() -> None:
	"""Run the create-STAC command-line interface."""
	logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")
	starttime = datetime.now()
	print(f"Start time: {starttime}")
	logger.info("Start time: %s", starttime)
	try:
		create_stac_main()
	finally:
		endtime = datetime.now()
		delta = endtime - starttime
		print(f"End time: {endtime}")
		print(f"Elapsed time: {delta}")
		logger.info("End time: %s", endtime)
		logger.info("Elapsed time: %s", delta)


if __name__ == "__main__":
	main()
