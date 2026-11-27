"""
flayre.ai Backend Configuration

Centralized settings management using Pydantic.
All configuration is loaded from environment variables.
"""

from functools import lru_cache
from pathlib import Path
from typing import Literal
from pydantic_settings import BaseSettings, SettingsConfigDict

BACKEND_DIR = Path(__file__).resolve().parent.parent


class Settings(BaseSettings):
    """Application settings loaded from environment variables."""
    
    model_config = SettingsConfigDict(
        env_file=(str(BACKEND_DIR / ".env"), ".env"),
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore"
    )
    
    # ===========================================
    # App Configuration
    # ===========================================
    environment: Literal["development", "staging", "production"] = "development"
    debug: bool = False
    app_name: str = "flayre.ai API"
    app_version: str = "2.0.0"
    frontend_url: str = "http://localhost:3000"
    
    # ===========================================
    # Google GenAI (Primary Cloud AI)
    # ===========================================
    ai_provider: Literal["gemini", "google_genai", "openrouter", "openai_compatible"] = "gemini"
    gemini_api_key: str = ""
    google_api_key: str = ""
    vision_model: str = "gemini-3.5-flash-lite"
    openrouter_api_key: str = ""  # Optional legacy fallback
    
    # ===========================================
    # Ollama (Local AI)
    # ===========================================
    use_ollama: bool = False  # Set to True to use Ollama instead of Google GenAI
    ollama_url: str = "http://localhost:11434"  # Use https://api.ollama.com for cloud
    ollama_api_key: str = ""  # API key for Ollama Cloud
    ollama_vision_model: str = "qwen3-vl:latest"
    
    # ===========================================
    # Supabase
    # ===========================================
    supabase_url: str = ""
    supabase_key: str = ""  # anon key
    supabase_service_key: str = ""  # service role key
    supabase_jwt_secret: str = ""  # JWT secret from Supabase dashboard (Settings > API)

    # ===========================================
    # Razorpay (Payments)
    # ===========================================
    razorpay_key_id: str = ""
    razorpay_key_secret: str = ""

    # ===========================================
    # Rate Limiting
    # ===========================================
    free_tier_monthly_limit: int = 10
    pro_tier_monthly_limit: int = 999999  # Effectively unlimited

    # ===========================================
    # Computed Properties
    # ===========================================
    @property
    def is_production(self) -> bool:
        return self.environment == "production"

    @property
    def allowed_origins(self) -> list[str]:
        """CORS allowed origins."""
        origins = [
            self.frontend_url,
            "http://localhost:3000",
            "http://127.0.0.1:3000",
            "http://localhost:8000",
            "https://flayreai.vercel.app",
            "https://flayre-ai.onrender.com",
        ]
        if not self.is_production:
            origins.extend([
                "http://localhost:3001",
                "http://localhost:5173",
                "http://127.0.0.1:5173",
            ])
        # Filter out empty strings and duplicates
        return list(dict.fromkeys(filter(None, origins)))


@lru_cache
def get_settings() -> Settings:
    """
    Cached settings instance.
    
    Use dependency injection to access settings:
        settings = Depends(get_settings)
    """
    return Settings()


# Global settings instance for convenience
settings = get_settings()
