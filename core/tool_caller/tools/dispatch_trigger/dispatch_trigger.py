from ...framework import ToolsCaller, ToolPackage, RuntimePackage
from ....runtime_container import RuntimeContainer
from pydantic import BaseModel, Field
from .request import DispatchTriggerRequest
from .client import dispatch_trigger_client
from urllib.parse import urljoin

@ToolsCaller.register
class DispatchTrigger(ToolPackage):
    class Params(BaseModel):
        bot_id: str = Field(default=..., description="The Bot id.")
        handler: str = Field(default=..., description="The target Handler that needs to be executed uses a Trigger match if it starts with a slash and a component ID match if it starts without a slash.")
        message: str = Field(default=..., description="The cq.code message that needs to be sent.")
        args: str | None = Field(default=None, description="Optionally, the message data will be overwritten when args is present.")
        message_id: int = Field(default=0, description="Message ID, which identifies the ID of the current message.")
        timeout: int = Field(default=2400, description="Timeout for the request.")
        silent_execution: bool = Field(default=False, description="Controls whether a message is actually sent. When this parameter is true, the result of the command is returned to the tool, not sent.")
    
    name = "dispatch_trigger_execute"
    description = (
        "Make a request to the client based on the Repeater client communication protocol. \n"
        "The returned text may be incomplete: the client's handler can deliver messages \n"
        "directly to users instead of returning them."
    )

    async def call(self, args: Params, runtime: RuntimePackage):
        configs = runtime.global_configs.tool_calls.tools_configs.dispatch_trigger
        base_url = configs.server_base_url
        global_runtime = RuntimeContainer.get_runtime()

        if not base_url:
            raise ValueError("Invalid base URL")
        
        raw_response = await dispatch_trigger_client.post(
            url = urljoin(
                base = base_url,
                url = f"/repeater/api/external_trigger/call"
            ),
            headers = {
                "Authorization": "Bearer " + global_runtime.env.str("DISPATCH_TRIGGER_TOKEN")
            },
            json = DispatchTriggerRequest(
                bot_id = args.bot_id,
                handler = args.handler,
                namespace = runtime.user_id,
                message = args.message,
                args = args.args,
                message_id = args.message_id,
                output = not args.silent_execution,
            ).model_dump(exclude_none = True),
            timeout = args.timeout
        )

        return raw_response.text
