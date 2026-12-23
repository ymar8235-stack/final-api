"""Application settings. One source of truth, read from the environment."""

from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_prefix="FINAL_", extra="ignore")

    env: str = "local"

    # Postgres. Supabase in production, local docker in dev, pgserver in CI.
    database_url: str = "postgresql+psycopg://postgres@/final_dev?host=/tmp/pgdata_final"
    db_pool_size: int = 5
    db_echo: bool = False

    # Auth
    jwt_secret: str = "dev-only-change-me"
    jwt_algorithm: str = "HS256"
    access_token_ttl_minutes: int = 60
    refresh_token_ttl_days: int = 30

    # Product
    default_locale: str = "ar"
    supported_locales: tuple[str, ...] = ("ar", "en")
    api_prefix: str = "/v1"

    # Object storage. "local" keeps files on disk until a bucket is wired.
    storage_backend: str = "local"
    storage_local_root: str = "/tmp/final-files"
    max_upload_bytes: int = 40 * 1024 * 1024  # 40MB; a scanned textbook is 20-40MB

    # Ingest. "auto" picks PaddleOCR when installed, else Tesseract.
    ingest_engine: str = "auto"
    ingest_dpi: int = 300
    ingest_ocr_lang: str = "ara"
    # Directory holding ara.traineddata. Nothing is read from the environment
    # by the ingest package; it is passed on every call, so it is configured here.
    tessdata_dir: str = "tessdata"

    # Assistant engine. Dense retrieval is an unproven extra (670MB of torch and
    # model weights bought nothing measurable on a real Arabic textbook), so it
    # stays off and is not a dependency.
    engine_data_dir: str = "/tmp/final-engine-data"
    engine_dense: bool = False
    engine_cache_size: int = 8

    # Embeddings: which model the pipeline should target.
    embedding_model: str = "intfloat/multilingual-e5-base"
    embedding_dims: int = 768


@lru_cache
def get_settings() -> Settings:
    return Settings()
