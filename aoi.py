from fastapi import APIRouter, HTTPException, Query
from app.core.database import execute_query
from .config import settings

router = APIRouter(prefix="/api", tags=["AOI"])

@router.get("/aois")
def get_aois():
    """List all Kazakhstan AOIs from the catalog."""
    query = "SELECT aoi_id, name_ru, name_en, aoi_type, parent_region_id FROM mart.aoi_catalog ORDER BY name_ru"
    return execute_query(query)

@router.get("/summary")
def get_summary(aoi_id: str = Query(settings.DEFAULT_AOI_ID)):
    """Get high-level ecological summary for a specific AOI."""
    query = "SELECT * FROM mart.aoi_catalog WHERE aoi_id = %s"
    aoi = execute_query(query, (aoi_id,))
    if not aoi:
        raise HTTPException(status_code=404, detail="AOI not found")
    
    # In Mega-Atlas, we'll add more complex aggregation here
    stats_query = """
        SELECT 
            risk_class, 
            count(*) as cell_count,
            round(avg(risk_score)::numeric, 2) as avg_score
        FROM mart.ecorisk_grid 
        WHERE aoi_id = %s 
        GROUP BY risk_class
    """
    stats = execute_query(stats_query, (aoi_id,))
    
    return {
        "aoi": aoi[0],
        "risk_distribution": stats
    }
