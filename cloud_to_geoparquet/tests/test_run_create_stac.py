import pytest

import src.run_create_stac as run_create_stac


def test_main_runs_create_stac_cli(monkeypatch: pytest.MonkeyPatch) -> None:
	called = False

	def create_stac_main() -> None:
		nonlocal called
		called = True

	monkeypatch.setattr(run_create_stac, "create_stac_main", create_stac_main)

	run_create_stac.main()

	assert called
