import math
import re
from collections import Counter
from pathlib import Path

from repoagent.repository.chunker import (
    chunk_python_file,
    deduplicate_chunks,
)
from repoagent.repository.models import CodeChunk


def tokenize(text: str) -> list[str]:
    return re.findall(r"[a-z0-9]+", text.lower())


def search(
    chunks: list[CodeChunk],
    query: str,
    top_k: int = 3,
) -> list[tuple[CodeChunk, float]]:

    terms = sorted(set(tokenize(query)))

    counts = [
        Counter(tokenize(c.content))
        for c in chunks
    ]

    n = len(chunks)

    if not n or not terms or top_k <= 0:
        return []

    avg_len = sum(c.total() for c in counts) / n

    k1 = 1.5
    b = 0.75

    scores = [0.0] * n

    for term in terms:
        df = sum(term in c for c in counts)

        idf = math.log1p(
            (n - df + 0.5) / (df + 0.5)
        )

        for i, c in enumerate(counts):
            tf = c[term]

            if tf == 0:
                continue

            norm = 1 - b + b * c.total() / avg_len

            scores[i] += (
                idf * tf * (k1 + 1)
                / (tf + k1 * norm)
            )

    hits = [
        (c, s)
        for c, s in zip(chunks, scores)
        if s > 0
    ]

    return sorted(
        hits,
        key=lambda hit: hit[1],
        reverse=True
    )[:top_k]


if __name__ == "__main__":
    root = Path("src/repoagent/repository")

    chunks = []

    for path in sorted(root.glob("*.py")):
        chunks.extend(chunk_python_file(path, root))

    chunks = deduplicate_chunks(chunks)

    results = search(chunks, "chunk python file")

    for chunk, score in results:
        print(
            f"{score:.3f}  "
            f"{chunk.name}  "
            f"{chunk.file_path}:{chunk.start_line}"
        )