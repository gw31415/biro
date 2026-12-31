# biro

Blood 製のシンタックスハイライトフィルタ（0.1.0）。ファイルか標準入力を一つ受け取り、端末に色を付けて表示する。言語判定、Tree-sitter、言語の埋め込み、トークン解析は kakehashi が担当する。

```sh
biro main.rs
diff -u old.rs new.rs | biro
biro -l python < snippet
diff -u old.rs new.rs | biro --color=always | less -R
```

## 使い方

```text
biro [-l LANG | --language LANG] [--color=auto|always|never] [--] [FILE|-]
biro -h | --help
```

- ファイル名や先頭行を手掛かりにする。標準入力でも shebang や通常の unified diff を認識できる。前置きのある差分には `-l diff`、言語が曖昧な断片には `-l rust` などを指定する。
- 既定の `auto` は出力先が端末のときに着色する。空でない `NO_COLOR` または `TERM=dumb` で無色になる。パイプ先へ色を渡すには `--color=always` を使う。
- `-l diff` は入力全体の言語を指定する。差分内のコードを着色するには、[対応する構文木](DESIGN.md#unified-diff)と対象言語のパーサ・クエリが必要。削除行は旧名、追加行・共通行は新名で言語を解決する。未知の拡張子でも増減の色は残る。コードは行ごとに解析するため、複数行コメントなどが誤って着色されることがある。
- 着色時は EOF まで待つ。1 MiB を超えた時点で無色の逐次出力に切り替える。無色指定時は最初から逐次出力し、解析を省く。空入力、不正な UTF-8、ESC や孤立 CR などを含む入力も解析しない。
- **閲覧用の出力**。無色でも入力の ESC、孤立 CR などの制御文字や不正な UTF-8 を可視化する。パッチ適用には元の差分を使う。
- 終了値は表示完了が 0、入出力エラーが 1、引数エラーが 2。下流のパイプ切断は 0。解析基盤の障害時は stderr に短く通知し、本文を無色で出力する。未対応言語でトークンが空なら通知しない。

## ビルドと導入

Blood から C ABI で kakehashi 1.1.0 の解析処理を直接呼ぶ。実行時の子プロセスや常駐サーバーは不要。パーサは同じプロセスに読み込むため、信頼できる配布元のものを使う。

- 両 OS のビルドに make、Git、Python 3.12 以降、Rust/Cargo 1.98 以降、Blood、C ツールチェーンを使う。初回ビルドでは依存ソースを取得する。
- Linux x86-64 では Blood 0.0.28、Clang 19、OpenSSL 開発パッケージを使う。静的ライブラリ `libcrypto.a` が必要（Debian では `libssl-dev`）。
- macOS Apple Silicon では Blood 0.0.23、Xcode Command Line Tools の Clang とシステムの CommonCrypto を使う。

```sh
make
make install PREFIX="$HOME/.local"
export PATH="$HOME/.local/bin:$PATH"
```

開発時は `build/bin/biro` を使える。移動時は `bin/biro` と `share/biro/` を同じプレフィックスに置く。

### 言語の準備

[同じ版の kakehashi CLI](https://github.com/atusy/kakehashi/releases/tag/v1.1.0) で必要なパーサとクエリを事前に導入する。保存先は標準のデータ領域か、導入時と表示時に共通の絶対パス `KAKEHASHI_DATA_DIR` を使う。表示時の自動取得は無効。言語資産の準備後は、どちらの OS でも Git や kakehashi CLI が PATH にない環境で実行できる。

```sh
for lang in diff rust python; do
    kakehashi language install "$lang" || exit 1
done
printf 'fn main() { let n = 42; }\n' | biro --color=always -l rust
```

初回にクエリの静的解析結果を `$XDG_CACHE_HOME/biro/queries-v1` に保存する。未設定または空の場合は macOS で `~/Library/Caches/biro/queries-v1`、Linux で `~/.cache/biro/queries-v1` を使う。入力本文、ファイル名、トークンは保存しない。削除や破損の後は再計算し、保存できなくても解析を続ける。

## テスト

```sh
make check
make test
for lang in diff rust python javascript typescript go cpp bash make; do
    kakehashi language install "$lang" || exit 1
done
make integration
make bench
```

`make test` は Blood の単体試験と CLI 試験、`make integration` は導入済みの言語を使う結合試験とキャッシュ試験。測定の条件は[検証手順](verification/RESULTS.md)と[旧版との比較](research/latency/README.md)を参照。

## 任意の fish 関数

```fish
source examples/idiff.fish
source examples/bview.fish
idiff old.rs new.rs
bview main.rs
```

`idiff` は外部の `diff -u` を呼び、差分ありで 1 を返す。`bview` は端末でのみページャを選ぶ。信頼する `PAGER` をシェルコマンドとして使い、未設定なら利用可能な `less -R` に渡す。空または `cat` で直結する。関数の試験は fish と GNU diff を用意して `python3 -B verification/fish.py` を実行する。

[設計](DESIGN.md) · [言語解決の調査](research/auto-language/README.md) · [レビュー](REVIEW.md)
