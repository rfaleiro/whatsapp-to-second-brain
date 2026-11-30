from pathlib import Path
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    whatsapp_verify_token: str = "dev_verify_token"
    whatsapp_app_secret: str = ""
    allowed_sender_phone: str = ""
    allowed_sender_bsuid: str = ""

    llm_base_url: str = "http://localhost:11434/v1"
    llm_model: str = "llama3.2:latest"
    llm_fallback_model: str = ""
    llm_api_key: str = "ollama"

    second_brain_dir: Path = Path("./second_brain")
    whatsapp_session_db: Path = Path.home() / ".whatsapp_second_brain" / "session.db"
    webhook_port: int = 8000
    auto_git_commit: bool = False
    send_confirmation_reply: bool = True

    # Optional: Google Calendar alarm + Google Tasks bridge for `!remind me`
    google_reminder_webhook_url: str = ""
    google_reminder_secret: str = ""
    user_timezone: str = "America/Los_Angeles"

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")


settings = Settings()
