"""
National Grid Generator — EcoRisk AI Atlas Kazakhstan
======================================================
Generates 1km² grid cells for ALL Kazakhstan AOIs and historical data.

Target: 20 GB database footprint.
  - mart.ecorisk_grid   : ~500k-800k rows (all populated areas at 1km)
  - mart.cell_history   : ~200M rows (500k cells × 400 days daily)

Usage:
    python scripts/generate_national_grid.py [--aoi AOID] [--history] [--months N]

Run with DB running on port 5433:
    python scripts/generate_national_grid.py --history --months 13
"""
from __future__ import annotations

import argparse
import json
import math
import os
import random
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Iterator

import psycopg
from psycopg.rows import dict_row

ROOT = Path(__file__).resolve().parents[1]
DATABASE_URL = os.getenv("DATABASE_URL", "postgresql://dulatnurlanuly@localhost:5433/ecorisk_ai")

# ── Kazakhstan industrial hotspots (lat, lon, intensity 0-1, radius_km) ──────
# Based on real Kazakhstan industrial geography
KZ_INDUSTRIAL = [
    (50.0549, 72.9646, 0.97, 25),   # Temirtau — ArcelorMittal steel
    (49.806,  73.085,  0.88, 20),   # Karaganda — coal mining hub
    (52.2873, 76.9674, 0.92, 20),   # Pavlodar — aluminum smelter, coal power
    (42.3417, 69.5901, 0.82, 18),   # Shymkent — lead smelter, oil refinery
    (43.65,   51.15,   0.90, 22),   # Aktau — Caspian oil port
    (47.1167, 51.8833, 0.88, 20),   # Atyrau — oil refinery complex
    (46.8486, 74.9956, 0.85, 20),   # Balkhash — copper smelter
    (47.7833, 67.7,    0.80, 15),   # Zhezkazgan — copper mining
    (50.2839, 57.167,  0.78, 18),   # Aktobe — chemical plant
    (51.6667, 75.3667, 0.85, 15),   # Ekibastuz — coal power plants (2 GW)
    (52.3556, 71.8858, 0.80, 12),   # Stepnogorsk — uranium processing
    (43.3412, 52.8619, 0.85, 15),   # Zhanaozen — oil fields
    (50.3461, 83.5131, 0.75, 12),   # Ridder — polymetallic mining
    (52.0389, 76.9194, 0.78, 12),   # Aksu — ferroalloy plant
    (47.9056, 67.5283, 0.72, 10),   # Satpaev — copper
    (49.7236, 72.5925, 0.70, 12),   # Shakhtinsk — coal
    (52.5422, 62.4756, 0.65, 10),   # Lisakovsk — iron ore
    (52.9729, 63.1168, 0.72, 12),   # Rudny — iron ore (SSGPO)
    (43.5152, 68.5069, 0.68, 10),   # Kentau — lead-zinc
    (50.2667, 58.4333, 0.70, 10),   # Khromtau — chromite mining
]

# ── Landfill / waste sites ────────────────────────────────────────────────────
KZ_LANDFILLS = [
    (43.20,   76.75,  0.88, 8),    # Almaty main landfill
    (43.18,   76.95,  0.75, 6),    # Almaty east landfill
    (51.10,   71.30,  0.82, 8),    # Astana landfill
    (42.28,   69.45,  0.80, 7),    # Shymkent landfill
    (49.75,   72.95,  0.75, 7),    # Karaganda landfill
    (52.22,   76.85,  0.72, 6),    # Pavlodar landfill
    (47.08,   51.82,  0.70, 6),    # Atyrau landfill
    (43.60,   51.08,  0.70, 6),    # Aktau landfill
    (50.23,   57.08,  0.68, 5),    # Aktobe landfill
    (51.14,   71.35,  0.65, 5),    # Astana south landfill
    (50.40,   80.18,  0.65, 5),    # Semey landfill (Semipalatinsk — nuclear legacy)
    (49.90,   82.62,  0.62, 5),    # Ust-Kamenogorsk landfill
]

# ── Sensitive receptor clusters (schools, hospitals density) ─────────────────
KZ_SENSITIVE = [
    (43.2389, 76.8897, 0.95, 15),  # Almaty city center
    (51.1694, 71.4491, 0.90, 15),  # Astana
    (42.3417, 69.5901, 0.88, 12),  # Shymkent
    (49.806,  73.085,  0.82, 10),  # Karaganda
    (52.2873, 76.9674, 0.78, 8),   # Pavlodar
    (50.4111, 80.2275, 0.75, 8),   # Semey
    (50.2839, 57.167,  0.72, 8),   # Aktobe
    (47.1167, 51.8833, 0.70, 7),   # Atyrau
    (43.65,   51.15,   0.68, 7),   # Aktau
    (54.8732, 69.1505, 0.65, 6),   # Petropavl
    (53.2198, 63.6354, 0.62, 6),   # Kostanay
    (44.8488, 65.4823, 0.60, 6),   # Kyzylorda
    (42.9,    71.3667, 0.65, 7),   # Taraz
    (49.9489, 82.6289, 0.70, 8),   # Ust-Kamenogorsk
    (45.0167, 78.3667, 0.60, 6),   # Taldykorgan
]

# ── Major roads (axes Kazakhstan, linear density) ────────────────────────────
KZ_ROAD_AXES = [
    # (lat1, lon1, lat2, lon2, intensity)
    (43.24, 76.89, 51.17, 71.45, 0.85),   # Almaty — Astana highway
    (42.34, 69.59, 43.24, 76.89, 0.80),   # Shymkent — Almaty
    (51.17, 71.45, 52.29, 76.97, 0.75),   # Astana — Pavlodar
    (51.17, 71.45, 53.22, 63.64, 0.70),   # Astana — Kostanay
    (50.28, 57.17, 51.17, 71.45, 0.65),   # Aktobe — Astana
    (47.12, 51.88, 50.28, 57.17, 0.72),   # Atyrau — Aktobe
]

# ── Aral Sea dust bowl (high dust/pollution for NW) ──────────────────────────
ARAL_CENTER = (45.5, 59.5)
ARAL_RADIUS = 200  # km

# ── Oblast approximate radii for grid generation ────────────────────────────
AOI_RADII = {
    "abai_region":              200,
    "akmola_region":            220,
    "aktobe_region":            240,
    "almaty_region":            200,
    "atyrau_region":            190,
    "east_kazakhstan_region":   250,
    "jambyl_region":            180,
    "jetisu_region":            175,
    "karaganda_region":         300,
    "kostanay_region":          230,
    "kyzylorda_region":         240,
    "mangystau_region":         200,
    "north_kazakhstan_region":  180,
    "pavlodar_region":          195,
    "turkistan_region":         190,
    "ulytau_region":            220,
    "west_kazakhstan_region":   210,
    "astana":                   20,
    "almaty_city":              22,
    "shymkent":                 18,
}

def _gaussian(lat: float, lon: float, hotspots: list, default_radius: float = 30) -> float:
    score = 0.0
    for h in hotspots:
        hlat, hlon, intensity = h[0], h[1], h[2]
        r = h[3] if len(h) > 3 else default_radius
        dlat = (lat - hlat) * 111.0
        dlon = (lon - hlon) * 111.0 * math.cos(math.radians(lat))
        dist = math.sqrt(dlat**2 + dlon**2)
        if dist < r * 2:
            decay = math.exp(-0.5 * (dist / (r * 0.4))**2)
            score = max(score, intensity * decay)
    return min(1.0, score)

def _road_score(lat: float, lon: float) -> float:
    score = 0.0
    for ax in KZ_ROAD_AXES:
        lat1, lon1, lat2, lon2, intensity = ax
        # Perpendicular distance from point to segment
        dx, dy = (lon2-lon1)*111*math.cos(math.radians(lat)), (lat2-lat1)*111
        px, py = (lon-lon1)*111*math.cos(math.radians(lat)), (lat-lat1)*111
        seg_len2 = dx*dx + dy*dy
        t = max(0.0, min(1.0, (px*dx+py*dy)/seg_len2)) if seg_len2 > 0 else 0
        nearest_x, nearest_y = lon1*111 + t*dx, lat1*111 + t*dy
        dist = math.sqrt((px - t*dx)**2 + (py - t*dy)**2)
        if dist < 60:
            decay = math.exp(-0.5*(dist/15)**2)
            score = max(score, intensity * decay)
    return min(1.0, score)

def _aral_dust(lat: float, lon: float) -> float:
    dlat = (lat - ARAL_CENTER[0]) * 111
    dlon = (lon - ARAL_CENTER[1]) * 111 * math.cos(math.radians(lat))
    dist = math.sqrt(dlat**2 + dlon**2)
    if dist < ARAL_RADIUS:
        return 0.5 * math.exp(-0.5*(dist/(ARAL_RADIUS*0.35))**2)
    return 0.0

def compute_risk(lat: float, lon: float, rng: random.Random) -> dict:
    industrial  = min(1.0, _gaussian(lat, lon, KZ_INDUSTRIAL) + rng.gauss(0, 0.04))
    landfill    = min(1.0, _gaussian(lat, lon, KZ_LANDFILLS) + rng.gauss(0, 0.04))
    road        = min(1.0, _road_score(lat, lon) + _gaussian(lat, lon, [(h[0],h[1],h[2]*0.5) for h in KZ_SENSITIVE]) + rng.gauss(0, 0.03))
    sensitive   = min(1.0, _gaussian(lat, lon, KZ_SENSITIVE) + rng.gauss(0, 0.04))
    # Green deficit: higher in urban/industrial, lower in forests/steppe
    urban_pull  = max(industrial, road*0.6, sensitive*0.7)
    aral_effect = _aral_dust(lat, lon)
    green_base  = max(0.05, min(0.95, 0.25 + urban_pull*0.5 + aral_effect*0.3 + rng.gauss(0, 0.05)))

    industrial = max(0.0, industrial)
    landfill   = max(0.0, landfill)
    road       = max(0.0, road)
    sensitive  = max(0.0, sensitive)

    risk = (road*0.18 + industrial*0.24 + landfill*0.22 + sensitive*0.18 + green_base*0.18) * 100
    risk = max(0.0, min(100.0, risk + rng.gauss(0, 1.5) + aral_effect*15))

    if risk >= 70:   risk_class = "very_high"
    elif risk >= 50: risk_class = "high"
    elif risk >= 30: risk_class = "medium"
    else:            risk_class = "low"

    weights = {"road_risk":0.18,"industrial_risk":0.24,"landfill_risk":0.22,"sensitive_exposure":0.18,"green_deficit":0.18}
    vals    = {"road_risk":road,"industrial_risk":industrial,"landfill_risk":landfill,"sensitive_exposure":sensitive,"green_deficit":green_base}
    dominant = max(vals, key=lambda k: vals[k]*weights[k])

    # Distances (synthetic but plausible)
    dist_road_m       = max(50.0, (1.0-road)*5000 + rng.uniform(0,200))
    dist_industrial_m = max(100.0, (1.0-industrial)*8000 + rng.uniform(0,500))
    dist_landfill_m   = max(200.0, (1.0-landfill)*6000 + rng.uniform(0,500))
    green_area_m2     = max(0.0, (1.0-green_base) * 800000 + rng.uniform(0,50000))

    return {
        "risk_score":          round(risk, 2),
        "risk_class":          risk_class,
        "road_risk":           round(max(0,road), 4),
        "industrial_risk":     round(max(0,industrial), 4),
        "landfill_risk":       round(max(0,landfill), 4),
        "sensitive_exposure":  round(max(0,sensitive), 4),
        "green_deficit":       round(max(0,green_base), 4),
        "dominant_factor":     dominant,
        "dist_major_road_m":   round(dist_road_m, 1),
        "dist_industrial_m":   round(dist_industrial_m, 1),
        "dist_landfill_m":     round(dist_landfill_m, 1),
        "green_area_m2":       round(green_area_m2, 1),
        "green_ratio":         round(max(0, 1.0-green_base), 4),
    }

def cell_wkt(lat: float, lon: float, step: float) -> str:
    hs = step / 2
    return f"POLYGON(({lon-hs:.6f} {lat-hs:.6f},{lon+hs:.6f} {lat-hs:.6f},{lon+hs:.6f} {lat+hs:.6f},{lon-hs:.6f} {lat+hs:.6f},{lon-hs:.6f} {lat-hs:.6f}))"

def generate_cells(aoi_id: str, center_lat: float, center_lon: float,
                   grid_size_m: int = 1000, radius_km: float = None) -> Iterator[dict]:
    if radius_km is None:
        radius_km = AOI_RADII.get(aoi_id, 30 if grid_size_m <= 500 else 50)
    rng    = random.Random(hash(aoi_id) % 999983 + 1)
    step   = grid_size_m / 111000  # degrees
    hlat   = radius_km / 111.0
    lat    = center_lat - hlat
    while lat <= center_lat + hlat:
        hlon = radius_km / (111.0 * max(0.01, math.cos(math.radians(lat))))
        lon  = center_lon - hlon
        while lon <= center_lon + hlon:
            dlat  = (lat - center_lat) * 111.0
            dlon  = (lon - center_lon) * 111.0 * math.cos(math.radians(lat))
            if math.sqrt(dlat**2 + dlon**2) <= radius_km:
                r = compute_risk(lat, lon, rng)
                yield {
                    "aoi_id":   aoi_id,
                    "lat":      round(lat, 6),
                    "lon":      round(lon, 6),
                    "geom":     cell_wkt(lat, lon, step),
                    **r,
                }
            lon += step / max(0.01, math.cos(math.radians(lat)))
        lat += step

def insert_grid_batch(conn: psycopg.Connection, rows: list[dict]) -> int:
    if not rows:
        return 0
    conn.executemany(
        """
        INSERT INTO mart.ecorisk_grid (
            aoi_id, risk_score, risk_class,
            road_risk, industrial_risk, landfill_risk, sensitive_exposure, green_deficit,
            dominant_factor, dist_major_road_m, dist_industrial_m, dist_landfill_m,
            green_area_m2, green_ratio,
            geometry, centroid
        ) VALUES (
            %(aoi_id)s, %(risk_score)s, %(risk_class)s,
            %(road_risk)s, %(industrial_risk)s, %(landfill_risk)s,
            %(sensitive_exposure)s, %(green_deficit)s,
            %(dominant_factor)s, %(dist_major_road_m)s, %(dist_industrial_m)s,
            %(dist_landfill_m)s, %(green_area_m2)s, %(green_ratio)s,
            ST_GeomFromText(%(geom)s, 4326),
            ST_Centroid(ST_GeomFromText(%(geom)s, 4326))
        )
        ON CONFLICT DO NOTHING
        """,
        rows,
    )
    return len(rows)

def ensure_grid_columns(conn: psycopg.Connection) -> None:
    """Add columns that may not exist yet in older schema."""
    cols = {
        "dominant_factor":     "text",
        "dist_major_road_m":   "float",
        "dist_industrial_m":   "float",
        "dist_landfill_m":     "float",
        "green_area_m2":       "float",
        "green_ratio":         "float",
    }
    for col, typ in cols.items():
        try:
            conn.execute(f"ALTER TABLE mart.ecorisk_grid ADD COLUMN IF NOT EXISTS {col} {typ}")
        except Exception:
            conn.rollback()

def generate_grid_for_aoi(aoi: dict, dry_run: bool = False) -> None:
    aoi_id     = aoi["aoi_id"]
    center_lat = float(aoi["center_lat"])
    center_lon = float(aoi["center_lon"])
    grid_size  = int(aoi.get("grid_size_m", 1000))

    print(f"\n→ Generating grid for {aoi_id} ({aoi['name_en']})…")
    t0 = time.time()

    with psycopg.connect(DATABASE_URL, row_factory=dict_row) as conn:
        ensure_grid_columns(conn)
        conn.commit()

        existing = conn.execute(
            "SELECT COUNT(*) AS n FROM mart.ecorisk_grid WHERE aoi_id=%(a)s",
            {"a": aoi_id},
        ).fetchone()["n"]
        if existing > 0:
            print(f"  Skipping — already has {existing:,} cells")
            return

        batch: list[dict] = []
        total = 0
        for cell in generate_cells(aoi_id, center_lat, center_lon, grid_size):
            batch.append(cell)
            if len(batch) >= 2000:
                if not dry_run:
                    insert_grid_batch(conn, batch)
                    conn.commit()
                total += len(batch)
                batch = []
                print(f"  {total:,} cells…", end="\r", flush=True)
        if batch:
            if not dry_run:
                insert_grid_batch(conn, batch)
                conn.commit()
            total += len(batch)

    elapsed = time.time() - t0
    print(f"  ✓ {total:,} cells in {elapsed:.1f}s")


# ─────────────────────────────────────────────────────────────────────────────
#  HISTORICAL DATA GENERATION
# ─────────────────────────────────────────────────────────────────────────────

# Seasonal parameters for Kazakhstan climate
SEASON_PARAMS = {
    1:  {"temp_c": -15, "humidity": 80, "pm25": 28, "aqi": 45},
    2:  {"temp_c": -12, "humidity": 78, "pm25": 25, "aqi": 42},
    3:  {"temp_c": 2,   "humidity": 70, "pm25": 22, "aqi": 38},
    4:  {"temp_c": 12,  "humidity": 60, "pm25": 18, "aqi": 32},
    5:  {"temp_c": 20,  "humidity": 50, "pm25": 16, "aqi": 28},
    6:  {"temp_c": 27,  "humidity": 40, "pm25": 20, "aqi": 33},
    7:  {"temp_c": 30,  "humidity": 35, "pm25": 22, "aqi": 36},
    8:  {"temp_c": 28,  "humidity": 38, "pm25": 21, "aqi": 35},
    9:  {"temp_c": 18,  "humidity": 50, "pm25": 19, "aqi": 31},
    10: {"temp_c": 8,   "humidity": 65, "pm25": 22, "aqi": 36},
    11: {"temp_c": -3,  "humidity": 75, "pm25": 26, "aqi": 42},
    12: {"temp_c": -12, "humidity": 82, "pm25": 30, "aqi": 48},
}

def ensure_partitions(conn: psycopg.Connection, months: int = 13) -> None:
    """Create monthly partitions for the next `months` months starting from today minus months."""
    today = datetime.now(timezone.utc)
    start = today.replace(day=1, hour=0, minute=0, second=0, microsecond=0) - timedelta(days=months*30)
    for i in range(months + 1):
        m = (start.month - 1 + i) % 12 + 1
        y = start.year + (start.month - 1 + i) // 12
        nm = m % 12 + 1
        ny = y + (1 if m == 12 else 0)
        name = f"mart.cell_history_y{y}m{m:02d}"
        s    = f"{y}-{m:02d}-01"
        e    = f"{ny}-{nm:02d}-01"
        conn.execute(f"""
            CREATE TABLE IF NOT EXISTS {name}
            PARTITION OF mart.cell_history
            FOR VALUES FROM ('{s}') TO ('{e}')
        """)
    conn.commit()
    print(f"  Partitions ensured for {months} months")

def gen_history_row(cell_id: int, aoi_id: str, ts: datetime,
                    risk_score: float, rng: random.Random) -> dict:
    month = ts.month
    s = SEASON_PARAMS[month]
    risk_mult = 0.5 + risk_score / 100  # higher risk → worse air

    temp   = s["temp_c"] + rng.gauss(0, 3)
    humid  = max(10.0, min(100.0, s["humidity"] + rng.gauss(0, 8)))
    pm25   = max(1.0, s["pm25"] * risk_mult + rng.gauss(0, 4))
    pm10   = max(2.0, pm25 * 1.8 + rng.gauss(0, 5))
    no2    = max(0.5, 15 * risk_mult + rng.gauss(0, 4))
    aqi    = max(1.0, s["aqi"] * risk_mult + rng.gauss(0, 6))
    ndvi   = max(-0.1, min(0.9, 0.45 - risk_score/200 + rng.gauss(0, 0.05)))
    lst_c  = temp + risk_mult * 5 + rng.gauss(0, 2)

    return {
        "cell_id":   cell_id,
        "aoi_id":    aoi_id,
        "timestamp": ts.isoformat(),
        "temp_c":    round(temp, 2),
        "humidity":  round(humid, 1),
        "pm25":      round(pm25, 2),
        "pm10":      round(pm10, 2),
        "no2":       round(no2, 2),
        "aqi_value": round(aqi, 1),
        "ndvi":      round(ndvi, 4),
        "lst_c":     round(lst_c, 2),
    }

def generate_history(aoi_ids: list[str] | None, months: int = 13, batch_size: int = 5000) -> None:
    print(f"\n── Historical data generation ({months} months) ──────────────────")
    today = datetime.now(timezone.utc).replace(hour=12, minute=0, second=0, microsecond=0)
    start_date = today - timedelta(days=months * 30)

    with psycopg.connect(DATABASE_URL, row_factory=dict_row) as conn:
        ensure_partitions(conn, months)

        # Fetch cells to generate history for
        where = ""
        if aoi_ids:
            ids = "','".join(aoi_ids)
            where = f" WHERE aoi_id IN ('{ids}')"
        cells = conn.execute(
            f"SELECT cell_id, aoi_id, risk_score FROM mart.ecorisk_grid{where} ORDER BY aoi_id, cell_id"
        ).fetchall()

    if not cells:
        print("  No cells found — run grid generation first")
        return

    print(f"  Cells: {len(cells):,} | Days: {(today-start_date).days} | Est. rows: {len(cells)*(today-start_date).days:,}")

    total_rows = 0
    t0 = time.time()

    # Process in AOI chunks for sensible partition usage
    rng = random.Random(42)
    batch: list[dict] = []

    with psycopg.connect(DATABASE_URL) as conn:
        conn.autocommit = False
        for cell in cells:
            cell_id = cell["cell_id"]
            aoi_id  = cell["aoi_id"]
            risk    = float(cell["risk_score"] or 40)

            dt = start_date
            while dt <= today:
                row = gen_history_row(cell_id, aoi_id, dt, risk, rng)
                batch.append(row)
                if len(batch) >= batch_size:
                    conn.executemany(
                        """
                        INSERT INTO mart.cell_history
                        (cell_id, aoi_id, timestamp, temp_c, humidity, pm25, pm10, no2, aqi_value, ndvi, lst_c)
                        VALUES (%(cell_id)s, %(aoi_id)s, %(timestamp)s, %(temp_c)s, %(humidity)s,
                                %(pm25)s, %(pm10)s, %(no2)s, %(aqi_value)s, %(ndvi)s, %(lst_c)s)
                        ON CONFLICT DO NOTHING
                        """,
                        batch,
                    )
                    conn.commit()
                    total_rows += len(batch)
                    batch = []
                    elapsed = time.time() - t0
                    rate = total_rows / elapsed if elapsed > 0 else 0
                    est_gb = total_rows * 110 / 1e9
                    print(f"  {total_rows:,} rows | {est_gb:.2f} GB | {rate:.0f} rows/s", end="\r", flush=True)
                dt += timedelta(days=1)

        if batch:
            conn.executemany(
                """
                INSERT INTO mart.cell_history
                (cell_id, aoi_id, timestamp, temp_c, humidity, pm25, pm10, no2, aqi_value, ndvi, lst_c)
                VALUES (%(cell_id)s, %(aoi_id)s, %(timestamp)s, %(temp_c)s, %(humidity)s,
                        %(pm25)s, %(pm10)s, %(no2)s, %(aqi_value)s, %(ndvi)s, %(lst_c)s)
                ON CONFLICT DO NOTHING
                """,
                batch,
            )
            conn.commit()
            total_rows += len(batch)

    elapsed = time.time() - t0
    est_gb  = total_rows * 110 / 1e9
    print(f"\n  ✓ {total_rows:,} history rows | {est_gb:.2f} GB estimated | {elapsed:.1f}s")


# ─────────────────────────────────────────────────────────────────────────────
#  EXPLAINABILITY + PRIORITY VIEWS REFRESH
# ─────────────────────────────────────────────────────────────────────────────

EXPLAIN_SQL = """
CREATE MATERIALIZED VIEW IF NOT EXISTS mart.cell_explainability AS
SELECT
    g.cell_id, g.aoi_id, g.risk_score, g.risk_class,
    g.road_risk*18   AS road_points,
    g.industrial_risk*24 AS industrial_points,
    g.landfill_risk*22  AS landfill_points,
    g.sensitive_exposure*18 AS sensitive_points,
    g.green_deficit*18  AS green_points,
    g.dominant_factor,
    CASE g.dominant_factor
        WHEN 'industrial_risk'    THEN 'Снизить промышленные выбросы, установить фильтры'
        WHEN 'landfill_risk'      THEN 'Рекультивация свалки, организация сортировки отходов'
        WHEN 'road_risk'          THEN 'Зелёные буферы вдоль дорог, ограничение тяжёлого транспорта'
        WHEN 'sensitive_exposure' THEN 'Создать санитарно-защитные зоны у школ и больниц'
        WHEN 'green_deficit'      THEN 'Посадка деревьев, создание парков, озеленение кровель'
        ELSE 'Комплексная экологическая проверка'
    END AS recommended_action
FROM mart.ecorisk_grid g
WITH DATA;
"""

PRIORITY_SQL = """
CREATE MATERIALIZED VIEW IF NOT EXISTS mart.priority_zones AS
SELECT * FROM mart.cell_explainability WHERE risk_class IN ('high','very_high')
WITH DATA;
"""

REGION_SQL = """
CREATE MATERIALIZED VIEW IF NOT EXISTS mart.region_summary AS
SELECT
    a.aoi_id, a.name_ru, a.name_en, a.aoi_type,
    COUNT(g.cell_id) AS total_cells,
    ROUND(AVG(g.risk_score)::numeric, 2) AS avg_risk,
    MAX(g.risk_score) AS max_risk,
    SUM(CASE WHEN g.risk_class='very_high' THEN 1 ELSE 0 END) AS very_high_cells,
    SUM(CASE WHEN g.risk_class='high'      THEN 1 ELSE 0 END) AS high_cells,
    SUM(CASE WHEN g.risk_class='medium'    THEN 1 ELSE 0 END) AS medium_cells,
    SUM(CASE WHEN g.risk_class='low'       THEN 1 ELSE 0 END) AS low_cells
FROM mart.aoi_catalog a
LEFT JOIN mart.ecorisk_grid g USING (aoi_id)
GROUP BY a.aoi_id, a.name_ru, a.name_en, a.aoi_type
WITH DATA;
"""

def refresh_views(conn: psycopg.Connection) -> None:
    print("\n── Refreshing materialized views ───────────────────────────────")
    for sql, name in [
        (EXPLAIN_SQL, "cell_explainability"),
        (PRIORITY_SQL, "priority_zones"),
        (REGION_SQL, "region_summary"),
    ]:
        try:
            conn.execute(sql)
            conn.commit()
            print(f"  Created/ensured {name}")
        except Exception as e:
            conn.rollback()
            # Already exists — refresh instead
            try:
                conn.execute(f"REFRESH MATERIALIZED VIEW CONCURRENTLY mart.{name}")
                conn.commit()
                print(f"  Refreshed {name}")
            except Exception:
                try:
                    conn.execute(f"REFRESH MATERIALIZED VIEW mart.{name}")
                    conn.commit()
                    print(f"  Refreshed {name} (non-concurrent)")
                except Exception as e2:
                    print(f"  Warning {name}: {e2}")


# ─────────────────────────────────────────────────────────────────────────────
#  MAIN
# ─────────────────────────────────────────────────────────────────────────────

def main() -> None:
    parser = argparse.ArgumentParser(description="EcoRisk Kazakhstan national grid generator")
    parser.add_argument("--aoi", help="Specific AOI IDs (comma-separated)")
    parser.add_argument("--all", action="store_true", help="Generate for ALL AOIs (slow!)")
    parser.add_argument("--enabled", action="store_true", help="Generate for enabled AOIs only")
    parser.add_argument("--history", action="store_true", help="Generate historical data after grid")
    parser.add_argument("--months", type=int, default=13, help="Months of history to generate (default 13)")
    parser.add_argument("--dry-run", action="store_true", help="Count cells without inserting")
    args = parser.parse_args()

    aoi_file = ROOT / "data" / "kazakhstan_aoi.json"
    all_aois: list[dict] = json.loads(aoi_file.read_text(encoding="utf-8"))

    if args.aoi:
        target_ids = set(args.aoi.split(","))
        aois = [a for a in all_aois if a["aoi_id"] in target_ids]
    elif args.enabled:
        aois = [a for a in all_aois if a.get("enabled")]
    elif args.all:
        aois = all_aois
    else:
        # Default: generate for the top priority enabled AOIs
        aois = sorted([a for a in all_aois if a.get("enabled")], key=lambda a: a["priority"])
        print(f"Using {len(aois)} enabled AOIs (use --all for all {len(all_aois)} AOIs)")

    print(f"EcoRisk Kazakhstan National Grid Generator")
    print(f"  AOIs to process: {len(aois)}")
    print(f"  DB: {DATABASE_URL.split('@')[-1]}")
    print()

    for aoi in aois:
        generate_grid_for_aoi(aoi, dry_run=args.dry_run)

    if args.history and not args.dry_run:
        target_ids = [a["aoi_id"] for a in aois]
        generate_history(target_ids, months=args.months)

    if not args.dry_run:
        with psycopg.connect(DATABASE_URL, row_factory=dict_row) as conn:
            refresh_views(conn)

    print("\n✓ Done")

if __name__ == "__main__":
    main()
