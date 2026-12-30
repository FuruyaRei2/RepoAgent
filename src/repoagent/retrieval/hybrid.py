from collections import defaultdict
from pathlib import Path

from repoagent.repository.chunker import (
    chunk_python_file,
    deduplicate_chunks,
)
from repoagent.repository.models import CodeChunk
from repoagent.retrieval.inverted_index import BM25Index
from repoagent.retrieval.vector import VectorIndex


class HybridIndex:
    def __init__(self, chunks: list[CodeChunk]):
        self.chunks = deduplicate_chunks(chunks)

        if not self.chunks:
            raise ValueError("没有可检索的代码块")

        self.bm25 = BM25Index(self.chunks)
        self.vector = VectorIndex(self.chunks)

    @staticmethod
    def rrf_fusion(
        rankings: list[list[tuple[CodeChunk, float]]],
        k: int = 60,
    ) -> list[tuple[CodeChunk, float]]:

        scores = defaultdict(float)
        chunk_map = {}

        for results in rankings:
            for rank, (chunk, _) in enumerate(results, start=1):
                chunk_id = chunk.chunk_id

                scores[chunk_id] += 1 / (k + rank)

                chunk_map[chunk_id] = chunk

        ranked_ids = sorted(
            scores,
            key=lambda chunk_id: scores[chunk_id],
            reverse=True,
        )

        return [
            (chunk_map[chunk_id], scores[chunk_id])
            for chunk_id in ranked_ids
        ]

    def search(
        self,
        query: str,
        top_k: int = 3,
        candidate_k: int = 10,
    ) -> list[tuple[CodeChunk, float]]:

        if not query.strip() or top_k <= 0:
            return []

        candidate_k = max(candidate_k, top_k)

        bm25_results = self.bm25.search(
            query,
            top_k=candidate_k,
        )

        vector_results = self.vector.search(
            query,
            top_k=candidate_k,
        )

        fused_results = self.rrf_fusion([
            bm25_results,
            vector_results,
        ])

        return fused_results[:top_k]


if __name__ == "__main__":
    root = Path("src/repoagent/repository")

    chunks = []

    for path in sorted(root.glob("*.py")):
        chunks.extend(chunk_python_file(path, root))

    index = HybridIndex(chunks)

    queries = [
        "AST 解析 file",
        "克隆仓库",
        "代码去重 chunk",
        "chunk python file",
    ]

    for query in queries:
        print(f"\n查询：{query}")

        print("\nBM25：")

        for chunk, score in index.bm25.search(query):
            print(f"{score:.6f}  {chunk.name}")

        print("\nVector：")

        for chunk, score in index.vector.search(query):
            print(f"{score:.6f}  {chunk.name}")

        print("\nHybrid：")

        for chunk, score in index.search(
            query,
            top_k=3,
            candidate_k=3,
        ):
            print(f"{score:.6f}  {chunk.name}")

        print("-" * 40)