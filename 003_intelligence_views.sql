CREATE SCHEMA IF NOT EXISTS mart;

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
END $$;
DROP MATERIALIZED VIEW IF EXISTS mart.priority_zones;
DROP MATERIALIZED VIEW IF EXISTS mart.region_summary;
DROP VIEW IF EXISTS mart.cell_explainability;

CREATE VIEW mart.cell_explainability AS
WITH scored AS (
    SELECT
        cell_id,
        aoi_id,
        aoi_name_ru,
        aoi_name_en,
        aoi_type,
        parent_region_id,
        risk_score,
        risk_class,
        road_risk,
        industrial_risk,
        landfill_risk,
        sensitive_exposure,
        green_deficit,
        green_ratio,
        sensitive_place_count,
        geometry,
        road_risk * 18.0 AS road_points,
        industrial_risk * 24.0 AS industrial_points,
        landfill_risk * 22.0 AS landfill_points,
        sensitive_exposure * 18.0 AS sensitive_points,
        green_deficit * 18.0 AS green_points
    FROM mart.ecorisk_grid
),
dominant AS (
    SELECT
        *,
        GREATEST(road_points, industrial_points, landfill_points, sensitive_points, green_points) AS dominant_points
    FROM scored
)
SELECT
    cell_id,
    aoi_id,
    aoi_name_ru,
    aoi_name_en,
    aoi_type,
    parent_region_id,
    risk_score,
    risk_class,
    road_risk,
    industrial_risk,
    landfill_risk,
    sensitive_exposure,
    green_deficit,
    green_ratio,
    sensitive_place_count,
    ROUND(road_points::numeric, 2) AS road_points,
    ROUND(industrial_points::numeric, 2) AS industrial_points,
    ROUND(landfill_points::numeric, 2) AS landfill_points,
    ROUND(sensitive_points::numeric, 2) AS sensitive_points,
    ROUND(green_points::numeric, 2) AS green_points,
    CASE dominant_points
        WHEN industrial_points THEN 'industrial_pressure'
        WHEN landfill_points THEN 'waste_pressure'
        WHEN road_points THEN 'traffic_pressure'
        WHEN sensitive_points THEN 'sensitive_population_exposure'
        ELSE 'green_space_deficit'
    END AS dominant_factor,
    CASE
        WHEN risk_score >= 70 AND industrial_points >= 18 THEN 'field_audit_industrial_buffer'
        WHEN risk_score >= 70 AND landfill_points >= 16 THEN 'waste_site_verification_cleanup'
        WHEN risk_score >= 70 AND green_points >= 14 THEN 'green_corridor_and_tree_canopy'
        WHEN risk_score >= 50 AND road_points >= 12 THEN 'traffic_emission_buffer'
        WHEN sensitive_points >= 12 THEN 'protect_sensitive_receptors'
        ELSE 'monitor_and_validate'
    END AS recommended_action,
    CASE
        WHEN risk_score >= 70 THEN 'urgent'
        WHEN risk_score >= 50 THEN 'high'
        WHEN risk_score >= 30 THEN 'watch'
        ELSE 'baseline'
    END AS priority,
    CASE
        WHEN green_ratio < 0.05 AND (industrial_risk > 0.7 OR landfill_risk > 0.7) THEN 'high'
        WHEN sensitive_place_count >= 5 AND risk_score >= 50 THEN 'high'
        WHEN risk_score >= 50 THEN 'medium'
        ELSE 'low'
    END AS field_validation_need,
    geometry
FROM dominant;

CREATE MATERIALIZED VIEW mart.priority_zones AS
SELECT
    cell_id,
    aoi_id,
    aoi_name_ru,
    aoi_name_en,
    aoi_type,
    parent_region_id,
    risk_score,
    risk_class,
    dominant_factor,
    recommended_action,
    priority,
    field_validation_need,
    road_points,
    industrial_points,
    landfill_points,
    sensitive_points,
    green_points,
    geometry
FROM mart.cell_explainability
WHERE risk_score >= 50
ORDER BY risk_score DESC;

CREATE UNIQUE INDEX priority_zones_cell_id_idx ON mart.priority_zones (cell_id);
CREATE INDEX priority_zones_aoi_idx ON mart.priority_zones (aoi_id);
CREATE INDEX priority_zones_geom_idx ON mart.priority_zones USING gist (geometry);

CREATE MATERIALIZED VIEW mart.region_summary AS
WITH rollup AS (
    SELECT
        COALESCE(a.parent_region_id, a.aoi_id) AS region_id,
        COUNT(DISTINCT g.aoi_id) FILTER (WHERE a.aoi_type IN ('city', 'republican_city')) AS loaded_city_aois,
        COUNT(*) AS cells,
        ROUND(AVG(g.risk_score), 2) AS avg_score,
        MAX(g.risk_score) AS max_score,
        COUNT(*) FILTER (WHERE g.risk_class = 'high') AS high_cells,
        COUNT(*) FILTER (WHERE g.risk_class = 'very_high') AS very_high_cells
    FROM mart.ecorisk_grid g
    JOIN mart.aoi_catalog a ON a.aoi_id = g.aoi_id
    GROUP BY COALESCE(a.parent_region_id, a.aoi_id)
),
dominant AS (
    SELECT
        COALESCE(a.parent_region_id, a.aoi_id) AS region_id,
        ce.dominant_factor,
        COUNT(*) AS cells,
        row_number() OVER (
            PARTITION BY COALESCE(a.parent_region_id, a.aoi_id)
            ORDER BY COUNT(*) DESC, ce.dominant_factor
        ) AS rn
    FROM mart.cell_explainability ce
    JOIN mart.aoi_catalog a ON a.aoi_id = ce.aoi_id
    GROUP BY COALESCE(a.parent_region_id, a.aoi_id), ce.dominant_factor
)
SELECT
    top.aoi_id AS region_id,
    top.name_ru AS region_name_ru,
    top.name_en AS region_name_en,
    top.aoi_type AS region_type,
    COALESCE(r.loaded_city_aois, 0) AS loaded_city_aois,
    COALESCE(r.cells, 0) AS cells,
    COALESCE(r.avg_score, 0) AS avg_score,
    COALESCE(r.max_score, 0) AS max_score,
    COALESCE(r.high_cells, 0) AS high_cells,
    COALESCE(r.very_high_cells, 0) AS very_high_cells,
    d.dominant_factor AS top_dominant_factor
FROM mart.aoi_catalog top
LEFT JOIN rollup r ON r.region_id = top.aoi_id
LEFT JOIN dominant d ON d.region_id = top.aoi_id AND d.rn = 1
WHERE top.aoi_type IN ('region', 'republican_city')
ORDER BY very_high_cells DESC, high_cells DESC, avg_score DESC, top.priority;

CREATE UNIQUE INDEX region_summary_region_id_idx ON mart.region_summary (region_id);

CREATE VIEW mart.almaty_cell_explainability AS
SELECT *
FROM mart.cell_explainability
WHERE aoi_id = 'almaty_city';

CREATE VIEW mart.almaty_priority_zones AS
SELECT *
FROM mart.priority_zones
WHERE aoi_id = 'almaty_city';
