from pathlib import Path

import numpy as np
import onnxruntime as ort
from tokenizers import Tokenizer

from repoagent.repository.chunker import chunk_python_file
from repoagent.repository.models import CodeChunk
from repoagent.retrieval.hybrid import HybridIndex


MODEL_DIR = (
    Path(__file__).resolve().parents[3]
    / "data"
    / "models"
    / "rerank"
)


class Reranker:
    def __init__(self):
        self.tokenizer = Tokenizer.from_file(
            str(MODEL_DIR / "tokenizer.json")
        ).compile()

        self.model = ort.InferenceSession(
            str(MODEL_DIR / "model.onnx"),
            providers=["CPUExecutionProvider"],
        )

    def rerank(
        self,
        query: str,
        hits: list[tuple[CodeChunk, float]],
        top_k: int = 3,
    ) -> list[tuple[CodeChunk, float]]:

        if not hits or top_k <= 0:
            return []

        pairs = [
            (query, chunk.content)
            for chunk, _ in hits
        ]

        tokens = self.tokenizer.encode_batch(pairs)

        results = []

        for (chunk, _), token in zip(
            hits, tokens, strict=True
        ):
            ids = token.ids

            if len(ids) > 512:
                ids = ids[:511] + ids[-1:]

            inputs = {
                "input_ids": np.array(
                    [ids],
                    dtype=np.int64,
                ),
                "attention_mask": np.ones(
                    (1, len(ids)),
                    dtype=np.int64,
                ),
            }

            score = self.model.run(
                None, inputs
            )[0][0, 0]

            results.append(
                (chunk, float(score))
            )

        return sorted(
            results,
            key=lambda x: x[1],
            reverse=True,
        )[:top_k]


if __name__ == "__main__":
    root = Path("src/repoagent/repository")

    chunks = []

    for path in sorted(root.glob("*.py")):
        chunks.extend(chunk_python_file(path, root))

    index = HybridIndex(chunks)

    reranker = Reranker()

    queries = [
        "AST 解析 file",
        "克隆仓库",
        "遍历文件",
        "代码去重",
    ]

    for query in queries:
        print(f"\n查询：{query}")

        hits = index.search(
            query,
            top_k=3,
            candidate_k=3,
        )

        print("\n重排序前：")

        for chunk, score in hits:
            print(f"{score:.6f}  {chunk.name}")

        ranked = reranker.rerank(
            query,
            hits,
            top_k=3,
        )

        print("\n重排序后：")

        for chunk, score in ranked:
            print(f"{score:.6f}  {chunk.name}")

        print("-" * 40)