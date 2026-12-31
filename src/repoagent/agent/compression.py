import json
from pathlib import Path

from repoagent.agent.context import ContextTools, dump
from repoagent.agent.explore import build_tools


class ContextCompressor:

    def __init__(self, keep_rounds: int = 1):
        if keep_rounds < 1:
            raise ValueError("至少保留一轮完整消息")

        self.keep_rounds = keep_rounds

    def compress(
        self,
        messages: list[dict],
    ) -> list[dict]:

        view = messages.copy()

        rounds = [
            i
            for i, message in enumerate(messages)
            if message.get("tool_calls")
        ]

        if len(rounds) <= self.keep_rounds:
            return view

        boundary = rounds[-self.keep_rounds]

        for i in range(boundary):

            message = messages[i]

            if message["role"] != "tool":
                continue

            try:
                data = json.loads(message["content"])

            except (json.JSONDecodeError, TypeError):
                continue

            items = (
                data
                if isinstance(data, list)
                else [data]
            )

            for item in items:

                if not isinstance(item, dict):
                    continue

                if "content" in item:
                    item["content"] = "[历史源码已省略]"

            view[i] = {
                **message,
                "content": dump(data),
            }

        return view

    @staticmethod
    def measure(messages: list[dict]) -> int:

        return sum(
            len(message["content"])
            for message in messages
            if message["role"] == "tool"
        )


if __name__ == "__main__":

    root = Path("src/repoagent/repository")

    registry = build_tools(root)

    context = ContextTools(registry)

    messages = [
        {
            "role": "system",
            "content": "你是一名代码分析助手。",
        },
        {
            "role": "user",
            "content": "分析代码仓库的文件扫描流程。",
        },
    ]

    calls = [
        (
            "search_code",
            {"query": "scan_repository"},
        ),
        (
            "get_symbol",
            {"name": "IGNORE_DIRS"},
        ),
        (
            "read_file",
            {
                "path": "scanner.py",
                "start_line": 40,
                "limit": 8,
            },
        ),
    ]

    for i, (name, args) in enumerate(calls, 1):

        call_id = f"call_{i}"

        raw_args = dump(args)

        messages.append({
            "role": "assistant",
            "tool_calls": [
                {
                    "id": call_id,
                    "type": "function",
                    "function": {
                        "name": name,
                        "arguments": raw_args,
                    },
                }
            ],
        })

        result = context.execute(name, raw_args)

        messages.append({
            "role": "tool",
            "tool_call_id": call_id,
            "content": dump(result),
        })

    compressor = ContextCompressor(keep_rounds=1)

    compressed = compressor.compress(messages)

    before = compressor.measure(messages)
    after = compressor.measure(compressed)

    ratio = (1 - after / before) * 100 if before else 0

    print("\n========== 压缩实验 ==========")

    print(f"压缩前：{before} 字符")
    print(f"压缩后：{after} 字符")
    print(f"节省比例：{ratio:.2f}%")

    print("\n========== 压缩后的消息 ==========")

    for message in compressed:
        if message["role"] == "tool":
            print(message["content"])

    print("\n========== 原始消息检查 ==========")

    assert compressor.measure(messages) == before

    print("原始消息未被修改")