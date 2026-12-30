from math import log2
from pathlib import Path
from statistics import mean
from time import perf_counter

from repoagent.repository.chunker import chunk_python_file
from repoagent.retrieval.hybrid import HybridIndex
from repoagent.retrieval.reranker import Reranker


CASES = [
    ("AST 解析 file", {"parse_python_file"}),
    ("克隆仓库", {"clone_repository"}),
    ("遍历文件", {"scan_repository"}),
    ("代码去重", {"deduplicate_chunks"}),
    ("clone_repository", {"clone_repository"}),
    (
        "解析并切分 Python 文件",
        {"parse_python_file", "chunk_python_file"},
    ),
]

K = 3


def metrics(
    names: list[str],
    gold: set[str],
):
    ranks = [
        i
        for i, name in enumerate(names[:K], 1)
        if name in gold
    ]

    hit = int(bool(ranks))

    recall = len(ranks) / len(gold)

    rr = 1 / ranks[0] if ranks else 0

    dcg = sum(
        1 / log2(i + 1)
        for i in ranks
    )

    ideal = sum(
        1 / log2(i + 1)
        for i in range(1, min(K, len(gold)) + 1)
    )

    ndcg = dcg / ideal

    return hit, recall, rr, ndcg


def main():
    root = Path("src/repoagent/repository")

    chunks = []

    for path in sorted(root.glob("*.py")):
        chunks.extend(chunk_python_file(path, root))

    names = {c.name for c in chunks}

    assert len(names) == len(chunks)
    assert all(
        gold and gold <= names
        for _, gold in CASES
    )

    index = HybridIndex(chunks)

    model = Reranker()

    def hybrid(q):
        return index.search(
            q,
            top_k=5,
            candidate_k=5,
        )

    methods = {
        "BM25": index.bm25.search,
        "Vector": index.vector.search,
        "Hybrid": hybrid,
        "Hybrid+Rerank": lambda q: model.rerank(
            q,
            hybrid(q),
            top_k=K,
        ),
    }

    print("方法 Hit@3 Recall@3 MRR@3 NDCG@3 平均毫秒")

    for label, search in methods.items():

        # 预热
        search("warmup")

        rows = []

        for query, gold in CASES:
            start = perf_counter()

            hits = search(query)

            ms = (perf_counter() - start) * 1000

            found = [
                c.name
                for c, _ in hits
            ]

            rows.append(
                (*metrics(found, gold), ms)
            )

        print(
            label,
            *(f"{mean(col):.3f}" for col in zip(*rows))
        )


if __name__ == "__main__":
    main()