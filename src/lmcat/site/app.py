"""One website for the shipped HBM monitor and lmcat results."""

from __future__ import annotations

import importlib.util
import sys
from collections.abc import Iterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated

from fastapi import Body, FastAPI, HTTPException, Query
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse

from lmcat.results import ResultRepository
from lmcat.site.demo_results import seed_demo_results

_HBM_FILES = {
    "": "index.html",
    "index.html": "index.html",
    "style.css": "style.css",
    "app.js": "app.js",
}
_MEDIA = {
    "index.html": "text/html; charset=utf-8",
    "style.css": "text/css; charset=utf-8",
    "app.js": "application/javascript; charset=utf-8",
}


def repo_root() -> Path:
    """Return the lmcat-v0.2 checkout that contains services/hbm_monitor."""
    return Path(__file__).resolve().parents[3]


def hbm_service_dir() -> Path:
    """Return the HBM monitor directory shipped in this checkout."""
    return repo_root() / "services" / "hbm_monitor"


def resolve_hbm_config() -> Path:
    """Prefer the operator's HBM config, otherwise the example file."""
    local = hbm_service_dir() / "config.yaml"
    return local if local.is_file() else hbm_service_dir() / "config.example.yaml"


def serve_site_app(home: Path) -> FastAPI:
    """Build the site served by ``lmcat serve`` on its single web port.

    Results come from the runtime database. HBM samples are real, not seeded.
    """
    return create_app(
        demo=False,
        mock_results=False,
        hbm_config=resolve_hbm_config(),
        hbm_db=hbm_service_dir() / "data" / "hbm.db",
        results_db=home / "lmcat.db",
    )


def _load_hbm(service_dir: Path):
    if str(service_dir) not in sys.path:
        sys.path.insert(0, str(service_dir))
    name = "hbm_monitor_server"
    existing = sys.modules.get(name)
    loaded_from = Path(getattr(existing, "__file__", "") or "")
    if existing is not None and loaded_from == service_dir / "server.py":
        return existing
    spec = importlib.util.spec_from_file_location(name, service_dir / "server.py")
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot load HBM monitor from {service_dir}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def create_app(
    *,
    demo: bool,
    hbm_config: Path,
    hbm_db: Path,
    results_db: Path,
    mock_results: bool = True,
    seed_hours: float = 24,
) -> FastAPI:
    """Build the site. HBM collection stays inside this process.

    ``demo`` only affects HBM samples. Test results stay mocked until
    ``mock_results`` is turned off.
    """
    service_dir = repo_root() / "services" / "hbm_monitor"
    hbm = _load_hbm(service_dir)
    config_store = hbm.ConfigStore(str(hbm_config))
    config = config_store.get()
    store = hbm.Store(str(hbm_db))
    if demo:
        hbm.seed_demo(store, config, seed_hours)
    if mock_results:
        seed_demo_results(results_db)
    collector = hbm.Collector(store, config_store, demo=demo)
    monitor = hbm.App(store, config_store, demo=demo)
    static_dir = Path(__file__).resolve().parent / "static"
    hbm_static = service_dir / "static"

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> Iterator[None]:
        collector.start()
        try:
            yield
        finally:
            collector.stop()
            collector.join(timeout=5)

    app = FastAPI(title="lmcat", docs_url=None, redoc_url=None, lifespan=lifespan)
    app.state.monitor = monitor
    app.state.demo = demo
    app.state.results_db = results_db

    def repository() -> ResultRepository | None:
        if not results_db.is_file():
            return None
        return ResultRepository(results_db)

    @app.get("/healthz")
    def healthz() -> dict[str, str]:
        monitor.health()
        return {"status": "ok"}

    @app.get("/api/health")
    def health() -> JSONResponse:
        payload = monitor.health()
        payload["site"] = "lmcat-v0.2"
        payload["results_mock"] = mock_results
        return JSONResponse(payload)

    def _machine_response(fn, *args, status_code: int = 200):
        try:
            machine = fn(*args)
        except LookupError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        if machine is None:
            return JSONResponse({"ok": True}, status_code=status_code)
        return JSONResponse(
            {"ok": True, "machine": hbm.public_machine(machine)},
            status_code=status_code,
        )

    @app.get("/api/machines")
    def machines() -> dict[str, list[dict[str, object]]]:
        cfg = config_store.get()
        return {"machines": [hbm.public_machine(item) for item in cfg["machines"]]}

    @app.post("/api/machines", status_code=201)
    def create_machine(payload: Annotated[dict[str, object], Body()]) -> JSONResponse:
        return _machine_response(
            hbm.add_machine, config_store.path, payload, status_code=201
        )

    @app.put("/api/machines/{name}")
    def replace_machine(
        name: str,
        payload: Annotated[dict[str, object], Body()],
    ) -> JSONResponse:
        return _machine_response(hbm.update_machine, config_store.path, name, payload)

    @app.delete("/api/machines/{name}")
    def remove_machine(name: str) -> JSONResponse:
        return _machine_response(hbm.delete_machine, config_store.path, name)

    @app.get("/api/state")
    def state(
        machine: str | None = None,
        date: str | None = None,
    ) -> JSONResponse:
        return JSONResponse(monitor.build_state(machine, date))

    @app.get("/api/runs")
    def runs(
        limit: int = Query(200, ge=1, le=1000),
        full: bool = False,
        benchmark: str | None = None,
        model: str | None = None,
        status: str | None = None,
        source_commit: str | None = None,
        started_after: str | None = None,
        started_before: str | None = None,
    ) -> dict[str, object]:
        repo = repository()
        if repo is None:
            return {"rows": [], "results_mock": mock_results}
        return {
            "results_mock": mock_results,
            "rows": repo.list_runs(
                full=full,
                limit=limit,
                benchmark=benchmark,
                model=model,
                status=status,
                source_commit=source_commit,
                started_after=started_after,
                started_before=started_before,
            ),
        }

    @app.get("/api/filters")
    def filters() -> dict[str, list[str]]:
        repo = repository()
        if repo is None:
            return {"benchmark": [], "model": [], "status": [], "source_commit": []}
        return repo.filter_values()

    @app.get("/")
    def home() -> FileResponse:
        return _file(static_dir / "index.html", "text/html; charset=utf-8")

    @app.get("/site.css")
    def site_css() -> FileResponse:
        return _file(static_dir / "site.css", "text/css; charset=utf-8")

    @app.get("/site.js")
    def site_js() -> FileResponse:
        return _file(static_dir / "site.js", "application/javascript; charset=utf-8")

    @app.get("/hbm")
    def hbm_slash() -> RedirectResponse:
        return RedirectResponse(url="/hbm/", status_code=307)

    @app.get("/hbm/")
    def hbm_index() -> FileResponse:
        return _file(hbm_static / "index.html", _MEDIA["index.html"])

    @app.get("/hbm/{name:path}")
    def hbm_file(name: str) -> FileResponse:
        filename = _HBM_FILES.get(name)
        if filename is None:
            raise HTTPException(status_code=404, detail="not found")
        return _file(hbm_static / filename, _MEDIA[filename])

    return app


def _file(path: Path, media_type: str) -> FileResponse:
    return FileResponse(
        path,
        media_type=media_type,
        headers={"Cache-Control": "no-cache"},
    )
