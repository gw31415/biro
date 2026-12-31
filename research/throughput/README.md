# 連結と制御文字の可視化にかかる時間（`cfb6acc` 時点）

このページは `dc08753` と `cfb6acc` を比較した記録である。現行版では、出力先が端末以外のときの `auto` と、すべての出力先での `never` が入力バイトをそのまま転送する。[現行版のバイト転送の測定](bytes.md)

当時の biro は `--color=never` でも不正な UTF-8 と制御文字を可視化していた。処理量を左右するのは、入力の検査にかかる時間と、変換が必要な箇所で何回書き込むかの二つ。たとえば印字可能な 300 B と ESC を繰り返す 16 MiB の入力には、約 5 万 6 千個の ESC がある。基準版 `dc08753` は 256 B 以上の連続した本文を直接書くため、この例では本文と ESC の出力が交互に発生する。

## 実測結果

2026 年 12 月 31 日（UTC）に、基準版 `dc08753` と `cfb6acc` を同じ入力で交互に実行した。各欄は起動から終了までの実時間の中央値（基準版 → `cfb6acc`、ms）。合成入力を使い、各条件 31 組を測った。[全条件の中央値と p90](results.csv)

- Linux は Intel Xeon Platinum 8573C、Debian 13（x86-64、4 CPU 相当）、Blood 0.0.28、Rust 1.98.0。
- macOS は Apple M3、macOS 27.3（arm64）、Blood 0.0.23、Rust 1.100.1。

両環境とも測定中にほかの負荷があった。機種やコンパイラも異なるため、各環境で基準版からの変化を見る。

| 合成入力 | Linux | macOS |
|---|---:|---:|
| ASCII、TAB、LF 64 MiB（`ascii`） | 16.43 → 14.81 | 19.57 → 19.44 |
| 日本語の短文 約 16 MiB（`japanese`） | 6.76 → 7.32 | 10.97 → 11.07 |
| 句読点や記号の多い文 約 16 MiB（`punctuation`） | 45.24 → 10.81 | 73.12 → 22.73 |
| 300 B ごとに ESC 約 16 MiB（`runs`） | 63.01 → 6.47 | 189.13 → 11.34 |
| 色指定を含む日本語 約 16 MiB（`ansi`） | 47.57 → 8.49 | 73.14 → 10.53 |
| 制御文字の連続 4 MiB（`dense`） | 134.53 → 4.92 | 72.64 → 7.75 |
| 短い多バイト文字列と制御文字 約 4 MiB（`short-unicode`） | 25.89 → 19.17 | 33.71 → 23.36 |
| Rust の差分 1 件を着色（`diff`） | 6.73 → 6.82 | 19.64 → 20.79 |
| Rust と Python 計 64 ファイルを着色（`mixed64`） | 125.45 → 11.98 | 194.65 → 53.39 |
| Rust の差分 32 ファイルを着色（`diff32`） | 90.52 → 12.18 | 188.76 → 118.75 |

両環境で短縮幅が大きかったのは、変換が繰り返し必要な入力と、一度の起動で複数のファイルを着色する場合だった。日本語の短文と単一の差分では両環境とも中央値が延びた。特に macOS の `diff32` は p90 が 392.01 → 299.35 ms と中央値から離れており、実行ごとのばらつきが大きい。

### 64 MiB を wc で読み切るまで

下表はパイプライン全体の実時間の中央値（ms）。各条件 41 組を測り、同じ経路に OS 付属の `cat` を入れた結果も併記した。

| 入力 | Linux の biro | Linux の cat | macOS の biro | macOS の cat |
|---|---:|---:|---:|---:|
| `yes` → `head` | 104.96 → 99.57 | 96.22 | 24.48 → 24.63 | 25.61 |
| 通常ファイル | 48.59 → 49.73 | 66.50 | 17.65 → 17.26 | 19.61 |

転送を含めると中央値の差は小さい。Linux の `yes` では中央値が下がった一方、p90 は 155.87 → 184.07 ms に延びた。`cat` は制御文字の可視化を行わないため、ここでは変換を必要としない入力での参考値とした。

## cat と yes から採り入れた点

- [GNU cat](https://github.com/coreutils/coreutils/blob/36ebb9cb87718e75245968403beadc6e6aeed41d/src/cat.c#L918-L996) は入出力の種類に応じて `copy_file_range` や `splice` を試し、[行番号の付加などを伴う処理](https://github.com/coreutils/coreutils/blob/36ebb9cb87718e75245968403beadc6e6aeed41d/src/cat.c#L265-L295)では変換結果をまとめて書く。[macOS の cat](https://github.com/apple-oss-distributions/text_cmds/blob/a82a2247d2d166c2267b6f908c4833f003d427b1/cat/cat.c#L424-L484) は出力先などに応じて大きさを決めたバッファを再利用する。biro では全入力の検査が必要なので、検査済みの範囲を直接書き、変換があれば本文も含めてまとめて書く。
- [macOS の yes](https://github.com/apple-oss-distributions/shell_cmds/blob/153bc13a66b193982ede082170c127ca0cfbcb3b/yes/yes.c#L60-L90) は短い行をバッファに並べて繰り返し書く。[FreeBSD](https://github.com/freebsd/freebsd-src/blob/557ba0c2a5138ce026c0ea9cb02f374f97378b7c/usr.bin/yes/yes.c#L88-L110) と [GNU](https://github.com/coreutils/coreutils/blob/3cbe0491bab713e07cf0b1e51f5e3dad2b707215/src/yes.c#L62-L190) は作成済みの部分を倍々に複製する。GNU が使う Linux の [vmsplice](https://man7.org/linux/man-pages/man2/vmsplice.2.html) では、パイプが参照中のページを上書きできない。biro は読み込むたびに内容が変わるので、繰り返し使える部分を `\x` の接頭辞と十六進数字の表に絞った。

## Blood での処理

[入力処理](../../src/input.blood)は読み取り末尾の CR と未完の UTF-8 を次回に持ち越す。[表示処理](../../src/render.blood)では印字可能な ASCII と TAB・LF の連続を先に読み飛ばす。UTF-8 の検証後は、制御文字の候補を SIMD でまとめて調べる。たとえば `E2` から始まるダッシュと双方向制御文字は後続の 2 B で区別できる。バイトの組み合わせを表で判定する考え方は [Keiser と Lemire の UTF-8 検証の論文](https://arxiv.org/abs/2010.03090)にも詳しい。

検証済みの UTF-8 で制御文字の候補を探すとき、探索開始位置から 48 B 以上進んで CRLF が見つかれば、その 2 B を読み飛ばして探索を続ける。間隔が短い場合は SIMD で複数の改行をまとめて調べる。48 B は探索を切り替える目安で、行の長さに制限はない。

制御文字の間に「日本」のような短い文字列があると、区切りごとに SIMD の探索を始める手間が大きい。変換中は先頭の数文字を個別に調べ、印字可能な ASCII が続けば早めにまとめて読み進める。Apple M3 では SIMD の比較結果からビットマスクを取り出す負担が大きかった。そこで macOS では短い ASCII の列を 8 B ずつ調べ、64 B 進んだら長い範囲をまとめて調べる処理に戻す。

連続する 16 B がすべて `\xHH` になる場合は、上位と下位の 4 ビットから数字を引き、接頭辞と並べて 64 B を作る。最後の CR が次の LF と組になる場合は個別に調べる。入力 1 B 当たりの出力は最大 4 B なので、変換用バッファは一度に処理する範囲の 4 倍まで確保して再利用する。着色対象の上限に達した文書も分割して処理できる。

## 複数ファイルの着色

同じ起動内で複数のファイルを着色するときは、入力ごとに設定とクエリを読み直し、文法と継承解決後のクエリ全文が一致すればコンパイル結果を再利用する。構文木とトークンは入力ごとに作る。保持するクエリは最大 24 件で、正規表現をコンパイルしたものなどは除く。[再利用の条件と容量の上限](../../DESIGN.md#同じ起動内でのクエリの再利用)

## 試作で比較した条件

2026 年 12 月 31 日（UTC）に Linux で測った 128 MB の合成日本語ログの CPU 時間は、基準版 `dc08753` が 52.91 ms、CRLF の探索を変更する直前の試作が 57.12 ms、48 B で切り替える試作が 51.06 ms だった。行の長さによっては時間が延びる。45 B の短い行を繰り返した 16 MiB の入力では、変更直前の試作と 48 B 案の二つを比較し、8.54 ms から 10.32 ms に増えた。

読み取り単位は 16～1,024 KiB を試した。128、256 KiB で大きな ASCII ファイルが速くなる場合もあったが、不正なバイトを含む入力や短い文書では効果が安定せず、必要なバッファも大きくなるため 64 KiB を維持した。変換処理を Rust に渡す試作と同程度の速度が出る条件もあり、UTF-8 の復号処理を二重に保守せずに済むよう、可視化は依存を増やさず Blood にまとめた。

Linux で 32 B のベクトルを一度に四つ調べる試作では、通常ファイルから標準入力に渡した 128 MiB の `y` と改行の処理で CPU 時間が 24.23 ms から 23.05 ms に減った。一方、96 MiB の `yes` から `wc` までの実時間は 126.66 ms と 126.56 ms でほぼ変わらず、色指定を含む 16 MiB の処理は遅くなった。macOS で ThinLTO を有効にすると CRLF の例では時間が短くなったが、不規則な UTF-8 や句読点の多い例では時間が延びた。いずれも採用を見送った。小さな差は負荷や実行順でも変動するため、同じ入力での繰り返しとパイプライン全体の実時間を併せて見る。

## 再現手順

[ビルド環境と試験用の言語資産](../../verification/RESULTS.md)を用意し、同じシェルでリポジトリ直下から実行する。以下の測定には `cfb6acc` のソースとスクリプトを使う。後続のコマンドも展開先の `$view` で実行する。着色の比較には Rust、Python、diff、TOML を使う。Linux では `speed.py` の実行コマンドの先頭に `taskset -c 2,3`、`yespipe.py` の実行コマンドの先頭に `taskset -c 0,1,2,3` を付けた。

```sh
base="$(mktemp -d)"
view="$(mktemp -d)"
git archive cfb6acc | tar -x -C "$view"
git archive dc08753 | tar -x -C "$base"
make -C "$base" all
cd "$view"
make all
python3 -B verification/speed.py "$base/build/bin/biro" build/bin/biro \
    --cases plain color pipe outpipe small-out rare sparse-files ansi \
    short-sgr short-runs short-lines short-unicode short-gaps jp-crlf -n 31
```

当時の `verification/speed.py` は計測前に両版の出力を照合し、着色例ではキーワードなどに実際に色が付いたことも検査する。各回にプロセスを起動し、組ごとに実行順を入れ替える。スクリプトは中央値と第 90 百分位（p90）を ms で出力する。処理量は変換前の入力サイズを中央値で割った値（MiB/s）。

通常の出力先は `/dev/null`。`pipe` は Python から標準入力に送り、`outpipe` はファイルを読み込ませて標準出力のパイプを Python で読み切る。どちらも転送時間を含む。言語資産を使わずに可視化だけを比較するには `--cases plain`、短時間で確認するには `-n 31` を `--quick`（3 組）に変更する。

### Linux で書き込み回数を確認する

上のビルド後に `runs` と同じ 16,777,138 B の通常ファイルを作り、起動時を含むシステムコールの回数を集計する。

```sh
python3 -c 'import sys
sys.stdout.buffer.write((b"x" * 300 + b"\x1b") * (16 * 1024 * 1024 // 301))' > "$base/runs"
for bin in "$base/build/bin/biro" build/bin/biro
do
    strace -c -e trace=read,write,rt_sigprocmask "$bin" --color=never "$base/runs" > /dev/null
done
```

基準版と試作版の `read` はともに 259 回。本文と ESC の変換結果をまとめると、`write` は 111,513 回から 256 回、シグナルマスクを操作する `rt_sigprocmask` は 223,028 回から 514 回に減った。`strace` 自体が実行時間に影響するため、速度の測定は別に行う。

起動時に一度だけプロセス全体で SIGPIPE を無視し、終了時に元の設定に戻す案も試した。Linux で同じ入力を使うと `rt_sigprocmask` は 514 回から 2 回に減った。ただし、起動前からブロックされ保留中だった SIGPIPE が無視の設定時に消え、設定を戻しても復元できない。実行時間の改善も条件によって異なるため、書き込みごとに抑制する方式を維持した。

### 変換箇所の間隔を変える

```sh
python3 verification/speed.py "$base/build/bin/biro" build/bin/biro \
    --cases rare sparse-files ansi short-sgr short-runs short-lines short-gaps short-unicode small-out jp-crlf
```

- `rare` は 64 KiB ごとに先頭に € を一つ置き、残りを ASCII で埋める。`sparse-files` は先頭に ESC を一つ置いた 64 KiB のファイルを引数に 512 回並べる。
- `ansi` は日本語を含む長い文字列に、`short-sgr` は短い英単語に色指定とリセットの制御列を繰り返し挿入する。どちらも出力で ESC が `\x1B` に変わることを確認する。
- `short-runs` は 8、10、15、31 B の ASCII に ESC と不正なバイト `FF` を交互に付ける。
- `short-unicode` は「日本」の後に NUL、「ああ」の後に ESC、「あ」の後に双方向制御文字 U+202E、「€€」の後に ESC を置き、この並びを約 4 MiB まで繰り返す。
- `short-lines` は `x` と LF の組を 4,096 行、LF だけの空行を 8,192 行、TAB 二つと `A` と CRLF の組を 1,024 行並べる。各まとまりの先頭に ESC を置き、全体を約 8 MiB まで繰り返す。
- `short-gaps` は LF の連続、TAB の連続、短い TSV 1 行のそれぞれに ESC を続ける。LF と TAB の長さを 8、24、64 B と変えながら約 8 MiB まで繰り返す。
- `small-out` は 4 KiB のファイルで `outpipe` と同じ経路を測る。
- `jp-crlf` は時刻、API パス、日本語のメッセージ、応答時間を含む合成ログ 1,024 行を約 16 MiB まで繰り返す。行末の CRLF を含め、無色の出力が入力と一致することを確認する。

### yes から wc までの測定

```sh
python3 -B research/throughput/yespipe.py "$base/build/bin/biro" build/bin/biro --file -n 41
```

[yespipe.py](yespipe.py) は OS 付属の `yes` から `head -c 67108864` で 64 MiB を取り出し、無色の biro または OS 付属の `cat` を通して `wc -c` で数える。`--file` を付けると、同じ大きさの `y` と改行の繰り返しを一時ファイルから読む条件も測る。

基準版、`cfb6acc`、`cat` を各 1 回試した後、順番をずらして 41 組測る。毎回、出力のバイト数と全プロセスの終了状態を確認する。`head` が入力を閉じると `yes` は SIGPIPE で終了する。時間にはパイプライン全体の起動、転送、集計、終了を含む。`--mib` で入力の大きさ、`-n` で組数、`--timeout` で 1 回の制限時間（既定 20 秒）を変更できる。
