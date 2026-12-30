from pathlib import Path

import numpy as np
import onnxruntime as ort
from tokenizers import Tokenizer

from repoagent.repository.chunker import (
    chunk_python_file,
    deduplicate_chunks,
)
from repoagent.repository.models import CodeChunk


MODEL_DIR = (
    Path(__file__).resolve().parents[3]
    / "data"
    / "models"
    / "bge"
)


class VectorIndex:
    def __init__(self, chunks: list[CodeChunk]):
        self.chunks = chunks

        self.tokenizer = Tokenizer.from_file(
            str(MODEL_DIR / "tokenizer.json")
        ).compile()

        self.model = ort.InferenceSession(
            str(MODEL_DIR / "model.onnx"),
            providers=["CPUExecutionProvider"],
        )

        self.vectors = np.stack([
            self.encode(
                chunk.name.replace("_", " ")
                + "\n"
                + chunk.content
            )
            for chunk in chunks
        ])

    def encode(self, text: str) -> np.ndarray:
        tokens = self.tokenizer.encode(text)

        inputs = {
            "input_ids": np.array(
                [tokens.ids[:512]],
                dtype=np.int64,
            ),
            "attention_mask": np.array(
                [tokens.attention_mask[:512]],
                dtype=np.int64,
            ),
            "token_type_ids": np.array(
                [tokens.type_ids[:512]],
                dtype=np.int64,
            ),
        }

        vector = self.model.run(None, inputs)[0][0, 0]

        return vector / np.linalg.norm(vector)

    def search(
        self,
        query: str,
        top_k: int = 3,
    ) -> list[tuple[CodeChunk, float]]:

        query_vector = self.encode(
            "为这个句子生成表示以用于检索相关文章：" + query
        )

        scores = self.vectors @ query_vector

        ids = np.argsort(-scores)[:top_k]

        return [
            (self.chunks[i], float(scores[i]))
            for i in ids
        ]


if __name__ == "__main__":
    root = Path("src/repoagent/repository")

    chunks = []

    for path in sorted(root.glob("*.py")):
        chunks.extend(chunk_python_file(path, root))

    chunks = deduplicate_chunks(chunks)

    index = VectorIndex(chunks)

    print("向量矩阵维度：", index.vectors.shape)

    queries = [
        "克隆仓库",
        "遍历文件",
        "代码去重",
    ]

    for query in queries:
        print(f"\n查询：{query}")

        results = index.search(query)

        for chunk, score in results:
            print(f"{score:.3f}  {chunk.name}")
            