from typing import Literal

from pydantic import Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

OPERATOR = "Артём"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore", hide_input_in_errors=True)
    database_url: str = "postgresql+psycopg://support@127.0.0.1:55436/supportiq"
    admin_password: SecretStr = SecretStr("")
    demo_admin: bool = False
    ai_mode: Literal["demo", "local", "live"] = "demo"
    ollama_url: str = "http://127.0.0.1:11434"
    timeout_seconds: int = Field(35, ge=1, le=300)
    ai_strategy: Literal["baseline", "rag", "agent"] = "rag"
    openai_api_key: SecretStr = SecretStr("")
    openai_model: str = Field("gpt-4.1-mini", min_length=1)
    embedding_model: Literal["text-embedding-3-small", "text-embedding-3-large"] = (
        "text-embedding-3-small"
    )
    dimensions: int = Field(512, ge=2, le=3072)
    index_version: str = Field("v1", min_length=1)
    vector_min: float = Field(0.42, ge=-1, le=1)
    max_calls: int = Field(4, ge=1, le=4)
    max_tools: int = Field(3, ge=1, le=3)
    max_embeddings: int = Field(3, ge=1, le=5)
    input_per_million: float | None = Field(None, ge=0)
    output_per_million: float | None = Field(None, ge=0)
    embedding_per_million: float | None = Field(None, ge=0)

    @property
    def index_key(self) -> str:
        return f"{self.embedding_model}/{self.dimensions}/{self.index_version}"

    @model_validator(mode="after")
    def check_modes(self):
        if self.demo_admin and "admin_password" not in self.model_fields_set:
            self.admin_password = SecretStr("admin")
        if self.ai_mode == "live" and not self.openai_api_key.get_secret_value().strip():
            raise ValueError("Для LIVE задайте OPENAI_API_KEY")
        if self.ai_mode == "local" and "timeout_seconds" not in self.model_fields_set:
            self.timeout_seconds = 180
        if self.ai_mode != "live" and self.ai_strategy == "agent":
            raise ValueError("Агент доступен только в LIVE")
        if self.embedding_model.endswith("small") and self.dimensions > 1536:
            raise ValueError("Для small допустимо до 1536 измерений")
        return self


settings = Settings()
