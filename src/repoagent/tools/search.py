from pydantic import BaseModel, ConfigDict, Field

from repoagent.retrieval.hybrid import HybridIndex


class SearchArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    query: str = Field(
        min_length=1,
        max_length=200,
        description="搜索关键词、函数名或代码功能描述",
    )


SEARCH_TOOL = {
    "type": "function",
    "function": {
        "name": "search_code",
        "description": (
            "搜索当前项目的源代码。"
            "当用户询问项目中的函数、类、"
            "代码位置或具体实现时使用。"
        ),
        "parameters": SearchArgs.model_json_schema(),
    },
}


def search_code(
    index: HybridIndex,
    query: str,
) -> list[dict]:

    hits = index.search(query, top_k=3)

    results = []

    for chunk, score in hits:
        results.append({
            "file_path": chunk.file_path,
            "name": chunk.name,
            "start_line": chunk.start_line,
            "end_line": chunk.end_line,
            "content": chunk.content,
        })

    return results