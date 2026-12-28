import asyncio
import inspect

from ..user_data_managers.context import (
    Context,
    CallingRequest,
    ContentUnit,
    ContentRole,
    ToolChoice,
)
from ..call_api.completions_api import (
    StreamClient,
    NoStreamClient,
    Request,
    Response,
    Runtime,
    Delta,
    APIError,
    APIStatusError,
    APIConnectionError
)
from ..clients.model_info import (
    ModelsClient,
    ModelInfo
)
from ..user_data_managers.user_config_manager import UserConfigs
from ..global_config_manager import GlobalConfigs
from typing import (
    AsyncGenerator,
    NoReturn,
    Callable,
    Awaitable,
)
from loguru import logger
from fastapi import Request as FastAPI_Request
from ._exceptions import *
from ..special_exception import HTTPException
from ._multi_response import MultiResponse
from ..tool_caller import ToolsCaller

class ModelRequester:
    def __init__(
            self,
            user_id: str,
            user_configs: UserConfigs,
            global_configs: GlobalConfigs,
            fastapi_request: FastAPI_Request,
            model_info_client: ModelsClient,
            stream_api_client: StreamClient,
            no_stream_api_client: NoStreamClient
        ):
        self._api_client = no_stream_api_client
        self._stream_api_client = stream_api_client
        self._user_configs = user_configs
        self._user_id = user_id
        self._global_configs = global_configs
        self._model_info_client = model_info_client
        self._fastapi_request = fastapi_request
        self._stream_chunk_queue: asyncio.Queue[Delta | ContentUnit | None] = asyncio.Queue()
        self._last_turn_inject_message: Callable[[], str | None | Awaitable[str | None]] = lambda: None
        self._running: bool = False

    @property
    def is_running(self) -> bool:
        return self._running
    
    async def generator(self) -> AsyncGenerator[Delta | ContentUnit, None]:
        failed_times: int = 0
        while True:
            try:
                delta = await asyncio.wait_for(
                    fut = self._stream_chunk_queue.get(),
                    timeout = 10
                )
            except asyncio.TimeoutError:
                failed_times += 1
                if failed_times > 5:
                    break
                continue
            if delta is None:
                break
            failed_times = 0
            yield delta
    
    def set_last_turn_inject_message_callback(self, callback: Callable[[], str | None | Awaitable[str | None]]):
        self._last_turn_inject_message = callback

    async def get_last_turn_inject_message(self) -> str | None:
        raw_result = self._last_turn_inject_message()
        if inspect.isawaitable(raw_result):
            return await raw_result
        return raw_result
    
    async def _parse_response(
            self,
            request: Request,
            response: Response,
            runtime: Runtime,
            available_tool_calls: set[str] | None = None,
            loop_times: int | None = None,
            max_loop_times: int | None = None,
        ) -> None:
        if available_tool_calls and response.tool_calls:
            with runtime.status_stack.enter("Calling Tools"):
                calling_requests: list[CallingRequest] = []
                for tool_call in response.tool_calls:
                    calling_requests.append(
                        tool_call.to_calling_request()
                    )
                results = await ToolsCaller.call_tool(
                    user_id = response.user_id,
                    tool_requests = calling_requests,
                    user_configs = self._user_configs,
                    global_configs = self._global_configs,
                    fastapi_request = self._fastapi_request,
                    available_tool_calls = available_tool_calls,
                    timeout = self._global_configs.tool_calls.timeout,
                    result_timeout = self._global_configs.tool_calls.tool_result_timeout,
                    loop_times = loop_times,
                    max_loop_times = max_loop_times,
                )
                for tool_response in results:
                    await self._stream_chunk_queue.put(tool_response)
                if request.context:
                    request.context.extend(response.new_context)
                else:
                    request.context = response.new_context
                request.context.extend(results)

                message = await self.get_last_turn_inject_message()

                if message is not None:
                    new_content = ContentUnit(
                        role = ContentRole.USER,
                        content = message
                    )
                    request.context.append(new_content)
                
                if not request.tool_calling_remove_reasoning:
                    request.remove_reasoning_prompt = False
                    
                response.new_context.clear()
                raise Regenerate(request, tool_responses = results)
        else:
            message = await self.get_last_turn_inject_message()
            if message is not None:
                new_content = ContentUnit(
                    role = ContentRole.USER,
                    content = message
                )
                if request.context:
                    request.context.append(new_content)
                else:
                    request.context = Context(
                        context_list = [new_content]
                    )
                
                if not request.tool_calling_remove_reasoning:
                    request.remove_reasoning_prompt = False
                    
                response.new_context.clear()
                raise Regenerate(request)

    async def _generate_loop(
        self,
        user_id: str,
        request: Request,
        runtime: Runtime,
        responses: MultiResponse,
        stream: bool = False,
        max_generated_times: int = 16,
        available_tool_calls: set[str] | None = None,
    ) -> NoReturn:
        generated_times: int = 0
        while True:
            try:
                generated_times += 1
                logger.info(
                    "Generate Times: {now}/{max}",
                    user_id = user_id,
                    now = generated_times,
                    max = max_generated_times
                )
                response = await self._send_request(
                    user_id = user_id,
                    request = request,
                    runtime = runtime,
                    stream = stream
                )
                responses.add_copy(response)
                responses.tool_requests.append([])
                try:
                    await self._parse_response(
                        request = request,
                        response = response,
                        runtime = runtime,
                        available_tool_calls = available_tool_calls,
                        loop_times = generated_times,
                        max_loop_times = max_generated_times
                    )
                except Regenerate as regenerate:
                    if regenerate.tool_responses:
                        responses.tool_requests[-1] = regenerate.tool_responses
                    raise
                raise GenerateFinished
            except Regenerate as e:
                logger.info(
                    "Regenerate",
                    user_id = user_id,
                )
                request = e.request
                runtime.content_buffer.clear()
                if generated_times >= max_generated_times:
                    logger.warning(
                        "Times too many, removeing tools",
                        user_id = user_id,
                    )
                    raise GenerateFinished
    
    async def submit(
        self,
        user_id:str,
        request: Request,
        runtime: Runtime,
        max_generated_times: int = 16,
        available_tool_calls: set[str] | None = None,
        tool_choice_model: ToolChoice = ToolChoice.AUTO,
        stream: bool = False,
    ) -> MultiResponse:
        responses: MultiResponse = MultiResponse()
        if request.context is None:
            historical_context = Context()
        else:
            historical_context = request.context.copy()
        responses.historical_context = historical_context.copy()
        remove_reasoning_prompt = request.remove_reasoning_prompt
        if request.remove_reasoning_prompt:
            submit_context = historical_context.remove_reasoning_content()
        else:
            submit_context = request.context
        request.context = submit_context
        if available_tool_calls and max_generated_times > 1:
            logger.info(
                "Using tools: {tools}",
                user_id = user_id,
                tools = ", ".join(ToolsCaller.allowed_tool_ids(available_tool_calls))
            )
            request.tools = ToolsCaller.to_request(available_tool_calls)
            request.tool_choice = ToolsCaller.to_choice(tool_choice_model)
        self._running = True
        try:
            await self._generate_loop(
                user_id,
                request,
                runtime,
                responses,
                stream = stream,
                max_generated_times = max_generated_times,
                available_tool_calls = available_tool_calls
            )
        except GenerateFinished as e:
            logger.info(
                "GenerateFinished",
                user_id = user_id,
            )
            runtime.content_buffer.clear()
            return responses
        finally:
            self._running = False
            request.remove_reasoning_prompt = remove_reasoning_prompt
            self._stream_chunk_queue.put_nowait(None)

    async def _send_request(
        self,
        user_id: str,
        request: Request,
        runtime: Runtime,
        stream: bool = False,
    ) -> Response:
        try:
            if stream:
                async def send_chunk(delta: Delta):
                    await self._stream_chunk_queue.put(delta)
                
                response = await self._stream_api_client.submit_request(
                    user_id = user_id,
                    request = request,
                    runtime = runtime,
                    chunk_callback = send_chunk
                )
            else:
                response = await self._api_client.submit_request(
                    user_id = user_id,
                    request = request,
                    runtime = runtime
                )

            return response
        except APIStatusError as e:
            if e.status_code == 400:
                raise
            await self._parse_request_error(
                error = e,
                user_id = user_id,
                request = request,
            )
        except APIConnectionError as e:
            await self._parse_request_error(
                error = e,
                user_id = user_id,
                request = request,
            )

    async def _parse_request_error(
        self,
        error: APIError,
        user_id: str,
        request: Request
    ):
        logger.error(
            "{error_type}: {error_message}",
            user_id = user_id,
            error_type = type(error).__name__,
            error_message = error.message,
        )

        await self._model_info_client.disable(
            model_id = request.model_uid,
            timeout = int(self._global_configs.callapi.failed_disable_timeout * 1e9)
        )

        model = await self._model_info_client.get_random_model(
            model_id = request.model_id
        )

        self.update_request_model(request, model)
        raise Regenerate(request) from error

    def update_request_model(self, request: Request, model: ModelInfo) -> None:
        request.url = model.get_base_url()
        request.model = model.id
        request.model_uid = model.uid
        request.limits = model.limits
        request.timeout = model.timeout
        if self._user_configs.model_timeout is None:
            request.timeout = model.timeout
        else:
            request.timeout = self._user_configs.model_timeout
        if model.api_key is not None:
            request.key = model.api_key
        else:
            raise HTTPException(
                status_code = 403,
                detail = "No api key for model",
            )
