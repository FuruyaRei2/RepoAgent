"""用模拟连接故障练习指数退避和死信队列，不调用真实模型。"""

import time

dead_letters = []


def run(task_id, busy_times):
    for attempt in range(1, 4):
        try:
            # 前 busy_times 次模拟连接失败。
            if attempt <= busy_times:
                raise ConnectionRefusedError("连接被拒绝")

            print(task_id, "第", attempt, "次成功")
            return

        except ConnectionRefusedError:
            # 首次执行加两次重试，仍然失败就进入模拟死信队列。
            if attempt == 3:
                dead_letters.append(task_id)
                return

            delay = 2 ** (attempt - 1)
            print(task_id, "等待", delay, "秒")
            time.sleep(delay)


if __name__ == "__main__":
    run("A", 2)
    run("B", 3)
    print("死信队列", dead_letters)
