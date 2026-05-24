import ee
import json
from pathlib import Path

# Placeholder for GEE credentials
SERVICE_ACCOUNT = "ecorisk-ai-atlas@your-project.iam.gserviceaccount.com"
KEY_FILE = "service_account.json"

class SatelliteAnalyst:
    def __init__(self):
        self.initialized = False
        try:
            if Path(KEY_FILE).exists():
                credentials = ee.ServiceAccountCredentials(SERVICE_ACCOUNT, KEY_FILE)
                ee.Initialize(credentials)
                self.initialized = True
        except: pass

    def get_ndwi_index(self, lat, lon, buffer_m=1000):
        """Calculate water index (NDWI) for a given location to detect drying reservoirs."""
        if not self.initialized: return "GEE not configured"
        
        point = ee.Geometry.Point([lon, lat])
        roi = point.buffer(buffer_m).bounds()
        
        # Sentinel-2 image collection
        s2 = ee.ImageCollection("COPERNICUS/S2_SR") \
            .filterBounds(roi) \
            .filterDate('2024-01-01', '2024-05-01') \
            .filter(ee.Filter.lt('CLOUDY_PIXEL_PERCENTAGE', 10)) \
            .median()
            
        ndwi = s2.normalizedDifference(['B3', 'B8']).rename('NDWI')
        mean_ndwi = ndwi.reduceRegion(ee.Reducer.mean(), roi, 10).get('NDWI').getInfo()
        
        return round(mean_ndwi, 4) if mean_ndwi else 0

sat_analyst = SatelliteAnalyst()
