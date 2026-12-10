"""The lmcat 0.2 website, served by ``lmcat serve``."""

__all__ = ["create_app"]


def create_app(*args, **kwargs):
    from lmcat.site.app import create_app as _create_app

    return _create_app(*args, **kwargs)
