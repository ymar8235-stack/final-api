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
    # "local" writes to the container filesystem, which is fine on a laptop and
    # wrong on a free host: the disk is wiped on every deploy and every wake from
    # idle, so an uploaded book disappears while its database row survives.
    # "supabase" keeps the bytes in Supabase Storage, which is free and durable.
    storage_backend: str = "local"
    storage_local_root: str = "/tmp/final-files"
    max_upload_bytes: int = 40 * 1024 * 1024  # 40MB; a scanned textbook is 20-40MB

    # Supabase Storage, used when storage_backend == "supabase". The service key
    # bypasses row-level security on Storage, so it lives only in the server's
    # environment and never in the client.
    supabase_url: str = ""
    supabase_service_key: str = ""
    supabase_bucket: str = "final"

    # The try-it page is a real client, not a bypass, but it is not a product
    # surface either: it lets anyone who reaches it create an account and upload
    # a file. Off by default, and turned on deliberately for a demo deployment.
    demo_page_enabled: bool = False

    # Ingest. "auto" picks PaddleOCR when installed, else Tesseract.
    # One web service and no background worker is the shape of a free plan, so the
    # queue is drained by the process that receives the request. Safe to run
    # alongside a separate worker: claim() uses FOR UPDATE SKIP LOCKED.
    booklet_worker_inline: bool = False
    # Wall-clock budget for one chapter job, model calls included. Past this the
    # job fails with a sentence the student can read instead of a spinner.
    booklet_deadline_seconds: int = 1200
    # Operator diagnostics for the booklet queue. Empty means the route does not
    # exist: an unset key is a closed door, not an open one.
    booklet_ops_key: str = ""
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
