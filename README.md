# biro

Blood 製のシンタックスハイライトフィルタ。ファイルか標準入力を一つ受け取り、端末に色を付けて表示する。言語判定、Tree-sitter、言語の埋め込み、トークン解析は kakehashi が担当する。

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
- 差分内の削除行は旧名、追加行・共通行は新名で言語を解決する。未知の拡張子でも増減の色は残る。コードは行ごとに解析するため、複数行コメントなどが誤って着色されることがある。
- 着色時は EOF まで待つ。1 MiB を超えた時点で無色の逐次出力に切り替える。無色指定時は最初から逐次出力し、どちらも kakehashi を起動しない。空入力や不正な UTF-8 も解析しない。
- **閲覧用の出力**。無色でも入力の ESC、孤立 CR などの制御文字や不正な UTF-8 を可視化する。パッチ適用には元の差分を使う。
- 終了値は表示完了が 0、入出力エラーが 1、引数エラーが 2。下流のパイプ切断は 0。解析基盤の障害時は stderr に短く通知し、本文を無色で出力する。未対応言語でトークンが空なら通知しない。

## 単発解析版（推奨）

`make native` で `build/native/bin/biro` を作る。Blood の CLI が専用の `biro-tokens` を一度だけ起動し、kakehashi の解析処理を直接使う。LSP の初期化や常駐プロセスは不要。ファイルを開く権限や障害の扱いは [設計書](DESIGN.md) を参照。

ビルドには Blood、make、C ツールチェーン、Python 3.12 以降、Rust/Cargo 1.98 以降、git が必要。Linux では OpenSSL の開発パッケージも必要。初回は固定した kakehashi と依存ソースを取得する。パーサとクエリは下記の手順であらかじめ用意する。

```sh
make native
make install-native PREFIX="$HOME/.local"
```

初回の着色で Tree-sitter のクエリ解析結果を保存する。次回は入力が変わっても同じパーサとクエリなら再利用できる。入力本文、ファイル名、トークンは保存しない。保存先は `$XDG_CACHE_HOME/biro/queries-v1`。未設定または空の場合は macOS で `~/Library/Caches/biro/queries-v1`、Linux で `~/.cache/biro/queries-v1`。削除後は必要な分を再生成する。書き込み不可や破損時も通常の解析ができる。[起動時間の比較](research/latency/README.md)

## Linux 同梱版

`biro-linux-x86_64.tar.gz` には kakehashi 1.1.0 と biro の Diff 用クエリ、Diff および 8 言語のパーサ・クエリを収録した。x86-64-v3、glibc 2.39 以降、libgcc_s.so.1 が必要。展開したディレクトリの構成を保って使う。

```sh
tar -xzf biro-linux-x86_64.tar.gz
export PATH="$PWD/biro-linux-x86_64/bin:$PATH"
printf 'fn main() { let x = 42; }\n' | biro -l rust
```

この版には kakehashi 標準データ領域の後に同梱資産を検索する設定を加えた。手元に別の kakehashi がある場合、上の PATH 設定は現在のシェルで同梱版を優先する。

## 標準版の導入と言語の準備

Linux x86-64 で [Blood 0.0.28](https://github.com/anomalyco/blood/releases/tag/v0.0.28)、Clang 19、make、[kakehashi 1.1.0](https://github.com/atusy/kakehashi/releases/tag/v1.1.0) を使用。各コマンドを絶対パスの PATH 要素から利用できるようにする。

```sh
make
make install PREFIX="$HOME/.local"
export PATH="$HOME/.local/bin:$PATH"
for lang in diff rust python; do
    kakehashi language install "$lang" || exit 1
done
biro --color=always -l rust <<'END'
fn main() { let n = 42; }
END
```

Blood の x86-64 既定ターゲットは x86-64-v3。古い CPU 向けには `BLOOD_CPU=generic make -B` で再ビルドする。開発中は `build/bin/biro` から直接実行できる。`bin/biro` と `share/biro/` は同じプレフィックスに置く。

単発解析版のヘルパーがない場合は kakehashi 1.1.0 の標準入出力 LSP を使う。ほかの用途で別バージョンを使う場合、1.1.0 の実行ファイルを `<prefix>/share/biro/libexec/kakehashi` に置くと、biro だけがその版を使う。配置していない場合は PATH から探す。配置した実行ファイルが壊れている場合は無色表示に戻る。

必要な言語だけ kakehashi で事前に導入する。表示時の自動取得は無効。標準のデータ領域か、絶対パスの `KAKEHASHI_DATA_DIR` を使う。biro 専用のユーザー設定は不要。信頼できる実行ファイルとパーサを使用する。

## fish で組み合わせる

```fish
source examples/idiff.fish
source examples/bview.fish
idiff old.rs new.rs
bview main.rs
diff -u old.rs new.rs | bview
```

`idiff` は外部の `diff -u` を呼び、差分ありで 1 を返す。`bview` は端末でのみページャを選ぶ。信頼する `PAGER` をシェルコマンドとして使い、未設定なら利用可能な `less -R` に渡す。空または `cat` で直結する。biro 本体はページャを起動しない。

## テスト

```sh
make check
make test
for lang in diff rust python javascript typescript go cpp bash make; do
    kakehashi language install "$lang" || exit 1
done
make integration
make test-native STOCK="$(command -v kakehashi)"
python3 -B verification/fish.py
make bench
```

試験には Python 3.12 の標準ライブラリを使用。`make test` は偽サーバー、`make integration` と `make bench` は実際の kakehashi を使う。fish の試験には fish と GNU diff が必要。

[設計](DESIGN.md) · [言語解決の調査](research/auto-language/README.md) · [レビュー](REVIEW.md) · [実測と制約](verification/RESULTS.md) · [初回コストと直接リンクの比較](research/latency/README.md)
