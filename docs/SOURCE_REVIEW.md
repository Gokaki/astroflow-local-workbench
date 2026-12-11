# Source review

[English](#english) · [日本語](#japanese) · [中文](#chinese)

<a id="english"></a>

This review covers path checks and their callers, the C sampler and ctypes bridge, build flags, historical token handling and native profile configuration. The targeted test commands and results appear below; the initial numerical and browser results are in [validation](VALIDATION.md).

## Path conversion and input checks

The bodies of `engine.validate`, `engine.metadata_match`, `catalog.image_header` and `pixinsight_adapter._safe_output` retain the original syntax-tree semantics. In particular, input paths are resolved before allowed-root checks, current headers still determine processing eligibility, and output paths are resolved before archive protection. `catalog.describe` now delegates filename-role hints to the externally configurable helper described below; recognized header roles still take precedence.

The review corrected these export issues:

- An absent retained-registry environment variable previously reduced native admission to the production runs directory. Native and archive admission now both require explicit retained registries and retain missing-directory and live/unknown-owner blocking. Relative registry paths resolve against the checkout. The server's duplicate installation-specific registry list was removed.
- Empty environment paths previously resolved to the checkout directory. They now raise an error. Generated vendor include roots reject control characters, quotes and backslashes; the expected vendor content hashes remain unchanged.
- The translated default image subtree was fixed in the source. `ASTROFLOW_DISCOVERY_ROOT` now selects an existing subtree without renaming files; explicit scan roots still take precedence.
- Separating the writable workspace from the checkout left historical source lookups pointing at workspace `app/` paths. The geometry dependency filter and inspection sampler-receipt lookup now use their actual source directory. The historical static route uses `historical_ui/` and includes the offline adapter. The server main entry point remains disabled.
- The configurable PixInsight settings file could differ from the profile used by the retained `--new=1` launch command. Profile inspection now rejects a different path before reading it. The required macOS instance001 location is documented in [CONFIGURATION.md](CONFIGURATION.md).

The disabled launcher expects the historical environment and server to be colocated. Use its source to inspect that startup sequence; configure and test a native workflow through the requirements in [configuration](CONFIGURATION.md).

## C sampler and compilation

`app/native/lanczos4.c` and `app/analytic_sampler.py` are byte-identical to the original files. The ctypes signature matches the C function's 13 arguments and integer return type, including buffer sizes, height/width, byte-order flag and failure-index pointer. The bridge validates contiguous float32 source arrays, same-shape uint8 masks, flat native float64 coordinates and caller-supplied chunk row count.

The C implementation checks the full 8-by-8 support kernel, rejects malformed visited masks and nonfinite supported donors, preserves finite signed samples and reports overflow. On error, the caller must discard the entire chunk. The implementation uses stack buffers and no heap allocation; it performs no clipping, WCS work or threading.

The build script uses C99, `-O3`, `-fno-fast-math`, `-ffp-contract=off` and warnings as errors. It selects the platform library switch, adds `-fPIC` and `-lm`, and uses the local compiler selected by `CC`. The numerical source and build flags were unchanged in this review; the original compilation result is recorded in [validation](VALIDATION.md). The kernel's source header describes its numerical behavior and the limits of comparison with Siril/OpenCV.

## Paths, identity and tokens

The historical server creates its CSRF token at runtime with `secrets.token_urlsafe(32)`. Its JavaScript reads the bootstrap token and sends it in a request header. The source review found no stored token, owner home/volume path or email address. The offline page loads its navigation adapter in place of the service JavaScript.

Profile inspection checks only whether the named email/license configuration fields are populated and returns booleans; the source includes field names, not credential values. Runtime paths and file hashes in future local receipts remain local configuration/output data. Original locations and export diffs are held in the separate private preparation records.

## Targeted verification

```sh
python3 -B -m unittest discover -s tests -p test_source_review.py -v
```

Result: 10 passed. Cases cover blank/control-character configuration, unsafe include delimiters, relative/invalid registry lists, missing registry configuration, unknown owners, archive admission, symlink input/output boundaries, discovery overrides, source-directory geometry filtering and mismatched profile rejection. Registry/process inspection and settings parsing are mocked in the relevant cases; no native application is launched. Path-admission cases use small synthetic files in `.local/source-review`.

Use [VALIDATION.md](VALIDATION.md) to select numerical and kernel checks, and [CONFIGURATION.md](CONFIGURATION.md) to prepare the native tools and input records.


## External discovery aliases

The final language review moved two legacy local-language filename hints from encoded source strings to external JSON configuration. The candidate keeps English defaults and accepts archive-specific labels through `ASTROFLOW_DISCOVERY_ALIASES`. Header-derived frame roles still win. Eight focused cases check precedence within and across evidence levels, broad parent exclusions, exact aliases, conflicting assignments, duplicate JSON keys and malformed settings; the existing numerical/FITS checks are recorded separately.

<a id="japanese"></a>

## 日本語

### ソースの確認

対象はパス検査とその呼出し元、Cサンプラーとctypes接続、ビルドフラグ、過去のトークン処理、ネイティブプロファイル設定です。対象テストと結果は以下に、初回の数値・ブラウザー検査は[検証記録](VALIDATION.md)に示しています。

### パス変換と入力検査

`engine.validate`、`engine.metadata_match`、`catalog.image_header`、`pixinsight_adapter._safe_output`の関数本体は、元の構文木の意味を保持します。入力パスは許可ルートの検査前に解決し、現在のヘッダーが処理対象かどうかを決め、出力パスはアーカイブ保護の検査前に解決します。`catalog.describe`のファイル名による役割推測は、後述する外部設定可能な関数に委ねています。認識したヘッダーの役割は引き続き優先です。

ソースの切り出しで生じた以下の問題を修正しました。

- 保持対象の管理記録を指定する環境変数がないと、ネイティブ実行の許可判定が本番実行ディレクトリだけに縮小していました。現在はネイティブとアーカイブの両判定に管理記録の明示が必要で、不足ディレクトリ、稼働中・管理元不明のプロセスは引き続き拒否します。相対記録パスはチェックアウトから解決します。サーバー側の重複した設置固有リストは除きました。
- 空の環境パスがチェックアウト自身に解決されていました。現在はエラーです。生成するベンダーincludeのルートは制御文字、引用符、バックスラッシュを拒否し、期待するベンダー内容のハッシュは保持しています。
- 翻訳された既定の画像サブディレクトリがソースに固定されていました。現在は`ASTROFLOW_DISCOVERY_ROOT`で、ファイルを改名せず既存のサブツリーを選べます。明示した探索ルートは優先です。
- 書込み領域をチェックアウトと分けた後も、過去のソース参照がworkspaceの`app/`を指していました。幾何の依存フィルターとサンプラー検査記録の参照は、現在の実ソースディレクトリを使います。過去の静的ルートは`historical_ui/`を使い、オフラインアダプターを含めます。サーバーの主入口は無効のままです。
- 設定可能なPixInsight設定ファイルが、引き継いだ`--new=1`起動コマンドで使うプロファイルと異なる場合がありました。現在は異なるパスなら読取り前に拒否します。macOS instance001の必要な位置は[CONFIGURATION.md](CONFIGURATION.md)に示しています。

無効化したランチャーは過去の環境とサーバーが同じ場所にあることを想定します。その起動順はソースで確認し、ネイティブ処理は[設定](CONFIGURATION.md)の要件に従って構成・検査してください。

### Cサンプラーとコンパイル

`app/native/lanczos4.c`と`app/analytic_sampler.py`は元ファイルとバイト単位で同一です。ctypes宣言は、バッファーサイズ、高さ・幅、バイト順フラグ、失敗位置へのポインターを含むC関数の13引数と整数戻り値に対応します。接続側は連続したfloat32元配列、同形状のuint8マスク、平坦なネイティブfloat64座標、呼出し側のチャンク行数を検証します。

C実装は8×8の支持カーネル全体を調べ、参照した不正マスクや有効範囲内の非有限画素を拒否し、有限の符号付き値を保持し、オーバーフローを報告します。エラー時は呼出し側でチャンク全体を破棄する必要があります。スタックバッファーを使い、ヒープ割当てはなく、クリッピング、WCS処理、スレッド処理は行いません。

ビルドはC99、`-O3`、`-fno-fast-math`、`-ffp-contract=off`を使い、警告をエラーにします。プラットフォーム用ライブラリーフラグを選び、`-fPIC`と`-lm`を加え、`CC`で選んだローカルコンパイラーを使います。この確認では数値ソースとビルドフラグは変えていません。元のコンパイル結果は[検証記録](VALIDATION.md)にあり、カーネルのヘッダーでは数値動作とSiril/OpenCVとの比較範囲を説明しています。

### パス、識別情報、トークン

過去のサーバーは実行時に`secrets.token_urlsafe(32)`でCSRFトークンを作ります。JavaScriptは初期化トークンを読み、リクエストヘッダーで送ります。ソースの確認では、保存されたトークン、利用者のホーム・ボリュームのパス、メールアドレスはありませんでした。オフラインページはサービス用JavaScriptの代わりに画面移動アダプターを読みます。

プロファイル検査は指定したメール・ライセンス設定に値が入っているかだけを調べ、真偽値を返します。ソースにあるのは項目名で、認証情報の値ではありません。今後ローカルで作る実行記録のパスとハッシュはローカル設定・出力として扱います。元の場所と切り出し時の差分は、別の非公開整理記録に保管しています。

### 対象を絞った検証

```sh
python3 -B -m unittest discover -s tests -p test_source_review.py -v
```

10件を通過しました。空・制御文字の設定、危険なinclude区切り、相対・無効な管理記録リスト、管理記録の設定不足、管理元不明のプロセス、アーカイブの許可判定、シンボリックリンクの入力・出力境界、探索先の上書き、実ソースからの幾何依存の選別、プロファイル不一致の拒否を確認します。該当ケースでは管理記録・プロセス検査と設定解析を模擬し、ネイティブアプリケーションは起動しません。パス許可のケースは`.local/source-review`の小さな人工ファイルを使います。

数値とカーネルの検査は[VALIDATION.md](VALIDATION.md)、ネイティブツールと入力記録の準備は[CONFIGURATION.md](CONFIGURATION.md)を参照してください。

### 外部設定による探索別名

最終の言語確認で、過去のローカル言語によるファイル名の手掛かり2件を、エンコードしたソース文字列から外部JSON設定へ移しました。英語の既定値を保ち、`ASTROFLOW_DISCOVERY_ALIASES`でアーカイブ固有ラベルを受け付けます。ヘッダーの役割は優先です。対象を絞った8ケースで、各根拠内・根拠間の優先順位、広い親フォルダー除外、完全一致別名、矛盾指定、重複JSONキー、不正設定を確認しました。既存の数値・FITS検査は別に記録しています。

<a id="chinese"></a>

## 中文

### 源码审查

本次审查覆盖路径检查及调用方、C采样核与ctypes接口、编译选项、历史令牌处理和原生配置。针对性测试及结果见下文；初次的数值和浏览器结果见[验证说明](VALIDATION.md)。

### 路径转换和输入检查

`engine.validate`、`engine.metadata_match`、`catalog.image_header`和`pixinsight_adapter._safe_output`的函数体保留原抽象语法树语义。输入路径在允许根目录检查前解析；当前文件头仍决定处理资格；输出路径在档案保护前解析。`catalog.describe`把文件名角色提示交给下文的外部可配置辅助函数，已识别的文件头角色继续优先。

整理导出时修正了这些问题：

- 未设保留登记环境变量时，原生准入原先只剩生产运行目录。现在原生和档案准入都要求明确的保留登记，并继续阻止缺目录及运行中/归属未知进程。相对登记路径以仓库解析，删除了服务器中重复的安装专用登记列表。
- 空环境路径原先解析为仓库目录，现在报错。生成的厂商include根路径拒绝控制字符、引号和反斜杠，预期厂商内容哈希保持不变。
- 翻译后的默认图像子树原先写死在源码中。现在`ASTROFLOW_DISCOVERY_ROOT`可选择既有子树而不改名，明确扫描根目录仍优先。
- 可写workspace与仓库分离后，历史源码查找仍指向workspace的`app/`。几何依赖筛选和检查用采样核记录现在使用实际源码目录。历史静态路由使用`historical_ui/`并包含离线适配器，服务器主入口仍禁用。
- 可配置的PixInsight设置文件可能不同于保留的`--new=1`启动命令所用配置。现在配置检查在读取前拒绝不同路径。macOS instance001必需位置见[CONFIGURATION.md](CONFIGURATION.md)。

已禁用的启动器预期历史环境与服务器位于同处。可阅读源码了解启动顺序；原生流程按[配置说明](CONFIGURATION.md)的要求设置与测试。

### C采样核与编译

`app/native/lanczos4.c`和`app/analytic_sampler.py`与原文件逐字节相同。ctypes签名匹配C函数13个参数和整数返回值，包括缓冲大小、高宽、字节序标志和失败索引指针。接口验证连续float32源数组、同形uint8掩码、展平的原生float64坐标及调用方提供的块行数。

C实现检查完整8×8支持核，拒绝访问到的无效掩码值，并拒绝参与采样的源像素中的非有限值，保留有限有符号采样，并报告溢出。出错时调用方必须丢弃整块。实现使用栈缓冲区、没有堆分配，不执行裁值、WCS或线程操作。

编译脚本使用C99、`-O3`、`-fno-fast-math`、`-ffp-contract=off`，把警告当错误，选择平台库选项、加入`-fPIC`和`-lm`，使用`CC`指定的本地编译器。此次审查没有改变数值源码和编译选项，原编译结果记于[验证说明](VALIDATION.md)。源码头部说明核的数值行为及与Siril/OpenCV比较的范围。

### 路径、身份与令牌

历史服务器运行时用`secrets.token_urlsafe(32)`生成CSRF令牌，JavaScript读取初始化令牌并通过请求头发送。源码审查未发现存储的令牌、本人home/外卷路径或邮箱。离线页加载导航适配器，替代服务JavaScript。

配置检查只判断指定邮箱/许可证字段是否有值，返回布尔值；源码包含字段名，不含凭据值。今后本地执行记录中的运行路径和文件哈希保持为本地配置/输出数据。原位置与导出差异保留在单独的私密整理记录。

### 针对性验证

```sh
python3 -B -m unittest discover -s tests -p test_source_review.py -v
```

结果为10项通过。覆盖空/控制字符配置、不安全include分隔符、相对/无效登记列表、缺登记配置、未知归属、档案准入、符号链接输入输出边界、发现路径覆盖、源码目录几何筛选和配置不匹配拒绝。相关用例模拟登记/进程检查及设置解析，不启动原生应用。路径准入测试使用`.local/source-review`的小型构造文件。

通过[VALIDATION.md](VALIDATION.md)选择数值和核检查，通过[CONFIGURATION.md](CONFIGURATION.md)准备原生工具及输入记录。

### 外部发现别名

最终语言审查把两项旧本地语言文件名提示从编码源码字符串移到外部JSON配置。保留英文默认值，通过`ASTROFLOW_DISCOVERY_ALIASES`接受档案特定标签，文件头角色仍优先。八个针对性用例检查同层和跨层依据优先级、广泛父目录排除、精确别名、冲突赋值、重复JSON键及错误配置。既有数值/FITS检查另行记录。
