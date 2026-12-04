# ==== 标准库 ==== #
import uuid
import atexit
import asyncio
import traceback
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
from ...status_map import StatusStack
from ...call_api.completions_api import (
    Request as CompletionsRequest,
    Runtime as RequestRuntime,
    Response as ModelResponse,
    CallAPIException,
    Delta,
    StreamClient,
    NoStreamClient
)
from ...model_requester import (
    ModelRequester,
    MultiResponse
)
from ...user_data_managers.context import (
    Context,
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
from ...special_exception import HTTPException
from ...request_log import (
    TimeStamp
)
from ...clients.model_info import (
    ModelInfo
)
from ...clients.static_resources_client import (
    StaticResourcesClient
)
from ...template_render import (
    TemplateParser
)
from ...runtime_container import RepeaterRuntime
from ._make_request import make_request
from ._make_context import make_context
from ._post_treatment import post_treatment
from ._check_rul import check_rul
from ._task_lifespan import TaskLifespan
from ._get_model import get_model
from ._merge_configs import merge_configs
from ._ctx_data_manager import ContextDataManager

class Chat:
    # region > Init
    def __init__(
            self,
            fastapi_request: FastAPI_Request,
            user_id: str,
            task_id: str | uuid.UUID,
            namespace_locks: AsyncLockPool[tuple[str, str]],
            runtime: RepeaterRuntime,
            user_configs: UserConfigs,
            stream_api_client: StreamClient,
            no_stream_api_client: NoStreamClient,
            context_branch_id: str | None = None,
            prompt_branch_id: str | None = None,
            echo: bool | None = None,
            fim_mode: bool = False,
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
            allowed_tool_calls: set[str] | None = None,
            stream: bool = False,
        ):
        """
        Initialize the Chat object.

        :param fastapi_request: The FastAPI request object.
        :param user_id: User ID.
        :param namespace_locks: RUL Pool.
        :param runtime: Repeater Runtime.
        :param context_loader: Context Loader.
        :param context_branch_id: Context branch ID.
        :param task_id: Task ID.
        :param max_concurrency: Pool Max Concurrency.
        :param echo: Returns the contents of the input when FIM Mode is enabled.
        :param fim_mode: Whether to use FIM mode.
        :param user_configs: User configs.
        :param history_messages: History messages.
        :param history_msg_role_map: History message role map.
        :param user_info: User info.
        :param role: Role.
        :param assistant_role: Assistant role.
        :param role_name: Role name.
        :param extra_template_fields: Extra template fields.
        :param temporary_prompt: Temporary prompt.
        :param additional_data: Additional data.
        :param model_id: Model ID.
        :param thinking: Whether to show thinking.
        :param load_prompt: Whether to load prompt.
        :param save_context: Whether to save context.
        :param save_new_only: Whether to save new only.
        :param cross_user_data_routing: Cross user data routing.
        :param allowed_tool_calls: Allowed tool calls.
        :param stream: Whether to stream.
        """
        self.global_configs: GlobalConfigs = ConfigManager.get_configs()
        self.fastapi_request = fastapi_request
        self.user_id = user_id
        self.namespace_locks = namespace_locks
        self.runtime = runtime
        self.context_loader = self.runtime.context_loader
        self.context_branch_id = context_branch_id
        self.prompt_branch_id = prompt_branch_id
        self.task_id = task_id
        self.echo = echo
        self.fim_mode = fim_mode
        self.user_configs = user_configs
        self.history_messages = history_messages
        self.history_msg_role_map = history_msg_role_map
        self.user_info = user_info
        self.role = role
        self.assistant_role = assistant_role
        self.role_name = role_name
        self.extra_template_fields = extra_template_fields
        self.temporary_prompt = temporary_prompt
        self.additional_data = additional_data
        self.model_id = model_id
        self.thinking = thinking
        self.load_prompt = load_prompt
        self.allowed_tool_calls = allowed_tool_calls
        self.stream = stream
        self._last_turn_inject_messages: asyncio.Queue[str] = asyncio.Queue()

        # 是否保存上下文
        if save_context is None:
            if self.user_configs.save_context is not None:
                save_context = self.user_configs.save_context
            else:
                save_context = self.global_configs.context.save_context
        self.save_context: bool = save_context
        
        # 是否在保存时删除多模态内容
        if self.user_configs.save_text_only is not None:
            save_only_text = self.user_configs.save_text_only
        else:
            save_only_text = self.global_configs.context.save_text_only
        self.save_only_text: bool = save_only_text

        # 是否只保存新内容
        if save_new_only is None:
            if self.user_configs.save_new_only is not None:
                save_new_only = self.user_configs.save_new_only
            else:
                save_new_only = self.global_configs.context.save_new_only
        self.save_new_only: bool = save_new_only

        # 是否启用助手模板
        self.enable_assistant_template: bool = self.global_configs.text_template.enable.assistant_template

        # 请求统计模板
        request_statistics_template = self.user_configs.request_statistics_template
        if request_statistics_template is None:
            request_statistics_template = self.global_configs.text_template.request_statistics_template
        self.request_statistics_template: str = request_statistics_template

        # 模型调用器
        self.model_caller = ModelRequester(
            user_id = self.user_id,
            user_configs = self.user_configs,
            global_configs = self.global_configs,
            fastapi_request = self.fastapi_request,
            model_info_client = self.runtime.model_info_client,
            stream_api_client = stream_api_client,
            no_stream_api_client = no_stream_api_client
        )
        
        self.model_caller.set_last_turn_inject_message_callback(
            callback = self._last_turn_callback
        )
    # endregion

    # region > get namespace lock
    async def _get_rul(
        self,
        user_id: str,
        branch_id: str
    ) -> asyncio.Lock:
        """
        获取指定用户的命名空间锁

        :param user_id: 用户ID
        :param branch_id: 分支ID
        :return:该命名空间的锁
        """
        
        return await self.namespace_locks.get_lock(
            (user_id, branch_id)
        )
    # endregion

    # region > check blacklist
    async def in_blacklist(
        self,
        user_id: str
    ) -> bool:
        """
        判断用户是否在黑名单中

        :param user_id: 用户ID
        :return: 是否在黑名单中
        """
        async def _match_blacklist(user_id: str, timeout: int | float | None) -> bool:
            if timeout is not None:
                return bool(await asyncio.wait_for(asyncio.to_thread(self.runtime.blacklist.check, user_id), timeout = timeout))
            else:
                return bool(await asyncio.to_thread(self.runtime.blacklist.check, user_id))
        
        try:
            if await _match_blacklist(user_id, self.runtime.blacklist_match_timeout):
                logger.info("User in blacklist", user_id = user_id)
                return True
        except asyncio.exceptions.TimeoutError:
            logger.warning("Blacklist match timeout", user_id = user_id)
            return False
        return False
    
    async def check_blacklist(
        self,
        user_id: str
    ) -> None:
        """
        检查用户是否在黑名单中

        :param user_id: 用户ID
        :return: 是否在黑名单中
        """
        # 判断用户是否在黑名单中
        if await self.in_blacklist(user_id):
            raise HTTPException(
                status_code = 403,
                detail = "Error: Sorry, you are in blacklist.",
            )
    # endregion

    # region > fill missing cross user data routing
    async def fill_missing_cross_user_data_routing(
        self,
        user_id: str,
        cross_user_data_routing: CrossUserDataRouting[str | None] | None = None
    ) -> CrossUserDataRouting[str]:
        """
        填充缺失的跨用户数据路由

        :param user_id: 用户ID
        :param cross_user_data_routing: 跨用户数据路由
        :return: 填充后的跨用户数据路由
        """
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

    # region > check stream mode
    def check_stream_mode(
            self,
            global_configs: GlobalConfigs,
    ) -> None:
        """
        检查流式模式是否合法

        :param global_configs: 全局配置
        """
        if not global_configs.model.stream and self.stream:
            raise HTTPException(
                status_code = 403,
                detail = "Error: The streaming response feature is turned off in the server configuration.",
            )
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
        
        output = user_info
        if user_info.nickname in nickname_mapping:
            logger.info("User Name [{user_name}] -> [{to_nickname}]", user_id=user_id, user_name = user_info.nickname, to_nickname = nickname_mapping[user_info.nickname])
            output.nickname = nickname_mapping[user_info.nickname]
        elif user_info.username in nickname_mapping:
            logger.info("User Name [{user_name}] -> [{to_nickname}]", user_id=user_id, user_name = user_info.username, to_nickname = nickname_mapping[user_info.username])
            output.username  = nickname_mapping[user_info.username]
        elif user_id in nickname_mapping:
            logger.info("User Name [{user_id}](ID) -> [{to_nickname}]", user_id=user_id, to_nickname = nickname_mapping[user_id])
            output.username = nickname_mapping[user_id]
        
        return output
    # endregion

    # region > get_template_parser
    async def get_template_parser(
        self,
        user_config: UserConfigs,
        global_config: GlobalConfigs,
        static_client: StaticResourcesClient,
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
            model_id = user_config.model_id
            if model_id is None:
                model_id = global_config.model_api.default_model_id
            model = await self.runtime.model_info_client.get_random_model(
                model_id = model_id,
            )
        
        template_parser = TemplateParser(
            model = model,
            user_info = user_info,
            global_config = global_config,
            user_config = user_config,
            static_client = static_client,
        )
        return template_parser
    # endregion

    # region > processing context
    async def processing_context(
        self,
        message: str | None,
        configs: UserConfigs,
        ctx_data_manager: ContextDataManager,
        template_parser: TemplateParser,
        task_status_stack: StatusStack[str],
        suffix: str | None = None,
        extra_template_fields: dict[str, Any] | None = None,
    ) -> tuple[Context, ContentUnit | None, str | None]:
        """
        处理上下文

        :param message: 消息
        :param configs: 用户配置
        :param ctx_data_manager: 上下文数据管理器
        :param template_parser: 模板解析器
        :param task_status_stack: 任务状态栈
        :param suffix: 后缀
        :param extra_template_fields: 额外的模板字段
        :return: 上下文, 用户输入, 后缀
        """
        submit_context, user_input = await make_context(
            message = message,
            configs = configs,
            ctx_data_manager = ctx_data_manager,
            template_parser = template_parser,
            static_resources_client = self.runtime.static_resources_client,
            history_messages = self.history_messages if not self.fim_mode else [],
            history_msg_role_map = self.history_msg_role_map,
            role = self.role,
            role_name = self.role_name,
            extra_template_fields = extra_template_fields,
            temporary_prompt = self.temporary_prompt,
            additional_data = self.additional_data,
            load_prompt = self.load_prompt,
            task_status_stack = task_status_stack
        )
        if suffix:
            if not self.fim_mode:
                raise ValueError("suffix is only available in fim mode")
            
            elif template_parser is not None:
                if extra_template_fields is None:
                    suffix = await template_parser.render_ex(
                        suffix,
                        self.user_id
                    )
                else:
                    suffix = await template_parser.render_ex(
                        suffix,
                        self.user_id,
                        **extra_template_fields
                    )

        return submit_context, user_input, suffix
    # endregion

    # region > make request object
    def make_request_object(
        self,
        submit_context: Context,
        model_id: str | list[str],
        model: ModelInfo,
        configs: UserConfigs,
        global_configs: GlobalConfigs,
        user_input: ContentUnit | None = None,
        suffix: str | None = None,
        extra_bodys: dict[str, Any] | None = None
    ) -> tuple[CompletionsRequest, int, set[str]]:
        """
        创建请求对象

        :param submit_context: 提交的上下文
        :param model_id: 模型ID
        :param model: 模型信息
        :param configs: 用户配置
        :param global_configs: 全局配置
        :param user_input: 用户输入
        :param suffix: 后缀
        :param extra_bodys: 额外参数
        :return: 请求对象, 最大循环次数，允许的工具集
        """
        request = make_request(
            user_id = self.user_id,
            user_input = user_input,
            suffix = suffix,
            echo = self.echo,
            fim_mode = self.fim_mode,
            user_info = self.user_info,
            submit_context = submit_context,
            model_id = model_id,
            model = model,
            configs = configs,
            global_configs = global_configs,
            assistant_role = self.assistant_role,
            role_name = self.role_name,
            thinking = self.thinking,
            extra_bodys = extra_bodys
        )

        if configs.max_generate_times:
            max_generate_times = configs.max_generate_times
        else:
            max_generate_times = global_configs.callapi.max_generate_times
        
        if global_configs.tool_calls.enabled:
            tool_calls_configs = global_configs.tool_calls
            # 服务器注册工具
            server_registed_tools = tool_calls_configs.registed

            # 用户注册工具
            if self.allowed_tool_calls:
                user_registed_tools = self.allowed_tool_calls
            elif configs.allowed_tool_calls:
                user_registed_tools = configs.allowed_tool_calls
            elif tool_calls_configs.allowed_by_default:
                user_registed_tools = tool_calls_configs.allowed_by_default
            else:
                user_registed_tools = set()

            # 服务器与用户工具集的交集
            available_tool_calls = server_registed_tools.intersection(user_registed_tools)
        else:
            # 不允许调用工具，返回空集
            available_tool_calls = set()

        return request, max_generate_times, available_tool_calls
    # endregion

    async def _last_turn_callback(self) -> str | None:
        if self._last_turn_inject_messages.empty():
            return None
        text_buffer: list[str] = []
        for index in range(self._last_turn_inject_messages.qsize()):
            text_buffer.append(await self._last_turn_inject_messages.get())
        return '\n'.join(text_buffer)

    # region > submit message at runtime
    async def submit_message(
            self,
            message: str
        ):
        """
        在运行时提交一条消息
        """
        if not self.model_caller.is_running:
            raise RuntimeError("Model Requester is not running")
        await self._last_turn_inject_messages.put(
            message
        )
    
    # region > Chat
    async def chat(
            self,
            message: str | None,
            suffix: str | None = None,
            extra_bodys: dict[str, Any] | None = None,
        ) -> Response | AsyncGenerator[Delta | ContentUnit, None]:
        """
        与模型对话

        :param message: 用户输入的消息
        :param suffix: FIM 后缀
        :param extra_bodys: 额外请求参数
        :return: 返回对话结果
        """
        try:
            # 记录开始时间
            task_start_time = TimeStamp()

            logger.info("====================================", user_id = self.user_id)
            logger.info(
                "Start Task {task_id}",
                user_id = self.user_id,
                task_id = self.task_id,
            )

            # region [Getting Context Loader]
            ctx_data_manager = ContextDataManager(
                user_id = self.user_id,
                context_branch_id = self.context_branch_id,
                prompt_branch_id = self.prompt_branch_id,
                context_loader = self.context_loader,
            )
            await ctx_data_manager.enter()
            context_branch_id = await ctx_data_manager.get_active_branch_id()
            # endregion

            # 获取用户锁对象
            lock = await self._get_rul(
                self.user_id,
                context_branch_id
            )

            enable_rul = check_rul(
                fim_mode = self.fim_mode,
                configs = self.user_configs,
                global_configs = self.global_configs,
                save_context = self.save_context
            )

            # 进入RUL执行
            async with TaskLifespan(
                user_id = self.user_id,
                task_id = self.task_id,
                rul = lock,
                enable_rul = enable_rul,
                runtime = self.runtime
            ) as task_lifespan:
                task_status_stack: StatusStack[str] = task_lifespan.task_status_stack

                # 进入状态
                with task_status_stack.enter("Tasking"):
                    logger.info(
                        "Enter Task {task_id}",
                        user_id = self.user_id,
                        task_id = task_lifespan.task_id_str
                    )
                
                    with task_status_stack.enter("Prepareing"):
                        prepare_start_time = TimeStamp()

                        # region [Checking Blacklist]
                        with task_status_stack.enter("Checking Blacklist"):
                            await self.check_blacklist(
                                user_id = self.user_id
                            )
                        # endregion

                        # region [Pre-Processing Arguments]
                        with task_status_stack.enter("Pre-Processing Arguments"):
                            extra_template_fields = self.extra_template_fields or {}
                        # endregion
                        
                        # region [Getting model]
                        with task_status_stack.enter("Getting model"):
                            model_id, model = await get_model(
                                model_id = self.model_id,
                                model_client = self.runtime.model_info_client,
                                user_configs = self.user_configs,
                                global_configs = self.global_configs
                            )
                        # endregion

                        # region [Getting model info]
                        with task_status_stack.enter("Mapping user name"):
                            # 进行用户名映射
                            user_info = await self.nickname_mapping(
                                user_id = self.user_id,
                                user_info = self.user_info,
                                global_configs = self.global_configs
                            )
                        # endregion

                        # region [Getting template parser]
                        with task_status_stack.enter("Getting template parser"):
                            # 获取变量展开器以展开变量内容
                            template_parser = await self.get_template_parser(
                                user_config = self.user_configs,
                                global_config = self.global_configs,
                                model = model,
                                user_info = user_info,
                                static_client = self.runtime.static_resources_client
                            )
                        # endregion

                        # region [Processing context]
                        with task_status_stack.enter("Processing context"):
                            submit_context, user_input, suffix = await self.processing_context(
                                message = message,
                                configs = self.user_configs,
                                ctx_data_manager = ctx_data_manager,
                                template_parser = template_parser,
                                task_status_stack = task_status_stack,
                                suffix = suffix,
                                extra_template_fields = extra_template_fields,
                            )
                        # endregion
                        
                        # region [Make Request Object]
                        with task_status_stack.enter("Make Request Object"):
                            request, max_generate_times, available_tool_calls = await asyncio.to_thread(
                                self.make_request_object,
                                submit_context = submit_context,
                                model_id = model_id,
                                model = model,
                                configs = self.user_configs,
                                global_configs = self.global_configs,
                                user_input = user_input,
                                suffix = suffix,
                                extra_bodys = extra_bodys,
                            )
                            # 创建内容缓冲区
                            content_buffer = task_lifespan.task_content_buffer
                        # endregion
                        
                        # region [Make Request Object]
                        with task_status_stack.enter("Make Request Runtime Object"):
                            request_runtime = RequestRuntime(
                                client_pool = self.runtime.openai_pool,
                                status_stack = task_status_stack,
                                content_buffer = content_buffer
                            )
                        # endregion

                        # region [Pre-filled output]
                        with task_status_stack.enter("Pre-filled output"):
                            # 输出 (为了自动填充输出内容)
                            output = Response()
                            output.model_group = model.parent
                            output.model_name = model.name
                            output.model_uid = model.uid
                            output.user_raw_input = message

                            if user_input is not None:
                                output.user_input = user_input.content
                        # endregion

                        # region [Pre-filled Model Response]
                        with task_status_stack.enter("Pre-filled Model Response"):
                            model_response = ModelResponse(
                                user_id = self.user_id,
                                stream = request.stream
                            )
                            model_response.request_log.user_id = self.user_id
                            model_response.request_log.task_id = task_lifespan.get_task_id_str()
                            model_response.request_log.task_start_time = task_start_time
                            model_response.request_log.prepare_start_time = prepare_start_time
                    
                    # 记录预处理结束时间
                    prepare_end_time = TimeStamp()

                    model_response.request_log.prepare_end_time = prepare_end_time
                    request_runtime.response = model_response

                    # region [Requesting]
                    with task_status_stack.enter("Requesting"):
                        try:
                            model_responses: MultiResponse | None = None
                            
                            async def submit():
                                nonlocal output, model_responses
                                model_responses = await self.model_caller.submit(
                                    user_id = self.user_id,
                                    request = request,
                                    runtime = request_runtime,
                                    max_generated_times = max_generate_times,
                                    available_tool_calls = available_tool_calls,
                                    stream = self.stream
                                )
                                
                                output = await post_treatment(
                                    user_id = self.user_id,
                                    save_to_user_id = self.user_id,
                                    active_context_branch_id = context_branch_id,
                                    output = output,
                                    responses = model_responses,
                                    template_parser = template_parser,
                                    user_input = user_input,
                                    save_context = self.save_context if not self.fim_mode else False,
                                    save_new_only = self.save_new_only,
                                    context_loader = self.context_loader,
                                    task_status_stack = task_status_stack,
                                    request_log_manager = self.runtime.request_log,
                                    enable_assistant_template = self.enable_assistant_template,
                                    request_statistics_template = self.request_statistics_template,
                                    save_only_text = self.save_only_text,
                                )
                            
                            task = asyncio.create_task(submit())

                            if self.stream:
                                return self.model_caller.generator()
                            else:
                                await task
                                return output
                        except CallAPIException as e:
                            traceback_info = traceback.format_exc()
                            logger.exception(
                                "CallAPI Error: \n{traceback_info}",
                                user_id = self.user_id,
                                traceback_info = traceback_info,
                            )
                            
                            raise HTTPException(
                                status_code = 500,
                                detail = f"API Error: {e}"
                            )
                    # endregion
        except Exception as e:
            traceback_info = traceback.format_exc()
            logger.error(
                "API call failed: \n{traceback}",
                user_id = self.user_id,
                traceback = traceback_info
            )
            raise
    # endregion