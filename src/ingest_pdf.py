import argparse
import hashlib
import math
import re
import sqlite3
from collections import Counter
from pathlib import Path
from typing import List, Tuple

import numpy as np
import pymupdf


# ==========================================
# 設定
# ==========================================
DEFAULT_DB = "local_vectors.db"
VECTORIZER_NAME = "char-ngram-tfidf-numpy"
DEFAULT_DIM = 2048


# ==========================================
# 1. PDFテキスト抽出・チャンク分割
# ==========================================
def extract_text_by_page(pdf_path: Path) -> List[Tuple[int, str]]:
    """PDFからページ番号(1始まり)とテキストのリストを抽出する"""
    pages: List[Tuple[int, str]] = []
    with pymupdf.open(pdf_path) as doc:
        for page_idx, page in enumerate(doc, start=1):
            text = page.get_text("text").strip()
            if text:
                pages.append((page_idx, text))
    return pages


def split_text_into_chunks(
    text: str, chunk_size: int = 400, overlap: int = 50
) -> List[str]:
    """テキストをオーバーラップ付きのチャンクに分割する"""
    cleaned = " ".join(text.split())
    if not cleaned:
        return []

    chunks: List[str] = []
    start = 0
    length = len(cleaned)
    while start < length:
        end = start + chunk_size
        chunks.append(cleaned[start:end])
        if end >= length:
            break
        start += max(1, chunk_size - overlap)
    return chunks


# ==========================================
# 2. 軽量ベクトル化（kernels / torch 非依存）
# ==========================================
def _token_hash(token: str, dim: int) -> int:
    digest = hashlib.blake2b(token.encode("utf-8"), digest_size=8).digest()
    return int.from_bytes(digest, "little") % dim


def _extract_features(text: str) -> Counter:
    """日本語・英数字の両方に効きやすい文字n-gram + 単語特徴量を抽出"""
    normalized = re.sub(r"\s+", " ", text.lower()).strip()
    features: Counter = Counter()

    # 単語（英数字・アンダースコア）
    for word in re.findall(r"[a-z0-9_]+", normalized):
        features[f"w:{word}"] += 1.5

    # 文字 2-gram / 3-gram（空白を除いた文字連続）
    compact = normalized.replace(" ", "")
    for n in (2, 3):
        if len(compact) >= n:
            for i in range(len(compact) - n + 1):
                features[f"c{n}:{compact[i:i+n]}"] += 1.0

    return features


def _text_to_vec(text: str, dim: int = DEFAULT_DIM) -> np.ndarray:
    """テキストをL2正規化済みのfloat32ベクトルに変換"""
    vec = np.zeros(dim, dtype=np.float32)
    features = _extract_features(text)
    if not features:
        return vec

    for feat, count in features.items():
        # TFの対数減衰
        tf = 1.0 + math.log(count)
        idx = _token_hash(feat, dim)
        vec[idx] += tf

    norm = float(np.linalg.norm(vec))
    if norm > 0.0:
        vec /= norm
    return vec


def embed_texts(texts: List[str], dim: int = DEFAULT_DIM) -> np.ndarray:
    if not texts:
        return np.zeros((0, dim), dtype=np.float32)
    return np.vstack([_text_to_vec(t, dim=dim) for t in texts]).astype(np.float32)


def embed_query(query: str, dim: int = DEFAULT_DIM) -> np.ndarray:
    return _text_to_vec(query, dim=dim).astype(np.float32)


# ==========================================
# 3. SQLite ローカルDB操作
# ==========================================
def init_db(conn: sqlite3.Connection) -> None:
    """テーブルを作成する"""
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS chunks (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            source_file TEXT NOT NULL,
            page_number INTEGER NOT NULL,
            chunk_index INTEGER NOT NULL,
            content TEXT NOT NULL,
            embedding BLOB NOT NULL,
            embedding_dim INTEGER NOT NULL,
            model_name TEXT NOT NULL,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
        """
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_source_file ON chunks(source_file)"
    )
    conn.commit()


def index_pdf(
    pdf_path: Path,
    db_path: Path,
    chunk_size: int = 400,
    overlap: int = 50,
    dim: int = DEFAULT_DIM,
) -> None:
    """PDFを読み込み、ベクトル化してSQLiteに保存する"""
    if not pdf_path.exists():
        raise FileNotFoundError(f"PDFが見つかりません: {pdf_path}")

    print(f"[1/3] PDF読み込み中: {pdf_path}")
    pages = extract_text_by_page(pdf_path)

    records: List[Tuple[int, int, str]] = []
    for page_num, text in pages:
        chunks = split_text_into_chunks(text, chunk_size=chunk_size, overlap=overlap)
        for idx, chunk in enumerate(chunks):
            records.append((page_num, idx, chunk))

    if not records:
        print("抽出できるテキストがありませんでした（スキャン画像PDF等の可能性があります）。")
        return

    print(f"[2/3] {len(records)} チャンクをベクトル化中 ({VECTORIZER_NAME})...")
    texts_to_encode = [r[2] for r in records]
    embeddings = embed_texts(texts_to_encode, dim=dim)

    print(f"[3/3] DBへ保存中: {db_path}")
    with sqlite3.connect(db_path) as conn:
        init_db(conn)
        conn.execute("DELETE FROM chunks WHERE source_file = ?", (pdf_path.name,))

        rows_to_insert = []
        for (page_num, chunk_idx, content), emb in zip(records, embeddings):
            emb_f32 = np.asarray(emb, dtype=np.float32)
            rows_to_insert.append(
                (
                    pdf_path.name,
                    page_num,
                    chunk_idx,
                    content,
                    emb_f32.tobytes(),
                    len(emb_f32),
                    VECTORIZER_NAME,
                )
            )

        conn.executemany(
            """
            INSERT INTO chunks (
                source_file, page_number, chunk_index,
                content, embedding, embedding_dim, model_name
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            rows_to_insert,
        )
        conn.commit()

    print(f"完了: {len(records)} 件を保存しました。")


def search_db(
    query: str,
    db_path: Path,
    top_k: int = 5,
    dim: int = DEFAULT_DIM,
) -> None:
    """保存済みDBから類似チャンクを検索して表示する"""
    if not db_path.exists():
        raise FileNotFoundError(f"DBが見つかりません: {db_path}")

    with sqlite3.connect(db_path) as conn:
        rows = conn.execute(
            "SELECT source_file, page_number, chunk_index, content, embedding FROM chunks"
        ).fetchall()

    if not rows:
        print("DBにデータが登録されていません。")
        return

    query_vec = embed_query(query, dim=dim)
    matrix = np.vstack([np.frombuffer(r[4], dtype=np.float32) for r in rows])
    scores = matrix @ query_vec

    top_indices = np.argsort(scores)[::-1][:top_k]

    print(f"\n=== 検索クエリ: {query} ===")
    for rank, idx in enumerate(top_indices, start=1):
        source_file, page_num, chunk_idx, content, _ = rows[idx]
        score = float(scores[idx])
        print(
            f"\n[{rank}] score={score:.4f} | {source_file} (p.{page_num}, chunk={chunk_idx})"
        )
        print(f"    {content}")


# ==========================================
# CLI エントリポイント
# ==========================================
def main() -> None:
    parser = argparse.ArgumentParser(
        description="PDFをローカルベクトル化してSQLiteに保存/検索する"
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    p_index = subparsers.add_parser("index", help="PDFをDBに登録する")
    p_index.add_argument("pdf", type=Path, help="入力PDFのパス")
    p_index.add_argument("--db", type=Path, default=Path(DEFAULT_DB), help="SQLite DBパス")
    p_index.add_argument("--chunk-size", type=int, default=400, help="1チャンクの文字数")
    p_index.add_argument("--overlap", type=int, default=50, help="チャンク間のオーバーラップ文字数")
    p_index.add_argument("--dim", type=int, default=DEFAULT_DIM, help="ベクトル次元数")

    p_search = subparsers.add_parser("search", help="DBから類似テキストを検索する")
    p_search.add_argument("query", type=str, help="検索クエリ")
    p_search.add_argument("--db", type=Path, default=Path(DEFAULT_DB), help="SQLite DBパス")
    p_search.add_argument("--top-k", type=int, default=5, help="表示件数")
    p_search.add_argument("--dim", type=int, default=DEFAULT_DIM, help="ベクトル次元数")

    args = parser.parse_args()

    if args.command == "index":
        index_pdf(
            pdf_path=args.pdf,
            db_path=args.db,
            chunk_size=args.chunk_size,
            overlap=args.overlap,
            dim=args.dim,
        )
    elif args.command == "search":
        search_db(
            query=args.query,
            db_path=args.db,
            top_k=args.top_k,
            dim=args.dim,
        )


if __name__ == "__main__":
    main()