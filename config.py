import os
from pydantic_settings import BaseSettings

class Settings(BaseSettings):
    APP_NAME: str = "EcoRisk Mega-Atlas"
    VERSION: str = "1.0.0"
    
    # Database
    DATABASE_URL: str = os.getenv("DATABASE_URL", "postgresql://dulatnurlanuly@localhost:5433/ecorisk_ai")
    DB_POOL_MIN: int = 5
    DB_POOL_MAX: int = 50  # Increased for high concurrency
    
    # GIS
    DEFAULT_AOI_ID: str = "almaty_city"
    GRID_RES_METERS: int = 250
    
    # AI Models
    LITELLM_MODEL: str = "anthropic/claude-3-5-sonnet"
    OLLAMA_MODEL: str = "qwen2.5:latest"
    
    # External APIs
    NASA_FIRMS_KEY: str = os.getenv("NASA_FIRMS_KEY", "DEMO_KEY")
    
    # Performance
    CACHE_DIR: str = "cache"
    LOG_LEVEL: str = "INFO"

    class Config:
        env_file = ".env"
        extra = "allow"

settings = Settings()
