from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    app_name: str = "travel-agent"
    log_level: str = "INFO"
    data_dir: str = "./data"
    output_dir: str = "./output"

    llm_api_key: str = ""
    llm_base_url: str = "https://api.deepseek.com/v1"
    llm_model: str = "deepseek-chat"
    llm_temperature: float = 0.2

    train_mcp_url: str = "https://mcp.pianam.cn/train-mcp/mcp"

    amap_api_key: str = ""
    fliggy_api_key: str = ""
    fliggy_api_secret: str = ""
    trip_api_key: str = ""
    tavily_api_key: str = ""


settings = Settings()
