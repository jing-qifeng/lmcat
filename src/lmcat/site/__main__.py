"""Run the lmcat 0.2 website."""

from __future__ import annotations

import argparse
from pathlib import Path

import uvicorn

from lmcat.paths import get_home
from lmcat.site.app import create_app, repo_root


def main() -> None:
    root = repo_root()
    service = root / "services" / "hbm_monitor"
    parser = argparse.ArgumentParser(description="lmcat 0.2 网站")
    parser.add_argument(
        "--demo",
        action="store_true",
        help="HBM 使用合成采样，不访问 NPU",
    )
    parser.add_argument(
        "--live-results",
        action="store_true",
        help="测试结果读取 ~/.lmcat/lmcat.db。默认仍使用 mock。",
    )
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8999)
    parser.add_argument("--hbm-config", type=Path)
    parser.add_argument("--hbm-db", type=Path)
    parser.add_argument("--results-db", type=Path)
    parser.add_argument("--seed-demo-hours", type=float, default=24)
    args = parser.parse_args()

    config = args.hbm_config
    if config is None:
        local = service / "config.yaml"
        config = local if local.is_file() else service / "config.example.yaml"
    if args.demo:
        hbm_db = args.hbm_db or root / "data" / "hbm-demo.db"
    else:
        hbm_db = args.hbm_db or service / "data" / "hbm.db"
    if args.live_results:
        results_db = args.results_db or (get_home() / "lmcat.db")
    else:
        results_db = args.results_db or root / "data" / "lmcat-demo.db"

    app = create_app(
        demo=args.demo,
        mock_results=not args.live_results,
        hbm_config=config,
        hbm_db=hbm_db,
        results_db=results_db,
        seed_hours=args.seed_demo_hours,
    )
    hbm_label = "HBM 合成数据" if args.demo else "HBM 真实采集"
    results_label = "测试结果真实库" if args.live_results else "测试结果 mock"
    url = f"http://{args.host}:{args.port}/"
    print(f"lmcat 0.2 网站：{url}  （{hbm_label}，{results_label}）", flush=True)
    uvicorn.run(app, host=args.host, port=args.port, log_level="info")


if __name__ == "__main__":
    main()
