from collections.abc import Callable

from pydantic import BaseModel, ValidationError


class ToolRegistry:
    def __init__(self):
        self.tools = {}

    def register(
        self,
        schema: dict,
        model: type[BaseModel],
        handler: Callable,
    ):
        name = schema["function"]["name"]

        if name in self.tools:
            raise ValueError(f"工具已注册：{name}")

        self.tools[name] = {
            "schema": schema,
            "model": model,
            "handler": handler,
        }

    def schemas(self) -> list[dict]:
        return [
            tool["schema"]
            for tool in self.tools.values()
        ]

    def execute(
        self,
        name: str,
        raw_args: str,
    ) -> list[dict] | dict:

        if name not in self.tools:
            return {
                "error": f"未知工具：{name}",
                "available_tools": list(self.tools),
            }

        tool = self.tools[name]

        try:
            args = tool["model"].model_validate_json(
                raw_args
            )

        except ValidationError as exc:
            return {
                "error": "工具参数校验失败",
                "details": exc.errors(
                    include_input=False,
                    include_url=False,
                ),
            }

        return tool["handler"](
            **args.model_dump()
        )