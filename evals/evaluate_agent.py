import json
from pathlib import Path
from statistics import mean
from time import perf_counter

from repoagent.agent.context import ContextTools
from repoagent.agent.explore import build_tools

from repoagent.agent.loop import run_agent

from repoagent.agent.optimized_loop import (
    run_agent as optimized,
)

from repoagent.llm.client import LLMClient


CASES = [
    (
        "克隆仓库使用哪个方法？depth设为多少？",
        ["repo.clone_from", "depth=1", "loader.py"],
    ),
    (
        "扫描允许什么扩展名？用什么方法识别符号链接？",
        [".py", "is_symlink", "scanner.py"],
    ),
    (
        "列出扫描函数和克隆函数的名称及其所在文件。",
        [
            "scan_repository",
            "clone_repository",
            "scanner.py",
            "loader.py",
        ],
    ),
]


class Meter(LLMClient):

    def __init__(self):
        super().__init__()

        self.requests = 0

    def chat_with_tools(self, messages, tools):

        msg = super().chat_with_tools(
            messages,
            tools,
        )

        self.requests += len(
            msg.tool_calls or []
        )

        return msg


def evaluate(
    mode,
    registry,
    question,
    gold,
):
    llm = Meter()

    runner = (
        optimized
        if mode == "compressed"
        else run_agent
    )

    tools = (
        ContextTools(registry)
        if mode == "dedup"
        else registry
    )

    start = perf_counter()

    answer = runner(
        question + " 请保留原始代码标识符并注明文件名。",
        llm,
        tools,
        max_steps=5,
    )

    elapsed = perf_counter() - start

    text = "".join(answer.lower().split())

    missing = [
        term
        for term in gold
        if term not in text
    ]

    return {
        "mode": mode,
        "question": question,
        "answer": answer,
        "missing": missing,
        "passed": not missing,
        "tool_requests": llm.requests,
        "seconds": elapsed,
        **llm.get_usage(),
    }


def main():

    registry = build_tools(
        Path("src/repoagent/repository")
    )

    modes = [
        "base",
        "dedup",
        "compressed",
    ]

    rows = []

    output = Path("data/agent_eval.jsonl")

    output.parent.mkdir(
        parents=True,
        exist_ok=True,
    )

    with output.open(
        "w",
        encoding="utf-8",
    ) as f:

        for i, (question, gold) in enumerate(CASES):

            for mode in modes[i:] + modes[:i]:

                print(f"\n当前版本：{mode}")
                print(f"当前问题：{question}")

                row = evaluate(
                    mode,
                    registry,
                    question,
                    gold,
                )

                rows.append(row)

                print(
                    json.dumps(
                        row,
                        ensure_ascii=False,
                    ),
                    file=f,
                    flush=True,
                )

    print("\n========== 评测结果 ==========")

    print(
        "版本 规则通过率 平均工具请求 "
        "平均Token 平均秒数"
    )

    for mode in modes:

        group = [
            r for r in rows
            if r["mode"] == mode
        ]

        print(
            mode,
            f"{mean(r['passed'] for r in group):.1%}",
            f"{mean(r['tool_requests'] for r in group):.2f}",
            f"{mean(r['total_tokens'] for r in group):.0f}",
            f"{mean(r['seconds'] for r in group):.2f}",
        )


if __name__ == "__main__":
    main()