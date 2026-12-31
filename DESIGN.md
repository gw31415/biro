# biro 設計書

**biro は Blood で実装した、標準出力向けのシンタックスハイライトフィルタ。** ファイルまたは標準入力の 1 文書を受け取り、kakehashi が返す semantic tokens に従って端末の文字色を付ける。導入方法は [README](README.md) を参照。

```sh
biro main.rs
biro -l rust < snippet
diff -u old.rs new.rs | biro -l diff
biro changes.diff
```

**Diff も 1 文書、1 言語として扱う。** `-l diff` と `-l rust` は同じ経路を通る。差分に含まれるコードの解析には kakehashi の Language Injection を使う。実機で確認できた範囲は [§4](#4-diff-の扱い) と [検証記録](verification/RESULTS.md) に示す。

## 1. 外部仕様

```text
biro [-l LANG | --language LANG] [--color=auto|always|never] [--] [FILE|-]
biro -h | --help
```

| 入力 | kakehashi に渡す情報 |
|---|---|
| FILE | 末尾名をヒントに渡す。言語未指定なら `languageId="plaintext"` で名前と内容からの推定を依頼 |
| FILE なし、または `-` | stdin を EOF まで読む。仮想名は `stdin`。未指定なら同じ推定を使う。確実に指定したいときは `-l` |
| `-l LANG` | ファイル名より優先し、kakehashi の言語 ID をそのまま渡す。`plaintext` は上記の推定を意味する |

- 1 回 1 入力。引数で指定したファイルだけを開く。文書に書かれたパスを開かない。言語 ID は空、先頭のハイフン、制御文字、パス区切り、単独の `.` と `..` を拒否する。別名や拡張子の一覧を CLI に持たない。
- `auto` は stdout が TTY、`TERM` が `dumb` 以外、`NO_COLOR` が未設定または空のときだけ着色。明示的な `always` / `never` が優先。無色時は解析を省く。パイプに色を渡すには `--color=always` を使う。
- stdout は表示結果だけ。エラーは stderr。入力由来の制御文字を可視化するため、閲覧用の出力となる。タブ、空白、行順、LF・CRLF、末尾改行の有無を保つ。
- 端末幅の測定、改行の追加、検索、スクロール、ページャの選択と起動、差分の生成、原本の探索を行わない。テーマ、独自のユーザー設定、常駐サービスも設けない。

| 終了値 | 条件 |
|---|---|
| 0 | 表示完了、空入力、構文色の省略、stdout の BrokenPipe、単独のヘルプ表示 |
| 1 | 入力を開けない、読み取り失敗、BrokenPipe 以外の出力失敗 |
| 2 | 未知のオプション、値の不足・不正、同種の指定の重複、複数入力、ヘルプと他の引数の併用。入力を読む前に終了 |

解析結果が空・言語未対応・上限超過の場合は黙って無色表示する。着色を要求された経路で解析基盤の起動・初期化・通信・応答検証に失敗した場合は短い固定文を stderr に 1 度だけ出し、本文を無色で表示する。子のログや文書を診断に含めない。診断には `std.sys.Stdio.eprintln` を使い、stderr への書き込み失敗で本文の表示を中断しない。

## 2. 実装の境界

```text
stdin / FILE → Input → Document ────────────────→ Renderer → stdout
                           └→ TokenSource → Span[] ─┘
                                   ↕ 一往復のパイプ または stdio LSP
                               kakehashi
                       言語判定・構文木・埋め込み・トークン
```

| Blood 内の単位 | 責務 |
|---|---|
| CLI / Input | 引数、端末判定、入力上限、ファイル名ヒント。ここで 1 文書を確定する |
| TokenSource | `(name, languageId, text) → Spans / Empty / Failure`。子プロセス、入出力の検証と座標変換を内包 |
| Renderer | 元のバイト列と検証済み区間を先頭から走査し、固定の色と表示用エスケープを出力 |

`Span` は元文書上の **UTF-8 バイト半開区間** と表示種別の列挙値。種別名と修飾子は [spans.blood](src/spans.blood) で解決する。Renderer に言語名、ファイル名、AST、LSP の数値 ID を渡さない。TokenSource は ANSI を生成しない。純粋な座標変換と描画は合成したトークンだけでテストできる。差分用の分岐、ハンク解析器、旧新の再構成、拡張用の外部プロトコルを足さない。

### Blood の実装方針

対象は Unix、最初の試験環境は Linux x86-64。Blood は開発初期のため [v0.0.28](https://github.com/anomalyco/blood/tree/v0.0.28) を基準に、言語と依存パッケージの版をそろえる。本体は [src/](src/) にあり、Blood 標準ライブラリのみでビルドできる。

- [標準入出力](https://github.com/anomalyco/blood/blob/v0.0.28/std/sys/host.blood) は `std.sys.Stdio.is_tty(1)`、`read_in_max`、`write_out_no_sigpipe` を使う。ファイルと stdin は同じチャンク読み取り処理へ渡す。未検証入力はバイト列で保持し、UTF-8 確認後だけ解析用文字列にする。
- [子プロセス](https://github.com/anomalyco/blood/blob/v0.0.28/std/sys/process/capture.blood) は `std.sys.spawn_io` と `IoChild`。stdin は Pipe、stdout は Capture、stderr は Null、独立したプロセスグループで起動する。ハンドルの所有者をセッション 1 個に限定し、最後に `wait` または `abort` で必ず一度消費する。
- [lsp.blood](src/lsp.blood) で単発の JSON 応答と、標準版用の `Content-Length` フレームを処理する。大きくなるトークン配列は `std.json.Pull` で順に読み、JSON ツリーを作らず整数列にする。初期化応答は `std.json.Cursor` で必要なフィールドの重複も検査する。コンパイラ内部の LSP 実装には依存しない。I/O の `needs` と `fails` は境界に寄せ、座標変換と色の決定はホスト機能に依存させない。

## 3. 読み取りと解析

### 3.1 入力の上限

初版は **1 文書 1 MiB まで** を着色対象とする。文書全体の解析で複数行構文と埋め込み範囲を維持するため、着色時は EOF まで出力が遅れる。任意のバイト位置で分割して解析しない。

- 無色時は最初からチャンクで表示する。着色時も 1 MiB + 1 バイトを確認したら保留分を一度だけ無色で出力し、残りも逐次表示する。長い単一行でも入力全体を確保しない。
- 空入力、不正 UTF-8、TAB・LF・CRLF 以外の C0、DEL、C1 を含む入力は子を起動しない。表示規則は §5 のとおり。境界越しの CRLF と UTF-8 の未完部分だけ次へ持ち越す。
- 解析の時間・サイズ制限は内部定数。無色へ切り替えても読み取りと出力のエラーを無視しない。

### 3.2 kakehashi の起動

[kakehashi v1.1.0](https://github.com/atusy/kakehashi/tree/v1.1.0) が言語推定、パーサ、クエリ、埋め込みとトークン抽出を担当する。1 文書を着色するのにワークスペースや編集通知は必要ない。[解析モジュール](https://github.com/atusy/kakehashi/blob/v1.1.0/src/lib.rs) は非公開なので、固定したソースツリー内に [単発の入口](cache/native.rs) を組み込む。CLI とネイティブパーサの間にはプロセス境界を残し、異常終了や期限超過でも Blood 側で本文を表示できるようにする。

1. 解析が必要になった時点で配布プロファイルの隣の `libexec/biro-tokens` を探す。存在しない場合に限り標準版の `libexec/kakehashi`、続いて信頼する PATH の絶対パス要素から `kakehashi` を探す。破損した実行ファイルや解析エラーに対して別の方法で再試行しない。シェルを介さず、起動する子は最大 1 個。
2. [runtime/](runtime/) を一式で `<prefix>/share/biro/` に配置し、起動した `<prefix>/bin/biro` の実体パスから位置を確定する。[kakehashi.toml](runtime/kakehashi.toml) は kakehashi 標準形式の配布資産。通常のユーザー・作業場所の設定を自動で読み込ませず、外部言語サーバーを設定しない。`searchPaths` はプロファイルのディレクトリと kakehashi のデータ領域。標準の `KAKEHASHI_DATA_DIR` を指定する場合は絶対パスを使う。
3. 子の cwd は専用の空の一時ディレクトリ（0700）。標準版では root URI もここを指す。文書は保存せず、仮想 `file:` URI に末尾名を単一の要素としてパーセント符号化する。無効な名前は `stdin` に置き換える。ファイル名は言語判定のヒントに限る。
4. プロファイルと初期化オプションの両方で `languages._.autoInstall=false`。パーサの導入は表示前の別操作とする。配布プロファイルの欠落・読み込み不能、相対データ領域、一時領域の作成失敗では解析しない。実行ファイル、ネイティブパーサ、配布資産、環境は信頼する。プロセス分離によるサンドボックスは想定しない。

### 3.3 単発解析

`biro-tokens <プロファイル絶対パス> <言語ID> <末尾名>` に UTF-8 本文をそのまま書き、stdin を閉じる。子は明示設定を読み、候補のロードとパーサを考慮した言語判定、構文解析、埋め込みを含む `handle_semantic_tokens_full` を実行する。サーバー、文書ストア、セッションは作らない。kakehashi の設定読取・トークン型と UTF-16 座標は共用する。

応答は JSON 1 個 `[tokenTypes, tokenModifiers, result]`。最後の値は `null` または `data` を持つオブジェクトとする。空のトークン列は正常。Blood は EOF、終了値 0、8 MiB 上限、legend、全トークンの妥当性を検査する。3 秒の期限、割り込み、子の回収は標準版と共通。解析スレッドの panic はヘルパーの失敗として通知する。

#### クエリの永続キャッシュ

[ビルド処理](cache/build.py) は kakehashi のコミットと Tree-sitter 0.27.2 の crate の SHA-256 を照合し、一時コピー内の [query.c](https://github.com/tree-sitter/tree-sitter/blob/v0.27.2/lib/src/query.c) で `ts_query__analyze_patterns` の呼び出しを差し替える。クエリの字句・構文解析と述語の処理は毎回行う。成功した解析のステップごとの 3 フラグ、パターンごとの non-local フラグ、反復シンボル列だけを [符号化](cache/analysis.h) する。ポインタを含む TSQuery、入力本文、ファイル名、出力は記録しない。

- [キー](cache/cache.h) に Tree-sitter とキャッシュ実装の識別子、パーサ共有ライブラリ全体の SHA-256 と言語位置、結合後のクエリ全バイトを使う。ライブラリは kakehashi の `immortal_library` が終了まで保持する。各スレッドで直近 1 件のパーサ識別子を再利用する。
- Linux の `/proc/self/maps`、macOS の `proc_pidinfo` でロード済み領域とファイルのデバイス・inode を照合する。照合不能、読み取り中の変更、64 MiB 超ではキャッシュを使わない。パーサの更新はファイル単位の置換を前提とする。
- [保存先](cache/storage.h) は標準キャッシュ領域内の `biro/queries-v1`。ディレクトリは 0700、ファイルは 0600。各要素をリンク追跡なしで開き、所有者と権限を確認する。上限は 1 件 1 MiB と検査値 32 バイト。並行書き込みは同じディレクトリで一時ファイルを作り rename する。キーに結び付けた SHA-256、サイズ、件数、値域、順序を検証してから復元する。検査値は破損検出用で、同じユーザーの悪意ある書き換えは想定しない。旧キーは自動削除しない。
- 非公開 API と内部表現への依存をこのビルドに限る。更新時は解析が変更する全フィールドとライブラリ寿命を再点検し、標準版との出力比較をやり直す。

### 3.4 標準版の LSP 通信

`kakehashi --config-file <配布プロファイルの絶対パス>` を使う。

1. `initialize` は `processId=null`、上記の root URI と初期化オプションを送る。位置は UTF-16、semantic tokens は relative、full、標準種別と修飾子一覧、重複と複数行は非対応。動的登録と refresh は要求しない。
2. `serverInfo` が kakehashi 1.1.0、位置が UTF-16（省略可）、full が true またはオブジェクト、legend が使用可能なら `initialized`。対応版は結合試験を通して追加する。設定失敗後に既定値で起動し得るため、初期化中に `window/showMessage` のエラー（type 1）を受けたら成功応答が続いても文書を送らない。
3. `textDocument/didOpen`（version 1、§1 の ID、本文）→ `textDocument/semanticTokens/full` → `textDocument/didClose`。未完の要求は一度に 1 個、応答は ID で照合。`ContentModified`（−32801）のみ期限内に 1 回再要求。正規の null 結果・空の `data` は Empty。エラーや不正応答は Failure。
4. UTF-8 のバイト数を `Content-Length` にする。ヘッダ 8 KiB、本文 1 フレーム 8 MiB、送受信の合計 32 MiB、legend は種別 65,536 件、修飾子 32 件まで。JSON 深度は Blood のデコーダ上限まで。長さの欠落・重複・桁あふれ・超過は確保前に拒否する。エラー通知は解析中も受信時点で中止し、ほかの通知は捨て、未対応のサーバー要求には −32601 を返す。
5. セッション開始から解析まで単調時計で 3 秒。子には終了猶予を含む 3.1 秒の `Command.timeout_ns` を設定。`write_some` の部分書き込み位置を保持し、WouldBlock では短い `read_stdout_within` を挟む。短い読み取り待ちの TimedOut は全体の期限内なら再試行する。通知の連続でも期限を更新しない。待機中の送受信量を制限し、未送信メッセージを無制限にためない。
6. 正常時は `shutdown` の応答後に `exit` と stdin のクローズ。両メッセージは `params` キーを省略し、固定 JSON を送る。終了期限は shutdown 送信開始から 100 ms とセッション開始から 3.1 秒の早い方。終了応答待ちと送信にも同じ期限を適用する。短い読み取りで stdout を排出しつつ `try_wait` で終了を確認してから `wait` で消費する。期限超過・通信異常・割り込み検出時は未消費のハンドルを `abort` で回収する。一時領域を片付けてから描画。解析結果が確定した後の終了処理失敗では有効なトークンを残す。解析中の SIGINT、SIGTERM、SIGHUP は子と一時領域を回収して 130、143、129 で終了する。OS の停止や強制終了による清掃不能までは保証しない。

## 4. Diff の扱い

`diff` は kakehashi がロードする言語の一つ。追加・削除の着色とコードの構文色は **配布する 2 種類のデータ** で実現する。

| 資産 | 役割 |
|---|---|
| [kakehashi.toml](runtime/kakehashi.toml) | 標準設定では空にマップされる `diff.plus` と `diff.minus` をそれぞれ `operator.declaration`、`operator.deprecated` に割り当てる |
| [queries/diff/injections.scm](runtime/queries/diff/injections.scm) | 標準クエリを `;; extends` で拡張。旧名で削除行、新名で追加行と共通行の言語を選び、`#offset!` で記号 1 バイトを除いて各行を独立に解析 |

例えば `+    let x = 2;` では、実機から `+    ` に `operator.declaration`、`let` に `keyword`、`2` に `number` が返った。biro は返された順に色を当てる。表示のために既存の LSP 修飾子を転用するため、別言語が同じ組を返した場合も同色になる。配布プロファイルはこの表示専用とする。

**言語解決**　通常の `diff -u` が生成する、ヘッダと本文が `source` 直下で並ぶ形式を対象とする。クエリの `@injection.language` に対し `#gsub!` で TAB 以降の日時、外側の二重引用符、ディレクトリを取り除く。最後の拡張子、または `Makefile` のような末尾名を kakehashi に渡す。言語 ID への変換は kakehashi が行う。biro とクエリは言語別の対応表を持たない。[言語解決の検証](research/auto-language/README.md) と実際の CLI で Rust、Python、JavaScript、TypeScript、Go、C++、Bash、Make の混在を確認した。

**制約**　既定の Diff クエリだけではコードを解析しない。今回の `@injection.filename` の試験でも拡張子からの自動解決は確認できなかった。行ごとの注入では複数行コメントや関数定義の文脈が失われる。`injection.combined` は同じ言語とパターンの別ハンクまで結合するため採用しない。複雑なエスケープを含むラベル、別の構文木形状、ヘッダと紛らわしい本文などでは誤着色し得る。旧新それぞれの原本に相当する正確な解析は保証しない。

## 5. トークンから表示へ

[LSP 3.17 の形式](https://microsoft.github.io/language-server-protocol/specifications/lsp/3.17/specification/#textDocument_semanticTokens) に従い、5 整数 `(deltaLine, deltaStart, length, typeIndex, modifierBits)` を復元する。

- 初期位置は (0, 0)。行差を加え、同じ行なら直前の**開始列**、改行後なら 0 を基準に列差を加える。長さと列は UTF-16 コード単位。TAB は 1、非 BMP 文字は 2。各行を前から走査し、行末を除く範囲で元の UTF-8 バイト位置に変換する。
- 種別と修飾子は応答の legend を使って名前に戻す。5 の倍数でない配列、不正な整数、桁あふれ、長さ 0、行外、行末越え、サロゲートの途中、重複、legend 範囲外では全区間を破棄する。文書を出し始める前に検証を終える。
- 固定の色表を使う。`operator.declaration` は緑、`operator.deprecated` は赤（両方なら赤優先）。keyword はマゼンタ、string / regexp は黄、number / decorator はシアン、function / method / macro は青、型は太字の青、comment は弱調。その他は既定色。装飾区間の直後にリセットし、改行のない最終行でも閉じる。
- 入力中の ESC、NUL、孤立 CR などの C0（TAB と行末を除く）、DEL、不正な UTF-8 の各バイトは `\xHH`、UTF-8 として有効な C1 は `\u{HH}` に可視化。無色でも適用する。端末に渡す制御列は固定の SGR だけ。**出力から自前の SGR を除くと無色出力と一致する。**
- stdout の BrokenPipe を検出した時点で読み取り・描画を終える。子への BrokenPipe は解析失敗として扱う。下流の切断を入力待ちの間に監視する機能は持たない。

## 6. fish での合成

任意の利用例。どちらも本体には組み込まない。

```fish
source examples/idiff.fish
source examples/bview.fish
idiff old.rs new.rs
bview main.rs
diff -u old.rs new.rs | bview -l diff
```

- [idiff](examples/idiff.fish) は 2 つのファイル名を受け、`diff -u --` と `biro -l diff` を合成する。通常は差分なし 0、差分あり 1、差分生成に失敗すれば生成元の終了値を返す。biro の失敗は 2。出力をさらにパイプすると既定では無色。
- [bview](examples/bview.fish) は言語・ファイル引数を受け、端末上でページャに渡すときだけ `--color` を補う。信頼する `PAGER` を引数付きシェルコマンドとして使い、未設定時だけ `less -R` を候補とする。空、`cat`、未設定で less がない場合、stdout が非 TTY の場合は直結。`NO_COLOR` と `TERM=dumb` を尊重する。`LESS` などの環境設定は上書きしない。任意のコマンド実行を許すため、未検証の `PAGER` では使わない。SGR の解釈は選択したページャに委ねる。

## 7. 実装時の合格条件

| 段階 | 試験 |
|---|---|
| Blood の入出力 | FILE と stdin、`--`、空入力、複数引数、TTY とパイプ、色指定の優先順位。無色時と上限超過時は子の起動 0 回 |
| 描画 | 全チャンク境界、CRLF、改行なし、ESC、C1、不正 UTF-8、1 MiB 前後で欠落・重複なし。SGR 除去後の一致 |
| TokenSource | 偽サーバーで UTF-16、結合文字、絵文字、legend 並べ替え、異常な配列、初期化エラー後の成功応答、通知連続、送信の一時停止、shutdown 無応答、exit 後停止、巨大フレーム、途中切断を再現。失敗時も本文を保持。終了猶予の超過で abort に進み子を回収 |
| 結合 | [検証ケース](verification/probe.py) を Blood の出力で再確認する。通常の言語と Diff のどちらも didOpen は 1 回。読み込むプロファイルを固定し、未導入の言語で自動取得や外部サーバー起動なし |
| UNIX の合成 | 下流を早期終了して BrokenPipe を確認。偽ページャで起動元・引数・終了値を検査し、本体のページャ起動 0 回を確認 |

[実測と再現方法](verification/RESULTS.md) · [敵対的レビュー記録](REVIEW.md)
