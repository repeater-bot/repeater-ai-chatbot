from pydantic import BaseModel, Field
from .compression_context import CompressionContext

class ContextConfig(BaseModel):
    context_shrink_limit: int | None = None
    save_context: bool = True
    save_text_only: bool = False
    save_new_only: bool = False
    tool_calling_remove_reasoning: bool = False
    remove_reasoning_prompt: bool = True
    make_multimodal_message: bool = True

    max_log_length_for_non_text_content: int | None = 25

    compression_context: CompressionContext = Field(default_factory = CompressionContext)