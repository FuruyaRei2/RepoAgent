import argparse
import json

from math import ceil
from pathlib import Path
from statistics import mean
from time import perf_counter, time_ns

from evals.reliable import run
from evals.evaluate_agent import Meter
from repoagent.agent.explore import build_tools


def normalize(text):
    return "".join(text.lower().split())


def evaluate(case, trial, registry):

    llm = Meter()

    start = perf_counter()

    error = None

    try:
        answer, trace = run(
            case["question"]
            + " 请保留原始代码标识符并注明文件名。",
            llm,
            registry,
        )

    except Exception as exc:

        answer = ""
        trace = []
        error = type(exc).__name__

    if trace and trace[-1].get("status") == "invalid_output":
        error = "InvalidOutput"

    seconds = perf_counter() - start

    text = normalize(answer)

    missing = [
        x
        for x in case["gold"]
        if normalize(x) not in text
    ]

    return {
        **case,
        "trial": trial,
        "answer": answer,
        "passed": error is None and not missing,
        "missing": missing,
        "error": error,
        "seconds": seconds,
        "trace": trace,
        **llm.get_usage(),
    }


def report(rows):

    for level in [
        "all",
        "easy",
        "medium",
        "hard",
    ]:

        group = [
            r for r in rows
            if level == "all"
            or r["level"] == level
        ]

        if not group:
            continue

        times = sorted(
            r["seconds"]
            for r in group
            if not r["error"]
        )

        if times:

            index = ceil(len(times) * 0.95) - 1

            p95 = f"{times[index]:.2f}s"

        else:

            p95 = "N/A"

        pass_rate = mean(
            r["passed"] for r in group
        )

        avg_tokens = mean(
            r["total_tokens"] for r in group
        )

        print(
            level,
            len(group),
            "规则通过率",
            f"{pass_rate:.1%}",
            "P95",
            p95,
            "平均Token",
            round(avg_tokens),
        )

    print("\n========== Token 统计 ==========")

    for key in [
        "prompt_tokens",
        "completion_tokens",
        "total_tokens",
    ]:

        print(
            key,
            sum(r[key] for r in rows),
        )

    print("\n========== 失败案例 ==========")

    for r in rows:

        if not r["passed"]:

            print(
                "失败",
                r["id"],
                r["trial"],
                r["error"] or r["missing"],
            )


def main():

    parser = argparse.ArgumentParser()

    parser.add_argument(
        "--repeat",
        type=int,
        default=1,
    )

    args = parser.parse_args()

    if args.repeat < 1:
        parser.error("--repeat 必须大于 0")

    path = Path(__file__).with_name(
        "cases.jsonl"
    )

    cases = [
        json.loads(s)
        for s in path.read_text(
            encoding="utf-8"
        ).splitlines()
        if s.strip()
    ]

    registry = build_tools(
        Path("src/repoagent/repository")
    )

    output = Path(
        f"data/reliable_{time_ns()}.jsonl"
    )

    output.parent.mkdir(exist_ok=True)

    rows = []

    print(f"评测文件：{output}")

    with output.open(
        "x",
        encoding="utf-8",
    ) as f:

        for trial in range(1, args.repeat + 1):

            for case in cases:

                print(
                    f"\n第 {trial} 次实验",
                    case["id"],
                    case["question"],
                )

                row = evaluate(
                    case,
                    trial,
                    registry,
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

    report(rows)


if __name__ == "__main__":
    main()