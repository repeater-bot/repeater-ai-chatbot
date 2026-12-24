# ==== 标准库 ==== #
from typing import (
    Any,
)

# ==== 第三方库 ==== #
# ...

# ==== 自定义库 ==== #
from ...user_data_managers.context import (
    ContextLoader,
    Context,
    ContentRole,
    ContentUnit,
)
from ...assist_struct import (
    CrossUserDataRouting,
    AdditionalData
)
from ...clients.static_resources_client import (
    StaticResourcesClient
)
from ...template_render import (
    TemplateParser
)

class ContextDataManager:
    def __init__(
            self,
            user_id: str,
            context_loader: ContextLoader,
            context_branch_id: str | None = None,
            prompt_branch_id: str | None = None,
            cross_user_data_routing: CrossUserDataRouting[str] | None = None,
    ):
        self._user_id: str = user_id
        self._context_load_user_id: str = user_id
        self._context_save_user_id: str = user_id
        self._prompt_load_user_id: str = user_id
        self.context_loader: ContextLoader = context_loader
        self._context_load_branch_id: str | None = context_branch_id
        self._context_save_branch_id: str | None = context_branch_id
        self._prompt_load_branch_id: str | None = prompt_branch_id
        self.cross_user_data_routing = cross_user_data_routing
        self._entered: bool = False

    @property
    def context_load_branch_id(self) -> str | None:
        if self._context_load_branch_id is not None:
            if self.context_save_user_id == self._user_id:
                return self._context_load_branch_id
        return None

    @property
    def context_save_branch_id(self) -> str | None:
        if self._context_save_branch_id is not None:
            if self.context_save_user_id == self._user_id:
                return self._context_save_branch_id
        return None

    @property
    def prompt_load_branch_id(self) -> str | None:
        if self._prompt_load_branch_id is not None:
            if self.context_save_user_id == self._user_id:
                return self._prompt_load_branch_id
        return None

    @property
    def context_load_user_id(self) -> str:
        return self._context_load_user_id

    @property
    def context_save_user_id(self) -> str:
        return self._context_save_user_id

    @property
    def prompt_load_user_id(self) -> str:
        return self._prompt_load_user_id

    async def enter(self) -> None:
        """
        初始化并锁定分支
        """
        if self._entered:
            return
        
        # 填充跨用户数据路由
        if self.cross_user_data_routing is not None:
            self._context_load_user_id = self.cross_user_data_routing.context.load_from_user_id
            self._context_save_user_id = self.cross_user_data_routing.context.save_to_user_id
            self._prompt_load_user_id = self.cross_user_data_routing.prompt.load_from_user_id

        if self._context_load_branch_id is None or self._context_save_branch_id is None:
            context_active_branch_id = await self.context_loader.get_active_branch_id(user_id = self.context_load_user_id)
            # 填充上下文加载默认分支
            if self._context_load_branch_id is None:
                self._context_load_branch_id = context_active_branch_id
            # 填充上下文保存默认分支
            if self._context_save_branch_id is None:
                self._context_save_branch_id = context_active_branch_id

        if self._prompt_load_branch_id is None:
            prompt_active_branch_id = await self.context_loader.get_active_branch_id(user_id = self.prompt_load_user_id)
            # 填充提示词加载默认分支
            if self._prompt_load_branch_id is None:
                self._prompt_load_branch_id = prompt_active_branch_id
        
        self._entered = True

    async def exit(self) -> None:
        self._entered = False

    async def __aenter__(self) -> "ContextDataManager":
        await self.enter()
        return self

    async def __aexit__(self, exc_type, exc_val, exc_tb) -> None:
        await self.exit()
        pass

    async def load_context(
            self
        ) -> Context:
        return await self.context_loader.load_context(
            user_id = self.context_load_user_id,
            branch_id = self.context_load_branch_id
        )
    
    async def load_prompt(
            self,
            static_resources_client: StaticResourcesClient,
            temporary_prompt: str | None = None,
            template_parser: TemplateParser | None = None
        ) -> ContentUnit:
        return await self.context_loader.load_prompt(
            user_id = self.prompt_load_user_id,
            static_resources_client = static_resources_client,
            temporary_prompt = temporary_prompt,
            template_parser = template_parser,
            branch_id = self.prompt_load_branch_id
        )

    async def load(
            self,
            static_resources_client: StaticResourcesClient,
            temporary_prompt: str | None = None,
            load_prompt: bool = True,
            template_parser: TemplateParser | None = None,
        ) -> Context:
        if load_prompt:
            prompt = await self.load_prompt(
                static_resources_client = static_resources_client,
                template_parser = template_parser,
                temporary_prompt = temporary_prompt,
            )
        else:
            prompt = ContentUnit()
        context = await self.load_context()
        context.prompt = prompt
        return context

    async def make_user_content(
            self,
            new_message: str,
            role: ContentRole = ContentRole.USER,
            role_name: str | None = None,
            enable_user_input_template: bool = False,
            additional_data: AdditionalData | None = None,
            make_multimodal_message: bool = True,
            extra_template_fields: dict[str, Any] | None = None,
            template_parser: TemplateParser | None = None
        ) -> ContentUnit:
        return await self.context_loader.make_user_content(
            user_id = self.context_load_user_id,
            new_message = new_message,
            role = role,
            role_name = role_name,
            enable_user_input_template = enable_user_input_template,
            additional_data = additional_data,
            make_multimodal_message = make_multimodal_message,
            extra_template_fields = extra_template_fields,
            template_parser = template_parser
        )

    async def save(
            self,
            context: Context,
            reduce_to_text:bool = False,
        ):
        return await self.context_loader.save(
            user_id = self.context_save_user_id,
            context = context,
            reduce_to_text = reduce_to_text,
            branch_id = self.context_save_branch_id
        )

    async def get_context_branchs(self) -> list[str]:
        return await self.context_loader.get_context_branchs(
            user_id = self.context_load_user_id
        )

    async def get_active_branch_id(self) -> str:
        if self.context_load_branch_id is not None:
            return self.context_load_branch_id
        return await self.context_loader.get_active_branch_id(
            user_id = self.context_load_user_id
        )