import hashlib
import math
import re
import sqlite3
from collections import Counter
from pathlib import Path

import numpy as np
from mcp.server.mcpserver import MCPServer

BASE_DIR = Path(__file__).resolve().parent.parent
DB_PATH = BASE_DIR / "local_vectors.db"
DEFAULT_SOURCE_FILE = "manual.pdf"
DEFAULT_DIM = 2048

mcp = MCPServer("manual-search")


def _token_hash(token: str, dim: int) -> int:
    digest = hashlib.blake2b(token.encode("utf-8"), digest_size=8).digest()
    return int.from_bytes(digest, "little") % dim


def _extract_features(text: str) -> Counter:
    normalized = re.sub(r"\s+", " ", text.lower()).strip()
    features: Counter = Counter()

    for word in re.findall(r"[a-z0-9_]+", normalized):
        features[f"w:{word}"] += 1.5

    compact = normalized.replace(" ", "")
    for n in (2, 3):
        if len(compact) >= n:
            for i in range(len(compact) - n + 1):
                features[f"c{n}:{compact[i:i+n]}"] += 1.0

    return features


def embed_query(query: str, dim: int = DEFAULT_DIM) -> np.ndarray:
    vec = np.zeros(dim, dtype=np.float32)
    features = _extract_features(query)
    if not features:
        return vec

    for feat, count in features.items():
        tf = 1.0 + math.log(count)
        idx = _token_hash(feat, dim)
        vec[idx] += tf

    norm = float(np.linalg.norm(vec))
    if norm > 0.0:
        vec /= norm
    return vec


@mcp.tool()
def search_manual(
    query: str,
    top_k: int = 5,
    source_file: str = DEFAULT_SOURCE_FILE,
) -> str:
    """登録済みPDF（デフォルト: manual.pdf）から類似チャンクを検索し、ページ番号と本文を返す。"""
    if not query.strip():
        return "検索語を入力してください。"
    if not DB_PATH.exists():
        return f"索引DBがありません: {DB_PATH}"

    with sqlite3.connect(DB_PATH) as conn:
        if source_file.strip():
            rows = conn.execute(
                "SELECT source_file, page_number, content, embedding FROM chunks WHERE source_file = ?",
                (source_file.strip(),),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT source_file, page_number, content, embedding FROM chunks"
            ).fetchall()

    if not rows:
        return (
            f"該当する索引がありません（DB: {DB_PATH}, source_file: {source_file}）。"
            "対象PDFを登録してから再度お試しください。"
        )

    matrix = np.vstack([np.frombuffer(row[3], dtype=np.float32) for row in rows])
    dim = int(matrix.shape[1])
    query_vector = embed_query(query, dim=dim)

    scores = matrix @ query_vector
    limit = max(1, min(int(top_k), 10))
    best = np.argsort(scores)[::-1][:limit]
    return "\n\n".join(
        f"[{rows[i][0]} p.{rows[i][1]} | score={scores[i]:.3f}]\n{rows[i][2]}"
        for i in best
    )


if __name__ == "__main__":
    mcp.run(transport="stdio")