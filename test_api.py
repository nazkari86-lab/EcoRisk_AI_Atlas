"""pytest test suite — requires the API to be running at http://127.0.0.1:8020"""
from __future__ import annotations

import pytest
import httpx

BASE = "http://127.0.0.1:8020"


@pytest.fixture(scope="session")
def client():
    with httpx.Client(base_url=BASE, timeout=30) as c:
        yield c


def test_health(client):
    r = client.get("/api/health")
    assert r.status_code == 200
    data = r.json()
    assert data["status"] == "ok"
    assert "postgis" in data
    assert "pool" in data
    assert "version" in data


def test_method(client):
    r = client.get("/api/method")
    assert r.status_code == 200
    data = r.json()
    assert "weights" in data
    assert "classes" in data


def test_aois(client):
    r = client.get("/api/aois")
    assert r.status_code == 200
    data = r.json()
    assert data["top_level_count"] >= 20
    assert any(aoi["aoi_id"] == "astana" for aoi in data["aois"])
    assert any(aoi["aoi_id"] == "almaty_city" for aoi in data["aois"])


def test_regions_summary(client):
    r = client.get("/api/regions/summary")
    assert r.status_code == 200
    data = r.json()
    assert data["count"] >= 20


def test_summary_almaty(client):
    r = client.get("/api/summary?aoi_id=almaty_city")
    assert r.status_code == 200
    data = r.json()
    assert data["risk_classes"], "No risk class summary"
    assert data["layers"], "No layers"
    assert data["city"]["cells"] > 0


def test_summary_unknown_aoi(client):
    r = client.get("/api/summary?aoi_id=nowhere_xyz")
    assert r.status_code == 404


def test_grid_almaty(client):
    r = client.get("/api/grid?aoi_id=almaty_city&min_score=50&limit=10")
    assert r.status_code == 200
    data = r.json()
    assert data["type"] == "FeatureCollection"
    assert len(data["features"]) > 0
    feat = data["features"][0]
    assert feat["geometry"]["type"] in ("Polygon", "MultiPolygon")
    assert float(feat["properties"]["risk_score"]) >= 50


def test_grid_astana(client):
    r = client.get("/api/grid?aoi_id=astana&limit=5")
    assert r.status_code == 200
    assert r.json()["type"] == "FeatureCollection"


def test_layer_major_roads(client):
    r = client.get("/api/layers/major_roads?aoi_id=almaty_city&limit=5")
    assert r.status_code == 200
    data = r.json()
    assert data["type"] == "FeatureCollection"
    assert len(data["features"]) > 0


def test_layer_unknown(client):
    r = client.get("/api/layers/foobar?aoi_id=almaty_city")
    assert r.status_code == 404


def test_priority_zones(client):
    r = client.get("/api/priority-zones?aoi_id=almaty_city&limit=5")
    assert r.status_code == 200
    data = r.json()
    assert data["type"] == "FeatureCollection"
    assert len(data["features"]) > 0


def test_cell_detail(client):
    grid = client.get("/api/grid?aoi_id=almaty_city&min_score=50&limit=1").json()
    cell_id = grid["features"][0]["properties"]["cell_id"]

    r = client.get(f"/api/cells/{cell_id}")
    assert r.status_code == 200
    data = r.json()
    assert data["cell_id"] == cell_id
    assert isinstance(data["narrative"], list)
    assert len(data["narrative"]) >= 4
    assert isinstance(data["scenarios"], list)
    assert len(data["scenarios"]) == 5


def test_cell_not_found(client):
    r = client.get("/api/cells/999999999")
    assert r.status_code == 404


def test_scenario(client):
    grid = client.get("/api/grid?aoi_id=almaty_city&min_score=50&limit=1").json()
    cell_id = grid["features"][0]["properties"]["cell_id"]

    r = client.get(f"/api/scenario/{cell_id}?intervention=combined_intervention")
    assert r.status_code == 200
    data = r.json()
    assert data["after_score"] < data["before_score"]
    assert data["absolute_delta"] < 0


def test_scenario_unknown(client):
    grid = client.get("/api/grid?aoi_id=almaty_city&min_score=50&limit=1").json()
    cell_id = grid["features"][0]["properties"]["cell_id"]
    r = client.get(f"/api/scenario/{cell_id}?intervention=magic_fix")
    assert r.status_code == 404


def test_report_html(client):
    grid = client.get("/api/grid?aoi_id=almaty_city&min_score=50&limit=1").json()
    cell_id = grid["features"][0]["properties"]["cell_id"]
    r = client.get(f"/api/report/{cell_id}")
    assert r.status_code == 200
    assert "text/html" in r.headers["content-type"]
    assert str(cell_id) in r.text


def test_report_pdf(client):
    grid = client.get("/api/grid?aoi_id=almaty_city&min_score=50&limit=1").json()
    cell_id = grid["features"][0]["properties"]["cell_id"]
    r = client.get(f"/api/report/{cell_id}/pdf")
    assert r.status_code == 200
    assert r.headers["content-type"] == "application/pdf"
    assert r.content[:4] == b"%PDF"


def test_tools_status(client):
    r = client.get("/api/tools/status")
    assert r.status_code == 200
    data = r.json()
    assert data["desktop_apps"]
    assert data["cli_tools"]
    assert data["python_packages"]
    assert data["external_services"]
    pkg_names = [p["name"] for p in data["python_packages"]]
    assert "Anthropic SDK" in pkg_names
    assert "psycopg-pool" in pkg_names
    assert "WeasyPrint" in pkg_names


def test_cache_clear(client):
    r = client.get("/api/cache/clear")
    assert r.status_code == 200
    assert "cleared" in r.json()


def test_data_quality(client):
    r = client.get("/api/summary?aoi_id=almaty_city")
    data = r.json()
    quality = data["data_quality"]
    assert quality["mode"] in ("live_osm", "mixed", "fallback", "not_loaded")
    assert quality["features"] >= 0
