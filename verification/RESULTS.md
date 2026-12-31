# Language Injection の検証

**結論**　kakehashi 1.1.0 が返す semantic tokens だけで差分記号と行内コードを色分けできた。標準の Diff クエリに、表示用のキャプチャ割り当てと拡張子別の注入クエリを加えた。行をまたぐ正確な旧新の構文解析は今回の方式の対象外。

## 再現条件

Linux x86-64、Python 3.12.14、[kakehashi 1.1.0](https://github.com/atusy/kakehashi/releases/tag/v1.1.0) を使用。以下はプロジェクト直下で実行する検証手順。パーサの導入時だけダウンロードとコンパイルを伴う。信頼できる実行ファイルと空の作業領域を使う。

```sh
export KAKEHASHI_DATA_DIR="$(mktemp -d)"
kakehashi --version
for lang in diff rust python; do
    kakehashi language install "$lang" --data-dir "$KAKEHASHI_DATA_DIR" || exit 1
done
timeout 30s python3 verification/probe.py
```

[probe.py](probe.py) は検証用の小さな LSP クライアント。Python は製品の実行依存に含めない。各ケースで新しいサーバーに 1 回だけ didOpen を送り、最初の full 応答を検査する。出力形式はケース名と `[行, UTF-16 開始列, 種別.修飾子, 本文]` の配列。行と列は 0 起点。失敗は非ゼロ終了。既知の制約を再現するケースでは誤着色そのものを観測条件にしている。kakehashi の更新で挙動が改善した場合は期待値も見直す。

## 観測結果

14 ケースを 3 回連続で実行し、各回の全出力が一致した。実行時のファイルと ID は [入力フィクスチャ](probe.py) に収録した。

| ケース | 変えた条件と観測 |
|---|---|
| stock | 自動取得のみ無効。ファイル名が string、ハンク見出しが decorator。変更行にはトークンなし |
| mapping | キャプチャ割り当てを追加。削除行全体が operator.deprecated、追加行全体が operator.declaration。コードの種別なし |
| mixed | 配布クエリを追加。`.rs` の共通行に keyword の `fn`、両側に `let` と number。後続の `.py` に `def` と function の `g` |
| rename | TAB で日時を区切った旧 `.rs` と新 `.py`。削除側の `let` と追加側の `def` がともに列 1 の keyword |
| unknown | 同じ本文で `.zzz` に変更。追加・削除の行全体の種別だけが残る |
| auto | `a.diff` と `plaintext` で `let` の注入に成功 |
| unicode | `a.rs` の `"🍣"` が列 17、その後の `let` が列 23。UTF-16 の位置を実文字列に復元できた |
| explicit | `stdin` と言語 ID `rust` で先頭の `let` が keyword |
| line-comment | 行単位の注入。削除した複数行コメント内部の `let` を keyword と誤認 |
| line-gap | 行単位の注入。別ハンクの `let` に前のハンクのコメント状態が移らない |
| filename | 同じパターンで固定の言語名を外し `@injection.filename` に変えると、Rust の注入は発生しない |
| combined-shared | 旧新と共通行を同じ Rust パターンで結合。削除行の `/*` に続く追加行の `let new = 2;` まで comment |
| combined-comment | 配布クエリの旧新別パターンに combined を付加。連続した削除行のコメント内の `let old = 1;` が comment |
| combined-gap | 同じ旧新別パターンで追加側の `let` は keyword に戻るが、離れたハンクの削除行まで comment |

別途、Diff のパーサとクエリだけを置いたデータ領域でも `PATCH` を確認した。Rust が未導入でも変更行は mapping と同じ種別で返った。

### 位置と色の関係

mixed の行 5 は `+    let x = 2;`。実際の応答を抜粋する。

| UTF-16 区間 | 文字列 | 種別 |
|---|---|---|
| [0, 5) | `+` と空白 4 個 | operator.declaration |
| [5, 8) | `let` | keyword |
| [9, 10) | `x` | variable |
| [11, 12) | `=` | operator |
| [13, 14) | `2` | number |

行頭の記号と空白は親の Diff に残り、コード内の区間は子の Rust が担当した。位置は最初から表示用文書の座標だったため、biro に行の再配置や記号幅の補正を持ち込まずに済む。

## 挙動を裏付けるソース

- [標準の対応表](https://github.com/atusy/kakehashi/blob/v1.1.0/src/config/defaults.rs) では `diff.plus` と `diff.minus` の出力先が空。導入した Diff の標準 injections.scm は comment のみを指定していた。
- [言語解決](https://github.com/atusy/kakehashi/blob/v1.1.0/src/language/injection/language.rs) は固定名、info string、`@injection.language` を扱う。追加実験では `#gsub!` による `.rs` → `rust` の明示的な変換でも注入できた。配布クエリには条件と注入先を分けて読める `#match?` と `#set!` を採用した。
- [結合処理](https://github.com/atusy/kakehashi/blob/v1.1.0/src/analysis/semantic/parallel.rs) は言語名とパターン番号をキーにしている。ファイル・ハンクの境界はそのキーに含まれない。
- [tree-sitter-diff の文法](https://github.com/tree-sitter-grammars/tree-sitter-diff/blob/3f1a49f4033c037654cae6c5826d0d4a447f53cc/grammar.js) では command を伴う block と、source 直下に並ぶ行で木の形が異なる。今回のクエリは後者を対象とする。

### 資産の版

`language install` が参照するパーサとクエリは変わり得る。今回のパーサ定義の revision は diff が `3f1a49f4033c037654cae6c5826d0d4a447f53cc`、rust が `77a3747266f4d621d0757825e6b11edcbf991ca5`、python が `v0.25.0`。照合用に導入した各クエリの SHA-256 を記す。

```text
6e7ac233333886d61fa0cd4186c36b7ab34fa95a86aea618ed87b60f9eaa4e4b  diff/highlights.scm
e8bc96da2faabe257a32d805d3954e200215d94a85fce4d521530c89e0969244  diff/injections.scm
724c778ab195875c7acb010c47d3a5ca0a9843dbc072bf438d21049b8c29fb1f  rust/highlights.scm
b21b3433d80ebee91134d68a9db9d3a4964799fd94296cbef232c76e46acfcf1  rust/injections.scm
475f4c038932be3b42c764c3e0340fff5056641c973d8f692ae5d07eb6b7e22b  python/highlights.scm
8558299709200b21d496890e4799153dc069bf302ce1545d23f70a0869c8b65d  python/injections.scm
```

## シェルの個別試験

fish 4.0.2 と代替の biro を使い、[idiff](../examples/idiff.fish) の同一入力・差分あり・先頭がハイフンの存在しないファイル・biro の異常終了・biro 未導入で終了値 0、1、2、2、2 を確認した。[bview](../examples/bview.fish) は擬似端末と代替ページャで、未設定、引数付き、NO_COLOR、TERM=dumb、cat、空、リダイレクト、ページャ失敗、biro 失敗の 9 ケースを確認した。これらはシェル関数の試験であり、Blood 製 CLI の実行試験は実装後に行う。
