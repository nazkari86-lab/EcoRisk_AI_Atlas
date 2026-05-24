import requests
import json
import logging
from app.core.database import execute_query, execute_batch
from app.core.config import settings

logging.basicConfig(level=logging.INFO)
log = logging.getLogger(__name__)

def expand_to_full_kazakhstan():
    """Populates the catalog with ALL Kazakhstan regions and major cities."""
    log.info("Expanding AOI Catalog to full Kazakhstan scale...")
    
    # Comprehensive list of Kazakhstan Regions (Oblasts) and Cities
    aois = [
        # Cities of Republican Significance
        {"id": "almaty_city", "name": "Алматы", "type": "city", "parent": "kz"},
        {"id": "astana_city", "name": "Астана", "type": "city", "parent": "kz"},
        {"id": "shymkent_city", "name": "Шымкент", "type": "city", "parent": "kz"},
        
        # Major Cities
        {"id": "semey_city", "name": "Семей", "type": "city", "parent": "abai_region"},
        {"id": "kokshetau_city", "name": "Кокшетау", "type": "city", "parent": "akmola_region"},
        {"id": "aktobe_city", "name": "Актобе", "type": "city", "parent": "aktobe_region"},
        {"id": "konaev_city", "name": "Конаев", "type": "city", "parent": "almaty_region"},
        {"id": "atyrau_city", "name": "Атырау", "type": "city", "parent": "atyrau_region"},
        {"id": "oral_city", "name": "Орал", "type": "city", "parent": "west_kz_region"},
        {"id": "taraz_city", "name": "Тараз", "type": "city", "parent": "zhambyl_region"},
        {"id": "taldykorgan_city", "name": "Талдыкорган", "type": "city", "parent": "zetysu_region"},
        {"id": "karaganda_city", "name": "Караганда", "type": "city", "parent": "karaganda_region"},
        {"id": "kostanay_city", "name": "Костанай", "type": "city", "parent": "kostanay_region"},
        {"id": "kyzylorda_city", "name": "Кызылорда", "type": "city", "parent": "kyzylorda_region"},
        {"id": "aktau_city", "name": "Актау", "type": "city", "parent": "mangystau_region"},
        {"id": "pavlodar_city", "name": "Павлодар", "type": "city", "parent": "pavlodar_region"},
        {"id": "petropavl_city", "name": "Петропавловск", "type": "city", "parent": "north_kz_region"},
        {"id": "turkistan_city", "name": "Туркестан", "type": "city", "parent": "turkistan_region"},
        {"id": "zhezkazgan_city", "name": "Жезказган", "type": "city", "parent": "ulytau_region"},
        {"id": "oskemen_city", "name": "Усть-Каменогорск", "type": "city", "parent": "east_kz_region"},

        # Oblasts (Regions)
        {"id": "abai_region", "name": "Абайская область", "type": "region", "parent": "kz"},
        {"id": "akmola_region", "name": "Акмолинская область", "type": "region", "parent": "kz"},
        {"id": "aktobe_region", "name": "Актюбинская область", "type": "region", "parent": "kz"},
        {"id": "almaty_region", "name": "Алматинская область", "type": "region", "parent": "kz"},
        {"id": "atyrau_region", "name": "Атырауская область", "type": "region", "parent": "kz"},
        {"id": "west_kz_region", "name": "Западно-Казахстанская область", "type": "region", "parent": "kz"},
        {"id": "zhambyl_region", "name": "Жамбылская область", "type": "region", "parent": "kz"},
        {"id": "zetysu_region", "name": "Жетысуская область", "type": "region", "parent": "kz"},
        {"id": "karaganda_region", "name": "Карагандинская область", "type": "region", "parent": "kz"},
        {"id": "kostanay_region", "name": "Костанайская область", "type": "region", "parent": "kz"},
        {"id": "kyzylorda_region", "name": "Кызылординская область", "type": "region", "parent": "kz"},
        {"id": "mangystau_region", "name": "Мангистауская область", "type": "region", "parent": "kz"},
        {"id": "pavlodar_region", "name": "Павлодарская область", "type": "region", "parent": "kz"},
        {"id": "north_kz_region", "name": "Северо-Казахстанская область", "type": "region", "parent": "kz"},
        {"id": "turkistan_region", "name": "Туркестанская область", "type": "region", "parent": "kz"},
        {"id": "ulytau_region", "name": "Улытауская область", "type": "region", "parent": "kz"},
        {"id": "east_kz_region", "name": "Восточно-Казахстанская область", "type": "region", "parent": "kz"},
    ]
    
    for aoi in aois:
        # Generate some defaults to satisfy NOT NULL constraints
        osm_query = f"Kazakhstan, {aoi['name']}"
        execute_query(
            """INSERT INTO mart.aoi_catalog 
               (aoi_id, name_ru, name_en, aoi_type, parent_region_id, osm_place_query, center_lat, center_lon, grid_size_m, enabled) 
               VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s) 
               ON CONFLICT (aoi_id) DO UPDATE SET name_ru = EXCLUDED.name_ru""",
            (aoi["id"], aoi["name"], aoi["id"], aoi["type"], aoi["parent"], osm_query, 48.0, 66.0, 250, True),
            fetch=False
        )
    log.info(f"Catalog expanded: {len(aois)} primary regions/cities added.")

def trigger_mega_grid_generation():
    """Triggers the 250m grid generation for all active AOIs in the database."""
    log.info("Starting massive 250m grid generation for all AOIs...")
    aois = execute_query("SELECT aoi_id FROM mart.aoi_catalog")
    
    for aoi in aois:
        try:
            aid = str(aoi['aoi_id'])
            log.info(f"Generating high-res grid for {aid}...")
            # We first need to ensure the partition exists for this aoi_id
            partition_name = f"ecorisk_grid_{aid}".replace("-", "_")
            execute_query(f"CREATE TABLE IF NOT EXISTS mart.{partition_name} PARTITION OF mart.ecorisk_grid FOR VALUES IN (%s)", (aid,), fetch=False)
            
            # Call the spatial grid generator using string formatting to avoid binding issues with functions
            result = execute_query(f"SELECT scripts.generate_250m_grid('{aid}')")
            log.info(f"Grid result for {aid}: {result[0]}")
        except Exception as e:
            log.error(f"Failed to generate grid for {aid}: {e}")

if __name__ == "__main__":
    expand_to_full_kazakhstan()
    trigger_mega_grid_generation()
