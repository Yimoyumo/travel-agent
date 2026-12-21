"""Application settings loaded from environment variables and ``.env``."""

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Runtime configuration for model, storage and MCP data-source settings."""

    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    app_name: str = "travel-agent"
    log_level: str = "INFO"
    data_dir: str = "./data"
    output_dir: str = "./output"
    checkpoint_db_path: str = "./data/checkpoints.sqlite"
    approval_db_path: str = "./data/approvals.sqlite"
    idempotency_db_path: str = "./data/idempotency.sqlite"
    run_db_path: str = ""
    audit_log_path: str = "./data/audit.jsonl"
    cors_origins: str = "http://localhost:5173,http://127.0.0.1:5173"

    llm_api_key: str = ""
    llm_base_url: str = "https://api.deepseek.com/v1"
    llm_model: str = "deepseek-chat"
    llm_temperature: float = 0.2
    llm_timeout_seconds: float = 60.0

    react_agents_enabled: bool = True
    react_max_steps: int = 5
    react_max_tool_calls: int = 8
    react_timeout_seconds: float = 60.0
    react_max_consecutive_failures: int = 2
    react_max_no_progress_steps: int = 1

    train_mcp_url: str = "https://mcp.pianam.cn/train-mcp/mcp"

    mcp_discovery_timeout_seconds: float = 15.0
    mcp_discovery_retry_seconds: float = 30.0
    mcp_warmup_enabled: bool = True

    amap_api_key: str = ""
    amap_mcp_url: str = "https://mcp.amap.com/mcp"

    flyai_api_key: str = ""
    # Backward-compatible alias for early project configurations.
    fliggy_api_key: str = ""
    # Installed locally by `make install-mcp`; relative paths resolve from the repo root.
    fliggy_mcp_command: str = "node"
    fliggy_mcp_args: str = (
        "tools/mcp_servers/flyai/node_modules/flyai-mcp-server/src/index.js"
    )

    trip_mcp_command: str = "uvx"
    trip_mcp_args: str = "china-travel-mcp==1.0.2"

    tavily_api_key: str = ""
    tavily_mcp_url: str = "https://mcp.tavily.com/mcp/"


settings = Settings()
