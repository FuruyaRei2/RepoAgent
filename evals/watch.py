"""在另一个终端运行 uv run python -m evals.watch 。默认查询本地代码。"""

import json
import os
import sys
from getpass import getpass
from urllib.error import HTTPError
from urllib.request import Request, urlopen

BASE = os.getenv("REPOAGENT_API_URL", "http://127.0.0.1:8000").rstrip("/")


def main():
    question = " ".join(sys.argv[1:]) or "本项目如何识别异步函数？请引用源码。"
    headers = {}
    if "--login" in sys.argv[1:]:
        question = (
            " ".join(a for a in sys.argv[1:] if a != "--login")
            or "本项目如何识别异步函数？"
        )
        credentials = {"username": input("用户名："), "password": getpass("密码：")}
        login = Request(
            BASE + "/auth/login",
            data=json.dumps(credentials).encode(),
            headers={"Content-Type": "application/json"},
        )
        with urlopen(login, timeout=10) as response:
            headers["Authorization"] = "Bearer " + json.load(response)["access_token"]
    request = Request(
        BASE + "/agent/tasks",
        data=json.dumps({"question": question, "stream_answer": True}).encode(),
        headers={**headers, "Content-Type": "application/json"},
    )
    with urlopen(request, timeout=10) as response:
        task = json.load(response)
        print("追踪编号", response.headers.get("X-Trace-ID"), flush=True)
    print("任务编号", task["task_id"], flush=True)
    preview = ""
    with urlopen(
        Request(BASE + task["events_url"], headers=headers), timeout=35
    ) as response:
        for line in response:
            if not line.startswith(b"data:"):
                continue
            event = json.loads(line[5:])
            kind = event["kind"]
            if kind == "answer_delta":
                print(event["text"], end="", flush=True)
                preview += event["text"]
                continue
            if kind == "answer_reset":
                print("\n[上一段为临时输出，已作废]", flush=True)
                preview = ""
                continue
            if kind == "succeeded":
                answer = event["result"]["answer"]
                if preview != answer:
                    print("\n最终答案", answer)
                print("\n任务完成，Token 用量", event["result"]["usage"])
                return
            if kind == "failed":
                raise SystemExit("\n任务失败，预览无效。" + event["error"])
            print(event, flush=True)
    raise SystemExit("连接中断。请用任务编号查询结果。")


if __name__ == "__main__":
    try:
        main()
    except HTTPError as exc:
        if trace := exc.headers.get("X-Trace-ID"):
            print("追踪编号", trace, flush=True)
        if exc.code == 401:
            raise SystemExit(
                "需要有效账号，使用 uv run python -m evals.watch --login 并输入正确的用户名和密码。"
            ) from None
        raise SystemExit(f"HTTP {exc.code}") from None
