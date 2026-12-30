import math
from collections import Counter, defaultdict
from pathlib import Path

from repoagent.repository.chunker import (
    chunk_python_file,
    deduplicate_chunks,
)
from repoagent.repository.models import CodeChunk
from repoagent.retrieval.bm25 import (
    search as baseline_search,
    tokenize,
)


class BM25Index:
    def __init__(self, chunks: list[CodeChunk]):
        self.chunks = list(chunks)
        self.postings = defaultdict(dict)
        self.lengths = []

        for doc_id, chunk in enumerate(self.chunks):
            counts = Counter(tokenize(chunk.content))

            self.lengths.append(counts.total())

            for term, tf in counts.items():
                self.postings[term][doc_id] = tf

        self.avg_len = (
            sum(self.lengths) / len(chunks)
            if chunks else 0
        )

    def search(
        self,
        query: str,
        top_k: int = 3,
    ) -> list[tuple[CodeChunk, float]]:

        if top_k <= 0 or not self.avg_len:
            return []

        scores = defaultdict(float)

        n = len(self.chunks)

        k1 = 1.5
        b = 0.75

        for term in sorted(set(tokenize(query))):
            docs = self.postings.get(term, {})

            df = len(docs)

            idf = math.log1p(
                (n - df + 0.5) / (df + 0.5)
            )

            for doc_id, tf in docs.items():
                norm = (
                    1 - b
                    + b * self.lengths[doc_id] / self.avg_len
                )

                scores[doc_id] += (
                    idf * tf * (k1 + 1)
                    / (tf + k1 * norm)
                )

        ranked = sorted(
            scores,
            key=lambda i: (-scores[i], i)
        )

        return [
            (self.chunks[i], scores[i])
            for i in ranked[:top_k]
        ]


if __name__ == "__main__":
    root = Path("src/repoagent/repository")

    chunks = []

    for path in sorted(root.glob("*.py")):
        chunks.extend(chunk_python_file(path, root))

    chunks = deduplicate_chunks(chunks)

    index = BM25Index(chunks)

    print("clone 的倒排表", index.postings.get("clone"))

    for query in ["chunk python file", "clone", "xyznotfound"]:
        hits = index.search(query)

        assert hits == baseline_search(chunks, query)

        print(query, [
            (c.name, round(s, 3))
            for c, s in hits
        ])