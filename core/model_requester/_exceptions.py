from ..call_api.completions_api import Request

class ModelRequesterException(Exception):
    """Base class for exceptions in this module."""
    pass

class GenerateControl(ModelRequesterException):
    """Used to control the build process."""
    pass

class Regenerate(GenerateControl):
    """Let the model continue to generate content."""
    def __init__(self, request: Request, tool_responses: list | None = None):
        self.request = request
        self.tool_responses = tool_responses if tool_responses is not None else []
        super().__init__("The model has finished generating content.")

class GenerateFinished(GenerateControl):
    """Let the model stop generating content."""
    pass
