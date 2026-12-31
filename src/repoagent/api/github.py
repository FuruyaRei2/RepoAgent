"""公开 GitHub 仓库的短期索引。临时目录在索引构建完毕后释放。"""
import ast
from concurrent.futures import Future
import os
import re
import subprocess
from collections import OrderedDict
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Lock
from time import monotonic

from repoagent.agent.explore import build_tools
from repoagent.repository.scanner import scan_repository
from repoagent.tools.registry import ToolRegistry


def repo_id(url: str) -> str:
    # 只允许 GitHub HTTPS 仓库主页，不接受用户名密码、端口或任意子路径。
    match = re.fullmatch(
        r"https://github\.com/([a-z0-9][a-z0-9-]{0,38})/([a-z0-9_.-]{1,104})/?",
        url, re.I | re.ASCII,
    )
    if not match:
        raise ValueError("请使用 https://github.com/owner/repo")
    owner, name = match.groups()
    name = name.lower().removesuffix(".git")
    if not name.strip(".") or len(name) > 100 or name.endswith(".git"):
        raise ValueError("仓库名无效")
    return f"{owner.lower()}/{name}"


def git(folder: Path, *args: str) -> str:
    # 不读取本机 Git 凭据、URL 重写规则或交互式密码提示。
    env = {
        "PATH": os.environ["PATH"], "HOME": str(folder),
        "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_TERMINAL_PROMPT": "0", "GIT_ALLOW_PROTOCOL": "https",
    }
    return subprocess.run(
        ["git", "-c", "http.followRedirects=false", *args],
        cwd=folder, env=env, check=True, capture_output=True,
        timeout=60, text=True, errors="replace",
    ).stdout.strip()


@dataclass(frozen=True)
class Snapshot:
    registry: ToolRegistry
    commit: str
    skipped: int


def build_snapshot(key: str) -> Snapshot:
    with TemporaryDirectory(prefix="repoagent-") as tmp:
        base = Path(tmp)
        git(base, "clone", "--depth=1", "--single-branch", "--no-tags",
            f"https://github.com/{key}.git", "repo")
        checkout = base / "repo"
        commit = git(checkout, "rev-parse", "HEAD")
        # 仅将可解析的普通 Python 文件复制到索引目录。绝不导入仓库模块。
        clean = base / "source"
        clean.mkdir()
        skipped = total = symbols = count = 0
        for path in scan_repository(checkout):
            if not path.is_file() or path.stat().st_size > 256_000:
                skipped += 1
                continue
            try:
                text = path.read_text(encoding="utf-8-sig")
                tree = ast.parse(text)
            except (UnicodeError, SyntaxError, RecursionError):
                skipped += 1
                continue
            count += 1
            total += path.stat().st_size
            symbols += sum(isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef,
                                          ast.ClassDef)) for n in ast.walk(tree))
            symbols += sum(len(n.targets) if isinstance(n, ast.Assign)
                           else int(isinstance(n, ast.AnnAssign)) for n in tree.body)
            if count > 500 or total > 5_000_000 or symbols > 5000:
                raise OverflowError("超出本地索引预算")
            target = clean / path.relative_to(checkout)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text, encoding="utf-8")
        if not symbols:
            raise ValueError("没有可索引的 Python 符号")
        return Snapshot(build_tools(clean), commit, skipped)


class RepoBusy(Exception):
    """所有构建名额都被占用。"""


class RepoCache:
    def __init__(self, capacity=2, ttl=600, max_builds=2):
        if capacity < 1 or ttl <= 0 or max_builds < 1:
            raise ValueError("容量、有效期和并发上限必须为正")
        self.items = OrderedDict()
        self.lock = Lock()
        self.capacity = capacity
        self.ttl = ttl
        self.max_builds = max_builds
        self.inflight: dict[str, Future[Snapshot]] = {}

    def get(self, key: str) -> tuple[Snapshot, bool]:
        # 第一段临界区只检查缓存、确定谁负责构建。
        with self.lock:
            cached = self.items.get(key)
            if cached and monotonic() < cached[0]:
                self.items.move_to_end(key)
                return cached[1], True

            self.items.pop(key, None)
            future = self.inflight.get(key)
            leader = future is None
            if leader:
                if len(self.inflight) >= self.max_builds:
                    raise RepoBusy()
                future = Future()
                self.inflight[key] = future

        # 等待和慢操作都必须在锁外进行。True 表示复用，包括等待中的结果。
        if not leader:
            return future.result(), True

        try:
            snapshot = build_snapshot(key)
            with self.lock:
                self.items[key] = (monotonic() + self.ttl, snapshot)
                self.items.move_to_end(key)
                if len(self.items) > self.capacity:
                    self.items.popitem(last=False)
        except BaseException as exc:
            # 将失败通知所有等待者，随后继续抛出原异常。
            future.set_exception(exc)
            raise
        else:
            future.set_result(snapshot)
            return snapshot, False
        finally:
            with self.lock:
                del self.inflight[key]
