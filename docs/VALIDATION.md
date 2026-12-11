# Validation

[English](#english) · [日本語](#japanese) · [中文](#chinese)

<a id="english"></a>

The initial checks ran on 7 December 2026, on macOS arm64. Numerical checks used Python 3.14.4, NumPy 2.4.4, Astropy 8.0.2, SciPy 1.17.1, Pillow 12.2.0, astropy-healpix 2.0.1 and Requests 2.33.1. Standard-library checks also ran under Python 3.15. All checks reused existing local environments.

## Core and numerical checks

```sh
python3 -B -m unittest discover -s tests -p test_core.py -v

# Optional sampler build, followed by the complete test suite.
python3 -B scripts/build_sampler.py
python3 -B -m unittest discover -s tests -v
```

The initial core suite passed 6 tests covering unit interpretation, recipe identity/revision, normalization, hashes, configured paths, source parsing and disabled service entry points. The full suite at that time passed 14 tests after the C sampler build. Without a local build, sampler cases are skipped.

Numerical cases cover orientation/invertibility, conservative projective bounds and pole rejection, schema serialization, signed FITS statistics and source preservation. Sampler cases cover byte order, negative values, partial support, malformed masks and nonfinite donors. The compiler uses warnings as errors, disables fast math and disables floating-point contraction.

The FITS fixture is a generated 2-by-3 float32 image with samples from -0.25 to 1.5. Sampler inputs are 16-by-16 synthetic arrays. Generated artifacts go under ignored `.local/`. These cases exercise numerical behavior on those inputs; full-field stellar geometry and photometric accuracy require their own image checks.

## Module imports

```sh
python3 -B scripts/audit_imports.py
```

The audit imported 110 modules with zero failures and unchanged repository hashes. It loads scientific dependencies first, then blocks subprocess creation and socket connect/bind during project-module imports. Processing functions are left for their dedicated tests.

The initial audit found import-time process inspection in operation-manager construction. Moving that construction into an explicit function, and removing import-time run-directory creation, allowed the final audit to pass.

## Historical interface

The initial browser check opened `historical_ui/index.html` from disk in headless Chrome at 1440 by 1100 pixels. It used a separate profile with background networking disabled. The rendered page showed the offline notice, sidebar, material inputs and review panel, with processing controls disabled and zero active historical application scripts. The screenshot was visually inspected. Screenshot, DOM and browser logs are held with the preparation records.

That browser result applies to the initial page. Later wording changes receive source/DOM checks unless a new rendered check is recorded. The page's content policy blocks connections and external resources.

## Local catalogs and WCS inputs

The 8 December local-catalog changes passed 8 tests, the 4 numerical cases and the 110-module import audit. Cases cover missing directories/chunks, format and digest rejection, fresh copies with unchanged sources, periodic HEALPix coverage, changed or missing local reference files, incompatible headers and local-text solver selection. Resource admission and installed-source dependencies are mocked in the synthetic catalog/renderer cases.

The HEALPix safety radius, cone selection, FITS WCS cone conversion, chunk naming and coverage-readiness functions retained their before/after ASTs. ImageSolver's local-text choice was checked against installed version 6.3.1 source.

```sh
python -B -m unittest discover -s tests -p 'test_local*.py' -v
```

The complete local-input suite passed 15 cases. It checks that missing WCS stops before catalog/native calls, valid local WCS reaches the SPCC fit/receipt path using the local catalog, calibrated sequence inputs reach remapping, missing mosaic registration stops before admission, and L-anchor preparation reads local SIP WCS. The tests capture native commands and supply synthetic images/logs in place of actual Siril or PixInsight execution.

The source review removed data acquisition commands and endpoints. Recipe defaults and postprocess packets accept `verified_local`; local registration-sequence paths are explicit. Remaining source URLs identify software/documentation, the XISF namespace or loopback services. Local artifact export and incomplete-file rejection remain part of the implementation.

## Recipe editing

```sh
python -B -m unittest discover -s tests -p test_recipe_cli.py -v
```

The usage revision passed 5 CLI behavior cases: edit/save/plan with unchanged input; filtered resource fields and bounds; typo paths and invalid values rejected before saving; unchanged values preserving the revision; and duplicate assignments reported explicitly. The saved copy keeps the recipe ID and increments the revision once when settings change.

## Native workflow checks

Siril calibration/integration, PixInsight registration/finishing, GraXpert inference, the full SPCC fit, external XISF decoding and live service integration need compatible local installations and authorised input material. Follow [configuration](CONFIGURATION.md) before testing one of those workflows. Original native logs and adopted images remain with their original project. [Source review](SOURCE_REVIEW.md) records the configuration and sampler checks.

<a id="japanese"></a>

## 日本語

### 検証記録

初回検査は2026年12月7日、macOS arm64で実行しました。数値検査の環境はPython 3.14.4、NumPy 2.4.4、Astropy 8.0.2、SciPy 1.17.1、Pillow 12.2.0、astropy-healpix 2.0.1、Requests 2.33.1です。標準ライブラリーの検査はPython 3.15でも実行しました。すべて既存のローカル環境を使いました。

### コアと数値の検査

```sh
python3 -B -m unittest discover -s tests -p test_core.py -v

# Optional sampler build, followed by the complete test suite.
python3 -B scripts/build_sampler.py
python3 -B -m unittest discover -s tests -v
```

初回のコアテストは6件を通過しました。単位の解釈、レシピのIDとrevision、正規化、ハッシュ、設定パス、ソース解析、無効なサービス入口を確認しています。その時点の全テストはCサンプラーのビルド後に14件を通過しました。ローカルビルドがなければサンプラーのケースをスキップします。

数値ケースは向きと可逆性、保守的な射影境界と特異点の拒否、schemaのシリアライズ、有符号FITS統計、元入力の保持を確認します。サンプラーはバイト順、負値、部分的な有効範囲、不正マスク、参照する画素の非有限値を確認します。コンパイル時は警告をエラーにし、fast mathと浮動小数点演算の縮約を無効にします。

FITS入力例は−0.25〜1.5のサンプルを持つ生成済み2×3のfloat32画像です。サンプラーは16×16の人工配列を使います。生成物は無視対象の`.local/`へ保存します。これらは該当入力での数値動作の検査であり、画像全体の星の幾何や測光精度は別に画像で確認します。

### モジュールのインポート

```sh
python3 -B scripts/audit_imports.py
```

110モジュールを失敗なく読み込み、リポジトリのハッシュは変わりませんでした。科学計算の依存パッケージを先に読み、その後、プロジェクトのモジュールを読む間は子プロセスの作成とsocketのconnect/bindを禁止します。処理関数は専用のテストで確認します。

初回検査では、操作管理オブジェクトの構築時にプロセスを調べる動作がインポート時にも起きていました。その構築を明示的な関数へ移し、インポート時の実行ディレクトリ作成も除いて、最終検査を通過しました。

### 過去のインターフェース

初回ブラウザー検査は、ディスク上の`historical_ui/index.html`を1440×1100のヘッドレスChromeで開きました。独立プロファイルを使い、バックグラウンド通信を無効にしました。描画された画面にはオフライン通知、サイドバー、素材入力、確認パネルがあり、処理操作は無効、実行中の旧アプリケーションスクリプトはゼロでした。スクリーンショットを実際に確認しました。画像、DOM、ブラウザーログは整理時の記録に保管しています。

この結果は初回ページに対応します。その後の文章変更は、新たな描画確認の記録がない限りソースとDOMで確認します。ページのコンテンツポリシーは通信と外部リソースを遮断します。

### ローカルカタログとWCS入力

12月8日のローカルカタログ変更では8テスト、数値4ケース、110モジュールのインポート検査を通過しました。ディレクトリ・断片不足、形式・ダイジェストの拒否、元を変えない新規コピー、周期的HEALPix範囲、参照ファイルの変更・不足、非互換ヘッダー、ローカルテキスト解算の選択を確認しました。人工カタログ・生成器のケースでは、資源の実行許可判定とインストール済みソースへの依存を模擬しています。

HEALPixの安全半径、円錐選択、FITS WCSから円錐への変換、断片名、範囲の準備状態を調べる関数は、変更前後で抽象構文木が一致していることを確認しました。ImageSolverのローカルテキスト選択はインストール済み6.3.1のソースと照合しました。

```sh
python -B -m unittest discover -s tests -p 'test_local*.py' -v
```

ローカル入力の全テストは15ケースを通過しました。WCS不足がカタログ・ネイティブ呼出し前に止まること、有効なローカルWCSがローカルカタログを使うSPCCフィットと記録へ届くこと、較正済みシーケンスが再マッピングに進むこと、モザイク登録不足が実行許可判定前に止まること、L基準の準備がローカルSIP WCSを読むことを確認します。実際のSirilやPixInsightの代わりにコマンドを捕捉し、人工画像とログを与えています。

ソース確認ではデータ取得コマンドと接続先を除きました。既定レシピと後処理パケットは`verified_local`を受け付け、ローカル登録シーケンスを明示します。残るURLはソフトウェア・文書、XISF名前空間、ループバックサービスを示します。ローカル出力の書出しと不完全ファイルの拒否は実装に残しています。

### レシピ編集

```sh
python -B -m unittest discover -s tests -p test_recipe_cli.py -v
```

使い勝手の修正ではCLI動作5ケースを通過しました。入力を変えない編集・保存・計画、リソース項目の絞込みと境界、保存前の誤記パス・不正値の拒否、値が変わらない場合のrevision保持、重複代入の明示エラーです。保存コピーはIDを保持し、設定が変わる場合だけrevisionを一度増やします。

### ネイティブ処理の検査

Siril較正・スタッキング、PixInsight位置合わせ・仕上げ、GraXpert推論、完全なSPCCフィット、外部XISFデコード、動的サービス連携には互換性のあるローカルアプリケーションと利用許可のある入力素材が必要です。試す前に[設定](CONFIGURATION.md)を確認してください。元のネイティブログと採用画像は元プロジェクトにあります。[ソース確認](SOURCE_REVIEW.md)に設定とサンプラーの検査を記録しています。

<a id="chinese"></a>

## 中文

### 验证记录

初次检查于2026年12月7日在macOS arm64执行。数值环境为Python 3.14.4、NumPy 2.4.4、Astropy 8.0.2、SciPy 1.17.1、Pillow 12.2.0、astropy-healpix 2.0.1、Requests 2.33.1。标准库检查也在Python 3.15中运行。全部复用既有本地环境。

### 核心和数值检查

```sh
python3 -B -m unittest discover -s tests -p test_core.py -v

# Optional sampler build, followed by the complete test suite.
python3 -B scripts/build_sampler.py
python3 -B -m unittest discover -s tests -v
```

初次核心测试通过6项，覆盖单位解释、配置ID/修订号、归一化、哈希、配置路径、源码解析及已禁用服务入口。当时完整套件在C采样核编译后通过14项；未本地编译时，采样用例会跳过。

数值用例覆盖方向/可逆性、保守投影边界及极点拒绝、schema序列化、有符号FITS统计和源文件保持。采样用例覆盖字节序、负值、部分支持、错误掩码、非有限源像素。编译器把警告当错误，关闭fast math和浮点运算收缩。

FITS输入是生成的2×3 float32图像，采样值从−0.25到1.5；采样核输入为16×16构造数组。生成文件位于被忽略的`.local/`。这些用例检查给定输入上的数值行为；全场恒星几何和测光精度需要各自图像检查。

### 模块导入

```sh
python3 -B scripts/audit_imports.py
```

审计导入110个模块、零失败，仓库哈希不变。先加载科学计算依赖，再在项目模块导入期间阻止创建子进程及socket connect/bind。处理函数交专门测试检查。

初次审计发现，构建操作管理器时会在导入阶段检查进程。将构建移入显式函数，并去掉导入时创建运行目录后，最终检查通过。

### 历史界面

初次浏览器检查用独立配置、关闭后台联网的无头Chrome，从磁盘打开`historical_ui/index.html`，分辨率1440×1100。实际页面显示离线提示、侧栏、素材输入和检查面板，处理控件禁用，没有活跃的历史应用脚本。已查看截图，截图、DOM和浏览器日志保留在整理记录中。

该浏览器结果对应初次页面。后续措辞修改以源码/DOM检查为准，除非另有新渲染检查记录。页面内容策略阻止连接及外部资源。

### 本地星表与WCS输入

12月8日本地星表修改通过8项测试、4个数值用例和110模块导入审计。覆盖目录/分块缺失、格式和摘要拒绝、新副本不改源、周期HEALPix覆盖、参考文件变化或丢失、不兼容文件头、本地文本解算选择。构造星表/生成器用例模拟资源准入和已安装源码依赖。

HEALPix安全半径、锥选、FITS WCS锥转换、分块名称及覆盖就绪函数的抽象语法树在修改前后保持一致。ImageSolver本地文本选项与已安装6.3.1源码核对。

```sh
python -B -m unittest discover -s tests -p 'test_local*.py' -v
```

完整本地输入套件通过15个用例，检查缺WCS在星表/原生命令前停止、有效本地WCS进入本地星表SPCC拟合及记录、已校准序列进入重映射、缺拼接配准在准入前停止，以及L锚准备读取本地SIP WCS。测试捕捉原生命令，用构造图像/日志代替真实Siril或PixInsight运行。

源码审查移除数据获取命令和入口。配置默认值及后处理输入包接受`verified_local`，配准序列路径明确由本地提供。保留URL指向软件/文档、XISF命名空间或回环服务。本地产物导出和不完整文件拒绝仍属于实现。

### 配置编辑

```sh
python -B -m unittest discover -s tests -p test_recipe_cli.py -v
```

使用体验修订通过5个命令行行为用例：编辑/保存/计划而输入不变；资源字段筛选与范围；拼错路径或无效值在保存前被拒；相同值保持修订号；重复赋值明确报错。保存副本保持配置ID，设置有变化时修订号仅增加一次。

### 原生流程检查

Siril校准/叠加、PixInsight配准/后期、GraXpert推理、完整SPCC拟合、外部XISF解码和实际服务联动需要兼容本地安装与授权输入。测试这些流程前先看[配置说明](CONFIGURATION.md)。原生执行日志和已采用图片保留在原项目。[源码审查](SOURCE_REVIEW.md)记录配置与采样核检查。
