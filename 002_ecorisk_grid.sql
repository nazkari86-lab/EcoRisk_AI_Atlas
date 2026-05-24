CREATE SCHEMA IF NOT EXISTS mart;

CREATE INDEX IF NOT EXISTS raw_major_roads_aoi_idx ON raw.major_roads (aoi_id);
CREATE INDEX IF NOT EXISTS raw_sensitive_places_aoi_idx ON raw.sensitive_places (aoi_id);
CREATE INDEX IF NOT EXISTS raw_industrial_sites_aoi_idx ON raw.industrial_sites (aoi_id);
CREATE INDEX IF NOT EXISTS raw_landfill_sites_aoi_idx ON raw.landfill_sites (aoi_id);
CREATE INDEX IF NOT EXISTS raw_green_spaces_aoi_idx ON raw.green_spaces (aoi_id);

CREATE INDEX IF NOT EXISTS raw_major_roads_geom_idx ON raw.major_roads USING gist (geometry);
CREATE INDEX IF NOT EXISTS raw_sensitive_places_geom_idx ON raw.sensitive_places USING gist (geometry);
CREATE INDEX IF NOT EXISTS raw_industrial_sites_geom_idx ON raw.industrial_sites USING gist (geometry);
CREATE INDEX IF NOT EXISTS raw_landfill_sites_geom_idx ON raw.landfill_sites USING gist (geometry);
CREATE INDEX IF NOT EXISTS raw_green_spaces_geom_idx ON raw.green_spaces USING gist (geometry);

DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_matviews WHERE schemaname = 'mart' AND matviewname = 'almaty_priority_zones') THEN
        EXECUTE 'DROP MATERIALIZED VIEW mart.almaty_priority_zones';
    ELSIF EXISTS (SELECT 1 FROM pg_views WHERE schemaname = 'mart' AND viewname = 'almaty_priority_zones') THEN
        EXECUTE 'DROP VIEW mart.almaty_priority_zones';
    END IF;
    IF EXISTS (SELECT 1 FROM pg_views WHERE schemaname = 'mart' AND viewname = 'almaty_cell_explainability') THEN
        EXECUTE 'DROP VIEW mart.almaty_cell_explainability';
    END IF;
    IF EXISTS (SELECT 1 FROM pg_matviews WHERE schemaname = 'mart' AND matviewname = 'almaty_ecorisk_grid') THEN
        EXECUTE 'DROP MATERIALIZED VIEW mart.almaty_ecorisk_grid';
    ELSIF EXISTS (SELECT 1 FROM pg_views WHERE schemaname = 'mart' AND viewname = 'almaty_ecorisk_grid') THEN
        EXECUTE 'DROP VIEW mart.almaty_ecorisk_grid';
    END IF;
END $$;
DROP MATERIALIZED VIEW IF EXISTS mart.priority_zones;
DROP MATERIALIZED VIEW IF EXISTS mart.region_summary;
DROP VIEW IF EXISTS mart.cell_explainability;
DROP MATERIALIZED VIEW IF EXISTS mart.ecorisk_grid;

DROP TABLE IF EXISTS mart.major_roads_m;
DROP TABLE IF EXISTS mart.sensitive_places_m;
DROP TABLE IF EXISTS mart.industrial_sites_m;
DROP TABLE IF EXISTS mart.landfill_sites_m;
DROP TABLE IF EXISTS mart.green_spaces_m;

CREATE TABLE mart.major_roads_m AS
SELECT aoi_id, ST_Transform(geometry, 3857)::geometry AS geom
FROM raw.major_roads
WHERE geometry IS NOT NULL AND aoi_id IS NOT NULL;
CREATE INDEX major_roads_m_aoi_idx ON mart.major_roads_m (aoi_id);
CREATE INDEX major_roads_m_geom_idx ON mart.major_roads_m USING gist (geom);

CREATE TABLE mart.sensitive_places_m AS
SELECT aoi_id, ST_Transform(geometry, 3857)::geometry AS geom
FROM raw.sensitive_places
WHERE geometry IS NOT NULL AND aoi_id IS NOT NULL;
CREATE INDEX sensitive_places_m_aoi_idx ON mart.sensitive_places_m (aoi_id);
CREATE INDEX sensitive_places_m_geom_idx ON mart.sensitive_places_m USING gist (geom);

CREATE TABLE mart.industrial_sites_m AS
SELECT aoi_id, ST_Transform(geometry, 3857)::geometry AS geom
FROM raw.industrial_sites
WHERE geometry IS NOT NULL AND aoi_id IS NOT NULL;
CREATE INDEX industrial_sites_m_aoi_idx ON mart.industrial_sites_m (aoi_id);
CREATE INDEX industrial_sites_m_geom_idx ON mart.industrial_sites_m USING gist (geom);

CREATE TABLE mart.landfill_sites_m AS
SELECT aoi_id, ST_Transform(geometry, 3857)::geometry AS geom
FROM raw.landfill_sites
WHERE geometry IS NOT NULL AND aoi_id IS NOT NULL;
CREATE INDEX landfill_sites_m_aoi_idx ON mart.landfill_sites_m (aoi_id);
CREATE INDEX landfill_sites_m_geom_idx ON mart.landfill_sites_m USING gist (geom);

CREATE TABLE mart.green_spaces_m AS
SELECT aoi_id, ST_Transform(geometry, 3857)::geometry AS geom
FROM raw.green_spaces
WHERE geometry IS NOT NULL
  AND aoi_id IS NOT NULL
  AND ST_Dimension(geometry) = 2;
CREATE INDEX green_spaces_m_aoi_idx ON mart.green_spaces_m (aoi_id);
CREATE INDEX green_spaces_m_geom_idx ON mart.green_spaces_m USING gist (geom);

ANALYZE mart.major_roads_m;
ANALYZE mart.sensitive_places_m;
ANALYZE mart.industrial_sites_m;
ANALYZE mart.landfill_sites_m;
ANALYZE mart.green_spaces_m;

CREATE MATERIALIZED VIEW mart.ecorisk_grid AS
WITH source_union AS (
    SELECT aoi_id, geom FROM mart.major_roads_m
    UNION ALL
    SELECT aoi_id, geom FROM mart.sensitive_places_m
    UNION ALL
    SELECT aoi_id, geom FROM mart.industrial_sites_m
    UNION ALL
    SELECT aoi_id, geom FROM mart.landfill_sites_m
    UNION ALL
    SELECT aoi_id, geom FROM mart.green_spaces_m
),
bounds AS (
    SELECT aoi_id, ST_Expand(ST_Envelope(ST_Collect(geom)), 1000) AS geom
    FROM source_union
    GROUP BY aoi_id
    HAVING NOT ST_IsEmpty(ST_Collect(geom))
),
grid AS (
    SELECT
        b.aoi_id,
        sq.geom AS geom_m,
        ST_Area(sq.geom) AS cell_area_m2
    FROM bounds b
    CROSS JOIN LATERAL ST_SquareGrid(1000, b.geom) AS sq
),
metrics AS (
    SELECT
        g.aoi_id,
        g.geom_m,
        g.cell_area_m2,
        (
            SELECT MIN(ST_Distance(g.geom_m, r.geom))
            FROM mart.major_roads_m r
            WHERE r.aoi_id = g.aoi_id
              AND ST_DWithin(g.geom_m, r.geom, 5000)
        ) AS dist_major_road_m,
        (
            SELECT MIN(ST_Distance(g.geom_m, i.geom))
            FROM mart.industrial_sites_m i
            WHERE i.aoi_id = g.aoi_id
              AND ST_DWithin(g.geom_m, i.geom, 8000)
        ) AS dist_industrial_m,
        (
            SELECT MIN(ST_Distance(g.geom_m, l.geom))
            FROM mart.landfill_sites_m l
            WHERE l.aoi_id = g.aoi_id
              AND ST_DWithin(g.geom_m, l.geom, 8000)
        ) AS dist_landfill_m,
        (
            SELECT COUNT(*)
            FROM mart.sensitive_places_m s
            WHERE s.aoi_id = g.aoi_id
              AND ST_Intersects(g.geom_m, s.geom)
        ) AS sensitive_place_count,
        (
            SELECT COALESCE(SUM(ST_Area(ST_Intersection(g.geom_m, gs.geom))), 0)
            FROM mart.green_spaces_m gs
            WHERE gs.aoi_id = g.aoi_id
              AND ST_Intersects(g.geom_m, gs.geom)
        ) AS green_area_m2
    FROM grid g
),
scores AS (
    SELECT
        aoi_id,
        geom_m,
        cell_area_m2,
        dist_major_road_m,
        dist_industrial_m,
        dist_landfill_m,
        sensitive_place_count,
        green_area_m2,
        LEAST(green_area_m2 / NULLIF(cell_area_m2, 0), 1.0) AS green_ratio,
        GREATEST(0, 1 - COALESCE(dist_major_road_m, 5000) / 1500.0) AS road_risk,
        GREATEST(0, 1 - COALESCE(dist_industrial_m, 8000) / 3000.0) AS industrial_risk,
        GREATEST(0, 1 - COALESCE(dist_landfill_m, 8000) / 3000.0) AS landfill_risk,
        LEAST(sensitive_place_count / 8.0, 1.0) AS sensitive_exposure,
        GREATEST(0, 1 - LEAST(green_area_m2 / NULLIF(cell_area_m2, 0), 1.0)) AS green_deficit
    FROM metrics
),
numbered AS (
    SELECT
        row_number() OVER (ORDER BY aoi_id, ST_YMin(geom_m), ST_XMin(geom_m)) AS cell_id,
        *
    FROM scores
)
SELECT
    n.cell_id,
    n.aoi_id,
    a.name_ru AS aoi_name_ru,
    a.name_en AS aoi_name_en,
    a.aoi_type,
    a.parent_region_id,
    ROUND((100 * (
        road_risk * 0.18
        + industrial_risk * 0.24
        + landfill_risk * 0.22
        + sensitive_exposure * 0.18
        + green_deficit * 0.18
    ))::numeric, 2) AS risk_score,
    CASE
        WHEN (100 * (
            road_risk * 0.18
            + industrial_risk * 0.24
            + landfill_risk * 0.22
            + sensitive_exposure * 0.18
            + green_deficit * 0.18
        )) >= 70 THEN 'very_high'
        WHEN (100 * (
            road_risk * 0.18
            + industrial_risk * 0.24
            + landfill_risk * 0.22
            + sensitive_exposure * 0.18
            + green_deficit * 0.18
        )) >= 50 THEN 'high'
        WHEN (100 * (
            road_risk * 0.18
            + industrial_risk * 0.24
            + landfill_risk * 0.22
            + sensitive_exposure * 0.18
            + green_deficit * 0.18
        )) >= 30 THEN 'medium'
        ELSE 'low'
    END AS risk_class,
    ROUND(road_risk::numeric, 4) AS road_risk,
    ROUND(industrial_risk::numeric, 4) AS industrial_risk,
    ROUND(landfill_risk::numeric, 4) AS landfill_risk,
    ROUND(sensitive_exposure::numeric, 4) AS sensitive_exposure,
    ROUND(green_deficit::numeric, 4) AS green_deficit,
    ROUND(green_ratio::numeric, 4) AS green_ratio,
    ROUND(dist_major_road_m::numeric, 2) AS dist_major_road_m,
    ROUND(dist_industrial_m::numeric, 2) AS dist_industrial_m,
    ROUND(dist_landfill_m::numeric, 2) AS dist_landfill_m,
    sensitive_place_count,
    ROUND(green_area_m2::numeric, 2) AS green_area_m2,
    ST_Transform(geom_m, 4326)::geometry(Polygon, 4326) AS geometry
FROM numbered n
JOIN mart.aoi_catalog a ON a.aoi_id = n.aoi_id;

CREATE UNIQUE INDEX ecorisk_grid_cell_id_idx ON mart.ecorisk_grid (cell_id);
CREATE INDEX ecorisk_grid_aoi_idx ON mart.ecorisk_grid (aoi_id);
CREATE INDEX ecorisk_grid_geom_idx ON mart.ecorisk_grid USING gist (geometry);

CREATE VIEW mart.almaty_ecorisk_grid AS
SELECT *
FROM mart.ecorisk_grid
WHERE aoi_id = 'almaty_city';
