# Configuration

[English](#english) · [日本語](#japanese) · [中文](#chinese)

<a id="english"></a>

Set `ASTROFLOW_<NAME>` environment variables before importing backend modules. [workbench_config.py](../app/workbench_config.py) resolves relative paths against the checkout and reads them without creating directories. Empty paths and control characters are rejected. Vendor include paths also reject quotes and backslashes because they appear in generated include directives.

| Variable | Default relative to checkout | Purpose |
|---|---|---|
| `ASTROFLOW_WORKSPACE` | `.local` | Job outputs, diagnostics and historical receipt lookup |
| `ASTROFLOW_ARCHIVE` | `inputs` | Read-only input archive root |
| `ASTROFLOW_DISCOVERY_ROOT` | `<archive>/astrophotography` | Default discovery subtree; explicit `scan(roots)` takes precedence |
| `ASTROFLOW_SIRIL` | `unconfigured/siril-cli` | Siril CLI executable |
| `ASTROFLOW_SIRIL_CONFIG` | `unconfigured/siril.ini` | Explicit local Siril configuration |
| `ASTROFLOW_PIXINSIGHT` | `unconfigured/PixInsight` | PixInsight executable |
| `ASTROFLOW_PI_APPLICATION` | `unconfigured/PixInsight.app` | Historical macOS application reveal/open action |
| `ASTROFLOW_PI_PROFILE` | `unconfigured/pixinsight.settings` | Existing macOS instance001 profile; validated against the native launch slot before reading |
| `ASTROFLOW_PI_LIBRARY` | `unconfigured/pi-library` | Local PixInsight extension models |
| `ASTROFLOW_PI_ADP` | `unconfigured/pi-adp` | Local vendor astronomy-script source directory |
| `ASTROFLOW_PI_INCLUDE` | `unconfigured/pi-include` | Vendor script includes |
| `ASTROFLOW_GRAXPERT` | `unconfigured/GraXpert` | GraXpert executable |
| `ASTROFLOW_GRAXPERT_SUPPORT` | `unconfigured/application-support` | Parent of `GraXpert` or `graxpert` preferences/model folders |
| `ASTROFLOW_GX_MEAN_PYTHON` | `unconfigured/gx-mean-python` | Historical exact NumPy 1.24.3 reduction runtime |
| `ASTROFLOW_GX_MEAN_PACKAGES` | `unconfigured/gx-site-packages` | That runtime's package directory |
| `ASTROFLOW_SPECTRAL_CATALOG` | `unconfigured/spectral-catalog` | Local catalog installation |
| `ASTROFLOW_RETAINED_REGISTRIES` | Unconfigured | OS-path-separator-delimited ownership registries; required for native/archive admission |
| `CC` | `cc` | Optional C compiler command for the project sampler |

For local recipe work:

```sh
export ASTROFLOW_WORKSPACE=.local
export ASTROFLOW_ARCHIVE=inputs
python3 -B scripts/inspect_recipe.py tests/fixtures/synthetic_hoo_recipe.json
```

Set `ASTROFLOW_DISCOVERY_ROOT` to the image subtree you want to inspect. An explicit `scan(roots)` argument takes precedence. Native and archive operations also require the complete ownership-registry configuration; missing directories and live or unknown owners stop admission. Relative registry paths resolve against the checkout.

Use `ASTROFLOW_DISCOVERY_ALIASES` to recognize existing filename or folder labels. Recognized acquisition headers take precedence over filename hints. For example:

```sh
export ASTROFLOW_DISCOVERY_ALIASES='{"ignored_parent_names":["calibration-dark-flat-bias"],"roles":{"bias":["zero-counts"]}}'
```

The filename is checked before nearby parent names. At each level, English role words take precedence over configured aliases; aliases apply when no English role hint is found. Aliases match complete filenames or individual nearby parent names, ignoring case. Supported roles are `darkflat`, `bias`, `dark`, `flat` and `light`; contradictory aliases, duplicate JSON keys and malformed settings are rejected. When reading an older archive, supply its actual local labels through this setting.

## Configure native tools

Check each adapter's supported tool version, profile, source/model hashes and prior execution receipts before running it. Generated vendor includes use the configured directories, and a changed vendor hash stops execution. The RC extension route uses `--new=1`, so `ASTROFLOW_PI_PROFILE` must resolve to the current macOS account's `~/Library/PixInsight/core-001-pxi.settings`. Choose the actual launch profile; the default path is unconfigured.

GraXpert's retained reduction path requires its separate NumPy 1.24.3 runtime. The numerical tests use a newer environment. The XISF reader requires `xisf` 1.0.1 and the source SHA recorded in `native_xisf.py`. Install the appropriate local dependencies and models separately. The optional C build in `.local/native` supports sampler tests; native mosaic reuse additionally requires its original build receipt and identity checks under `app/native`. That receipt is kept outside this package. Archive extraction uses macOS `libarchive`; process ownership, Finder actions and resource locks also have operating-system-specific behavior.

## Already-local catalog inputs

Provide existing local XP catalog directories through `source_directories` or `ASTROFLOW_SPECTRAL_CATALOG`. [spectral_catalog.py](../app/spectral_catalog.py) checks the target's HEALPix coverage, pinned uncompressed hashes, binary headers, monotonic indexes and record lengths before creating a fresh output directory. It then copies and verifies the required chunks. Missing, incompatible or unresolved-checksum chunks raise `CatalogError`; supply a complete compatible local catalog to proceed. The recipe policy is `verified_local`.

For [shared_panel_astrometry.py](../app/shared_panel_astrometry.py), provide `local_catalogs.panel1` and `local_catalogs.panel2`, each with an absolute local `path` and complete `sha256`. Use CSV or TSV compatible with ImageSolver 6.3.1 `CustomCatalog`: `id,alpha,delta` and optional `magnitude` or supported auxiliary fields. Legacy `Name,RA,Dec` headers are accepted. Coordinates use degrees. Rendering verifies both files, and the generated script checks them again before selecting `CatalogMode.prototype.LocalText` and the panel's `databasePath`. Supply the original-image identities, same-grid evidence and solver hints required by the packet. The renderer reads installed vendor sources to check identity and retain their attribution.

Bring your own local images, catalogs, models, profiles, licenses and execution records. These remain outside the source package. The historical service entry points are disabled. The static page uses `connect-src 'none'` and loads the offline navigation adapter.


### Local WCS and sequence registration

Pass an existing local FITS image with finite data and a finite nonsingular celestial WCS to `Job.spcc(source)`. It derives catalog coverage from the header, verifies the local XP chunks, runs the selected SPCC response model and saves the coefficient/statistics receipt. Missing WCS stops preparation with a request for an already-solved local image. Both the recipe and postprocess packet use `verified_local`.

For `astrometric_registration.align_channels`, prepare calibrated monochrome F32 FITS images with the requested TAN-SIP order and a matching `local_registration_sequence`. Set `registration.local_registration_sequence` in the recipe to forward that path to the job. The sequence needs reference-first channel order, `colors_` names and complete registration rows. Confirm that its transforms belong to these exact images. The function checks the sequence structure, copies the images into fresh files and remaps them using the supplied registration.

For `mosaic_projection.project_union`, provide calibrated local SIP WCS images and `job.options['local_mosaic_registration_sequence']` with the matching `panels_` names and image order. The function remaps science and support masks, then validates the union. `mosaic_anchor_projection.solve_new_l_basis` reads existing local L-anchor SIP WCS and input hashes. Its callable name and `fresh_owned_l_solve` mode key support older callers; the receipt identifies the local input basis. Verify the resulting stellar geometry before accepting a mosaic.

<a id="japanese"></a>

## 日本語

### 設定

バックエンドをインポートする前に`ASTROFLOW_<NAME>`環境変数を設定します。[workbench_config.py](../app/workbench_config.py)は相対パスをチェックアウトから解決し、ディレクトリを作らず読みます。空のパスと制御文字は拒否します。ベンダーincludeパスは生成するinclude文に入るため、引用符とバックスラッシュも拒否します。

| 変数 | チェックアウトに対する既定値 | 用途 |
| --- | --- | --- |
| `ASTROFLOW_WORKSPACE` | `.local` | ジョブ出力、診断、過去の実行記録の参照 |
| `ASTROFLOW_ARCHIVE` | `inputs` | 読取り専用の入力アーカイブ |
| `ASTROFLOW_DISCOVERY_ROOT` | `<archive>/astrophotography` | 既定の画像探索先。明示した`scan(roots)`が優先 |
| `ASTROFLOW_SIRIL` | `unconfigured/siril-cli` | Siril CLI実行ファイル |
| `ASTROFLOW_SIRIL_CONFIG` | `unconfigured/siril.ini` | 明示的なローカルSiril設定 |
| `ASTROFLOW_PIXINSIGHT` | `unconfigured/PixInsight` | PixInsight実行ファイル |
| `ASTROFLOW_PI_APPLICATION` | `unconfigured/PixInsight.app` | 過去のmacOSアプリケーション表示・起動操作 |
| `ASTROFLOW_PI_PROFILE` | `unconfigured/pixinsight.settings` | 既存macOS instance001プロファイル。読む前にネイティブ起動枠と照合 |
| `ASTROFLOW_PI_LIBRARY` | `unconfigured/pi-library` | ローカルPixInsight拡張モデル |
| `ASTROFLOW_PI_ADP` | `unconfigured/pi-adp` | ローカルのベンダー天文スクリプトソース |
| `ASTROFLOW_PI_INCLUDE` | `unconfigured/pi-include` | ベンダースクリプトのinclude |
| `ASTROFLOW_GRAXPERT` | `unconfigured/GraXpert` | GraXpert実行ファイル |
| `ASTROFLOW_GRAXPERT_SUPPORT` | `unconfigured/application-support` | `GraXpert`または`graxpert`設定・モデルフォルダーの親 |
| `ASTROFLOW_GX_MEAN_PYTHON` | `unconfigured/gx-mean-python` | 過去のNumPy 1.24.3を厳密に使う集計環境 |
| `ASTROFLOW_GX_MEAN_PACKAGES` | `unconfigured/gx-site-packages` | その環境のパッケージディレクトリ |
| `ASTROFLOW_SPECTRAL_CATALOG` | `unconfigured/spectral-catalog` | ローカルのカタログ |
| `ASTROFLOW_RETAINED_REGISTRIES` | 未設定 | OSのパス区切りで列挙する管理記録。ネイティブ実行とアーカイブ操作の許可判定に必須 |
| `CC` | `cc` | プロジェクトのサンプラー用の任意Cコンパイラー |

ローカルのレシピを扱う例です。

```sh
export ASTROFLOW_WORKSPACE=.local
export ASTROFLOW_ARCHIVE=inputs
python3 -B scripts/inspect_recipe.py tests/fixtures/synthetic_hoo_recipe.json
```

確認したい画像のサブディレクトリを`ASTROFLOW_DISCOVERY_ROOT`で指定します。明示的な`scan(roots)`は優先されます。ネイティブ実行とアーカイブ操作は完全な管理記録の設定も必要で、ディレクトリがない場合や稼働中・管理元不明のプロセスがある場合は許可判定で止まります。管理記録の相対パスはチェックアウトから解決します。

既存のファイル名・フォルダー名を認識させるには`ASTROFLOW_DISCOVERY_ALIASES`を使います。認識した撮影ヘッダーはファイル名の推測より優先です。

```sh
export ASTROFLOW_DISCOVERY_ALIASES='{"ignored_parent_names":["calibration-dark-flat-bias"],"roles":{"bias":["zero-counts"]}}'
```

近くの親フォルダー名より先にファイル名を調べます。各段階では英語の役割名を設定別名より優先し、英語の手掛かりがなければ別名を使います。別名は大文字小文字を区別せず、完全なファイル名または個々の近い親フォルダー名と照合します。対応する役割は`darkflat`、`bias`、`dark`、`flat`、`light`です。矛盾する別名、重複JSONキー、不正設定は拒否します。古いアーカイブには実際のローカル名称を設定してください。

### ネイティブツールを設定する

実行前に、各アダプターが対応するツール版、プロファイル、ソース・モデルのハッシュ、過去の実行記録を確認してください。生成するベンダーincludeは設定ディレクトリを使い、ベンダーハッシュが変わると実行を止めます。RC拡張経路は`--new=1`を使うため、`ASTROFLOW_PI_PROFILE`は現macOSアカウントの`~/Library/PixInsight/core-001-pxi.settings`へ解決される必要があります。実際の起動プロファイルを選んでください。既定パスは未設定です。

既存のGraXpert集計経路には別のNumPy 1.24.3環境が必要です。数値テストは新しい環境を使います。XISF読取りには`xisf` 1.0.1と`native_xisf.py`に記録されたソースSHAが必要です。対応するローカル依存パッケージとモデルを別途導入してください。`.local/native`の任意Cビルドはサンプラーテスト用です。ネイティブモザイクでの再利用には、`app/native`に対応する元ビルドの記録と識別検査も必要で、その記録は本パッケージの外に保管しています。アーカイブ展開はmacOSの`libarchive`を使い、プロセス管理、Finder操作、リソースロックにもOS固有の動作があります。

### 既にローカルにあるカタログ入力

既存のローカルXPカタログを`source_directories`または`ASTROFLOW_SPECTRAL_CATALOG`で渡します。[spectral_catalog.py](../app/spectral_catalog.py)は対象のHEALPix範囲、固定した非圧縮ハッシュ、バイナリヘッダー、単調な索引、レコード長を検査してから、新しい出力ディレクトリを作ります。その後、必要な断片をコピーして検証します。不足、非互換、チェックサム未確定の断片は`CatalogError`になります。完全な互換カタログを用意してください。レシピの方針は`verified_local`です。

[shared_panel_astrometry.py](../app/shared_panel_astrometry.py)には`local_catalogs.panel1`と`local_catalogs.panel2`を渡し、それぞれ絶対ローカル`path`と完全な`sha256`を指定します。ImageSolver 6.3.1の`CustomCatalog`に対応するCSV/TSVを使い、`id,alpha,delta`および任意の`magnitude`や対応する追加列を用意します。旧`Name,RA,Dec`ヘッダーも受け付けます。座標の単位は度です。生成前に両ファイルを検証し、生成スクリプトも再検査してから`CatalogMode.prototype.LocalText`とパネルの`databasePath`を選びます。入力パケットが要求する元画像の識別情報、同じ格子の根拠、ソルバーの初期情報を用意してください。生成器はインストール済みベンダーソースを読み、識別情報と著作者表記を確認・保持します。

画像、カタログ、モデル、プロファイル、ライセンス、実行記録は利用者がローカルに用意し、ソースパッケージの外に置きます。過去のサービス入口は無効です。静的ページは`connect-src 'none'`を使い、オフライン用画面移動アダプターを読みます。

### ローカルWCSとシーケンス位置合わせ

有限のデータと、有限かつ特異でない天球WCSを持つ既存ローカルFITS画像を`Job.spcc(source)`に渡します。ヘッダーからカタログ範囲を求め、ローカルXP断片を検証し、選択したSPCC応答モデルを計算して、係数・統計の記録を保存します。WCSがなければ準備を止め、既に天球座標の解が得られたローカル画像を求めます。レシピと後処理パケットは両方`verified_local`を使います。

`astrometric_registration.align_channels`には、指定したTAN-SIP次数の較正済み単色F32 FITS画像と、対応する`local_registration_sequence`を用意します。レシピの`registration.local_registration_sequence`でそのパスをジョブへ渡します。シーケンスは基準画像を先にしたチャンネル順、`colors_`名、完全な位置合わせ行を必要とします。変換が今回の画像に対応することを確認してください。関数はシーケンス構造を検査し、画像を新しいファイルへコピーして、入力の位置合わせ情報で再マッピングします。

`mosaic_projection.project_union`には、較正済みローカルSIP WCS画像と、対応する`panels_`名・画像順を持つ`job.options['local_mosaic_registration_sequence']`を渡します。関数は画像と有効領域マスクを再マッピングし、結合領域を検証します。`mosaic_anchor_projection.solve_new_l_basis`は既存のローカルL基準画像のSIP WCSと入力ハッシュを読みます。関数名と`fresh_owned_l_solve`モードキーは旧呼出し元との互換用で、記録はローカル入力を基にしたことを示します。モザイクを採用する前に、結果の星の幾何を確認してください。

<a id="chinese"></a>

## 中文

### 配置

导入后端模块前设置`ASTROFLOW_<NAME>`环境变量。[workbench_config.py](../app/workbench_config.py)以仓库为基准解析相对路径，读取设置时不创建目录，拒绝空路径和控制字符。厂商include路径还会拒绝引号与反斜杠，因为这些路径要进入生成的include指令。

| 变量 | 相对仓库的默认值 | 用途 |
| --- | --- | --- |
| `ASTROFLOW_WORKSPACE` | `.local` | 任务输出、诊断与历史执行记录查找 |
| `ASTROFLOW_ARCHIVE` | `inputs` | 只读输入档案根目录 |
| `ASTROFLOW_DISCOVERY_ROOT` | `<archive>/astrophotography` | 默认发现子目录，明确的`scan(roots)`优先 |
| `ASTROFLOW_SIRIL` | `unconfigured/siril-cli` | Siril命令行程序 |
| `ASTROFLOW_SIRIL_CONFIG` | `unconfigured/siril.ini` | 明确的本地Siril配置 |
| `ASTROFLOW_PIXINSIGHT` | `unconfigured/PixInsight` | PixInsight可执行文件 |
| `ASTROFLOW_PI_APPLICATION` | `unconfigured/PixInsight.app` | 历史macOS应用显示/打开操作 |
| `ASTROFLOW_PI_PROFILE` | `unconfigured/pixinsight.settings` | 既有macOS instance001配置，读取前与原生启动实例核对 |
| `ASTROFLOW_PI_LIBRARY` | `unconfigured/pi-library` | 本地PixInsight扩展模型 |
| `ASTROFLOW_PI_ADP` | `unconfigured/pi-adp` | 本地厂商天文脚本源码目录 |
| `ASTROFLOW_PI_INCLUDE` | `unconfigured/pi-include` | 厂商脚本include |
| `ASTROFLOW_GRAXPERT` | `unconfigured/GraXpert` | GraXpert可执行文件 |
| `ASTROFLOW_GRAXPERT_SUPPORT` | `unconfigured/application-support` | `GraXpert`或`graxpert`偏好/模型文件夹的父目录 |
| `ASTROFLOW_GX_MEAN_PYTHON` | `unconfigured/gx-mean-python` | 历史精确NumPy 1.24.3归约运行环境 |
| `ASTROFLOW_GX_MEAN_PACKAGES` | `unconfigured/gx-site-packages` | 该运行环境的包目录 |
| `ASTROFLOW_SPECTRAL_CATALOG` | `unconfigured/spectral-catalog` | 本地星表安装目录 |
| `ASTROFLOW_RETAINED_REGISTRIES` | 未配置 | 用操作系统路径分隔符列出的归属登记记录，原生/档案操作准入必需 |
| `CC` | `cc` | 项目采样核的可选C编译器命令 |

本地配置示例：

```sh
export ASTROFLOW_WORKSPACE=.local
export ASTROFLOW_ARCHIVE=inputs
python3 -B scripts/inspect_recipe.py tests/fixtures/synthetic_hoo_recipe.json
```

把`ASTROFLOW_DISCOVERY_ROOT`设为待检查的图像子树；明确的`scan(roots)`参数优先。原生与档案操作还要求完整的归属登记配置；目录缺失或存在运行中、归属未知的进程时会停止准入。登记文件的相对路径以仓库为基准。

用`ASTROFLOW_DISCOVERY_ALIASES`识别已有文件名或目录标签。已识别的采集文件头优先于文件名提示。例如：

```sh
export ASTROFLOW_DISCOVERY_ALIASES='{"ignored_parent_names":["calibration-dark-flat-bias"],"roles":{"bias":["zero-counts"]}}'
```

先检查文件名，再检查附近父目录名。每一层优先使用英文角色词，没有英文角色线索时才用配置别名。别名匹配完整文件名或单个附近父目录名，不区分大小写。支持`darkflat`、`bias`、`dark`、`flat`和`light`；矛盾别名、重复JSON键及错误设置会被拒绝。读取旧档案时，通过此设置提供真实本地标签。

### 配置原生工具

运行前检查各适配器支持的工具版本、配置、源码/模型哈希和既有执行记录。生成的厂商include使用配置目录；厂商哈希变化会停止运行。RC扩展流程使用`--new=1`，所以`ASTROFLOW_PI_PROFILE`必须解析到当前macOS账号的`~/Library/PixInsight/core-001-pxi.settings`。应选择真实启动配置，默认路径尚未配置。

保留的GraXpert归约流程需要独立的NumPy 1.24.3环境；数值测试使用更新的环境。XISF读取器需要`xisf` 1.0.1及`native_xisf.py`记录的源码SHA。请另行安装对应本地依赖和模型。`.local/native`中的可选C编译支持采样测试；原生拼接复用还需与`app/native`对应的原始编译记录和身份检查，该记录保留在本包之外。档案解压使用macOS的`libarchive`；进程归属、Finder操作、资源锁也有操作系统特有行为。

### 已在本地的星表输入

通过`source_directories`或`ASTROFLOW_SPECTRAL_CATALOG`提供既有本地XP星表目录。[spectral_catalog.py](../app/spectral_catalog.py)在创建新输出目录前检查目标HEALPix覆盖范围、固定的未压缩哈希、二进制文件头、单调索引和记录长度，然后复制并验证所需分块。缺失、不兼容、校验值无法确定的分块会引发`CatalogError`，应提供完整兼容的本地星表。配置策略为`verified_local`。

对[shared_panel_astrometry.py](../app/shared_panel_astrometry.py)，提供`local_catalogs.panel1`和`local_catalogs.panel2`，各含绝对本地`path`和完整`sha256`。使用兼容ImageSolver 6.3.1 `CustomCatalog`的CSV/TSV：`id,alpha,delta`及可选`magnitude`或支持的辅助字段。也接受旧`Name,RA,Dec`头。坐标单位为度。生成器验证两个文件，生成的脚本在选择`CatalogMode.prototype.LocalText`和面板`databasePath`前再次验证。还需提供输入包要求的原图身份、同一网格依据及解算提示。生成器读取已安装厂商源码，以核身份并保留署名。

图像、星表、模型、配置、许可和执行记录由使用者自行在本地提供，保留在源码包之外。历史服务入口已禁用。静态页使用`connect-src 'none'`并加载离线导航适配器。

### 本地WCS与序列配准

向`Job.spcc(source)`传入既有本地FITS图像，要求像素有限，天球WCS有限且非奇异。它从文件头推导星表覆盖，验证本地XP分块，运行选定的SPCC响应模型，保存系数/统计记录。缺WCS会停止准备，要求提供已解算的本地图像。配置与后处理输入包均使用`verified_local`。

为`astrometric_registration.align_channels`准备已校准的单色F32 FITS图像，具备要求阶数的TAN-SIP，并提供匹配的`local_registration_sequence`。在配置中设置`registration.local_registration_sequence`，将该路径传给任务。序列要求参考通道优先的顺序、`colors_`名称和完整配准行。应核对变换确实属于这些图像。函数检查序列结构，把图像复制为新文件，再用所提供的配准信息重映射。

为`mosaic_projection.project_union`提供已校准的本地SIP WCS图像，以及具备匹配`panels_`名称和图像顺序的`job.options['local_mosaic_registration_sequence']`。函数重映射科学图像与支持掩码，再验证并集。`mosaic_anchor_projection.solve_new_l_basis`读取既有本地L锚图像的SIP WCS及输入哈希。函数名和`fresh_owned_l_solve`模式键保留旧调用兼容性，执行记录标明依据的是本地输入。采用拼接结果前应检查恒星几何。
