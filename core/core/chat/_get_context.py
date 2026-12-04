# ==== 标准库 ==== #

# ==== 第三方库 ==== #
from loguru import logger

# ==== 自定义库 ==== #
from ...user_data_managers.context import (
    ContextLoader,
    Context,
    ContentUnit,
)
from ...assist_struct import (
    CrossUserDataRouting,
)
from ...template_render import (
    TemplateParser
)
from ...clients.static_resources_client import (
    StaticResourcesClient,
)
from ._ctx_data_manager import (
    ContextDataManager
)

async def get_context(
    ctx_data_manager: ContextDataManager,
    static_resources_client: StaticResourcesClient,
    history_messages: list[ContentUnit] | None = None,
    temporary_prompt: str | None = None,
    load_prompt: bool = True,
    template_parser: TemplateParser | None = None
) -> Context:
    """
    获取上下文

    :param ctx_data_manager: 上下文加载器
    :param cross_user_data_routing: 跨用户数据路由
    :param static_resources_client: 静态资源客户端
    :param history_messages: 历史消息
    :param temporary_prompt: 临时提示词
    :param load_prompt: 是否加载提示
    :param template_parser: 模板解析器
    :return: 上下文对象
    """
    if history_messages is None:
        context: Context = await ctx_data_manager.load_context()
    else:
        context: Context = Context(
            context_list = history_messages,
        )

    if load_prompt:
        prompt: ContentUnit = await ctx_data_manager.load_prompt(
            static_resources_client = static_resources_client,
            temporary_prompt = temporary_prompt,
            template_parser = template_parser
        )
        context.prompt = prompt

    return context