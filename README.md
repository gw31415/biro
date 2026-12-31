# biro 0.1.0

ファイルや標準入力を端末で読むための Blood 製フィルタ。通常のソースも、`diff -u` の出力に含まれるコードも、同じ言語資産で着色する。

```sh
biro main.rs
biro -l python < snippet
diff -u old.rs new.rs | biro
diff -u old.rs new.rs | biro -y
diff -u old.rs new.rs | biro -y -W 120 --color=always | less -R
```

## 使い方

```text
biro [-l LANG | --language LANG] [--color=auto|always|never] [-y [-W WIDTH]] [--] [FILE|-]
biro -h | --help
```

ファイルは一つ。省略時と `-` は標準入力を読む。既定では原文の行順、タブ、改行を保つ。

- 言語はファイル名や先頭行から判定する。判定しにくい断片には `-l rust`、前置きのある unified diff には `-l diff` を指定する。
- GNU diff と同じ `-y`（`--side-by-side`）で、読み込んだ unified diff の旧版を左、新版を右に並べる。比較するファイルを二つ渡すのは上流の `diff`。Git は不要。似た行を対応付け、着色時は変更箇所に下線を引く。左右表示ではタブを空白に展開し、長い行を折り返す。`-y` と併用できる言語指定は `-l diff` のみ。
- `-W 120`（`--width 120`）は区切りを含む全幅。`-y` と併用し、ASCII 数字で 1〜4096 を指定する。省略時は標準出力の端末幅を使う（上限 4096 列）。**幅が不明か 20 列未満なら一列に戻る**。ページャーなどにパイプするときは幅を明示する。
- `--color=auto` は出力先が端末で、`NO_COLOR` が未設定か空、かつ `TERM` が `dumb` 以外のときに着色する。`always` で強制し、`never` では左右表示でも構文解析と色指定を省く。

差分内の言語は旧名・新名と各変更区間の本文から別々に判定する。未知の言語でも増減は表示できる。区間の外で始まったコメントなどは正しく着色できない場合がある。欠損や曖昧な境界を検出した差分は全文を無色一列で表示する。

**出力は閲覧用**。パイプでも ESC、孤立した CR、双方向制御文字、不正な UTF-8 などを可視化する。パッチ適用には元の差分を使う。着色や左右の配置には通常 EOF まで待つ。可視化が必要と分かった時点か、1 MiB を超えた時点で無色一列の逐次出力に切り替える。無色の通常表示、無色で指定幅が 20 列未満の場合、無色で端末以外に幅指定なしで出力する場合は最初から逐次出力する。

終了値は表示完了と下流のパイプ切断が 0、入出力エラーが 1、引数エラーが 2。解析障害を検出した場合は標準エラーに通知し、本文を無色で表示する。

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
diff -u old.rs new.rs | bview -y -W 120
```

`idiff` は外部の `diff -u` を呼び、差分ありで 1 を返す。`bview` は端末でのみ、信頼する `PAGER` をシェルコマンドとして実行する。未設定なら利用可能な `less -R` を使い、空または `cat` なら直接表示する。ページャーに渡した後の幅は固定される。

[設計](DESIGN.md) · [テストと測定の手順](verification/RESULTS.md) · [レビュー](REVIEW.md)
