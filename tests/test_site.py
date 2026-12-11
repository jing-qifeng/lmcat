"""The combined site serves HBM and stored benchmark rows."""

from fastapi.testclient import TestClient

from lmcat.hbmm import example_config
from lmcat.site.app import create_app


def test_demo_site_serves_hbm_and_results(tmp_path):
    app = create_app(
        demo=True,
        hbm_config=example_config(),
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
        assert body["machines"][0]["cards_total"] == 8
        assert body["machines"][0]["chips_total"] == 16
        assert body["selected"]["chips"]
        assert {chip["total_mb"] for chip in body["selected"]["chips"]} == {65536}
        script = client.get("/hbm/app.js").text
        assert "每芯片" in script
        assert "grid-template-columns: repeat(" in script

        runs = client.get("/api/runs", params={"full": True})
        assert runs.status_code == 200
        rows = runs.json()["rows"]
        succeeded = next(row for row in rows if row["status"] == "succeeded")
        assert succeeded["parameters"]["num_users"] == 100
        assert succeeded["actual_qps"] is not None
        assert len(succeeded["uuid"]) == 36
        page = client.get("/site.js").text
        assert "rotate(-90)" in page
        assert ".slice(0, 10)" in page
        assert "selectRow(row)" in page
        assert runs.json()["results_mock"] is True
        assert client.get("/api/health").json()["results_mock"] is True
        assert client.get("/api/filters").json()["benchmark"] == ["multi-round-qa"]
        bare = client.get("/hbm", follow_redirects=False)
        assert bare.status_code == 307
        assert client.get("/healthz").json()["status"] == "ok"
        assert 'id="manage-btn"' in hbm.text
        assert "管理机器" in hbm.text
        assert 'id="add-machine"' not in hbm.text


def test_empty_board_offers_local_enrollment(monkeypatch, tmp_path):
    from lmcat.hbmm import ensure_runtime

    monkeypatch.setattr(
        "lmcat.site.app.local_machine_spec",
        lambda: {"name": "this-host", "ip": "192.0.2.10", "user": "jqf", "local": True},
    )
    started = []
    monkeypatch.setattr(
        "lmcat.site.app.start_setup",
        lambda machine, _cfg: started.append(machine)
        or {"state": "ready", "detail": "本机直接采集"},
    )
    config, db = ensure_runtime(tmp_path)
    app = create_app(
        demo=False,
        mock_results=False,
        hbm_config=config,
        hbm_db=db,
        results_db=tmp_path / "lmcat.db",
    )
    with TestClient(app) as client:
        page = client.get("/hbm/")
        assert page.status_code == 200
        assert "Internal Server Error" not in page.text
        assert "还没有纳管机器" in page.text
        assert "添加本机" in page.text
        created = client.post("/api/machines/local")
        assert created.status_code == 201
        body = created.json()["machine"]
        assert body["local"] is True
        assert body["name"] == "this-host"
        assert started[0]["local"] is True
        again = client.post("/api/machines/local")
        assert again.status_code == 400
        state = client.get("/api/state").json()
        assert state["collecting"] is True
        assert state["selected"]["name"] == "this-host"
        removed = client.delete("/api/machines/this-host")
        assert removed.status_code == 200
        empty = client.get("/api/state").json()
        assert empty["machines"] == []
        assert empty["selected"] is None


def test_site_starts_before_any_machine_is_added(tmp_path):
    from lmcat.hbmm import ensure_runtime

    config, db = ensure_runtime(tmp_path)
    app = create_app(
        demo=False,
        mock_results=False,
        hbm_config=config,
        hbm_db=db,
        results_db=tmp_path / "lmcat.db",
    )
    with TestClient(app) as client:
        state = client.get("/api/state")
        assert state.status_code == 200
        body = state.json()
        assert body["machines"] == []
        assert body["selected"] is None
        created = client.post(
            "/api/machines",
            json={"name": "hwb1", "ip": "192.168.0.8", "user": "jqf"},
        )
        assert created.status_code == 201
        names = [item["name"] for item in client.get("/api/state").json()["machines"]]
        assert names == ["hwb1"]


def test_add_machine_keeps_the_rest_of_the_config(tmp_path):
    source = example_config()
    config = tmp_path / "config.yaml"
    original = source.read_text(encoding="utf-8")
    config.write_text(original, encoding="utf-8")
    app = create_app(
        demo=True,
        hbm_config=config,
        hbm_db=tmp_path / "hbm.db",
        results_db=tmp_path / "lmcat.db",
        seed_hours=0.02,
    )
    with TestClient(app) as client:
        created = client.post(
            "/api/machines",
            json={
                "name": "hwb99",
                "ip": "192.168.0.9",
                "external_ip": "203.0.113.9",
                "user": "jqf",
            },
        )
        assert created.status_code == 201
        body = created.json()["machine"]
        assert body["name"] == "hwb99"
        assert body["local"] is False
        assert "token" not in created.text
        names = [item["name"] for item in client.get("/api/state").json()["machines"]]
        assert names[-1] == "hwb99"
        duplicate = client.post(
            "/api/machines",
            json={"name": "hwb99", "ip": "192.168.0.10"},
        )
        assert duplicate.status_code == 400
        same_ip = client.post(
            "/api/machines",
            json={"name": "hwb100", "ip": "192.168.0.9"},
        )
        assert same_ip.status_code == 400
        listed = [
            item["name"] for item in client.get("/api/machines").json()["machines"]
        ]
        assert listed == ["hwb8", "hwb12", "hwb25", "hwb137", "hwb99"]
        edited = client.put(
            "/api/machines/hwb99",
            json={
                "name": "hwb98",
                "ip": "192.168.0.19",
                "external_ip": "203.0.113.19",
                "user": "jqf",
                "local": False,
                "agent_group": "HwHiAiUser",
            },
        )
        assert edited.status_code == 200
        assert edited.json()["machine"]["ip"] == "192.168.0.19"
        assert edited.json()["machine"]["local"] is False
        after_edit = [
            item["name"] for item in client.get("/api/machines").json()["machines"]
        ]
        assert after_edit == ["hwb8", "hwb12", "hwb25", "hwb137", "hwb98"]
        removed = client.delete("/api/machines/hwb98")
        assert removed.status_code == 200
        after_delete = [
            item["name"] for item in client.get("/api/machines").json()["machines"]
        ]
        assert after_delete == ["hwb8", "hwb12", "hwb25", "hwb137"]
        missing = client.delete("/api/machines/hwb98")
        assert missing.status_code == 404
    written = config.read_text(encoding="utf-8")
    assert written.split("machines:", 1)[0] == original.split("machines:", 1)[0]
    assert "remote_dir:" in written
    assert "agent_group: HwHiAiUser" in written
    assert "name: hwb99" not in written
    assert "192.168.0.110" in written
