import os
from pathlib import Path


IGNORE_DIRS = {
    ".git",
    ".venv",
    "venv",
    "__pycache__",
    ".idea",
    ".vscode",
    "node_modules",
    "dist",
    "build",
}

ALLOWED_EXTENSIONS = {".py"}

def scan_repository(repo_path: Path) -> list[Path]:
    files = []

    for root, dirs, filenames in os.walk(repo_path):
        dirs[:] = [
            d for d in dirs
            if d not in IGNORE_DIRS
        ]

        for filename in filenames:
            file_path = Path(root) / filename

            if file_path.is_symlink():
                continue

            if file_path.suffix in ALLOWED_EXTENSIONS:
                files.append(file_path)

    return files


if __name__ == "__main__":
    from repoagent.repository.loader import clone_repository

    repo_path = clone_repository(
        "https://github.com/FuruyaRei2/OpsPilot.git"
    )

    files = scan_repository(repo_path)

    for file in files:
        print(file.relative_to(repo_path))

    print(f"共找到 {len(files)} 个 Python 文件")

    