from pathlib import Path

from repoagent.repository.models import CodeChunk
from repoagent.repository.parser import parse_python_file


def chunk_python_file(
    file_path: Path,
    repo_path: Path
) -> list[CodeChunk]:

    source = file_path.read_text(encoding="utf-8")
    lines = source.splitlines(keepends=True)

    symbols = parse_python_file(file_path)

    chunks = []

    for symbol in symbols:
        start = symbol["start_line"]
        end = symbol["end_line"]

        content = "".join(lines[start - 1:end])

        chunk = CodeChunk(
            file_path=file_path.relative_to(repo_path).as_posix(),
            name=symbol["name"],
            type=symbol["type"],
            start_line=start,
            end_line=end,
            content=content,
        )

        chunks.append(chunk)

    return chunks


def deduplicate_chunks(
    chunks: list[CodeChunk]
) -> list[CodeChunk]:

    unique_chunks = {}

    for chunk in chunks:
        unique_chunks[chunk.chunk_id] = chunk

    return list(unique_chunks.values())


if __name__ == "__main__":
    from repoagent.repository.loader import clone_repository
    from repoagent.repository.scanner import scan_repository

    repo_path = clone_repository(
        "https://github.com/FuruyaRei2/OpsPilot.git"
    )

    files = scan_repository(repo_path)

    all_chunks = []

    for file in files:
        chunks = chunk_python_file(file, repo_path)
        all_chunks.extend(chunks)

    # 模拟重复扫描
    all_chunks = all_chunks * 2

    print(f"去重前：{len(all_chunks)}")

    unique_chunks = deduplicate_chunks(all_chunks)

    print(f"去重后：{len(unique_chunks)}")

    for chunk in unique_chunks:
        print(chunk.model_dump_json(indent=4))