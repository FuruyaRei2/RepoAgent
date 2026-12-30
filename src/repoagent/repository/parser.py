import ast
from pathlib import Path


def parse_python_file(file_path: Path) -> list[dict]:
    source = file_path.read_text(encoding="utf-8")

    tree = ast.parse(source)

    symbols = []

    for node in ast.walk(tree):
        if isinstance(
            node,
            (
                ast.FunctionDef,
                ast.AsyncFunctionDef,
                ast.ClassDef,
            ),
        ):
            start_line = node.lineno

            if node.decorator_list:
                start_line = node.decorator_list[0].lineno

            symbols.append({
                "name": node.name,
                "type": type(node).__name__,
                "start_line": start_line,
                "end_line": node.end_lineno,
            })

    # 提取模块级变量
    for node in tree.body:
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name):
                    symbols.append({
                        "name": target.id,
                        "type": "Assign",
                        "start_line": node.lineno,
                        "end_line": node.end_lineno,
                    })

        elif isinstance(node, ast.AnnAssign):
            if isinstance(node.target, ast.Name):
                symbols.append({
                    "name": node.target.id,
                    "type": "AnnAssign",
                    "start_line": node.lineno,
                    "end_line": node.end_lineno,
                })

    return symbols


if __name__ == "__main__":
    from repoagent.repository.loader import clone_repository
    from repoagent.repository.scanner import scan_repository

    repo_path = clone_repository(
        "https://github.com/FuruyaRei2/OpsPilot.git"
    )

    files = scan_repository(repo_path)

    for file in files:
        print(file.relative_to(repo_path))

        symbols = parse_python_file(file)

        for symbol in symbols:
            print(symbol)