"""The combined site serves HBM and stored benchmark rows."""

from fastapi.testclient import TestClient

from lmcat.site.app import create_app, repo_root


def test_demo_site_serves_hbm_and_results(tmp_path):
    app = create_app(
        demo=True,
        hbm_config=repo_root() / "services" / "hbm_monitor" / "config.example.yaml",
        hbm_db=tmp_path / "hbm.db",
        results_db=tmp_path / "lmcat.db",
        seed_hours=1,
    )
    with TestClient(app) as client:
        home = client.get("/")
        assert home.status_code == 200
        assert home.text.index("测试结果") < home.text.index("HBM监控台")
        assert 'id="hbm-view" title="HBM 占用监控" src="/hbm/" hidden' in home.text
        assert 'id="results-view" hidden' not in home.text

        hbm = client.get("/hbm/")
        assert hbm.status_code == 200
        assert "HBM 占用监控" in hbm.text
        assert client.get("/hbm/style.css").status_code == 200
        assert client.get("/hbm/app.js").status_code == 200

        state = client.get("/api/state")
        assert state.status_code == 200
        body = state.json()
        assert body["demo"] is True
        assert len(body["machines"]) == 4
        assert body["selected"]["chips"]

        runs = client.get("/api/runs", params={"full": True})
        assert runs.status_code == 200
        rows = runs.json()["rows"]
        succeeded = next(row for row in rows if row["status"] == "succeeded")
        assert succeeded["parameters"]["num_users"] == 100
        assert succeeded["actual_qps"] is not None
        assert runs.json()["results_mock"] is True
        assert client.get("/api/health").json()["results_mock"] is True
        assert client.get("/api/filters").json()["benchmark"] == ["multi-round-qa"]
        bare = client.get("/hbm", follow_redirects=False)
        assert bare.status_code == 307
        assert client.get("/healthz").json()["status"] == "ok"
