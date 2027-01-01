# ==== 标准库 ==== #
import uuid
import atexit
import asyncio
from pathlib import Path
from typing import (
    AsyncGenerator,
    Any,
)

# ==== 第三方库 ==== #
import orjson
import aiofiles
from loguru import logger
from fastapi import Request as FastAPI_Request

# ==== 自定义库 ==== #
from ...call_api.completions_api import (
    Delta,
    StreamClient,
    NoStreamClient
)
from ...user_data_managers.context import (
    ContentRole,
    ContentUnit,
)
from ...user_data_managers.user_config_manager import (
    UserConfigs
)
from ...pools.lock_pool import AsyncLockPool
from ...global_config_manager import (
    ConfigManager,
    GlobalConfigs
)
from ...assist_struct import (
    Response,
    RequestUserInfo,
    CrossUserDataRouting,
    AdditionalData
)
from ...clients.model_info import (
    ModelInfo
)
from ...template_render import (
    TemplateParser
)
from ...runtime_container import RepeaterRuntime
from ._chat import Chat
from ._chat_result import ChatResult, StreamUnit
from ._chat_compact import ChatCompactInfo
from ._ctx_data_manager import ContextDataManager

class Core:
    # region > init
    def __init__(self, runtime: RepeaterRuntime, max_concurrency: int | None = None):
        # 配置最大并发数
        global_configs = ConfigManager.get_configs()
        self._max_concurrency = (
            max_concurrency
            if max_concurrency is not None else
            global_configs.callapi.max_concurrency
        )
        self.stream_client = StreamClient(max_concurrency = self._max_concurrency)
        self.no_stream_client = NoStreamClient(max_concurrency = self._max_concurrency)

        # 全局锁(用于获取会话锁)
        self.lock = asyncio.Lock()

        # 初始化锁池
        self.namespace_locks: AsyncLockPool[tuple[str, str]] = AsyncLockPool()

        self.runtime = runtime

        # 添加退出函数
        def _exit():
            """
            退出时执行的任务
            """
            configs = ConfigManager.get_configs()
            # 保存调用日志
            if configs.request_log.auto_save:
                self.runtime.request_log.save_request_log()
            logger.info("Exiting...")
        
        # 注册退出函数
        atexit.register(_exit)
    # endregion
    
    # region > nickname mapping
    async def nickname_mapping(
            self,
            user_id: str,
            user_info: RequestUserInfo,
            global_configs: GlobalConfigs
        ) -> RequestUserInfo:
        """
        用户昵称映射

        :param user_id: 用户ID
        :param user_info: 用户信息
        :param global_configs: 全局配置
        :return: 昵称
        """
        user_nickname_mapping_file_path = Path(global_configs.user_nickname_mapping.file_path)
        if not user_nickname_mapping_file_path.exists():
            return user_info
        async with aiofiles.open(user_nickname_mapping_file_path, "rb") as f:
            fdata = await f.read()
            try:
                nickname_mapping = orjson.loads(fdata)
            except orjson.JSONDecodeError:
                logger.warning(
                    "Failed to decode nickname mapping file [{user_nickname_mapping_file_path}]",
                    user_id = user_id,
                    user_nickname_mapping_file_path = user_nickname_mapping_file_path
                )
                nickname_mapping = {}
        
        if user_info.nickname in nickname_mapping:
            logger.info("User Name [{user_name}] -> [{to_nickname}]", user_id=user_id, user_name = user_info.nickname, to_nickname = nickname_mapping[user_info.nickname])
            return user_info.model_copy(update = {"nickname": nickname_mapping[user_info.nickname]})
        elif user_info.username in nickname_mapping:
            logger.info("User Name [{user_name}] -> [{to_nickname}]", user_id=user_id, user_name = user_info.username, to_nickname = nickname_mapping[user_info.username])
            return user_info.model_copy(update = {"username": nickname_mapping[user_info.username]})
        elif user_id in nickname_mapping:
            logger.info("User Name [{user_id}](ID) -> [{to_nickname}]", user_id=user_id, to_nickname = nickname_mapping[user_id])
            return user_info.model_copy(update = {"username": nickname_mapping[user_id]})
        return user_info
    # endregion

    # region > get config
    async def get_config(self, user_id: str, branch_id: str | None = None) -> UserConfigs:
        """
        加载用户配置

        :param user_id: 用户ID
        :return: 用户配置
        """
        config: UserConfigs = await self.runtime.user_config_manager.load(
            user_id = user_id,
            branch_id = branch_id
        )
        return config
    # endregion

    # region > get_template_parser
    async def get_template_parser(
        self,
        user_configs: UserConfigs,
        global_configs: GlobalConfigs,
        model: ModelInfo | None = None,
        user_info: RequestUserInfo | None = None,
    ) -> TemplateParser:
        """
        获取模板解析器

        :param user_config: 用户配置
        :param global_config: 全局配置
        :param model: 模型信息
        :param user_info: 用户信息
        :return: 模板解析器
        """
        if model is None:
            model_id = user_configs.model_id
            if model_id is None:
                model_id = global_configs.model_api.default_model_id
            model = await self.runtime.model_info_client.get_random_model(
                model_id = model_id,
            )
        
        template_parser = TemplateParser(
            model = model,
            user_info = user_info,
            global_config = global_configs,
            user_config = user_configs,
            static_client = self.runtime.static_resources_client
        )
        return template_parser
    # endregion
    
    # region > fill missing cross user data routing
    async def fill_missing_cross_user_data_routing(self, user_id: str, cross_user_data_routing: CrossUserDataRouting[str | None] | None = None) -> CrossUserDataRouting[str]:
        if cross_user_data_routing is None:
            cross_user_data_routing = CrossUserDataRouting()
        if not cross_user_data_routing.is_all_defined():
            cross_user_data_routing.fill_missing(user_id = user_id)
        parsed_cross_user_data_routing = await cross_user_data_routing.removal_not_allowed_user(
            user_id = user_id,
            user_config_manager = self.runtime.user_config_manager
        )
        return parsed_cross_user_data_routing
    # endregion

    # region > Inject Message
    async def inject_message(
            self,
            task_id: uuid.UUID,
            message: str,
        ) -> None:
        raise NotImplementedError("Not implemented yet")
    # endregion

    # region > Chat
    async def chat(
            self,
            fastapi_request: FastAPI_Request,
            message: str | None,
            user_id: str,
            context_branch_id: str | None = None,
            prompt_branch_id: str | None = None,
            task_id: str | uuid.UUID | None = None,
            suffix: str | None = None,
            echo: bool | None = None,
            fim_mode: bool = False,
            user_configs: UserConfigs | None = None,
            history_messages: list[ContentUnit] | None = None,
            history_msg_role_map: dict[ContentRole, ContentRole | None] | None = None,
            user_info: RequestUserInfo = RequestUserInfo(),
            role: ContentRole = ContentRole.USER,
            assistant_role: ContentRole = ContentRole.ASSISTANT,
            role_name:  str | None = "",
            extra_template_fields: dict[str, Any] | None = None,
            temporary_prompt: str | None = None,
            additional_data: AdditionalData | None = None,
            model_id: str | list[str] | None = None,
            thinking: bool | None = None,
            load_prompt: bool | None = None,
            save_context: bool | None = None,
            save_new_only: bool | None = None,
            cross_user_data_routing: CrossUserDataRouting[str | None] | None = None,
            allowed_tool_calls: set[str] | None = None,
            stream: bool = False,
            extra_bodys: dict[str, Any] | None = None,
        ) -> ChatResult:
        """
        与模型对话

        :param fastapi_request: FastAPI 原始请求对象
        :param message: 用户输入的消息
        :param user_id: 用户ID
        :param context_branch_id: 上下文分支ID
        :param prompt_branch_id: 提示分支ID
        :param task_id: 任务ID
        :param suffix: 结尾
        :param echo: 是否回显
        :param fim_mode: 是否使用 FIM 模式
        :param user_configs: 用户配置
        :param history_messages: 历史消息
        :param history_msg_role_map: 历史消息角色映射
        :param user_info: 用户信息
        :param role: 角色
        :param assistant_role: 助手角色
        :param role_name: 角色名
        :param extra_template_fields: 模板字段扩展
        :param temporary_prompt: 临时提示词
        :param additional_data: 额外数据
        :param model_id: 模型 ID
        :param thinking: 使用思考模式
        :param load_prompt: 是否加载提示
        :param save_context: 是否保存上下文
        :param save_new_only: 是否只保存最新的内容
        :param cross_user_data_routing: 跨用户数据流
        :param allowed_tool_calls: 是否允许工具调用
        :param stream: 是否流式输出
        :param extra_bodys: 额外请求参数
        :return: 返回对话结果
        """
        user_configs = await self.get_config(
            user_id = user_id,
        )
        parsed_cross_user_data_routing = await self.fill_missing_cross_user_data_routing(
            user_id = user_id,
            cross_user_data_routing = cross_user_data_routing,
        )
        if parsed_cross_user_data_routing.config.load_from_user_id != user_id:
            submit_user_configs = await self.get_config(
                user_id = parsed_cross_user_data_routing.config.load_from_user_id,
            )
        else:
            submit_user_configs = user_configs
        
        if task_id is None:
            task_id = uuid.uuid4()
        else:
            task_id = task_id

        global_configs: GlobalConfigs = ConfigManager.get_configs()

        template_parser = await self.get_template_parser(
            user_configs = user_configs,
            global_configs = global_configs,
            user_info = user_info,
        )

        # 创建 Chat 对象
        chat = Chat(
            fastapi_request = fastapi_request,
            user_id = user_id,
            namespace_locks = self.namespace_locks,
            runtime = self.runtime,
            user_configs = submit_user_configs,
            global_configs = global_configs,
            stream_api_client = self.stream_client,
            no_stream_api_client = self.no_stream_client,
            context_branch_id = context_branch_id,
            prompt_branch_id = prompt_branch_id,
            task_id = task_id,
            echo = echo,
            fim_mode = fim_mode,
            history_messages = history_messages,
            history_msg_role_map = history_msg_role_map,
            user_info = user_info,
            role = role,
            assistant_role = assistant_role,
            role_name = role_name,
            extra_template_fields = extra_template_fields,
            temporary_prompt = temporary_prompt,
            template_parser = template_parser,
            additional_data = additional_data,
            model_id = model_id,
            thinking = thinking,
            load_prompt = load_prompt,
            save_context = save_context,
            save_new_only = save_new_only,
            allowed_tool_calls = allowed_tool_calls,
            stream = stream,
        )

        loop = asyncio.get_running_loop()
        response_future: asyncio.Future[Response] = loop.create_future()
        stream_queue: asyncio.Queue[StreamUnit | None] = asyncio.Queue()

        # background task
        await self.runtime.chat_task_pool.start_task(
            user_id = user_id,
            task_id = str(task_id),
            coro = self.submit(
                chat = chat,
                message = message,
                user_id = user_id,
                user_configs = user_configs,
                global_configs = global_configs,
                template_parser = template_parser,
                response_future = response_future,
                suffix = suffix,
                stream_queue = stream_queue,
                extra_template_fields = extra_template_fields,
                extra_bodys = extra_bodys,
            )
        )

        async def output_stream() -> AsyncGenerator[StreamUnit, None]:
            while True:
                stream_unit = await stream_queue.get()
                if stream_unit is None:
                    break
                yield stream_unit
            await response_future

        result = ChatResult(
            response = response_future,
            stream = output_stream()
        )
        return result

    async def queue_stream(
        self,
        chat: Chat,
        context_data_manager: ContextDataManager,
        stream_queue: asyncio.Queue[StreamUnit | None],
    ) -> None:
        async for unit in chat.get_chat_generator():
            await stream_queue.put(
                StreamUnit(
                    content = unit,
                    branch_id = await context_data_manager.get_active_branch_id(),
                )
            )
    
    async def run_chat(
        self,
        chat: Chat,
        message: str | None,
        suffix: str | None,
        extra_bodys: dict[str, Any] | None,
        context_data_manager: ContextDataManager,
        stream_queue: asyncio.Queue[StreamUnit | None],
    ) -> Response:
        chat_task = asyncio.create_task(
            coro = chat.chat(
                message = message,
                suffix = suffix,
                extra_bodys = extra_bodys,
                ctx_data_manager = context_data_manager,
            )
        )
        queue_task = asyncio.create_task(
            coro = self.queue_stream(
                chat = chat,
                context_data_manager = context_data_manager,
                stream_queue = stream_queue,
            )
        )
        try:
            await asyncio.gather(
                chat_task,
                queue_task,
            )
        except BaseException:
            chat_task.cancel()
            queue_task.cancel()
            await asyncio.gather(
                chat_task,
                queue_task,
                return_exceptions = True,
            )
            raise
        return chat_task.result()

    async def submit(
        self,
        chat: Chat,
        message: str | None,
        user_id: str,
        user_configs: UserConfigs,
        global_configs: GlobalConfigs,
        template_parser: TemplateParser,
        stream_queue: asyncio.Queue[StreamUnit | None],
        response_future: asyncio.Future[Response],
        suffix: str | None = None,
        extra_template_fields: dict[str, Any] | None = None,
        extra_bodys: dict[str, Any] | None = None,
    ) -> None:
        ctx_data_manager = chat.make_ctx_data_manager()
        new_ctx_data_manager: ContextDataManager | None = None
        try:
            # 发送消息
            await ctx_data_manager.enter()
            response = await self.run_chat(
                chat = chat,
                message = message,
                suffix = suffix,
                extra_bodys = extra_bodys,
                context_data_manager = ctx_data_manager,
                stream_queue = stream_queue,
            )

            # 检查是否需要压缩
            compact_info = self.make_compact_info(
                response = response,
                user_configs = user_configs,
                global_configs = global_configs
            )

            # 应用压缩并将信息填入 Response
            if compact_info.compact:
                new_ctx_data_manager = await self.compact(
                    chat = chat,
                    user_id = user_id,
                    suffix = suffix,
                    response = response,
                    compact_info = compact_info,
                    template_parser = template_parser,
                    stream_queue = stream_queue,
                    extra_template_fields = extra_template_fields,
                    extra_bodys = extra_bodys,
                )
                response.compact_new_branch = await new_ctx_data_manager.get_active_branch_id()

            # 将原始 Branch 信息填入 Response
            response.branch_id = await ctx_data_manager.get_active_branch_id()
        except BaseException as e:
            # 捕获异常并返回
            if not response_future.done():
                response_future.set_exception(e)
        else:
            if not response_future.done():
                response_future.set_result(response)
        finally:
            try:
                if new_ctx_data_manager is not None:
                    await new_ctx_data_manager.exit()
                await ctx_data_manager.exit()
            finally:
                stream_queue.put_nowait(None)

    @staticmethod
    def make_compact_info(
        response: Response,
        user_configs: UserConfigs,
        global_configs: GlobalConfigs
    ) -> ChatCompactInfo:
        """
        Make compact info.

        :param response: Last response
        :param user_configs: User configs
        :param global_configs: Global configs
        """
        max_compact_tokens = user_configs.max_compact_tokens
        if max_compact_tokens is None:
            max_compact_tokens = global_configs.model.max_compact_tokens

        compact_save_memory_prompt = user_configs.compact_save_memory_prompt
        if compact_save_memory_prompt is None:
            compact_save_memory_prompt = global_configs.model.compact_save_memory_prompt

        compact_sync_memory_prompt = user_configs.compact_sync_memory_prompt
        if compact_sync_memory_prompt is None:
            compact_sync_memory_prompt = global_configs.model.compact_sync_memory_prompt

        compact_new_branch_template = user_configs.compact_new_branch_template
        if compact_new_branch_template is None:
            compact_new_branch_template = global_configs.model.compact_new_branch_template

        compact = bool(
            max_compact_tokens is not None and
            response.request_log and
            response.request_log[-1].total_tokens is not None and
            response.request_log[-1].total_tokens > max_compact_tokens
        )

        compact_info = ChatCompactInfo(
            max_compact_tokens = max_compact_tokens,
            compact_save_memory_prompt = compact_save_memory_prompt,
            compact_sync_memory_prompt = compact_sync_memory_prompt,
            compact_new_branch_template = compact_new_branch_template,
            compact = compact,
        )
        return compact_info

    async def compact(
        self,
        chat: Chat,
        user_id: str,
        suffix: str | None,
        response: Response,
        compact_info: ChatCompactInfo,
        template_parser: TemplateParser,
        stream_queue: asyncio.Queue[StreamUnit | None],
        extra_template_fields: dict[str, Any] | None = None,
        extra_bodys: dict[str, Any] | None = None,
    ) -> ContextDataManager:
        """
        Compact the context.

        :param chat: Chat object.
        :param user_id: User ID.
        :param suffix: Suffix.
        :param response: Response.
        :param compact_info: Compact info.
        :param template_parser: Template parser.
        :param extra_template_fields: Extra template fields.
        :param extra_bodys: Extra bodys.
        :return: Locked context data manager.
        """

        # 将数据存入记忆
        ctx_data_manager = chat.make_ctx_data_manager()
        async with ctx_data_manager:
            compact_response = await self.run_chat(
                chat = chat,
                message = compact_info.compact_save_memory_prompt,
                suffix = suffix,
                extra_bodys = extra_bodys,
                context_data_manager = ctx_data_manager,
                stream_queue = stream_queue,
            )

        # 将响应结果拼接回 Response
        if response.context is not None and compact_response.context is not None:
            response.context.extend(compact_response.context)
        if response.request_log is not None and compact_response.request_log is not None:
            response.request_log.extend(compact_response.request_log)

        # 生成新分支
        branch_id = await template_parser.render_ex(
            text = compact_info.compact_new_branch_template,
            user_id = user_id,
            response = response,
            compact_response = compact_response,
            max_compact_tokens = compact_info.max_compact_tokens,
            compact_save_memory_prompt = compact_info.compact_save_memory_prompt,
            compact_sync_memory_prompt = compact_info.compact_sync_memory_prompt,
            compact_new_branch_template = compact_info.compact_new_branch_template,
        )
        # 使用新分支同步记忆
        new_ctx_data_manager = chat.make_ctx_data_manager(context_branch_id = branch_id)
        await new_ctx_data_manager.enter()
        try:
            sync_response = await self.run_chat(
                chat = chat,
                message = compact_info.compact_sync_memory_prompt,
                suffix = suffix,
                extra_bodys = extra_bodys,
                context_data_manager = new_ctx_data_manager,
                stream_queue = stream_queue,
            )

            # 将响应结果拼接回 Response
            if response.context is not None and sync_response.context is not None:
                response.context.extend(sync_response.context)
            if response.request_log is not None and sync_response.request_log is not None:
                response.request_log.extend(sync_response.request_log)

            # 重新生成 request_statistics
            if response.request_statistics:
                response.request_statistics = await template_parser.render_ex(
                    text = chat.request_statistics_template,
                    user_id = user_id,
                    last_request_log = response.request_log[-1] if response.request_log else None,
                    request_logs = response.request_log,
                    **(extra_template_fields or {}),
                )
        except BaseException:
            await new_ctx_data_manager.exit()
            raise

        # 新分支同步成功后再切换，避免失败时活动分支指向未完成的上下文
        await self.runtime.context_manager.set_active_branch_id(
            user_id = user_id,
            branch_id = branch_id
        )

        # 返回未解锁的数据管理器
        return new_ctx_data_manager
    # endregion
