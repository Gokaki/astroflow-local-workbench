# AstroFlow Local Workbench

[English](#english) · [日本語](#japanese) · [中文](#chinese)

<a id="english"></a>

I wanted a repeatable way to turn telescope images into pictures with the structure and colour I had in mind. AstroFlow connects calibration, frame selection, alignment and grouped stacking with multi-band composition, colour calibration, stretching and image review in a local automated workflow.

I set the processing goals and image treatment, and design the sequence of steps and the controls for choosing inputs and settings. I compare pictures and relevant measurements before accepting a result or directing revisions. AI helps me research methods, write and check code, and carry out repeated steps using Siril, PixInsight and GraXpert. Work starts from each data set's available materials and processing history, including raw exposures and existing integrated images. I have been developing this workflow software since September 2026.

The earlier local HTML workbench let me select inputs and parameters, launch supported native workflows, review results and continue processing. Development now aims to make this workflow easier to control through the interface.

This repository shares the processing implementation, recipe tools and a [historical interface](historical_ui/index.html) with execution controls disabled. Follow the [configuration guide](docs/CONFIGURATION.md) for native-tool requirements. Saved images and processing choices from the same photographic project are in the related [astrophotography processing study](https://github.com/Gokaki/astrophotography-processing-study).

## Start with a recipe

From the repository root, using Python 3:

```sh
python3 -B scripts/inspect_recipe.py tests/fixtures/synthetic_hoo_recipe.json --summary
```

The summary shows the H/O channels, selected image count, CPU and memory settings, and input warnings. The supplied recipe has empty image selections and unknown signal linearity. Use it to explore settings; select actual images and check their processing history before preparing a job.

List the resource controls and their allowed values:

```sh
python3 -B scripts/inspect_recipe.py tests/fixtures/synthetic_hoo_recipe.json --summary --fields resources
```

Change the thread ceiling and interpolation, review the changes and plan, then save a new recipe:

```sh
python3 -B scripts/inspect_recipe.py tests/fixtures/synthetic_hoo_recipe.json \
  --set resources.threads=2 --set 'registration.interpolation="linear"' \
  --summary --plan --output .local/recipes/linear-two-threads.json
```

`--set` accepts the paths listed by `--fields` and JSON values: numbers, `true`, `false`, `null`, or quoted strings. Edits pass through the existing recipe validator. A changed recipe keeps its identity and increments its revision once. The output must be a new path; the input stays unchanged. Omit `--output` to review edits before saving.

`resources.threads` limits native CPU threads; `null` leaves the choice automatic. `resources.siril_memory_ratio` sets Siril's memory ceiling as a fraction of free memory. The summary reports logical CPUs and flags a higher thread setting. Actual memory use depends on image size, processing stage and the native tool. See [configuration](docs/CONFIGURATION.md) before running a native workflow.

## Follow the processing code

Recipes store the settings separately from execution. Header-derived frame roles take precedence over filename hints, and configurable aliases let an existing archive keep its names. Fresh output directories, file hashes and receipts connect a result to its inputs.

```mermaid
flowchart LR
  I[Local image paths] --> H[Headers and material roles]
  R[Recipe settings] --> V[Validation and plan]
  H --> V
  V --> N[Configured native tools]
  N --> O[New outputs and receipts]
  O --> C[Compare and review results]
  T[Synthetic fixtures] --> Q[Recipe and numerical checks]
```

Read the [module guide](docs/architecture.md) for entry functions and intermediate outputs.

| Task | Implementation | Included check |
| --- | --- | --- |
| Identify material and interpret calibration units | [catalog.py](app/catalog.py), [calibration_units.py](app/calibration_units.py) | Header roles, ambiguous units and malformed scale declarations |
| Edit and validate processing settings | [schema.py](app/schema.py), [recipe CLI](scripts/inspect_recipe.py) | Recipe identity, revisions, parameter bounds and saved copies |
| Track input identity and processing results | [engine.py](app/engine.py), [provenance.py](app/provenance.py), [native_ownership.py](app/native_ownership.py) | Unchanged synthetic FITS hashes, statistics and process ownership rules |
| Register and combine images with valid support | Geometry, mosaic and radiometry modules; [analytic_sampler.py](app/analytic_sampler.py) wraps the project C Lanczos4 kernel | Orientation, projective poles, byte order, signed samples and invalid masks |
| Coordinate astronomy applications | Siril, PixInsight and GraXpert adapters; [resources.py](app/resources.py) serializes heavy stages | Module imports with subprocess and socket operations blocked |

## Run the checks

The core and recipe CLI tests use the Python standard library:

```sh
python3 -B -m unittest discover -s tests -p test_core.py -v
python3 -B -m unittest discover -s tests -p test_recipe_cli.py -v
```

For numerical checks, use an environment with [requirements-numerics.txt](requirements-numerics.txt). Tested dependency versions and recorded results are in [validation](docs/VALIDATION.md).

```sh
# Optional C sampler build with your local compiler.
python3 -B scripts/build_sampler.py

# Synthetic numerical, FITS and sampler checks.
python3 -B -m unittest discover -s tests -v

# Check imports while blocking subprocesses and sockets.
python3 -B scripts/audit_imports.py
```

Generated test files and compiler outputs go under ignored `.local/`. The initial checks passed 14 tests and imported 110 modules. Later local-catalog, WCS and recipe checks are recorded separately in [validation](docs/VALIDATION.md) and [source review](docs/SOURCE_REVIEW.md).

## Local inputs and native processing

SPCC requires an already-solved local FITS image with valid celestial WCS and verified local XP catalog chunks. Shared-panel astrometry requires explicit local reference catalogs. Sequence remapping requires calibrated SIP WCS images and matching local registration records. The [local input contract](docs/CONFIGURATION.md#already-local-catalog-inputs) describes each format and missing-input error.

Native workflows require compatible Siril, PixInsight or GraXpert installations, any licensed extensions used, local models/catalogs and the recorded dependency identities. Full native processing and live interface/backend integration remain to be tested for this edition. The historical server and launcher entry points are disabled; [interface notes](docs/HISTORICAL_UI.md) explain the offline view. The XISF reader requires its pinned external backend.

## Project work and files

- `app/`: processing implementation, historical service code and path configuration.
- `app/native/lanczos4.c`: analytic sampling kernel.
- `historical_ui/`: historical HTML/CSS/JavaScript and offline navigation.
- `tests/`: synthetic inputs and behavior checks.
- `scripts/`: recipe editing, import checks and the optional kernel build.
- `docs/`: configuration, module guide and validation records.

Original source hashes and preparation records are kept separately. The project license remains to be selected. [Third-party notices](THIRD_PARTY.md) identify external software and its requirements.

<a id="japanese"></a>

## 日本語

### AstroFlow Local Workbench

望遠鏡で撮影した画像から、思い描いた構造や色を表現する天体写真を繰り返し仕上げたいと考えました。AstroFlowは、キャリブレーション、選別、位置合わせ、グループごとのスタッキングから、複数の波長帯の画像の合成、色較正、ストレッチ、画像の確認までをつなぐ、ローカルの自動処理ワークフローです。

私は処理の目標と画像の見せ方を考え、処理の手順や、素材・設定を選ぶ操作を設計します。画像と必要な測定結果を比較して、結果の採用や修正を判断します。AIは、手法の調査、コードの作成・確認、Siril・PixInsight・GraXpertを使う反復作業に活用しています。各データの素材と処理履歴に応じて、未処理の露光画像や既存のスタッキング画像から作業を始めます。この処理ソフトウェアを2026年9月から開発しています。

以前のローカルHTMLワークベンチでは、素材とパラメーターの選択、対応するネイティブ処理の実行、結果の確認、続きの処理を行えました。現在は、このワークフローを画面からさらに操作しやすくすることを目指しています。

このリポジトリには処理の実装、レシピ用ツール、実行操作を無効にした[過去の画面](historical_ui/index.html)を収録しています。ネイティブツールの必要条件は[設定ガイド](docs/CONFIGURATION.md#japanese)を参照してください。同じ天体写真プロジェクトの保存画像と処理上の選択は、関連する[天体写真処理例](https://github.com/Gokaki/astrophotography-processing-study#japanese)で紹介しています。

### レシピから始める

リポジトリのルートからPython 3で実行します。

```sh
python3 -B scripts/inspect_recipe.py tests/fixtures/synthetic_hoo_recipe.json --summary
```

概要にはH/Oチャンネル、選択画像数、CPU・メモリー設定、入力の警告を表示します。付属レシピの画像選択は空で、信号の線形性も不明です。設定を調べる例として使い、ジョブの準備前に実画像を選び、処理履歴を確認してください。

リソース設定と許可される値を表示します。

```sh
python3 -B scripts/inspect_recipe.py tests/fixtures/synthetic_hoo_recipe.json --summary --fields resources
```

スレッド上限と補間を変更し、変更内容と計画を確認して、新しいレシピに保存します。

```sh
python3 -B scripts/inspect_recipe.py tests/fixtures/synthetic_hoo_recipe.json \
  --set resources.threads=2 --set 'registration.interpolation="linear"' \
  --summary --plan --output .local/recipes/linear-two-threads.json
```

`--set`には`--fields`に表示されるパスとJSON値を指定します。値は数値、`true`、`false`、`null`、または引用符付き文字列です。変更後も既存のレシピ検証を通ります。設定が変わったレシピは同じIDを保持し、revisionを一度だけ増やします。出力先は新しいパスが必要で、元入力は変更しません。保存前に確認する場合は`--output`を省きます。

`resources.threads`はネイティブアプリケーションのCPUスレッド上限で、`null`なら自動です。`resources.siril_memory_ratio`は空きメモリーに対するSirilの上限比率です。概要は論理CPU数を表示し、それより多いスレッド設定に警告します。実使用メモリーは画像サイズ、処理段階、ネイティブツールによります。実行前に[設定](docs/CONFIGURATION.md)を確認してください。

### 処理コードを読む

レシピは設定を実行と分けて保存します。画像ヘッダーから得た役割はファイル名の推測より優先され、設定可能な別名で既存アーカイブの名前をそのまま使えます。新しい出力先、ファイルハッシュ、実行記録で結果と入力を対応付けます。

```mermaid
flowchart LR
  I[ローカル画像のパス] --> H[ヘッダーと素材の役割]
  R[レシピ設定] --> V[検証と計画]
  H --> V
  V --> N[設定済みのネイティブツール]
  N --> O[新しい出力と実行記録]
  O --> C[結果を比較して確認]
  T[人工入力] --> Q[レシピと数値の検査]
```

入口関数と中間出力は[モジュール案内](docs/architecture.md)に示しています。

| 作業 | 実装 | 収録する検査 |
| --- | --- | --- |
| 素材の識別と較正単位の解釈 | [catalog.py](app/catalog.py)、[calibration_units.py](app/calibration_units.py) | ヘッダーの役割、曖昧な単位、不正なスケール宣言 |
| 処理設定の編集と検証 | [schema.py](app/schema.py)、[レシピCLI](scripts/inspect_recipe.py) | ID、revision、パラメーター範囲、保存コピー |
| 入力と結果の対応の記録 | [engine.py](app/engine.py)、[provenance.py](app/provenance.py)、[native_ownership.py](app/native_ownership.py) | 人工FITSのハッシュ保持、統計、プロセスの管理規則 |
| 有効範囲を保つ位置合わせと合成 | 幾何・モザイク・放射測定モジュール。[analytic_sampler.py](app/analytic_sampler.py)はプロジェクトのC製Lanczos4カーネルを呼ぶ | 向き、射影の特異点、バイト順、符号付きサンプル、不正マスク |
| 天文アプリケーションの調整 | Siril、PixInsight、GraXpertアダプター。[resources.py](app/resources.py)は重い処理を順次実行させる | subprocessとsocketを禁止したモジュール読込み |

### 検査を実行する

コアとレシピCLIのテストはPython標準ライブラリーを使います。

```sh
python3 -B -m unittest discover -s tests -p test_core.py -v
python3 -B -m unittest discover -s tests -p test_recipe_cli.py -v
```

数値検査には[requirements-numerics.txt](requirements-numerics.txt)を備えた環境を使います。確認済み依存版と実行結果は[検証記録](docs/VALIDATION.md)にあります。

```sh
# Optional C sampler build with your local compiler.
python3 -B scripts/build_sampler.py

# Synthetic numerical, FITS and sampler checks.
python3 -B -m unittest discover -s tests -v

# Check imports while blocking subprocesses and sockets.
python3 -B scripts/audit_imports.py
```

生成したテストファイルとコンパイル出力は無視対象の`.local/`に置きます。初回検査では14テストを通過し、110モジュールを読み込みました。その後のローカルカタログ、WCS、レシピの検査は[検証記録](docs/VALIDATION.md)と[ソース確認](docs/SOURCE_REVIEW.md)に分けて記録しています。

### ローカル入力とネイティブ処理

SPCCには、有効な天球WCSがあり、天球座標の解が得られたローカルFITS画像と、検証済みローカルXPカタログ断片が必要です。共有パネルの位置解析には明示的なローカル参照カタログ、シーケンスの再マッピングには較正済みSIP WCS画像と対応するローカル登録記録が必要です。[ローカル入力の仕様](docs/CONFIGURATION.md#already-local-catalog-inputs)に形式と不足時のエラーを示しています。

ネイティブ処理には互換性のあるSiril、PixInsightまたはGraXpert、使用する拡張のライセンス、ローカルモデル・カタログ、記録された依存ファイルの識別情報が必要です。この版の全ネイティブ処理と動的な画面・バックエンド連携は、今後の実行検査が必要です。過去のサーバーとランチャーの入口は無効です。[画面の説明](docs/HISTORICAL_UI.md)にオフライン表示を説明しています。XISF読取りには版を固定した外部バックエンドが必要です。

### 本人の作業とファイル

- `app/`：処理実装、過去のサービスコード、パス設定。
- `app/native/lanczos4.c`：解析的サンプリングカーネル。
- `historical_ui/`：過去のHTML/CSS/JavaScriptとオフライン画面移動。
- `tests/`：人工入力と動作検査。
- `scripts/`：レシピ編集、読込み検査、任意のカーネルビルド。
- `docs/`：設定、モジュール案内、検証記録。

元ソースのハッシュと整理時の記録は別に保管しています。プロジェクト自身のライセンスは未選定です。[第三者ソフトウェアの表記](THIRD_PARTY.md)に外部ソフトウェアと必要条件を示しています。

<a id="chinese"></a>

## 中文

### AstroFlow本地工作台

我希望能反复把望远镜拍摄的图像处理成符合自己结构与色彩设想的天体照片。AstroFlow把校准、选片、配准和分组叠加，与多波段合成、颜色校准、拉伸及图像检查接成一套本地自动化处理流程。

我确定处理目标和图像的呈现方式，设计处理步骤，以及选择素材和设置的操作。我比较照片及相关测量，再决定采用还是要求修改。AI帮助我调查方法、编写和检查代码，并使用Siril、PixInsight和GraXpert执行重复步骤。每批数据按实际素材和已有处理历史，从原始曝光或已有积分图开始接续。我自2026年9月起开发这套处理软件。

此前的本地HTML工作台已经可以选择素材和参数、启动支持的原生处理、查看结果并继续处理。目前的方向是让这套流程更容易通过界面操作。

本仓库收录处理实现、配置工具及已禁用执行操作的[历史界面](historical_ui/index.html)。原生工具所需环境见[配置说明](docs/CONFIGURATION.md#chinese)。同一天体摄影项目保存的图片与处理选择见相关[天体摄影处理研究](https://github.com/Gokaki/astrophotography-processing-study#chinese)。

### 从处理配置开始

在仓库根目录使用Python 3运行：

```sh
python3 -B scripts/inspect_recipe.py tests/fixtures/synthetic_hoo_recipe.json --summary
```

摘要显示H/O通道、所选图像数量、CPU与内存设置、输入警告。示例配置未选择图像，信号线性状态未知。可用来探索设置；准备实际任务前，应选择真实图像并检查其处理历史。

列出资源控制字段及允许值：

```sh
python3 -B scripts/inspect_recipe.py tests/fixtures/synthetic_hoo_recipe.json --summary --fields resources
```

修改线程上限和插值方式，查看变化与计划，再保存新配置：

```sh
python3 -B scripts/inspect_recipe.py tests/fixtures/synthetic_hoo_recipe.json \
  --set resources.threads=2 --set 'registration.interpolation="linear"' \
  --summary --plan --output .local/recipes/linear-two-threads.json
```

`--set`接收`--fields`列出的路径和JSON值，包括数字、`true`、`false`、`null`或带引号的字符串。修改通过现有配置验证器检查。发生变化的配置保持原ID，修订号只增加一次。输出必须用新路径，输入保持不变；省略`--output`即可在保存前查看修改。

`resources.threads`限制原生程序的CPU线程，`null`表示自动选择。`resources.siril_memory_ratio`以空闲内存的比例设置Siril内存上限。摘要报告逻辑CPU数量，并标出高于此数的线程设置。实际内存用量取决于图像尺寸、处理阶段和原生工具。运行原生流程前先看[配置说明](docs/CONFIGURATION.md)。

### 阅读处理代码

配置把设置与执行分开保存。文件头确定的图像角色优先于文件名提示，可配置别名让已有档案保留原名称。新输出目录、文件哈希和执行记录将结果与输入联系起来。

```mermaid
flowchart LR
  I[本地图像路径] --> H[文件头和素材角色]
  R[处理配置] --> V[验证与计划]
  H --> V
  V --> N[已配置的原生工具]
  N --> O[新输出和执行记录]
  O --> C[比较和检查结果]
  T[构造输入] --> Q[配置与数值检查]
```

入口函数和中间输出见[模块说明](docs/architecture.md)。

| 工作 | 实现 | 收录的检查 |
| --- | --- | --- |
| 识别素材、解释校准单位 | [catalog.py](app/catalog.py)、[calibration_units.py](app/calibration_units.py) | 文件头角色、歧义单位和错误缩放声明 |
| 编辑和验证处理设置 | [schema.py](app/schema.py)、[配置命令行](scripts/inspect_recipe.py) | 配置ID、修订号、参数边界和保存副本 |
| 追踪输入及处理结果 | [engine.py](app/engine.py)、[provenance.py](app/provenance.py)、[native_ownership.py](app/native_ownership.py) | 构造FITS哈希保持、统计和进程归属规则 |
| 在有效区域中配准和合成图像 | 几何、拼接、辐射测量模块；[analytic_sampler.py](app/analytic_sampler.py)调用项目C语言Lanczos4核 | 方向、投影极点、字节序、有符号采样和无效掩码 |
| 协调天文软件 | Siril、PixInsight、GraXpert适配器；[resources.py](app/resources.py)使重计算阶段串行执行 | 阻止子进程和套接字操作后的模块导入 |

### 运行检查

核心与配置命令行测试使用Python标准库：

```sh
python3 -B -m unittest discover -s tests -p test_core.py -v
python3 -B -m unittest discover -s tests -p test_recipe_cli.py -v
```

数值检查使用具备[requirements-numerics.txt](requirements-numerics.txt)依赖的环境。测试过的版本和实际结果见[验证说明](docs/VALIDATION.md)。

```sh
# Optional C sampler build with your local compiler.
python3 -B scripts/build_sampler.py

# Synthetic numerical, FITS and sampler checks.
python3 -B -m unittest discover -s tests -v

# Check imports while blocking subprocesses and sockets.
python3 -B scripts/audit_imports.py
```

生成的测试文件与编译结果位于被Git忽略的`.local/`。初次检查通过14项测试并导入110个模块。后续本地星表、WCS和配置检查另记于[验证说明](docs/VALIDATION.md)和[源码审查](docs/SOURCE_REVIEW.md)。

### 本地输入与原生处理

SPCC要求已经解算、带有效天球WCS的本地FITS图像，以及经过验证的本地XP星表分块。共享面板天体测量要求明确的本地参考星表；序列重映射要求已校准的SIP WCS图像和匹配的本地配准记录。[本地输入要求](docs/CONFIGURATION.md#already-local-catalog-inputs)说明各格式与缺输入报错。

原生流程要求兼容的Siril、PixInsight或GraXpert，以及所用扩展的许可、本地模型和星表、记录的依赖身份信息。本版完整原生处理与实际界面/后端联动仍待测试。历史服务器和启动器入口已禁用；[界面说明](docs/HISTORICAL_UI.md)介绍离线视图。XISF读取器需要固定版本的外部后端。

### 项目工作与文件

- `app/`：处理实现、历史服务代码与路径配置。
- `app/native/lanczos4.c`：解析采样核。
- `historical_ui/`：历史HTML/CSS/JavaScript及离线导航。
- `tests/`：构造输入和行为检查。
- `scripts/`：配置编辑、导入检查和可选采样核编译。
- `docs/`：配置、模块说明和验证记录。

原始源码哈希与整理记录单独保留。项目自身的许可证尚未选定。[第三方说明](THIRD_PARTY.md)列出外部软件和必要条件。
