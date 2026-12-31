# biro の言語自動判定

**推奨は、言語名への変換を kakehashi に一元化すること。** Diff のクエリは旧名と新名のどちらを使うかを選び、拡張子または末尾名を渡す。biro は言語の対応表を持たない。kakehashi 1.1.0 のまま、言語別の分岐を持たない [試作クエリ](injections.scm) で 8 言語の混在を確認した。

これは [設計書](../../DESIGN.md) §4 の「言語ごとにクエリを追加する」という前提を見直すための調査結果。配布用の runtime は従来のまま。採用時は既存の `runtime/queries/diff/injections.scm` を試作クエリで置き換える。旧版と併用すると同じ領域を二重に捕捉し得る。

## 1. 利用者に見せる振る舞い

```sh
biro src/main.rs
diff -u old.rs new.rs | biro
idiff old.rs new.py
biro -l rust < snippet
```

上記は実装後の利用例。今回試験したのは kakehashi の実行ファイルと LSP であり、Blood 版の CLI はまだない。

| 主体 | 持つ知識と責務 |
|---|---|
| biro | 指定された言語 ID、入力名、本文、出力先。未指定なら仮想 URI の末尾にファイル名または `stdin` を使い、`languageId="plaintext"` で文書を 1 回だけ送る。返ったトークンを描画 |
| 呼び出し側 | 入力形式が既知のときだけ明示。例えば [idiff](../../examples/idiff.fish) は `-l diff` を指定。旧新それぞれの言語を利用者に尋ねない |
| kakehashi の Diff クエリ | 削除行には旧名、追加・共通行には新名を使う。ヘッダから候補を切り出し、変更記号を解析範囲から外す。元ファイルは開かない |
| kakehashi 本体 | 文書の言語推定、埋め込みの候補から言語 ID への正規化、パーサの選択、トークンと位置の復元 |
| 配布側 | 既存の kakehashi データを使い、初期対応を保証するパーサとクエリは導入時に用意する。閲覧中の自動ダウンロードは無効のままにする |

**設定不要の範囲**　対応する資産を導入済みなら拡張子の登録も入力時の指定も不要。クリーンな端末でも同じ体験にするには、配布時に OS・CPU・ABI に合う信頼済みのパーサと互換性のあるクエリをそろえる。未導入の言語は既存の差分色を残す。パーサの導入と、どの言語かの判定は別の処理である。

## 2. 現行版で動く理由

文書と埋め込みには別の判定経路がある。

- **文書全体**　[didOpen](https://github.com/atusy/kakehashi/blob/v1.1.0/src/lsp/lsp_impl/text_document/did_open.rs#L55-L62) で `plaintext` を送ると、[ファイル名と先頭行からの推定](https://github.com/atusy/kakehashi/blob/v1.1.0/src/language/coordinator.rs#L1722-L1746) が動く。ファイル名や shebang が有効なヒントになる。今回の GNU diff の `--- ` で始まる出力も認識した。
- **埋め込み**　[クエリの解釈](https://github.com/atusy/kakehashi/blob/v1.1.0/src/language/injection/language.rs#L10-L83) で `@injection.language` に適用した [`#gsub!` の結果](https://github.com/atusy/kakehashi/blob/v1.1.0/src/language/query_directives.rs#L400-L455) が使われる。[言語解決](https://github.com/atusy/kakehashi/blob/v1.1.0/src/language/coordinator.rs#L2016-L2078) は識別子と base を試し、続いて [syntect の言語辞書](https://github.com/atusy/kakehashi/blob/v1.1.0/src/language/heuristic.rs#L190-L212) で正規化し、必要なら注入対象の先頭行を調べる。埋め込みの `plaintext` は特別扱いなので文書の推定には流用できない。

例として、旧名が `src/a.rs`、新名が `src/b.py` のときは次のように解決する。

```text
削除行 ← 旧ラベル "src/a.rs" + TAB + 時刻 → rs → kakehashi → rust
追加行 ← 新ラベル "src/b.py" + TAB + 時刻 → py → kakehashi → python
共通行 ← 新ラベル                        → py → kakehashi → python
```

クエリで TAB 以降の日時、外側の引用符、ディレクトリ部分を順に外す。最後のドットの前後が空でなければ末尾の拡張子を取り、拡張子がなければ `Makefile` のような末尾名を残す。この処理はキャプチャのメタデータにだけ適用し、表示する本文は変えない。`#offset!` は先頭の差分記号 1 バイトだけを注入範囲から除く。

## 3. 実測した範囲

Linux x86-64、GNU diffutils 3.10、kakehashi 1.1.0。試験を 3 回連続で実行し、すべて同じ判定結果を得た。調査時の[最新リリース](https://github.com/atusy/kakehashi/releases/tag/v1.1.0)と main の先頭は同じ [6779bd5](https://github.com/atusy/kakehashi/commit/6779bd5d362ad819315d0eac71042ceb931e1839) だった。[Diff 文法](https://github.com/tree-sitter-grammars/tree-sitter-diff/blob/3f1a49f4033c037654cae6c5826d0d4a447f53cc/grammar.js) は `source` 直下にヘッダと本文が続く構造を対象にした。

| 条件 | 観測 |
|---|---|
| 8 ファイルを連結した Diff を仮想名 stdin、言語未指定相当で送信 | Rust、Python、JavaScript、TypeScript、Go、C++、Bash、Makefile の削除・追加 16 行すべてで、想定した位置に各言語の代表的トークンを取得 |
| `.rs` → `.py`、日時付きラベル | 削除側の `let` と追加側の `def` がそれぞれ列 1 から keyword |
| GNU diff の空白を含む名前、複数ドット、`.RS`、CRLF | 対象のトークンを確認。引用された名前の完全な復号までは行わない |
| 同じ `a.rs` を加工せず `@injection.language` または `@injection.filename` に渡す対照試験 | どちらもコードの種別が得られず、差分色だけが残った |
| `.zzz` と `dir.rs/name` の通常のコード行 | 差分色だけが残った。ディレクトリの拡張子を採用しなかった |
| 先頭が空行・前置きの Diff、名前のない `fn main() {}` | いずれも未指定では空の結果。空行付き Diff は `-l diff` 相当で回復 |
| ファイル名のない Python の shebang 付き文書 | 後続の関数定義も解析できた |
| 拡張子のないファイルの Diff に同じ shebang | shebang 行だけ解析され、直後の `def` に言語は伝わらなかった |

先頭の `--- hello` だけでも Diff と判定されたため、自動判定は形式の検証には使えない。また、拡張子が曖昧なファイル、複合拡張子、複数行コメント、異なる構文木の形式には限界がある。行単位の注入を続ける理由は [既存の結合試験](../../verification/RESULTS.md) に記した。

## 4. 既存技術との比較と次の一手

| 実装 | この設計に活かせる点 |
|---|---|
| [Tree-sitter](https://github.com/tree-sitter/tree-sitter/blob/0386ef2470de37f3221acaa96e845f1d695c791e/docs/src/3-syntax-highlighting.md#L322-L348) | 共通の契約は `@injection.language` と `@injection.content`。言語名の扱いとディレクティブの実装はホストに依存 |
| [Neovim](https://github.com/neovim/neovim/blob/1a0066bb3f20bb0622d675655ce1c31ae2e581c6/runtime/lua/vim/treesitter/languagetree.lua#L1081-L1089) | `@injection.filename` を `vim.filetype.match` に渡し、通常の言語判定を再利用 |
| [Helix](https://github.com/helix-editor/helix/blob/ffcec2edeb996a0169ca50e5d3e707cf1a1fb4b4/book/src/guides/injection.md#L25-L42) | `@injection.filename` と `@injection.shebang` を拡張として定義し、エディタの言語設定を参照 |
| [Zed](https://github.com/zed-industries/zed/blob/a83ce67129ca2ba66addf5f5707cd2aa775f9f5b/docs/src/extensions/languages.md#L26-L35) | ファイル名と先頭行の手がかりを言語定義に集約 |
| [Magika](https://github.com/google/magika/blob/d7f66fcfe86935b715c2e44e5d7f5168d02b661a/README.md) | 本文によるファイル種別推定の候補。1 行の変更断片での精度は未評価。別の依存関係とパーサ ID への変換が増えるため今回の既定には採用しない |

**中長期の推奨**　kakehashi に `@injection.filename` の対応を提案する。クエリはヘッダの日時と引用符だけを取り除いて名前を渡し、kakehashi が通常文書と共通のファイル名判定を行う。明示的な注入言語を優先し、ファイル名は開かず、候補が得られない場合は親の色を残す。言語推定とパーサ取得の許可を分ける。新機能が検証できた版に限り、現行の拡張子切り出しを外す。これは将来案であり、現行版の利用に上流変更は要らない。

## 5. 再現

プロジェクト直下で、信頼する kakehashi 1.1.0、GNU diff、Python 3.12 を使う。初回の言語導入時だけネットワークとコンパイラが必要。検証スクリプトは一時領域にプロファイルとクエリを配置し、標準のデータ領域や配布用クエリを上書きしない。

```sh
export KAKEHASHI_DATA_DIR="$(mktemp -d)"
for lang in diff rust python javascript typescript go cpp bash make; do
    kakehashi language install "$lang" --data-dir "$KAKEHASHI_DATA_DIR" || exit 1
done
timeout 30s python3 -B research/auto-language/check.py
```

[試験コード](check.py) は [既存の LSP 試験](../../verification/probe.py) を再利用する。導入されるパーサとクエリは更新されるため、未解決だった入力が将来認識された場合も期待値を見直す。
