from dataclasses import dataclass, field

@dataclass
class ChatCompactInfo:
    max_compact_tokens: int | None = None
    compact_save_memory_prompt: str = ""
    compact_sync_memory_prompt: str = ""
    compact_new_branch_template: str = ""
    compact: bool = False