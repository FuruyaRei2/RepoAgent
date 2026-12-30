import json
from pathlib import Path

from repoagent.agent.explore import build_tools
from repoagent.agent.loop import run_agent
from repoagent.llm.client import LLMClient
from repoagent.tools.registry import ToolRegistry


def dump(value) -> str:
    return json.dumps(
        value,
        ensure_ascii=False,
        default=str,
    )


class ContextTools:
    def __init__(
        self,
        registry: ToolRegistry,
        budget: int = 8000,
    ):
        self.registry = registry

        self.remaining = budget

        self.calls = set()

        self.seen = set()

    def schemas(self) -> list[dict]:
        return self.registry.schemas()

    def execute(
        self,
        name: str,
        raw_args: str,
    ) -> list[dict] | dict:

        # 1. 标准化工具调用参数
        try:
            key = (
                name,
                json.dumps(
                    json.loads(raw_args),
                    sort_keys=True,
                ),
            )

        except ValueError:
            return {
                "error": "参数必须是合法 JSON"
            }

        # 2. 检测重复工具调用
        if key in self.calls:
            return {
                "note": "已执行过，请参考前文或更换参数"
            }

        # 3. 检查剩余预算
        if self.remaining <= 0:
            return {
                "note": "证据预算已用完，请总结"
            }

        # 4. 执行真实工具
        result = self.registry.execute(
            name,
            raw_args,
        )

        if isinstance(result, dict) and "error" in result:
            return result

        # 5. 检索结果去重
        if name in {"search_code", "get_symbol"}:

            fresh = []

            for item in result:
                ref = (
                    item["file_path"],
                    item["start_line"],
                    item["end_line"],
                )

                if ref not in self.seen:
                    fresh.append((ref, item))

            if result and not fresh:
                return {
                    "note": "命中的代码已在前文，请直接引用"
                }

            result = [
                item
                for _, item in fresh
            ]

        # 6. 检查工具返回内容长度
        size = len(dump(result))

        if size > self.remaining:
            return {
                "note": (
                    "结果过长，请缩小范围"
                    "或用 read_file 分段读取"
                ),
                "remaining": self.remaining,
            }

        # 7. 更新上下文状态
        self.remaining -= size

        self.calls.add(key)

        if name in {"search_code", "get_symbol"}:
            self.seen.update(
                ref for ref, _ in fresh
            )

        print(f"本次证据字符数：{size}")
        print(f"剩余证据字符预算：{self.remaining}")

        return result


if __name__ == "__main__":

    root = Path("src/repoagent/repository")

    registry = build_tools(root)

    context = ContextTools(
        registry=registry,
        budget=8000,
    )

    llm = LLMClient()

    question = (
        "这个项目是如何扫描代码仓库的？"
        "IGNORE_DIRS 和 ALLOWED_EXTENSIONS "
        "分别定义了哪些内容？"
    )

    answer = run_agent(
        question=question,
        llm=llm,
        registry=context,
        max_steps=5,
    )

    print("\n========== 最终回答 ==========")
    print(answer)

    print("\n========== 上下文统计 ==========")
    print("已接收的工具调用数：", len(context.calls))
    print("已返回的唯一代码块：", len(context.seen))
    print("剩余字符预算：", context.remaining)

    print("\n========== Token 消耗 ==========")
    print(llm.get_usage())