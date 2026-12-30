from pathlib import Path

from git import Repo

REPO_DIR = Path(__file__).resolve().parents[3] / "data" / "repos"

def clone_repository(repo_url: str) -> Path:
    repo_name = repo_url.rstrip("/").split("/")[-1].removesuffix(".git")

    repo_path = REPO_DIR / repo_name

    if repo_path.exists():
        print(f"仓库已存在：{repo_path}")
        return repo_path

    REPO_DIR.mkdir(parents=True, exist_ok=True)

    print(f"正在克隆仓库：{repo_name}")

    Repo.clone_from(repo_url, repo_path, depth=1)

    print("仓库克隆完成")

    return repo_path

if __name__ == "__main__":
    path = clone_repository(
        "https://github.com/FuruyaRei2/OpsPilot.git"
    )
    print(path)