from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    APP_NAME: str = "CodeJudge Platform"
    APP_ENV: str = "development"
    SECRET_KEY: str = "dev-secret-change-in-production"
    BASE_URL: str = "http://localhost:8000"

    ADMIN_EMAIL: str = "admin@codejudge.local"
    ADMIN_PASSWORD: str = ""
    DEMO_USER_PASSWORD: str = "DemoPass123!"

    DATABASE_URL: str = "postgresql+psycopg://codejudge:codejudge_dev_pass@db:5432/codejudge"
    REDIS_URL: str = "redis://redis:6379/0"
    RUNNER_URL: str = "http://runner:8080"

    MAX_TIME_LIMIT_MS: int = 5000
    MAX_MEMORY_LIMIT_MB: int = 256
    MAX_OUTPUT_BYTES: int = 65536
    WORKER_CONCURRENCY: int = 2

    SMTP_HOST: str = "mailpit"
    SMTP_PORT: int = 1025
    SMTP_USER: str = ""
    SMTP_PASSWORD: str = ""
    SMTP_FROM: str = "noreply@codejudge.local"

    AI_ENABLED: bool = True
    AI_PROVIDER: str = "mock"
    AI_API_KEY: str = ""
    GROQ_API_KEY: str = ""
    AI_MODEL: str = "llama-3.3-70b-versatile"
    AI_TIMEOUT_SECONDS: int = 15


settings = Settings()
