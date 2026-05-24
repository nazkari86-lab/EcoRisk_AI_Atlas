-- Mega-Atlas SQL Schema: High-Resolution (250m) National Grid & Partitioned Metrics
-- Target: 20GB+ Storage via National Coverage and Historical Series

-- 1. AOI Catalog Extension (Ensure all regions are present)
-- This table acts as the registry for all 17 oblasts and 80+ cities.
CREATE SCHEMA IF NOT EXISTS raw;
CREATE SCHEMA IF NOT EXISTS mart;

-- 2. The Mega Grid (250m Resolution)
-- At 250m, urban areas will have millions of cells.
-- We use a partitioned table by region to handle the volume.
CREATE TABLE IF NOT EXISTS mart.ecorisk_grid (
    cell_id SERIAL,
    aoi_id TEXT NOT NULL,
    risk_score FLOAT DEFAULT 0,
    risk_class TEXT,
    
    -- Detailed Risk Factors
    road_risk FLOAT DEFAULT 0,
    industrial_risk FLOAT DEFAULT 0,
    landfill_risk FLOAT DEFAULT 0,
    sensitive_exposure FLOAT DEFAULT 0,
    green_deficit FLOAT DEFAULT 0,
    
    -- Metrics
    dist_major_road_m FLOAT,
    dist_industrial_m FLOAT,
    dist_landfill_m FLOAT,
    green_area_m2 FLOAT,
    
    -- Spatial
    geometry GEOMETRY(Polygon, 4326),
    centroid GEOMETRY(Point, 4326),
    
    PRIMARY KEY (cell_id, aoi_id)
) PARTITION BY LIST (aoi_id);

CREATE INDEX IF NOT EXISTS idx_grid_geom ON mart.ecorisk_grid USING GIST(geometry);
CREATE INDEX IF NOT EXISTS idx_grid_aoi ON mart.ecorisk_grid(aoi_id);

-- 3. Historical Metrics (Partitioned by Month)
-- This is where the bulk of the 20GB will come from.
-- Storing hourly AQI/Weather for every cell.
CREATE TABLE IF NOT EXISTS mart.cell_history (
    cell_id INTEGER NOT NULL,
    aoi_id TEXT NOT NULL,
    timestamp TIMESTAMP WITH TIME ZONE NOT NULL,
    
    -- Atmospheric
    temp_c FLOAT,
    humidity FLOAT,
    pm25 FLOAT,
    pm10 FLOAT,
    no2 FLOAT,
    aqi_value FLOAT,
    
    -- Satellite Indices
    ndvi FLOAT, -- Vegetation index
    lst_c FLOAT -- Land surface temperature
) PARTITION BY RANGE (timestamp);

-- Example Partition
CREATE TABLE IF NOT EXISTS mart.cell_history_y2026m05 PARTITION OF mart.cell_history
    FOR VALUES FROM ('2026-05-01') TO ('2026-06-01');

-- 4. Helper Function to generate 250m Grid for an AOI
CREATE OR REPLACE FUNCTION scripts.generate_250m_grid(target_aoi_id TEXT)
RETURNS TEXT AS $$
DECLARE
    aoi_geom GEOMETRY;
BEGIN
    SELECT geometry INTO aoi_geom FROM mart.aoi_catalog WHERE aoi_id = target_aoi_id;
    
    IF aoi_geom IS NULL THEN
        RETURN 'AOI not found';
    END IF;

    -- Generate grid using ST_CreateFishnet or similar logic
    INSERT INTO mart.ecorisk_grid (aoi_id, geometry, centroid)
    SELECT 
        target_aoi_id,
        geom,
        ST_Centroid(geom)
    FROM (
        SELECT (ST_Dump(ST_MakeGrid(aoi_geom, 0.0025, 0.0025))).geom -- ~250m at KZ latitudes
    ) AS cells;

    RETURN 'Success';
END;
$$ LANGUAGE plpgsql;
