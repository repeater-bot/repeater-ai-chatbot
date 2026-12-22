from pydantic import BaseModel, ConfigDict, Field
from ._sandbox import SandboxConfig
from ._time import TimeConfig

class EnableTemplateConfig(BaseModel):
    user_input_template: bool = False
    assistant_template: bool = False
    request_statistics_template: bool = False
    api_template: bool = False

class TextTemplateConfig(BaseModel):
    version: str | None = None
    sandbox: SandboxConfig = Field(default_factory=SandboxConfig)
    time: TimeConfig = Field(default_factory=TimeConfig)
    default_user_profile: str = ""
    request_statistics_template: str = "Total Tokens: {{request_logs | map(attribute=\"total_tokens\") | sum}} | Input: {{request_logs | map(attribute=\"prompt_tokens\") | sum}} | Output: {{request_log | map(attribute=\"completion_tokens\") | sum}}"
    enable: EnableTemplateConfig = Field(default_factory=EnableTemplateConfig)