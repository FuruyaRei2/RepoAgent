# RepoAgent

面向 Python 仓库的代码检索项目，目前已支持 AST 代码切分、代码块去重、BM25 倒排索引、BGE 向量检索与 RRF 排名融合。

## 本地运行

在仓库根目录使用 Python 3.12 和 uv 运行关键词检索示例。

```bash
uv sync --locked
uv run python -m repoagent.retrieval.inverted_index
```

混合检索还需要将 bge-small-zh-v1.5 的 ONNX 模型和配套分词器放在 data/models/bge/ 下，分别命名为 model.onnx 和 tokenizer.json。模型文件未提交。

```bash
uv run python -m repoagent.retrieval.hybrid
```

示例检索本项目 src/repoagent/repository 下的 Python 代码，不需要克隆其他仓库。
