"""Keep HBM setup from opening SSH during tests."""

import pytest


@pytest.fixture(autouse=True)
def _no_remote_hbm_setup(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("lmcat.hbmm.setup._remote", lambda *_args, **_kwargs: None)