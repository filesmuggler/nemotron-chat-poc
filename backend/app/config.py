from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=Path(__file__).resolve().parent.parent / ".env", env_file_encoding="utf-8", extra="ignore"
    )

    database_url: str = "postgresql://studylab:studylab@localhost:5433/studylab"

    # "nvidia" calls the hosted NVIDIA API; "fake" is a deterministic offline stand-in
    # used by tests and for UI work without an API key.
    provider: Literal["nvidia", "fake"] = "nvidia"
    nvidia_api_key: str = ""
    nvidia_base_url: str = "https://integrate.api.nvidia.com/v1"
    chat_model: str = "nvidia/nemotron-3.5-lightning-30b-a3b"
    # Reasoning is toggled via chat_template_kwargs.enable_thinking (per the model card).
    chat_enable_thinking: bool = False
    # Comma-separated chat models users may pick in the UI (CHAT_MODEL is always included).
    chat_models: str = (
        "nvidia/nemotron-3.5-lightning-30b-a3b,"
        "nvidia/nemotron-3.5-super-vl-120b-a12b,"
        "nvidia/nemotron-3-ultra-550b-a55b,"
        "nvidia/nemotron-3.5-bolt-e4b,"
        "nvidia/nemotron-3-nano-omni-30b-a3b-reasoning"
    )
    chat_temperature: float = 0.6
    chat_top_p: float = 0.95
    chat_max_tokens: int = 2048

    embed_model: str = "nvidia/nemotron-3.5-embed-1b"
    # Native size is 2048; pgvector indexes cap at 2000 dims, so we request a shorter
    # (re-normalised) vector. Changing this requires a fresh database.
    embed_dim: int = 1024
    embed_batch: int = 32

    rerank_enabled: bool = True
    rerank_model: str = "nvidia/llama-3.2-nv-rerankqa-1b-v2"
    rerank_url: str = "https://ai.api.nvidia.com/v1/retrieval/nvidia/llama-3_2-nv-rerankqa-1b-v2/reranking"

    # Experiment configuration (Notion plan): A = rag, B = rag_tools, C = full.
    tutor_config: Literal["rag", "rag_tools", "full"] = "full"

    retrieve_candidates: int = 20
    retrieve_top_k: int = 6
    chunk_chars: int = 1200
    chunk_overlap: int = 200

    # Concept/question extraction cost guard.
    extract_section_chars: int = 14000
    extract_max_sections: int = 8

    # Abuse and retention limits.
    max_upload_mb: int = 20
    max_pages: int = 300
    max_documents_per_session: int = 5
    max_message_chars: int = 4000
    session_rate_per_hour: int = 10
    chat_rate_per_minute: int = 20
    upload_rate_per_hour: int = 10
    session_ttl_hours: int = 24

    cors_origins: list[str] = ["http://localhost:3000"]

    @property
    def allowed_chat_models(self) -> list[str]:
        models = [self.chat_model] + [m.strip() for m in self.chat_models.split(",") if m.strip()]
        return list(dict.fromkeys(models))


@lru_cache
def get_settings() -> Settings:
    return Settings()
