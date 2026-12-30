from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field

from repoagent.agent.loop import build_registry, run_agent
from repoagent.llm.client import LLMClient
from repoagent.repository.chunker import chunk_python_file
from repoagent.repository.scanner import scan_repository
from repoagent.retrieval.hybrid import HybridIndex
from repoagent.tools.registry import ToolRegistry


class ListArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ReadArgs(ListArgs):
    path: str = Field(
        min_length=1,
        description="list_files 返回的相对路径",
    )

    start_line: int = Field(
        default=1,
        ge=1,
        description="开始读取的行号",
    )

    limit: int = Field(
        default=30,
        ge=1,
        le=60,
        description="读取的最大行数",
    )


def build_tools(root: Path) -> ToolRegistry:

    files = {}
    chunks = []

    for path in sorted(scan_repository(root)):

        if not path.is_file():
            continue

        if path.stat().st_size > 256_000:
            continue

        key = path.relative_to(root).as_posix()

        files[key] = path.read_text(
            encoding="utf-8"
        ).splitlines()

        chunks.extend(
            chunk_python_file(path, root)
        )

    index = HybridIndex(chunks)

    registry = build_registry(index)

    def list_files() -> list[dict]:
        return [
            {
                "name": name,
                "lines": len(lines),
            }
            for name, lines in files.items()
        ]

    def read_file(
        path: str,
        start_line: int,
        limit: int,
    ) -> dict:

        if path not in files:
            return {
                "error": "路径不在允许列表内，请先调用 list_files"
            }

        lines = files[path]

        if start_line > len(lines):
            return {
                "error": "起始行超出范围",
                "total": len(lines),
            }

        start = start_line - 1

        part = lines[start:start + limit]

        content = "\n".join(
            f"{i}: {line}"
            for i, line in enumerate(part, start_line)
        )

        return {
            "path": path,
            "total": len(lines),
            "content": content,
        }

    for name, desc, model, handler in [
        (
            "list_files",
            "列出当前仓库中允许读取的Python文件和行数",
            ListArgs,
            list_files,
        ),
        (
            "read_file",
            "按行读取指定源代码文件，包括入口代码和全局变量",
            ReadArgs,
            read_file,
        ),
    ]:

        schema = {
            "type": "function",
            "function": {
                "name": name,
                "description": desc,
                "parameters": model.model_json_schema(),
            },
        }

        registry.register(
            schema=schema,
            model=model,
            handler=handler,
        )

    return registry


if __name__ == "__main__":

    root = Path("src/repoagent/repository")

    registry = build_tools(root)

    print("已注册工具：", list(registry.tools))

    llm = LLMClient()

    question = (
        "请先使用list_files查看当前仓库的文件结构，"
        "然后使用read_file读取scanner.py的完整内容，"
        "分析if __name__ == '__main__'中的执行流程，"
        "并标注对应的代码行号。"
    )

    answer = run_agent(
        question=question,
        llm=llm,
        registry=registry,
        max_steps=5,
    )

    print("\n========== 最终回答 ==========")
    print(answer)

    print("\n========== Token 消耗 ==========")
    print(llm.get_usage())