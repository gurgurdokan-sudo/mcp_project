# PDF Search MCP

PDFをローカルで索引化し、MCPツールから関連箇所を検索するPythonプロジェクトです。現状は**回答文を生成するチャットボットではなく、質問に近いPDF本文の抜粋とページ番号を返す検索ツール**です。

## できること

1. PDFからページごとにテキストを抽出する
2. テキストをチャンクに分割し、軽量な文字2・3-gram特徴量に変換する
3. SQLiteデータベースに本文・ページ番号・ベクトルを保存する
4. MCPツール `search_manual` から近いチャンクを検索する

検索ツールが返した抜粋を使って回答文を作るのは、接続先のMCPホスト（対応するAIアプリ）です。

## 必要なもの

- Python 3.13以上
- [uv](https://docs.astral.sh/uv/)
- MCPに対応したホスト（任意。MCP Inspectorで動作確認もできます）

依存関係は `pyproject.toml` で管理します。

```bash
uv sync
```

## PDFの索引を作る

`data/pdfs/` にPDFを置き、索引を作ります。以下ではPDF名を `manual.pdf` としています。

```bash
uv run python src/ingest_pdf.py index data/pdfs/manual.pdf --db local_vectors.db
```

主なオプション：

- `--db`: 保存先SQLite DB（省略時は `local_vectors.db`）
- `--chunk-size`: チャンクの文字数（既定値 400）
- `--overlap`: チャンク間の重なり（既定値 50）
- `--dim`: ベクトル次元数（既定値 2048）


### ターミナルから検索する

```bash
uv run python src/ingest_pdf.py search "昇給" --db local_vectors.db --top-k 5
```

このCLIはSQLite内の索引を検索し、候補を表示します。複数PDFを同じDBに入れた場合は、対象PDFを絞らずに検索します。

## MCPサーバーを起動する

MCP Inspectorで確認する場合：

```bash
uv run mcp dev src/rules_server.py
```

通常はMCP対応ホストの設定から `src/rules_server.py` を起動します。現在のサーバーはstdio方式です。MCPホストがプロセスを起動し、ツールの入出力をやり取りします。
公開されるツール：

- `search_manual(query, top_k=5, source_file="manual.pdf")`
- `query`: 探したい内容
- `top_k`: 返す候補数（最大10）
- `source_file`: 索引DBに登録したPDFのファイル名と完全一致させる

`rules_server.py` はプロジェクト直下の `local_vectors.db` を読み込みます。別のDBを使う場合は、サーバー側の `DB_PATH` も合わせて変更してください。

## 検索方式と制限

- 現在の検索は文字2・3-gramのハッシュ特徴量と内積による類似度検索です。外部の埋め込みAPIは使わず、ローカルで動作します。
- 意味を理解するモデルではないため、質問と規程の表現が大きく違う場合や、同義語による検索は弱いことがあります。
- 検索ツールは原文候補を返すだけです。回答文の生成、根拠の妥当性判断、法的な解釈は行いません。
- PDFに書かれていない内容や、別規程に委ねられている内容は、このPDFだけでは回答できません。必要な規程も別途索引化してください。
- 現状はページ番号を返しますが、条・項・号の境界を認識する索引ではありません。

## PDF・索引DBの取り扱い
PDFとSQLite DBには、社内文書の本文が含まれる可能性があります。社内の承認なしに公開リポジトリへアップロードしないでください。索引DBもPDFと同じ機密度として扱います。

## Claude Desktopで使う
Claude Desktopから `search_manual` を呼び出せます。

### 事前確認

- `uv run python src/ingest_pdf.py index ...` で索引を作成済みであること
- プロジェクト直下に `local_vectors.db` があること

### 設定手順

1. Claude Desktopを開く
2. **設定 > デスクトップアプリ > 拡張機能** を開く
 <img width="784" height="630" alt="image" src="https://github.com/user-attachments/assets/65191901-b6ac-43a1-97de-a92baef664d2" />
 
3. `src/rules_server.py` を起動するMCPサーバーとして登録する
<img width="1018" height="605" alt="image" src="https://github.com/user-attachments/assets/7d8cd845-abdb-4c77-bf6d-5518a9b7dd6e" />


   設定ファイル(`claude_desktop_config.json`)には、次のように記述します。

   ```json
   {
     "mcpServers": {
       "pdf-search": {
         "command": "uv",
         "args": [
           "--directory",
           "/絶対パス/プロジェクト",
           "run",
           "src/rules_server.py"
         ]
       }
     }
   }
   ```

5. Claude Desktopを再起動し、チャット画面のツール一覧に `search_manual` が表示されることを確認する

### 使い方

チャットで、たとえば次のように質問します。

```
manual.pdf の中から給与について検索して、該当ページと内容を教えて
```

Claude Desktopが `search_manual` を呼び出し、返された抜粋とページ番号をもとに回答します。

### 注意

- 本サーバーはstdio方式のため、通常は手動で起動する必要はありません。Claude Desktopが `rules_server.py` のプロセスを起動します。
- 検索対象は `local_vectors.db` に索引化されたPDFだけです。別のPDFを使う場合は、索引を作り直してから Claude Desktop を再起動してください。
- 回答の根拠は、必ずツールが返すページ番号と原文で確認してください。

## Google Chatなどへの展開

このリポジトリのMCPサーバーはローカルstdio用で、Google Chatから直接呼び出すHTTPエンドポイントではありません。
Google ChatにBotとして展開する場合は、Apps Scriptで検索処理を移植するか、Chatアプリから呼び出せるHTTPバックエンドを別途用意する必要があります。
現時点で共有Bot、認証、外部公開は実装していません。
