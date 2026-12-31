# biro 0.1.0

ファイルや標準入力を端末で読むための Blood 製フィルタ。通常のソースも、`diff -u` の出力に含まれるコードも、同じ言語資産で着色する。

```sh
biro main.rs
printf '\n' | biro main.rs - helper.py
biro -l python < snippet
diff -u old.rs new.rs | biro
diff -u old.rs new.rs | biro --color=always | less -R
```

## 使い方

```text
biro [-l LANG | --language LANG] [--color=auto|always|never] [--] [FILE|-]...
biro -h | --help
```

ファイルを指定順に読み、区切りや改行を加えずに連結する。ファイルを省略すると標準入力を読む。`-` を指定するとその位置で標準入力を読み、複数回指定しても読み終えた内容は繰り返さない。`-` で始まるファイル名は `--` の後に指定する。名前が `-` そのものなら `./-` と書く。原文の行順、タブ、改行を保つ。比較は上流の `diff` に、折り返しやスクロールは端末やページャーに任せる。

- `-l` はすべての入力に適用する。未指定なら入力ごとに言語を判定する。ファイル名を優先し、拡張子が未知でも先頭行のシバンなどを調べる。判別できない場合は本文から一部の TOML や JSON を推定する。代入だけの断片や JSON 配列は推定しない。判定しにくい断片には `-l rust`、前置きのある unified diff には `-l diff` を指定する。
- unified diff では削除行の `-` と追加行の `+` を色分けし、似た行を対応付けて変更箇所に下線を引く。
- `--color=auto` は出力先が端末で、`NO_COLOR` が未設定か空、かつ `TERM` が `dumb` 以外のときに着色する。`always` で強制し、`never` では構文解析と色指定を省く。

差分内の言語は旧名・新名と各変更区間の本文から別々に判定する。未知の言語でも増減は表示できる。区間の外で始まったコメントなどは正しく着色できない場合がある。欠損や曖昧な境界を検出した差分は全文を無色で表示する。

`--color=always` で差分をパイプに送ると、対応する行をページャーに伝える制御列（PTX・CVT）も付く。端末や通常ファイルに直接出す場合の装飾は SGR のみ。試した `less -R`（668、710）と ov 0.55.0 では色や下線を含め従来どおりの一列表示だった。BusyBox 版 less の `-R` は対象外。パイプから端末にそのまま転送すると、Ghostty では診断ログが出ることがある。

**出力は閲覧用**。パイプでも ESC、孤立した CR、双方向制御文字、不正な UTF-8 などを可視化する。パッチ適用には元の差分を使う。着色時は通常 EOF まで待つ。可視化が必要と分かった時点か、1 MiB を超えた時点で無色の逐次出力に切り替える。無色なら最初から逐次出力する。

終了値は表示完了と下流のパイプ切断が 0、入出力エラーが 1、引数エラーが 2。開けないファイルがあっても後続の入力を処理し、終了値は 1 になる。解析障害を検出した場合は標準エラーに通知し、本文を無色で表示する。

## ビルドと導入

ビルドには make、Git、Python 3.12 以降、Rust/Cargo 1.98 以降、Blood、C ツールチェーンを使う。初回は依存ソースを取得する。

- Linux x86-64 では Blood 0.0.28、Clang 19、静的な `libcrypto.a`（Debian の `libssl-dev`）を使う。
- macOS Apple Silicon では Blood 0.0.23、Xcode Command Line Tools の Clang、システムの CommonCrypto を使う。

```sh
make all
make install PREFIX="$HOME/.local"
export PATH="$HOME/.local/bin:$PATH"
```

導入するのは `bin/biro` だけ。開発時は `build/bin/biro` を直接使える。実行時は kakehashi 1.1.0 をプロセス内で呼び出し、外部コマンドや常駐サーバーを必要としない。

### コードの着色

[同じ版の kakehashi CLI](https://github.com/atusy/kakehashi/releases/tag/v1.1.0) で読みたい言語のパーサとクエリを事前に導入する。パーサはプロセス内で実行されるため、信頼できるものを使う。差分専用パーサは不要。

```sh
kakehashi language install rust
kakehashi language install python
printf 'fn main() { let n = 42; }\n' | biro --color=always -l rust
```

標準のデータ領域を使うか、導入時と表示時に同じ絶対パスを `KAKEHASHI_DATA_DIR` に指定する。表示時の自動取得は無効。クエリの静的解析結果だけを `$XDG_CACHE_HOME/biro/queries-v1` に保存する。既定の親ディレクトリは Linux で `~/.cache`、macOS で `~/Library/Caches`。キャッシュを使えない場合は再計算する。

### kakehashi の設定と埋め込み言語

着色時は `$XDG_CONFIG_HOME/kakehashi/kakehashi.toml`（既定は `~/.config/kakehashi/kakehashi.toml`）のユーザー設定を読む。作業ディレクトリの設定は探索しない。パーサやクエリの探索先には信頼できる場所だけを指定する。

例えば、拡張子のないファイルの差分で追加行を Rust として読むには、`kakehashi language install diff` と `kakehashi language install rust` を済ませ、次の指定を加える。

```toml
[languages.diff]
queries = [{ path = "rust-additions.scm", kind = "injections" }]
```

同じディレクトリの `rust-additions.scm` で、行頭の `+` を除いた本文を指定する。

```scheme
((addition) @injection.content
 (#set! injection.language "rust")
 (#set! injection.include-children)
 (#offset! @injection.content 0 1 0 0))
```

次の入力では追加行の `let` にキーワードの色が付く。

```sh
printf '%s\n' '--- old' '+++ new' '@@ -1 +1 @@' '-let x = 1;' '+let x = 2;' | biro -l diff --color=always
```

この例はファイル名にかかわらず全追加行を一行ずつ解析する。埋め込みで色が付く部分は旧新の断片から得た色より優先し、増減記号と変更箇所の下線は保つ。複数行にまたがる構文には、既定の区間ごとの解析が向いている。

### テーマ

設定なしで使える。配色を変える場合は `$XDG_CONFIG_HOME/tree-sitter/config.json`（既定は `~/.config/tree-sitter/config.json`）の `theme` に、例えば次のように指定する。

```json
{"theme":{"keyword":{"color":"purple","bold":true},"diff.minus":160,"diff.plus":"#00af5f"}}
```

[対応するキーと装飾](DESIGN.md#配色)は Tree-sitter CLI の一部。本文は kakehashi のトークン種別を使う。

## 任意の fish 関数

```fish
source examples/idiff.fish
source examples/bview.fish
idiff old.rs new.rs
bview main.rs
diff -u old.rs new.rs | bview -l diff
```

`idiff` は外部の `diff -u` を呼び、差分ありで 1 を返す。`bview` は端末でのみ、信頼する `PAGER` をシェルコマンドとして実行する。未設定なら利用可能な `less -R` を使い、空または `cat` なら直接表示する。

[設計](DESIGN.md) · [テストと測定の手順](verification/RESULTS.md) · [レビュー](REVIEW.md)

## Homebrew での導入

Apple Silicon 搭載の Mac（macOS 15 以降）では、[Homebrew Tap](https://github.com/gw31415/homebrew-tap) から導入できます。

```sh
brew install gw31415/tap/biro
```

ソースコードの構文を着色するには、[コードの着色](#コードの着色) を参照してください。

## ライセンス

Copyright © gw31415

biro は [GNU General Public License 第 3 版のみ（GPL-3.0-only）](LICENSE) で配布しています。第三者のソフトウェアにはそれぞれのライセンスが適用されます。著作権表示とライセンスは、[配布アーカイブ](https://github.com/gw31415/biro/releases) 内の `notices/` に収録しています。Homebrew で導入した場合は `$(brew --prefix biro)/share/biro/notices/` にあります。
