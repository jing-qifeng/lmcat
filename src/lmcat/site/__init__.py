"""The lmcat 0.2 website."""

__all__ = ["create_app", "main"]


def create_app(*args, **kwargs):
    from lmcat.site.app import create_app as _create_app

    return _create_app(*args, **kwargs)


def main() -> None:
    from lmcat.site.__main__ import main as _main

    _main()
