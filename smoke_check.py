from __future__ import annotations

import json
import urllib.request
import urllib.error


BASE_URL = "http://127.0.0.1:8020"


def get_json(path: str) -> dict:
    with urllib.request.urlopen(f"{BASE_URL}{path}", timeout=20) as response:
        return json.loads(response.read().decode("utf-8"))


def main() -> None:
    health = get_json("/api/health")
    assert health["status"] == "ok", health

    aois = get_json("/api/aois")
    assert aois["top_level_count"] >= 20, aois["top_level_count"]
    assert any(aoi["aoi_id"] == "astana" for aoi in aois["aois"]), "Astana AOI missing"

    regions = get_json("/api/regions/summary")
    assert regions["count"] >= 20, regions["count"]

    summary = get_json("/api/summary?aoi_id=almaty_city")
    assert summary["risk_classes"], "No risk class summary returned"
    assert summary["layers"], "No layers returned"

    tools = get_json("/api/tools/status")
    assert tools["desktop_apps"], "No desktop app status returned"
    assert tools["python_packages"], "No Python package status returned"

    grid = get_json("/api/grid?aoi_id=almaty_city&min_score=50&limit=10")
    assert grid["type"] == "FeatureCollection"
    assert len(grid["features"]) > 0, "No high-risk cells returned"

    astana_grid = get_json("/api/grid?aoi_id=astana&limit=10")
    assert astana_grid["type"] == "FeatureCollection"

    roads = get_json("/api/layers/major_roads?aoi_id=almaty_city&limit=3")
    assert roads["type"] == "FeatureCollection"
    assert len(roads["features"]) > 0, "No road features returned"

    priorities = get_json("/api/priority-zones?aoi_id=almaty_city&limit=3")
    assert priorities["type"] == "FeatureCollection"
    assert len(priorities["features"]) > 0, "No priority zones returned"

    cell_id = grid["features"][0]["properties"]["cell_id"]
    cell = get_json(f"/api/cells/{cell_id}")
    assert cell["aoi_id"] == "almaty_city", cell
    assert cell["narrative"], "No cell narrative returned"
    assert cell["scenarios"], "No scenarios returned"

    scenario = get_json(f"/api/scenario/{cell_id}?intervention=combined_intervention")
    assert scenario["after_score"] < scenario["before_score"], scenario

    try:
        get_json("/api/summary?aoi_id=missing_aoi")
    except urllib.error.HTTPError as error:
        assert error.code == 404, error
    else:
        raise AssertionError("Invalid AOI did not fail")

    print("EcoRisk smoke check passed")


if __name__ == "__main__":
    main()
