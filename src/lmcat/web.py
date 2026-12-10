# ruff: noqa: E501
"""Read-only HTTP dashboard for lmcat benchmark results."""

from __future__ import annotations

import threading
import time
from pathlib import Path

import httpx
import uvicorn
from fastapi import FastAPI, Query
from fastapi.responses import HTMLResponse

from lmcat.results import ResultRepository


class WebServerError(RuntimeError):
    """The managed dashboard server could not start or stop cleanly."""


def web_health_url(host: str, port: int) -> str:
    """Return the loopback URL used to probe a locally bound web listener."""
    probe_host = "127.0.0.1" if host in {"0.0.0.0", "::"} else host
    if ":" in probe_host and not probe_host.startswith("["):
        probe_host = f"[{probe_host}]"
    return f"http://{probe_host}:{port}/healthz"


def web_is_healthy(host: str, port: int, *, timeout: float = 0.5) -> bool:
    try:
        with httpx.Client(trust_env=False, timeout=timeout) as client:
            response = client.get(web_health_url(host, port))
    except httpx.HTTPError:
        return False
    return response.status_code == 200


def create_app(database_path: Path) -> FastAPI:
    """Create the read-only results dashboard application."""
    app = FastAPI(docs_url=None, redoc_url=None)

    def repository() -> ResultRepository:
        return ResultRepository(database_path)

    @app.get("/healthz")
    def health() -> dict[str, str]:
        repository().list_runs(full=False, limit=1)
        return {"status": "ok"}

    @app.get("/api/runs")
    def runs(
        limit: int = Query(200, ge=1, le=1000),
        benchmark: str | None = None,
        model: str | None = None,
        status: str | None = None,
        source_commit: str | None = None,
        started_after: str | None = None,
        started_before: str | None = None,
    ) -> dict[str, object]:
        return {
            "rows": repository().list_runs(
                full=False,
                limit=limit,
                benchmark=benchmark,
                model=model,
                status=status,
                source_commit=source_commit,
                started_after=started_after,
                started_before=started_before,
            )
        }

    @app.get("/api/filters")
    def filters() -> dict[str, list[str]]:
        return repository().filter_values()

    @app.get("/", response_class=HTMLResponse)
    def dashboard() -> str:
        return DASHBOARD_HTML

    return app


class WebServer:
    """Run the dashboard in a thread owned by the serve worker."""

    def __init__(self, database_path: Path, *, host: str, port: int):
        self.host = host
        self.port = port
        self.server = uvicorn.Server(
            uvicorn.Config(
                create_app(database_path),
                host=host,
                port=port,
                access_log=False,
                log_level="warning",
            )
        )
        self.start_error: BaseException | None = None
        self.thread = threading.Thread(target=self._run, name="lmcat-web")

    def _run(self) -> None:
        try:
            self.server.run()
        except BaseException as exc:
            self.start_error = exc

    def start(self, *, timeout: float = 10) -> None:
        self.thread.start()
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if self.server.started and web_is_healthy(self.host, self.port):
                return
            if not self.thread.is_alive():
                detail = f": {self.start_error}" if self.start_error else ""
                raise WebServerError(
                    f"dashboard exited before becoming healthy{detail}"
                )
            time.sleep(0.05)
        self.stop()
        raise WebServerError("dashboard did not become healthy before timeout")

    def stop(self, *, timeout: float = 10) -> None:
        self.server.should_exit = True
        self.thread.join(timeout)
        if self.thread.is_alive():
            raise WebServerError("dashboard did not stop before timeout")


DASHBOARD_HTML = """<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>lmcat benchmark results</title>
<style>
body{background:#f5f7fb;color:#15223b;font:14px system-ui,sans-serif;margin:0;padding:24px}main{max-width:1500px;margin:auto}h1{margin-top:0}.panel{background:#fff;border:1px solid #dce3ef;border-radius:10px;padding:16px;margin:16px 0;box-shadow:0 1px 2px #1020400b}form{display:flex;gap:10px;flex-wrap:wrap;align-items:end}label{display:grid;gap:4px;font-size:12px;font-weight:600}select,input,button{border:1px solid #aebbd0;border-radius:5px;padding:7px;background:#fff}button{background:#155eef;color:#fff;border:0;font-weight:600;cursor:pointer}table{border-collapse:collapse;width:100%;font-size:12px}th,td{border-bottom:1px solid #e4e9f2;padding:8px;text-align:left;white-space:nowrap}th{background:#f8faff}.scroll{overflow:auto}.charts{display:grid;grid-template-columns:repeat(auto-fit,minmax(420px,1fr));gap:16px}svg{width:100%;height:240px;background:#fbfcff;border-radius:6px}.axis{stroke:#aebbd0}.line{fill:none;stroke:#155eef;stroke-width:2}.point{fill:#155eef}small{color:#61708b}
</style></head><body><main><h1>Benchmark results</h1><small id="updated">Loading…</small>
<section class="panel"><form id="filters"><label>Benchmark<select name="benchmark"><option value="">All</option></select></label><label>Model<select name="model"><option value="">All</option></select></label><label>Status<select name="status"><option value="">All</option></select></label><label>Commit<input name="source_commit" placeholder="commit prefix"></label><label>From<input name="started_after" type="datetime-local"></label><label>To<input name="started_before" type="datetime-local"></label><button>Apply</button></form></section>
<section class="charts"><div class="panel"><h2>QPS overview</h2><svg id="qps-chart" aria-label="QPS overview"></svg></div><div class="panel"><h2>TTFT overview</h2><svg id="ttft-chart" aria-label="TTFT overview"></svg></div></section>
<section class="panel scroll"><table><thead><tr><th>Started</th><th>Status</th><th>Benchmark</th><th>Model</th><th>Commit</th><th>Requests</th><th>QPS (req/s)</th><th>TTFT (s)</th></tr></thead><tbody id="runs"></tbody></table></section>
</main><script>
const form=document.querySelector('#filters'), body=document.querySelector('#runs');
function option(select,value){const item=document.createElement('option');item.value=value;item.textContent=value;select.append(item)}
function value(row,key){return row[key] ?? '-'}
function draw(id,rows,key){const svg=document.querySelector('#'+id),ns='http://www.w3.org/2000/svg',w=600,h=240,p=32,data=[...rows].reverse().filter(row=>row[key]!=null);svg.replaceChildren();const line=(x1,y1,x2,y2,klass)=>{const e=document.createElementNS(ns,'line');e.setAttribute('x1',x1);e.setAttribute('y1',y1);e.setAttribute('x2',x2);e.setAttribute('y2',y2);e.setAttribute('class',klass);svg.append(e)};line(p,h-p,w-p,h-p,'axis');line(p,p,p,h-p,'axis');if(!data.length)return;const max=Math.max(...data.map(row=>Number(row[key]))),min=Math.min(...data.map(row=>Number(row[key]))),span=max-min||1,points=data.map((row,index)=>[p+(w-2*p)*(data.length===1?.5:index/(data.length-1)),h-p-(h-2*p)*(Number(row[key])-min)/span]);const path=document.createElementNS(ns,'path');path.setAttribute('d',points.map((point,index)=>(index?'L':'M')+point.join(',')).join(' '));path.setAttribute('class','line');svg.append(path);for(const [index,point] of points.entries()){const dot=document.createElementNS(ns,'circle');dot.setAttribute('cx',point[0]);dot.setAttribute('cy',point[1]);dot.setAttribute('r',3);dot.setAttribute('class','point');dot.append(document.createElementNS(ns,'title')).textContent=`${data[index].source_commit||'no commit'}: ${data[index][key]}`;svg.append(dot)}}
async function refresh(){const query=new URLSearchParams(new FormData(form));for(const [key,val] of [...query])if(!val)query.delete(key);const response=await fetch('/api/runs?'+query);const {rows}=await response.json();body.replaceChildren(...rows.map(row=>{const tr=document.createElement('tr');for(const key of ['started_at','status','benchmark','model','source_commit','total_requests','actual_qps','average_ttft']){const td=document.createElement('td');td.textContent=value(row,key);tr.append(td)}return tr}));draw('qps-chart',rows,'actual_qps');draw('ttft-chart',rows,'average_ttft');document.querySelector('#updated').textContent=`Updated ${new Date().toLocaleTimeString()} · ${rows.length} records`}
async function loadFilters(){const filters=await (await fetch('/api/filters')).json();for(const key of ['benchmark','model','status'])for(const item of filters[key])option(form.elements[key],item)}form.addEventListener('submit',event=>{event.preventDefault();refresh()});loadFilters().then(refresh);setInterval(refresh,15000);
</script></body></html>"""
