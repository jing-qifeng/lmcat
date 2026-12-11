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

from lmcat.demo import hbm_database, hbm_demo_enabled, results_database
from lmcat.hbmm import ensure_runtime, local_machine_spec, package_dir
from lmcat.hbmm.setup import begin as start_setup
from lmcat.hbmm.setup import status as setup_status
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


def serve_site_app(home: Path) -> FastAPI:
    """Build the site served by ``lmcat web`` on its single web port.

    Results come from ``lmcat.db`` unless ``lmcat demo results on`` selected
    the demo snapshot. HBM samples come from ``hbmm/hbm.db``, or from
    ``hbmm/hbm-demo.db`` when that switch is on. Collection does not write
    into the snapshot. The monitor code is the installed ``lmcat.hbmm``
    package. Its config lives under ``home / "hbmm"``.
    """
    hbm_config, _live_hbm = ensure_runtime(home)
    snapshot = hbm_demo_enabled(home)
    return create_app(
        demo=False,
        mock_results=False,
        hbm_config=hbm_config,
        hbm_db=hbm_database(home),
        results_db=results_database(home),
        record_hbm=not snapshot,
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
    record_hbm: bool = True,
) -> FastAPI:
    """Build the site. HBM collection stays inside this process.

    ``demo`` only affects HBM samples. Test results stay mocked until
    ``mock_results`` is turned off.
    """
    service_dir = package_dir()
    hbm = _load_hbm(service_dir)
    config_store = hbm.ConfigStore(str(hbm_config))
    store = hbm.Store(str(hbm_db))
    if demo:
        hbm.seed_demo(store, config_store.get(), seed_hours)
    if mock_results:
        seed_demo_results(results_db)
    collector = hbm.Collector(store, config_store, demo=demo, record=record_hbm)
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

    def _with_setup(machine: dict) -> dict:
        public = hbm.public_machine(machine)
        public["setup"] = setup_status(str(machine["name"]))
        return public

    def _after_add(machine: dict) -> JSONResponse:
        cfg = config_store.get()
        saved = next(
            item for item in cfg["machines"] if item["name"] == machine["name"]
        )
        setup = start_setup(saved, cfg)
        public = hbm.public_machine(saved)
        public["setup"] = setup
        return JSONResponse({"ok": True, "machine": public}, status_code=201)

    @app.get("/api/machines")
    def machines() -> dict[str, list[dict[str, object]]]:
        cfg = config_store.get()
        return {"machines": [_with_setup(item) for item in cfg["machines"]]}

    @app.post("/api/machines/local", status_code=201)
    def create_local_machine() -> JSONResponse:
        try:
            machine = hbm.add_machine(config_store.path, local_machine_spec())
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return _after_add(machine)

    @app.post("/api/machines", status_code=201)
    def create_machine(payload: Annotated[dict[str, object], Body()]) -> JSONResponse:
        try:
            machine = hbm.add_machine(config_store.path, payload)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return _after_add(machine)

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
        try:
            payload = monitor.build_state(machine, date)
        except Exception as exc:  # noqa: BLE001
            payload = {
                "machines": [],
                "selected": None,
                "collecting": True,
                "error": str(exc),
            }
        return JSONResponse(payload)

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
