# CLI の起動から出力回収までの時間

## 現行版と 79a8f3b の比較

[ビルド環境](../../README.md)を用意する。リポジトリ直下から旧版だけを別の作業ツリーに展開する。旧版のソースはそのままに、ビルド後の配布先へ現行の拡張クエリをコピーして条件を揃える。両方の実行ファイルから同じ Diff、Rust、Python のパーサとクエリを使えるようにする。

```sh
set -e
export KAKEHASHI_DATA_DIR="${KAKEHASHI_DATA_DIR:-$HOME/.local/share/biro-bench}"
for lang in diff rust python; do
    kakehashi language install "$lang"
done
work=$(mktemp -d)
git worktree add --detach "$work/child" 79a8f3b
make -C "$work/child" native
install -m644 runtime/queries/diff/injections.scm "$work/child/build/native/share/biro/queries/diff/injections.scm"
make
python3 -B research/latency/ffi.py \
    "$work/child/build/native/bin/biro" build/bin/biro \
    -n 31 --seed 42 > "$work/pairs.json"
printf '%s\n' "$work/pairs.json"
git worktree remove "$work/child"
```

[ffi.py](ffi.py) は旧版の子プロセス方式を `child`、現行版の直接呼び出しを `ffi` とする。プロファイルと拡張クエリの一致を確認し、各条件で予備の一組を除外する。以降は先に走らせる版の回数がほぼ等しくなるように順番を無作為化する。毎回 CLI を新規起動し、パイプ転送と終了までを含める。端末の描画時間は含まない。

- `hit` は版ごとに予備実行で作ったクエリキャッシュを維持し、記録の内容と更新の有無を確認する。`new` は毎回空の保存先を使う。OS のページキャッシュは維持する。`off` は無色表示。
- 各試行で終了値、stderr、着色済み出力の一致、SGR 除去後の本文、必要な色を検査する。JSON にはハッシュ、各組の実測値、中央値、p90 が入る。`median_saved_ms` は各組の「旧版 − 現行版」の中央値で、正なら現行版の所要時間が短い。
- 比較対象には言語判定や解析処理の変更も含まれる。差全体からプロセス起動単独の費用は求められない。再測定時はホスト、ツールチェーン、言語資産を揃える。

## 埋め込みの並列化条件

Linux で直接リンク版 `cc96455` と、埋め込みだけを常に逐次処理する実験版を比較した。クエリキャッシュを温め、毎回 CLI を新規起動して順番を交互に変え、着色出力の一致を確認した。表は 32 組を 2 回測り、計 64 組の「基準版 − 逐次版」の中央値を取ったもの。正なら逐次処理が速い。

| 入力 | 時間差（ms） |
|---|---:|
| 自動判定の差分 79 B | +0.983 |
| Rust 追加 4 行 | +0.934 |
| 32 行 | +0.303 |
| 128 行 | −0.427 |
| 1,000 行 | −5.661 |

1 行に複数の文を含む 4 行の追加でも、922 B では +0.785 ms、2,858 B では −0.495 ms だった（各 32 組）。少数の長い行でも並列処理が有利になり得るため、従来の並列化対象のうち、文書が 2 KiB 未満かつ再解析が 64 件未満の場合に限って逐次処理に切り替えた。以上は分岐条件を選ぶための実験値で、条件を適用した版の性能は別途測定する。

## クエリの状態探索だけを変更した比較

Linux で [prefilter.py](prefilter.py) を使い、Tree-sitter 0.27.2 の元の実装と、状態が存在しないときだけ探索を省く実装を比較した。ビルド後に 9 言語を導入したデータ領域の絶対パスを `KAKEHASHI_DATA_DIR` に指定し、リポジトリ直下で実行する。

```sh
CC=clang python3 -B research/latency/prefilter.py
```

導入済みの `.scm` 18 件と各言語 13 件の合成クエリを合わせた 135 件で、成功 67 件の符号化した解析結果、失敗 68 件（構造エラー 10 件を含む）のエラー種別と位置が一致した。

Clang 19.1.7、`-O3 -DNDEBUG` で各言語 9 組、実行順を交互に入れ替えた。表は導入済みクエリについて言語ごとに合計した `ts_query_new` の CPU 時間の中央値（ms）。キャッシュ、プロセス起動、合成クエリを計時から除いた。

| 言語 | 元の実装 | フィルタあり |
|---|---:|---:|
| Bash | 65.553 | 61.893 |
| C++ | 244.098 | 180.493 |
| Diff | 0.211 | 0.223 |
| Go | 12.556 | 11.389 |
| JavaScript | 10.003 | 7.600 |
| Make | 6.105 | 6.341 |
| Python | 51.571 | 37.494 |
| Rust | 95.798 | 65.474 |
| TypeScript | 77.773 | 65.568 |

この環境では C++ と Rust で短縮幅が大きく、Diff と Make ではわずかに時間が増えた。フィルタにはサブグラフごとに 128 バイトの表とその作成処理が必要になる。キャッシュ再利用時はこの解析を省く。

## 過去の記録（外部 LSP 版と子プロセス版）

以下の数値とコマンドは直接リンク導入前の記録。旧ターゲットを使う場合は 79a8f3b 側で実行する。


### 単発版とプロセスをまたぐキャッシュ

[cache.py](cache.py) で CLI の起動から出力回収・終了までを計測した。各列の値は ms の中央値。Apple M3 では 25 回、Linux x86-64 では 15 回。順番を毎回入れ替え、初回の組を捨てた。全試行で表示結果はバイト単位で一致した。

| 環境・入力 | 公式 LSP | 単発・空キャッシュ | 単発・再利用 | 参考・LSP で再利用 |
|---|---:|---:|---:|---:|
| macOS Rust 25 B | 58.48 | 56.87 | **11.24** | 15.61 |
| macOS 自動 Diff 79 B | 81.85 | 82.96 | **24.33** | 28.47 |
| Linux Rust 25 B | 101.19 | 103.11 | **10.23** | 15.76 |
| Linux 自動 Diff 79 B | 119.38 | 114.29 | **26.50** | 34.80 |

すべて毎回新しいプロセスで計測した。空キャッシュは呼び出しごとに新しい XDG_CACHE_HOME を使い、OS のファイルキャッシュは維持した。Rust は言語を明示し、Diff は標準入力からの自動判定を含む。ホストの負荷で値は変動する。再利用できるのはクエリの静的解析部分で、初回やパーサ・クエリの更新後には再計算が必要になる。

参考列には開発途中の解析キャッシュを組み込んだ kakehashi のサーバーを用いた。単発版ではその後にパーサの識別処理も改良したため、差全体を LSP 通信の時間とは解釈できない。改善の主因は [Tree-sitter 0.27.2 の静的解析](https://github.com/tree-sitter/tree-sitter/blob/v0.27.2/lib/src/query.c#L1656-L2177) の再利用。単発版ではサーバーと文書管理を起動せずに同じ言語判定・埋め込み・トークン処理を呼び出せた。公開 API に限る利用者向けには標準版を維持した。

```sh
make test-native STOCK="$(command -v kakehashi)"
python3 -B research/latency/cache.py build/bin/biro build/native/bin/biro
```

標準版には kakehashi 1.1.0 を用意する。入力の変更、クエリの変更、破損と復旧、並行書き込み、ファイル権限は [verification/cache.py](../../verification/cache.py) で別途検証する。Rust の試験では 2 ファイル計 792 バイトだった。

### 導入前の内訳

同じクエリとパーサで、kakehashi 1.1.0 の公式バイナリ、同じタグからビルドした stdio サーバー、そのビルドと同じ Rust ライブラリの直接呼び出しを比べる。製品の実行依存は増やさない。

### 計測結果

Linux x86-64 で各 15 回、単位は ms。下の表は各区間の中央値で、列の和と全体の中央値は一致しない。初回は準備を含む最初のトークン取得まで、再利用は 2〜11 件目の文書の open から取得まで。

| 入力 | 公式 stdio 初回 | 同一ビルド stdio 初回 | Rust 直接 初回 | 公式 stdio 再利用 | 同一ビルド stdio 再利用 | Rust 直接 再利用 |
|---|---:|---:|---:|---:|---:|---:|
| Rust 25 B | 100.52 | 113.28 | 97.17 | 0.99 | 0.98 | 0.51 |
| Rust の Diff 79 B、自動 | 121.72 | 135.55 | 134.32 | 2.20 | 1.83 | 0.76 |
| 同じ Diff、明示 | 128.83 | 116.45 | 107.12 | 1.66 | 1.91 | 0.73 |
| Python 18 B | 58.48 | 65.06 | 60.83 | 1.07 | 0.85 | 0.39 |

公式 stdio の内訳と、別途計測した直接呼び出しのクエリコンパイル時間を示す。

| 入力 | 起動要求から Popen 復帰 | 初期化 | 最初の open から取得 | 終了 | 直接版での初回クエリコンパイル | 2 件目のコンパイル |
|---|---:|---:|---:|---:|---:|---:|
| Rust 25 B | 0.56 | 7.56 | 90.83 | 3.80 | 97.41 | 0.00 |
| Rust の Diff 79 B、自動 | 0.50 | 6.22 | 115.78 | 4.82 | 99.67 | 0.00 |
| 同じ Diff、明示 | 0.50 | 6.15 | 122.78 | 7.81 | 109.15 | 0.00 |
| Python 18 B | 0.49 | 5.98 | 51.77 | 4.84 | 53.64 | 0.00 |

Rust の直接版で、最初の open からトークン取得までの計測窓は 99.90 ms。その中で 8675 バイトの highlights.scm は 71.64 ms、2414 バイトの injections.scm は 27.21 ms かかった。自動判定の Diff でも、Diff 自身のクエリ 2 件はそれぞれ 0.20 ms と 0.72 ms で、注入先の Rust のコンパイルに 72.92 ms と 25.52 ms かかった。4 入力とも計測した全 15 セッションで 2 件目の open からトークン取得までの区間でコンパイルは 0 回だった。各試行でコンパイルに費やした区間の長さを初回の計測窓で割ると、中央値は Rust 96.95%、自動判定の Diff 79.88% だった。

Rust 初回の 90 パーセンタイルは同一ビルドの stdio が 195.38 ms、直接版が 153.64 ms。実行ごとの変動があるため、中央値の小差から方式の優劣は断定しない。

別測定の Linux 版 biro 自体は、無色 1.71 ms、Rust 99.85 ms、自動判定の Diff 119.38 ms。公式 stdio の区間計測とは起動元と試行が異なる。

### 判断

**最初に効くのはコンパイル済みのクエリの再利用。** [読み込み処理](https://github.com/atusy/kakehashi/blob/v1.1.0/src/language/query_loader.rs) は Tree-sitter の Query を作り、[ストア](https://github.com/atusy/kakehashi/blob/v1.1.0/src/language/query_store.rs) は同じプロセス内で共有する。直接呼び出しでも新しいプロセスではコンパイルが発生した。Blood から直接リンクするには別途 Rust と C ABI の境界、メモリの所有権、パニック・中断処理、ネイティブパーサの障害分離を設計する必要がある。

短い入力を続けて表示する用途では、まず kakehashi のセッションを複数の文書に使い回す案を試す。単発コマンド同士で共有するなら、利用者ごとに限定したローカル接続、文書 ID の分離、完了時の close、アイドル時の終了、資産更新時の再起動、利用不能時の単発実行が必要になる。biro の言語判定、独自の拡張子表や解析結果キャッシュを増やす必要はない。今回の試験は直列処理のみ。常駐サービスは導入しておらず、新しい CLI からの接続時間やメモリ残留は未測定。

単発の初回をさらに短縮する候補は、上流のクエリコンパイル時間の改善や、パーサ・クエリの版に対応した事前コンパイル。Tree-sitter 0.27.2 の[公開 C API](https://github.com/tree-sitter/tree-sitter/blob/v0.27.2/lib/include/tree_sitter/api.h) に TSQuery の永続化 API は見当たらない。クエリの省略は着色の範囲を変えるため、同等の高速化に数えない。

### 再現

[プロジェクトのテスト手順](../../README.md) で言語資産を導入する。以下は Linux x86-64、GNU リンカ、Rust 1.98.0、Python 3.12 で実行した例。直接呼び出しのドライバは検証用チェックアウトに一時的に追加し、終了時に取り除く。

```sh
d=$(mktemp -d)
git clone --depth=1 --branch v1.1.0 https://github.com/atusy/kakehashi "$d/server"
export CARGO_TARGET_DIR="$d/target"
sh research/latency/compile.sh "$d/server"
timeout 180s python3 -B research/latency/measure.py --build "$d/target/release" > "$d/data.jsonl" &&
python3 -B research/latency/stats.py < "$d/data.jsonl"
python3 -B research/latency/command.py build/bin/biro
```

公式サーバー単体の計測は `--build` を外す。専用の実行ファイルを調べる場合は `--release "$HOME/.local/share/biro/libexec/kakehashi"` を指定する。Mac ではこの方法を使い、直接呼び出しの測定は Linux に限る。

### 読み方

- 各入力と経路の順番を固定シードで入れ替え、最初の組を捨てる。各経路につき新しいプロセスを起動する。OS のファイルキャッシュは消さない。各セッションで 11 文書を順に開き、毎回 URI と数値リテラルを変更する。各文書で `didOpen → semanticTokens/full → didClose` を実行し、返った legend とすべてのトークンが経路間で一致することを確認する。差分は追加・削除両方の let の位置も検査する。
- `release` と `local` は [measure.py](measure.py) で stdio から測る。`spawn` は Popen が戻るまでで、サーバーの初期化完了を意味しない。`initialize` はそこから初期化応答を受信し initialized 通知を送るまで。`ready` は両者の合計。`shutdown` は最後の didClose 送信後から親が終了を確認するまで。Python の wait(timeout=3) のポーリング待ちも含み、サーバー内部の終了処理時間とは区別する。時刻は単調時計で記録する。
- `direct` は [direct.rs](direct.rs) が [Kakehashi](https://github.com/atusy/kakehashi/blob/v1.1.0/src/lsp/lsp_impl.rs) に型付き引数で [LanguageServer](https://docs.rs/tower-lsp-server/0.23.0/tower_lsp_server/trait.LanguageServer.html) のメソッドを呼ぶ。入力準備後に Tokio ランタイムを作る直前から測る。プロセス起動、入力の復号、結果の書き出し、Blood との FFI と描画を含まない。直接呼び出しに有利な比較で、差にはミドルウェア、Python の処理、初期化の同期方法の違いも含む。差全体をパイプのコストとはみなせない。
- `to_tokens` は各経路の起点から最初の結果まで。`first` と `warm` は初回と後続 10 件の open 開始からトークン取得まで。close を除く。既定の warm は 15 セッション内の計 150 件であり、すべてが独立した試行ではない。直接呼び出しの `open_return` はハンドラが返るまで。バックグラウンドの解析はその後も続き得る。`batch_to_last` は初期化後から最終応答までの比較用で、中間の close を含む。直接版は各処理区間の合計で、ループの管理処理は除く。いずれもサーバーをまたいだキャッシュや端末描画は含まない。
- `compile` は独立した測定。GNU ld の [--wrap](https://sourceware.org/binutils/docs/ld/Options.html) で [ts_query_new](https://github.com/tree-sitter/tree-sitter/blob/v0.27.2/lib/src/query.c) の前後の時刻を [query.c](query.c) に記録する。各文書の測定窓に重なる区間の和集合を求める。`cold_queries` と `next_queries` は初回と 2 件目のコンパイル中の時間で、並行する他の仕事もあり得る。個別のキーは文書、言語、クエリのバイト数、成功フラグ。通常計測では記録を無効化する。
- `command.py` は実際の biro を起動し、出力回収とプロセス終了まで測る。後続の値は同じ解析器を再利用した場合の参考値。CLI を繰り返し起動した場合の速度は command.py で測る。
