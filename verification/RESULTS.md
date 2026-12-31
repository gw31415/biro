# biro 0.1.2 の検証

## 現行版の再現手順

[ビルド環境](../README.md)を準備し、リポジトリ直下で実行する。Python の assert は有効にしておく。

```sh
make all
make check
make test
```

`make check` は Blood の型検査と lint、`make test` は Blood の単体試験、Rust の[装飾モジュール単独の試験](../cache/view.rs)、言語資産がなくても実行できる [CLI 試験](cli.py)を行う。装飾範囲の順序と境界、行数と区間の矛盾、改行なしの注記、原文の保持、書記素、制御文字、予算超過、パイプ切断を検査する。着色した差分ではパイプ・端末・通常ファイルを比較し、PTX・CVT の位置と引数、SGR と本文の一致も確認する。

[CLI 試験](cli.py)では実際のパイプと raw モードの疑似端末を使う。標準入力を開いたまま 1 バイトずつ送り、転送時には未完の UTF-8 や CR も即座に届くことを確かめる。閲覧時は不正が確定した時点で先頭から無色で届き、後続の制御文字を可視化すること、無色の端末でも同じ可視化を行うことを調べる。通常ファイルへの転送、入力間の境界、読み取り・書き込みの失敗、パイプ切断後に次の FIFO を開かないことも確認する。

自己追記の試験では子プロセスの `RLIMIT_FSIZE` を 4 KiB、実行時間を 4 秒に制限する。各モードで同じファイル名、ハードリンク、標準入力を試し、前後のファイルだけが追記されて終了値が 1 になることを確認する。入出力がともに `/dev/null` の場合は成功を期待する。

### 実際の言語資産を使う試験

以下は空のデータ領域を作る例。kakehashi 1.1.0 の CLI を使い、導入から測定まで同じシェルで実行する。

```sh
export KAKEHASHI_DATA_DIR="$(mktemp -d)"
for lang in diff rust python javascript typescript go cpp bash make markdown markdown_inline html css json toml lua; do
    kakehashi language install "$lang" || exit 1
done
make integration
make bench
```

`html` の導入時に継承元の `html_tags` クエリも入る。一部の試験は必要な言語がないと省略されるため、上記の言語をすべて導入してから実行する。

`make integration` は [CLI 結合試験](cli.py)（`--real`）、[TOML と JSON の本文判定](detection.py)、[キャプチャの試験](capture.py)、[言語資産の試験](asset_safety.py)、[言語注入の試験](injection.py)、[TOML から Lua への注入試験](toml.py)、[キャッシュ試験](cache.py)を行う。言語判定、改名、共通行の新側の色、差分パーサなしの表示、テーマ、外部コマンドの不使用、破損キャッシュの再生成と並行書き込みなどを確認する。

`verification/capture.py` は Markdown の見出しと強調の重なり、リンクのラベルと URL、テーマの継承と解除、コードフェンス、HTML 内の JavaScript が引用記号まで着色しないことを確認する。差分の増減記号、クエリの優先順位と範囲調整、着色と埋め込みの祖先述語による上限超過も検査する。

`verification/asset_safety.py` はパーサの探索順、未導入とリンク切れの違い、長い埋め込み言語名、設定ファイルの権限と FIFO、未使用の `bindings` クエリの破損や欠損を検査する。

`verification/injection.py` は一時的なユーザー設定で Rust の文字列や差分の追加行に Python を注入し、設定とクエリの変更が出力に反映されるかを検査する。`verification/toml.py` は TOML と Lua のパーサが両方ある場合だけ実行する。`#lua-match?` で `lua_` から始まるキーを選び、単一引用符の文字列と三重引用符の複数行文字列（LF、CRLF）について、注入の有無と通常のキーの色を原文と統一差分の両方で照合する。どちらの試験も引数に検証対象の実行ファイルを指定できる。

`make bench` は[単体測定](bench.py)で出力を照合してから、起動から終了までを測る。転送の測定は `--color=never` を使う。出力先は差分のパイプ試験を除き /dev/null とする。任意の [fish 関数の試験](fish.py)には fish と GNU diff を用意する。

```sh
python3 -B verification/fish.py
```

### 埋め込みとクエリ解析の改善（0.1.2）

直接着色を導入済みの `b7455aa` を BEFORE、改善版を AFTER とする。[比較スクリプト](layers.py)に両方の実行ファイルを渡す。上記の言語資産を共有し、各組で実行順を入れ替える。Linux は Debian 13 x86-64、Blood 0.0.28、Rust 1.98.0 で、設定を空にした。Mac は Apple M3、macOS 27.3 arm64 で、導入済みの基準版と Blood 0.0.23、Rust 1.100.1 でビルドした改善版をユーザー設定で比較した。Mac は負荷が高く、測定中の変動も大きかった。

```sh
# Linux
taskset -c 0-3 python3 -B verification/layers.py BEFORE AFTER -n 21 --cases empty md md100 md-html-js inline nested quote table prose files rust-macros macros
taskset -c 0-3 python3 -B verification/layers.py BEFORE AFTER --mode cold -n 9 --cases md md-html-js nested quote rust-macros
taskset -c 0 python3 -B verification/layers.py BEFORE AFTER -n 9 --cases md100 nested quote table rust-macros
taskset -c 0,1 python3 -B verification/layers.py BEFORE AFTER -n 9 --cases md100 nested quote table rust-macros

# Mac
python3 -B verification/layers.py BEFORE AFTER --user -n 15 --cases empty md md100 md-html-js nested inline quote table prose files rust-macros macros
python3 -B verification/layers.py BEFORE AFTER --user --mode cold -n 7 --cases md md-html-js nested quote rust-macros
```

各版を入力ごとに 1 回ずつ予熱し、版別の解析キャッシュを再利用した。毎回プロセスを起動し、パイプから出力を読み終えて終了を確認するまでの経過時間と、全スレッドのユーザー時間とシステム時間を合計した CPU 時間を測った。表は各中央値（ms）を基準版 → 改善版の順で示す。両環境とも各入力で終了値は 0、標準エラーは空で、ANSI 制御列を含む標準出力が版間でバイト単位で一致した。装飾を除いた原文と、各層の代表的な語の着色数も照合した。

| 入力 | Linux 経過 | Linux CPU | Mac 経過 | Mac CPU |
|---|---:|---:|---:|---:|
| `empty` | 1.761 → 1.837 | 1.496 → 1.610 | 13.376 → 13.392 | 7.749 → 7.708 |
| `md` | 6.449 → 6.928 | 6.181 → 6.678 | 20.769 → 19.853 | 17.460 → 17.027 |
| `md100` | 26.029 → 22.638 | 25.980 → 26.039 | 34.487 → 29.544 | 31.719 → 32.687 |
| `md-html-js` | 9.799 → 8.508 | 9.449 → 8.202 | 25.675 → 17.964 | 22.688 → 15.320 |
| `inline` | 20.772 → 19.856 | 20.693 → 20.594 | 27.614 → 26.325 | 25.247 → 27.339 |
| `nested` | 21.562 → 20.580 | 22.516 → 20.293 | 38.251 → 29.297 | 35.350 → 27.878 |
| `quote` | 93.160 → 81.126 | 100.890 → 118.888 | 98.694 → 82.031 | 96.027 → 111.993 |
| `table` | 111.029 → 95.372 | 116.479 → 111.487 | 96.577 → 83.747 | 96.752 → 117.479 |
| `prose` | 115.516 → 113.340 | 114.909 → 112.629 | 104.126 → 98.206 | 94.409 → 92.364 |
| `files` | 65.654 → 39.211 | 65.304 → 38.553 | 172.446 → 77.315 | 162.345 → 71.339 |
| `rust-macros` | 364.820 → 242.451 | 414.547 → 340.685 | 340.978 → 210.144 | 350.474 → 288.707 |
| `macros` | 370.071 → 246.332 | 419.711 → 343.860 | 374.004 → 233.850 | 382.665 → 310.634 |

- `inline` は見出し、強調、Rust を含む Markdown 160 節。`files` は同じ本文を 40 ファイルに分け、1 回の起動で読ませた。部分的に成功したクエリを同じプロセスで再利用できる後者で差が大きい。
- `md-html-js` は Markdown 内の HTML と JavaScript。`nested` は引用内の HTML に CSS と JavaScript を含む 80 節で、クラス名と `const`、`alert` の色を検査した。`quote` は引用記号を除くと各 3 区間に分かれる 1,229 個の引用。`prose` はインライン領域が 1 個だけの対照例。
- `quote` は両環境で経過時間が短くなり、CPU 時間は増えた。並行処理で待ち時間が減っても総仕事量が減るとは限らない。Linux の 2 CPU では 92.735 → 92.188 ms に対して CPU は 100.775 → 126.449 ms だった。`rust-macros` は同じ呼び出しを、`macros` は関数名と値を変えて各 5,000 回試した。並列化を使わない 1 CPU でも `rust-macros` は 366.255 → 285.335 ms、`md100` は 26.399 → 26.136 ms だった。
- 短い `md`（115 B）は Linux で 0.48 ms 延びた。別に同じ入力を標準入力から `--color=always -l markdown` に渡し、空の設定、版別の予熱済みキャッシュ、パイプ出力で交互に 100 組測ると 6.898 → 6.729 ms で、改善版が速かったのは 53 組。差の方向は安定しなかった。別途 64 組のネイティブ処理を追跡すると、解析キャッシュの読み出し回数の中央値は両版とも 31 回だった。

#### 空の解析キャッシュと疑似端末

`--mode cold` は毎回空の解析キャッシュで起動し、OS のページキャッシュは消去しない。経過時間の中央値（ms）は次のとおり。

| 入力 | Linux 9 組 | Mac 7 組 |
|---|---:|---:|
| `md` | 118.640 → 91.907 | 125.603 → 106.275 |
| `md-html-js` | 126.569 → 104.003 | 152.908 → 120.744 |
| `nested` | 150.451 → 121.224 | 163.945 → 135.120 |
| `quote` | 155.649 → 113.701 | 154.908 → 118.267 |
| `rust-macros` | 436.008 → 322.186 | 479.958 → 314.279 |

別途 `md100` をファイルで渡し、`--color=auto` で raw モードの疑似端末に出力した。予熱後、起動から最初のバイトが届くまでの中央値は Linux（11 組）で 26.286 → 20.839 ms、Mac（9 組）で 57.100 → 45.745 ms。端末の描画は含まない。不正な UTF-8 を含むファイルを挟んでも後続ファイルの色が単独実行と一致した。

#### 直接着色への移行で CPU 時間と経過時間が逆に動いた理由

以下は旧 Semantic Tokens 版 `647d282` → 直接着色版 `b7455aa` の調査。Linux で通常ファイルを標準入力にし、出力先を `/dev/null` にした予熱後の 7 組で、`rust-macros` は経過 353.82 → 380.60 ms、CPU 528.61 → 425.18 ms、`md100` は経過 24.16 → 26.71 ms、CPU 36.09 → 27.32 ms だった。

別にネイティブ関数を各 5 回追跡した。構文解析と着色・埋め込みのクエリ実行のうち、先頭 3 件を親、残りを埋め込みとして、それぞれ最初の開始から最後の終了までを測った。`rust-macros` の親は 209.39 → 154.15 ms、埋め込みは 66.86 → 244.71 ms。親の初回解析を除き、埋め込みの Rust 構文解析呼び出しだけを数えると、各回とも 5,000 件で、異なるスレッド ID は 4 個から 1 個に減った。直列化で延びた時間が親の短縮分を上回った。`md100` でもインライン 300 回と Rust 100 回の解析があり、埋め込みは 10.48 → 16.25 ms だった。各区間は途中の読み込みや待ち時間も含み、親と埋め込みが重なる場合もある。区間別の中央値を足して CLI の経過時間は求められない。

Rust のマクロ引数だけを解析すると、Tree-sitter のエラー回復で欠けた記号の候補を探す。直接着色版のサンプリングでは 308 件中 67 件がこの探索中の表引きに集まった。改善版では [Tree-sitter の修正](../cache/recovery.patch)を取り込み、記号の順序を保って表の繰り返し走査を減らした。

#### Markdown 内の HTML と JavaScript の処理時間

同じ 5 回の追跡で、直接着色版 `b7455aa` の `md-html-js` は埋め込み区間の中央値が 9.34 ms だった。HTML の構文解析は 0.02 ms、HTML 内の埋め込みを探すクエリの実行は 0.51 ms、JavaScript の構文解析は 0.04 ms。区間には言語資産の準備やクエリのコンパイルも含まれ、残りの時間を一つの処理には帰せない。

別途 Linux で `md-html-js` のネイティブ処理を予熱後に 40 組、交互に追跡した。`b7455aa` → 改善版で、検査対象の最初の `.scm` を開き始めてから次の Tree-sitter クエリのコンパイル開始までを都度合計した時間の中央値は 1.999 → 0.401 ms だった。これには継承クエリの結合など、入出力以外の処理も含む。解析キャッシュの読み出し回数の中央値は両版とも 59 回だった。

### 過去の比較（Semantic Tokens から直接着色への移行）

[比較スクリプト](speed.py)の `BEFORE` に基準版 `647d282`、`AFTER` に直接着色版の実行ファイルのパスを指定する。上で設定した `KAKEHASHI_DATA_DIR` を両版で共有する。

```sh
python3 -B verification/speed.py BEFORE AFTER --cases captures rust-macros -n 21
```

Rust、差分、Markdown と埋め込み言語、マクロを多く含む Rust を標準入力から渡す。測定前に両版のキャッシュを温め、装飾を除いた原文と期待する色を照合する。Markdown の装飾の追加と `println!` の色の変更を区別して検査する。実行順を交互に入れ替えて各 21 回、起動を含む経過時間と CPU 時間を測る。測定時の出力先は `/dev/null` とする。

#### キャプチャから直接着色した場合の測定結果

各環境で両版に同じ言語資産を使った。表は上記の手順で測った 21 組の経過時間の中央値をミリ秒で示す。

- Linux は Debian 13 x86-64、Blood 0.0.28、Rust 1.98.0。
- Mac は Apple M3、macOS 27.3 arm64、Blood 0.0.23、Rust 1.100.1。

| 入力 | Linux 基準版 | Linux 直接着色版 | Mac 基準版 | Mac 直接着色版 |
|---|---:|---:|---:|---:|
| `rust-small` | 5.307 | 4.814 | 11.603 | 12.239 |
| `diff-auto` | 6.978 | 6.344 | 12.143 | 11.145 |
| `diff1000` | 18.253 | 14.684 | 33.909 | 28.131 |
| `comment` | 24.604 | 21.814 | 41.263 | 39.970 |
| `rust5000` | 112.567 | 74.168 | 112.630 | 78.379 |
| `md` | 8.370 | 6.541 | 23.572 | 16.854 |
| `md100` | 23.168 | 29.021 | 39.788 | 36.963 |
| `md-html-js` | 10.160 | 14.132 | 30.287 | 31.075 |
| `rust-macros` | 347.762 | 382.084 | 318.070 | 360.785 |

差分の 2 例と Rust の 5,000 行（`rust5000`）では両環境で経過時間が短くなった。短い Rust は Mac でやや長くなった。

直接着色版は基準版で省かれていた Markdown の見出しや強調、リンクも装飾する。HTML 内の JavaScript を含む `md-html-js` は両環境で経過時間が延びた。Markdown を 100 回繰り返す `md100` は Linux で延び、Mac で短くなった。CPU 時間の中央値は Linux で 35.509 → 28.552 ms、Mac で 43.084 → 29.897 ms だった。

埋め込みの多い `rust-macros`（`println!` を 5,000 回）は両環境で経過時間が延びた。CPU 時間の中央値は Linux で 580.554 → 428.883 ms、Mac で 418.855 → 336.740 ms に減った。後日の切り分けは上の移行調査を参照。測定値は実行環境や負荷によって変わる。

#### バイト転送

当時のバイト転送は [cfb6acc との比較](../research/throughput/bytes.md)を参照。

### 旧版の比較を再現する場合

[dc08753 との比較](../research/throughput/README.md)は `--color=never` でも制御文字を可視化していた頃の測定。再現には `cfb6acc` 時点の実行ファイルとスクリプトを組み合わせる。

[比較スクリプト](../research/latency/view.py)には異なる実行ファイルを二つ渡す。基準版 `ddff552` と `cfb6acc` で同じ言語資産を使い、両方に共通する出力形式で測定する。上の言語資産に加え、Linux では GNU time、macOS ではシステムの time を使う。

```sh
work="$(mktemp -d)"
for rev in ddff552 cfb6acc; do
    mkdir "$work/$rev"
    git archive "$rev" | tar -x -C "$work/$rev"
    make -C "$work/$rev" all
done
python3 -B "$work/cfb6acc/research/latency/view.py" "$work/ddff552/build/bin/biro" "$work/cfb6acc/build/bin/biro" -n 21 > "$work/view.json"
```

各回にプロセスを起動し、実行順を変える。ファイルと標準入力、無色と着色、クエリキャッシュの再利用と空の状態を区別する。OS のページキャッシュは消去しない。パイプで先頭バイトと終了までの時間の中央値・p95 を取り、大きいファイルでは /dev/null への処理量も記録する。最大 RSS は出力を検査する別の実行で測る。無色の `cat` は素通しの参考値とする。端末の描画時間は含まない。

## 過去の測定結果（左右表示を含む版、Linux x86-64）

以下は表示と着色を分離する前の値。左右表示を含む当時の条件を再現する場合は、`ddff552` の実行ファイルと同じ時点の比較スクリプトを使う。

Linux 6.18.64、Python 3.12.14、乱数シード 42 で 32 条件を各 21 回測定した。実行ファイルの SHA-256 の先頭 12 桁は基準版が `e0e459a599d8`、当時の比較対象が `43648e857de5`。以下はファイル入力からパイプへ着色出力し、起動から終了までを測った時間（中央値 / p95、ms）。左右表示は `-y -W 120` を指定した。

| 入力 | クエリキャッシュ | 基準版 6d4cddd | 当時の比較対象 |
|---|---|---:|---:|
| Rust 25 B | 再利用 | 4.81 / 8.18 | 4.86 / 8.66 |
| 差分 79 B、自動判定 | 再利用 | 6.15 / 7.10 | 5.24 / 7.52 |
| 差分 79 B、自動判定 | 空 | 67.95 / 77.78 | 64.50 / 73.22 |
| 差分 79 B、左右表示 | 再利用 | — | 4.89 / 6.25 |
| 差分 79 B、左右表示 | 空 | — | 65.40 / 75.63 |
| Rust 追加 1,000 行、12,037 B | 再利用 | 21.59 / 29.85 | 14.96 / 17.13 |
| Rust 追加 1,000 行、12,037 B | 空 | 82.50 / 97.54 | 72.97 / 81.29 |

短い Rust の中央値は 0.05 ms 増えた。79 B の自動判定では中央値は下がったが、再利用時の p95 は上がった。キャッシュが空だと初回のクエリ解析が必要で、当時の比較対象でも同じ差分の中央値は 64.50 ms だった。1,000 行追加の再利用時は先頭バイトまでの中央値が 20.80 → 14.67 ms、別実行の最大 RSS が 8,896 → 7,456 KiB だった。

日本語と ASCII を含む 8 MiB の UTF-8 ファイルを無色一列で /dev/null に出力した場合、終了までの中央値 / p95 は基準版 16.43 / 18.06 ms、当時の比較対象 4.01 / 5.05 ms、`cat` 2.13 / 2.80 ms。当時の比較対象の処理量の中央値は 1,997 MiB/s だった。

## 過去の直接リンク版 3880071 の結果

以下の試験数、配布物、性能は各見出しの旧実装に限る。

### Linux x86-64

Blood の単体試験 11 件、CLI 試験 6 件、導入済み言語を使う結合試験 13 件がすべて成功した。クエリキャッシュと fish 関数の試験も通過した。`060625f` の結合試験 12 件に、埋め込みの並列化条件の境界で本文とキーワードの着色数を検査する試験を加えた。

`strace` で確認した 9 入力すべてで、着色出力は `060625f` とバイト単位で一致した。各実行の `execve` は 1 回で、ネットワーク呼び出しは観測されなかった。この環境で 2,047 バイトの差分を処理したとき、追加 63 行ではワーカーが 0、64 行では 4 スレッドだった。2,048 バイトでは 63 行、64 行ともに 4 スレッドだった。

`DESTDIR` にインストールされたのは実行ファイル、プロファイル、Diff の拡張クエリの 3 ファイルだけだった。`PATH` を空にして動作を確認した。

### Apple M3（macOS 27.3、arm64）

Blood は 11 件中 11 件、CLI は 6 件中 5 件、結合試験は 13 件中 12 件が成功し、キャッシュ試験も通過した。残る 2 件は環境に該当せずスキップした。CLI では `/dev/full` が必要な試験、結合試験では Linux の XDG データ領域に関する試験が該当する。

Developer ID で署名した実行ファイルの厳格な署名検証が通った。インストール後のプロファイルと拡張クエリが配布元と一致することを `cmp` で確認した。旧ヘルパーのない状態で通常の `PATH` を使い、環境変数を上書きせずに差分の自動判定と Rust の着色を確認した。

追加試験では、読み取り専用のファイル記述子を標準出力に指定すると、stderr にエラーを表示して終了値 1 を返した。信頼しない作業ディレクトリに同じ言語資産へのシンボリックリンクを置き、`KAKEHASHI_DATA_DIR=.` と `HOME=.` を個別に試すと、どちらも警告を出し、入力と完全に一致する無色の本文を出力して終了値 0 を返した。対照として一時ディレクトリの絶対パスを `HOME` に指定すると、本文に色が付き、stderr は空だった。

## 過去の記録（外部 LSP 版）

以下は同じ版番号を使っていた旧実装の記録。試験数、起動プロセス、所要時間、参照先のコードと手順はいずれも当時のもの。


Linux x86-64、Blood 0.0.28、Clang 19、kakehashi 1.1.0 で確認。

- `blood check`、`blood lint` は指摘 0。`BLOOD_NO_VERDICT_CACHE=1 blood test --release --engine native` は 18 件中 18 件が成功。
- [CLI のブラックボックス試験](cli.py) は 12 件が成功。実行ファイルを一時ディレクトリから呼び出し、制御文字、1 MiB 境界、TTY、異常応答、期限、割り込み、出力障害を確認。
- 実サーバーとの結合試験は 2 件が成功。1 件は 8 言語の混在する差分について旧新両方の色を照合。もう 1 件は自動判定、言語切り替え、絵文字、shebang、未知の拡張子を含む 6 入力の照合。SGR を取り除いた本文の一致も検査した。
- 空のデータ領域で Rust を明示し、`strace -ff -e trace=execve,connect` で実行を追跡した。起動したのは biro と kakehashi の 2 つ。接続は観測されず、本文を無色で表示した。

### 性能

[bench.py](bench.py) を `make bench` で実行した。Blood 既定の x86-64-v3、release ビルド。各入力の出力を一度照合し、その後 9 回の実時間を計測した。毎回プロセスを新規起動し、出力先は /dev/null。着色時は kakehashi の起動から終了、パイプでは Python からの転送も含む。ファイルはページキャッシュに載った状態で、実際の端末の描画時間は含まない。

| 入力 | 中央値 | 最小 – 最大 |
|---|---:|---:|
| 無色 79 B | 2.56 ms | 1.99 – 4.48 ms |
| 無色 16 MiB、パイプ | 43.26 ms | 35.09 – 85.36 ms |
| 無色 16 MiB、ファイル | 5.44 ms | 4.89 – 6.65 ms |
| 1 MiB + 1 B、着色を省略 | 3.38 ms | 2.72 – 14.30 ms |
| Rust 25 B | 99.50 ms | 88.23 – 109.87 ms |
| unified diff 79 B、自動判定 | 131.27 ms | 114.68 – 182.75 ms |
| Rust の追加 1,000 行、12,037 B | 144.26 ms | 132.64 – 197.61 ms |
| Rust のコメント 1 MiB | 423.74 ms | 273.24 – 476.64 ms |

無色の 16 MiB ファイルは汎用 CPU 向けビルドでも同じ方法で測り、中央値 24.10 ms だった。通常ビルドでは ASCII の連続部分をブロック走査できる。着色時は短い入力でも都度サーバーを起動し、結果を待ってから一括で表示する。端末やマシン負荷によって値は変動する。

---

### 旧版の Language Injection の検証

[旧配布資産](../research/auto-language/fixture/)を使う調査の記録。現行版の結合試験とは別に扱う。

**当時の結論**　kakehashi 1.1.0 が返す semantic tokens だけで差分記号と行内コードを色分けできた。標準の Diff クエリに、表示用のキャプチャ割り当てと拡張子別の注入クエリを加えた。行をまたぐ正確な旧新の構文解析は今回の方式の対象外。

### 再現条件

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

### 観測結果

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
| filename | ファイル名の加工を外し `@injection.filename` に変えると、Rust の注入は発生しない |
| combined-shared | 旧新と共通行を同じ Rust パターンで結合。削除行の `/*` に続く追加行の `let new = 2;` まで comment |
| combined-comment | 配布クエリの旧新別パターンに combined を付加。連続した削除行のコメント内の `let old = 1;` が comment |
| combined-gap | 同じ旧新別パターンで追加側の `let` は keyword に戻るが、離れたハンクの削除行まで comment |

別途、Diff のパーサとクエリだけを置いたデータ領域でも `PATCH` を確認した。Rust が未導入でも変更行は mapping と同じ種別で返った。

#### 位置と色の関係

mixed の行 5 は `+    let x = 2;`。実際の応答を抜粋する。

| UTF-16 区間 | 文字列 | 種別 |
|---|---|---|
| [0, 5) | `+` と空白 4 個 | operator.declaration |
| [5, 8) | `let` | keyword |
| [9, 10) | `x` | variable |
| [11, 12) | `=` | operator |
| [13, 14) | `2` | number |

行頭の記号と空白は親の Diff に残り、コード内の区間は子の Rust が担当した。位置は最初から表示用文書の座標だったため、biro に行の再配置や記号幅の補正を持ち込まずに済む。

### 挙動を裏付けるソース

- [標準の対応表](https://github.com/atusy/kakehashi/blob/v1.1.0/src/config/defaults.rs) では `diff.plus` と `diff.minus` の出力先が空。導入した Diff の標準 injections.scm は comment のみを指定していた。
- [言語解決](https://github.com/atusy/kakehashi/blob/v1.1.0/src/language/injection/language.rs) は固定名、info string、`@injection.language` を扱う。追加実験では `#gsub!` による `.rs` → `rust` の明示的な変換でも注入できた。当時の配布クエリでは `#gsub!` で末尾名または拡張子を渡し、kakehashi に言語 ID の解決を任せた。
- [結合処理](https://github.com/atusy/kakehashi/blob/v1.1.0/src/analysis/semantic/parallel.rs) は言語名とパターン番号をキーにしている。ファイル・ハンクの境界はそのキーに含まれない。
- [tree-sitter-diff の文法](https://github.com/tree-sitter-grammars/tree-sitter-diff/blob/3f1a49f4033c037654cae6c5826d0d4a447f53cc/grammar.js) では command を伴う block と、source 直下に並ぶ行で木の形が異なる。今回のクエリは後者を対象とする。

#### 資産の版

`language install` が参照するパーサとクエリは変わり得る。今回のパーサ定義の revision は diff が `3f1a49f4033c037654cae6c5826d0d4a447f53cc`、rust が `77a3747266f4d621d0757825e6b11edcbf991ca5`、python が `v0.25.0`。照合用に導入した各クエリの SHA-256 を記す。

```text
6e7ac233333886d61fa0cd4186c36b7ab34fa95a86aea618ed87b60f9eaa4e4b  diff/highlights.scm
e8bc96da2faabe257a32d805d3954e200215d94a85fce4d521530c89e0969244  diff/injections.scm
724c778ab195875c7acb010c47d3a5ca0a9843dbc072bf438d21049b8c29fb1f  rust/highlights.scm
b21b3433d80ebee91134d68a9db9d3a4964799fd94296cbef232c76e46acfcf1  rust/injections.scm
475f4c038932be3b42c764c3e0340fff5056641c973d8f692ae5d07eb6b7e22b  python/highlights.scm
8558299709200b21d496890e4799153dc069bf302ce1545d23f70a0869c8b65d  python/injections.scm
```

### シェルの個別試験

fish 4.0.2 と代替の biro を使い、[idiff](../examples/idiff.fish) の同一入力・差分あり・先頭がハイフンの存在しないファイル・biro の異常終了・biro 未導入で終了値 0、1、2、2、2 を確認した。[bview](../examples/bview.fish) は擬似端末と代替ページャで、未設定、引数付き、NO_COLOR、TERM=dumb、cat、空、リダイレクト、ページャ失敗、biro 失敗の 9 ケースを確認した。実際の Blood バイナリとの組み合わせでも [fish.py](fish.py) の試験が通った。
