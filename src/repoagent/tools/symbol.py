from pydantic import BaseModel, ConfigDict, Field

from repoagent.retrieval.hybrid import HybridIndex


class SymbolArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(
        min_length=1,
        max_length=100,
        description="需要精确查找的函数名、类名或变量名",
    )


SYMBOL_TOOL = {
    "type": "function",
    "function": {
        "name": "get_symbol",
        "description": (
            "根据准确的符号名称查找源代码定义。"
            "当已经知道具体函数名、类名或变量名时，"
            "优先使用此工具。"
        ),
        "parameters": SymbolArgs.model_json_schema(),
    },
}


def get_symbol(
    index: HybridIndex,
    name: str,
) -> list[dict]:

    results = []

    for chunk in index.chunks:
        if chunk.name == name:
            results.append({
                "file_path": chunk.file_path,
                "name": chunk.name,
                "type": chunk.type,
                "start_line": chunk.start_line,
                "end_line": chunk.end_line,
                "content": chunk.content,
            })

    return results