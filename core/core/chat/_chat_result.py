# ==== 标准库 ==== #
import asyncio
from dataclasses import dataclass
from typing import (
    AsyncGenerator,
)

# ==== 第三方库 ==== #
from pydantic import BaseModel

# ==== 自定义库 ==== #
from ...call_api.completions_api import (
    Delta,
)
from ...user_data_managers.context import (
    ContentRole,
    ContentUnit,
)
from ...assist_struct import (
    Response
)

class StreamUnit(BaseModel):
    content: Delta | ContentUnit
    branch_id: str

@dataclass
class ChatResult:
    """
    AI Chat Result
    """

    response: asyncio.Future[Response]
    stream: AsyncGenerator[StreamUnit, None]

    async def get_response(self) -> Response:
        """
        Get the response from the chat result
        """
        return await self.response

    def get_stream(self) -> AsyncGenerator[StreamUnit, None]:
        """
        Get the stream from the chat result
        """
        return self.stream