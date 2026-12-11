# Historical interface

[English](#english) · [日本語](#japanese) · [中文](#chinese)

<a id="english"></a>

The original local HTML workbench connected material and parameter selection, plan review, native execution and result inspection. Supported workflows were run on real telescope images with the installed astronomy applications. This public edition preserves the Process and Results layouts for offline exploration; processing and data-entry controls are disabled. Open `historical_ui/index.html` to explore the layouts, or edit saved recipes with [the command-line tool](../scripts/inspect_recipe.py).

The original JavaScript modules remain alongside the page as readable source. Their script tags use `type="text/plain"` and `data-historical-src`; the page loads `offline.js` for navigation. Its content policy blocks connections, remote resources and form submission. Library lists and processing panels are empty because this view has no connected catalog or service.

The initial browser check inspected the page at 1440 by 1100 pixels, including its offline notice, sidebar, material inputs and review panel. It used a local file URL. The corresponding screenshot and DOM record are kept with the preparation records.

The main entry points in `app/server.py` and `app/launcher.py` are disabled. Importing backend modules also avoids creating run directories or constructing operation managers that inspect system processes. See [configuration](CONFIGURATION.md) for the dependencies needed to test a native workflow.

## Read the offline controls

Only Process, Results and New workflow switch layouts. Section links and expandable notes can be read. All other buttons and input fields are disabled by `offline.js`. Hidden historical dialogs remain in the HTML source and do not open in this view.

| On-screen label | Meaning in this edition |
| --- | --- |
| Process / Results / New workflow | Switch between the historical processing and results layouts. Results is empty in this offline view. |
| Library / Analyze library / Tools | Library, library analysis and tool controls are disabled here. |
| Help & reference / User guide / Project reference | Open the reference menu and follow its links to this guide. |
| Material / Processing / Run | Jump to the input, settings and pre-run review sections. |
| Add folder / Refresh library | Historical controls for adding a folder and refreshing the material list; disabled. |
| Recipe / Import recipe / Export recipe / Undo | The menu shows recipe import/export and draft undo controls; they are disabled. Use the recipe CLI for edits. |
| Target / Workflow | Target names the object; Workflow names the processing path. Both inputs are disabled. |
| Linear preparation / Scientific PixInsight finishing / Rendered RGB · HDR experiment · unavailable | Historical workflow choices: linear preparation, PixInsight finishing, and an unavailable rendered-RGB experiment. |
| Acquisition / Mono camera · separate filters / One-shot color · broadband / One-shot color · HO + SO pair / Supplied channels / masters | The input-source choices distinguish separate mono filters, broadband colour, paired dual-band colour and supplied channel/master images. |
| Output palette / RGB / LRGB / HOO / SHO / OSC / Mono | The retained choices show the output channels: R/G/B; separate L and RGB; Hα/OIII/OIII; SII/Hα/OIII; colour master; or a single channel. |
| Input channels / Get a suggestion | The historical input-selection and recommendation area is empty and disabled. |
| Source evidence & declarations / Source / state evidence | Expand the note to read the request for processing history and explicit unknowns. The text field is disabled. |
| Adjust settings / Complete recipe · advanced editor | The advanced section can be expanded to read the recipe note. Settings and the JSON editor are disabled. |
| Load current draft / Apply recipe edits | Historical draft loading and revision controls; use the CLI in this edition. |
| Review & run / Run name / Review & edit / Auto-run | The retained layout shows a run name and the choice between reviewing a plan or running after validation. These controls are disabled. |
| Validate workflow / Start processing | Historical validation and processing controls; neither starts a job in this offline page. |
| Current plan / Planned path | The plan summary has no loaded data in this edition. |
| Offline source review / Historical layout · no draft loaded / Library not connected | These describe the offline layout: no current draft and no connected material library. |
| Needs validation / A current validation is required before processing | These are retained pre-run labels, not results from a validation performed by the offline page. |
| Originals stay in place. Every result gets a fresh run folder. | The historical workflow's input-preservation rule. This offline page creates no processing result. |

To inspect a saved recipe, run `python3 -B scripts/inspect_recipe.py tests/fixtures/synthetic_hoo_recipe.json --summary` from the repository root. The [configuration guide](CONFIGURATION.md) explains local inputs and native tools.

<a id="japanese"></a>

## 日本語

### 過去のインターフェース

以前のローカルHTMLワークベンチは、素材とパラメーターの選択、計画の確認、ネイティブ処理の実行、結果の確認をつないでいました。対応する処理では、実際の望遠鏡画像とインストール済みの天文アプリケーションを使った実行記録があります。この公開版はProcessとResultsの画面構成をオフラインで確認するためのもので、処理操作と入力は無効です。`historical_ui/index.html`で画面を確認し、保存済みレシピの編集には[コマンドラインツール](../scripts/inspect_recipe.py)を使ってください。

元のJavaScriptモジュールは読めるソースとしてページと同じ場所に残しています。対応するscriptタグは`type="text/plain"`と`data-historical-src`を使い、画面移動は`offline.js`を読み込みます。コンテンツポリシーは通信、外部リソース、フォーム送信を遮断します。接続されたカタログやサービスがないため、ライブラリー一覧と処理パネルは空です。

初回のブラウザー検査では、ローカルファイルURLを使い、1440×1100ピクセルでオフライン通知、サイドバー、素材入力、確認パネルを調べました。対応するスクリーンショットとDOM記録は整理時の記録とともに保管しています。

`app/server.py`と`app/launcher.py`の主要入口は無効です。バックエンドのインポートでも実行ディレクトリを作成せず、システムプロセスを調べる操作管理オブジェクトを構築しません。ネイティブ処理のテストに必要な依存関係は[設定](CONFIGURATION.md)を参照してください。

### オフライン画面の操作と表示

Process、Results、New workflowだけが画面を切り替えます。節へのリンクと展開できる説明は読めます。ほかのボタンと入力欄はすべて`offline.js`で無効になっています。非表示の旧ダイアログはHTMLソースに残っていますが、この画面では開きません。

| 画面の英語 | 日本語での意味 | この版での動作 |
| --- | --- | --- |
| Process / Results / New workflow | 処理 / 結果 / 新しい処理 | 過去の処理画面と結果画面を切り替えます。オフラインの結果一覧は空です。 |
| Library / Analyze library / Tools | ライブラリー / 素材の解析 / ツール | 素材一覧、素材解析、ツールの操作はここでは無効です。 |
| Help & reference / User guide / Project reference | ヘルプと参考資料 / 利用案内 / プロジェクト資料 | 参考メニューを開き、リンクからこの案内を読めます。 |
| Material / Processing / Run | 素材 / 処理 / 実行 | 入力、設定、実行前の確認欄へ移動します。 |
| Add folder / Refresh library | フォルダー追加 / 素材一覧の更新 | フォルダー追加と素材一覧更新の旧操作です。この版では無効です。 |
| Recipe / Import recipe / Export recipe / Undo | レシピ / 読込み / 書出し / 元に戻す | メニュー内のレシピ読込み・書出しと編集取消は無効です。編集にはレシピCLIを使います。 |
| Target / Workflow | 対象天体 / 処理の種類 | 対象天体名と処理経路を指定する欄です。両方とも入力は無効です。 |
| Linear preparation / Scientific PixInsight finishing / Rendered RGB · HDR experiment · unavailable | 線形画像の準備 / PixInsightでの仕上げ / 表示RGBのHDR実験（利用不可） | 旧画面の処理候補です。表示RGBの実験は利用不可と記されています。 |
| Acquisition / Mono camera · separate filters / One-shot color · broadband / One-shot color · HO + SO pair / Supplied channels / masters | 撮影方式 / モノクロ・個別フィルター / ワンショットカラー・広帯域 / ワンショットカラー・HOとSO / 入力済みチャンネル・マスター | 入力素材の撮影方式を分ける選択肢です。この版では変更できません。 |
| Output palette / RGB / LRGB / HOO / SHO / OSC / Mono | 出力パレット / RGB / LRGB / HOO / SHO / OSC / Mono | 出力のチャンネル対応を示します。R/G/B、別のLとRGB、Hα/OIII/OIII、SII/Hα/OIII、カラーマスター、単一チャンネルです。 |
| Input channels / Get a suggestion | 入力チャンネル / 提案を得る | 旧入力選択・推奨欄は空で、操作は無効です。 |
| Source evidence & declarations / Source / state evidence | 入力の根拠と申告 / 入力・状態の根拠 | 説明を展開すると、処理履歴と不明な項目を明記する旨を読めます。入力欄は無効です。 |
| Adjust settings / Complete recipe · advanced editor | 設定の調整 / レシピ全体・詳細編集 | 詳細欄を展開して説明を読めます。設定とJSON編集欄は無効です。 |
| Load current draft / Apply recipe edits | 現在の草稿を読込む / レシピの編集を適用 | 旧草稿の読込みと編集操作です。この版ではCLIを使います。 |
| Review & run / Run name / Review & edit / Auto-run | 確認と実行 / 実行名 / 確認と編集 / 自動実行 | 実行名、計画確認と検証後実行の選択を示す旧画面です。これらの操作は無効です。 |
| Validate workflow / Start processing | 処理手順を検証 / 処理を開始 | 旧検証・処理ボタンです。このオフラインページではジョブを開始しません。 |
| Current plan / Planned path | 現在の計画 / 処理の順序 | この版では計画データが読み込まれていません。 |
| Offline source review / Historical layout · no draft loaded / Library not connected | オフラインでソースを確認 / 旧画面・草稿未読込み / 素材一覧未接続 | オフラインの画面で、現在の草稿も素材一覧への接続もない状態を表します。 |
| Needs validation / A current validation is required before processing | 要検証 / 処理前に現在の設定の検証が必要 | 旧画面の実行前表示です。オフラインページが実際に検証した結果ではありません。 |
| Originals stay in place. Every result gets a fresh run folder. | 原画像は元の場所に保持。結果は新しい実行フォルダーへ。 | 元の処理の入力保持方針を示します。このオフラインページは処理結果を作成しません。 |

保存済みレシピの確認は、リポジトリのルートから`python3 -B scripts/inspect_recipe.py tests/fixtures/synthetic_hoo_recipe.json --summary`で始めます。ローカル入力とネイティブツールは[設定案内](CONFIGURATION.md#japanese)を参照してください。

<a id="chinese"></a>

## 中文

### 历史界面

原来的本地HTML工作台连接了素材和参数选择、计划检查、原生执行及结果查看。支持的流程已用真实望远镜图像和本机安装的天文软件运行。本公开版保留Process和Results布局供离线查看，处理和数据输入控件已禁用。打开`historical_ui/index.html`可查看布局，使用[命令行工具](../scripts/inspect_recipe.py)编辑已保存的处理配置。

原JavaScript模块保留在页面旁供阅读，其script标签使用`type="text/plain"`与`data-historical-src`；页面加载`offline.js`实现导航。内容策略阻止网络连接、外部资源和表单提交。由于没有接入素材目录或服务，素材列表和处理面板为空。

初次浏览器检查使用本地文件URL，在1440×1100像素下查看离线提示、侧栏、素材输入和检查面板。相应截图与DOM记录和整理记录一起保留。

`app/server.py`和`app/launcher.py`的主入口已禁用。导入后端模块也不会创建运行目录，或构建会检查系统进程的操作管理器。原生流程测试需要的依赖见[配置说明](CONFIGURATION.md)。

### 离线画面的操作与显示

只有Process、Results和New workflow会切换布局。章节链接与可展开说明可以阅读；其余按钮和输入栏均由`offline.js`禁用。隐藏的历史对话框仍保留在HTML源码中，本页面不会打开它们。

| 画面英文 | 中文含义 | 本版行为 |
| --- | --- | --- |
| Process / Results / New workflow | 处理 / 结果 / 新流程 | 切换历史处理页与结果页；离线结果列表为空。 |
| Library / Analyze library / Tools | 素材库 / 分析素材库 / 工具 | 本页禁用素材库、素材分析及工具操作。 |
| Help & reference / User guide / Project reference | 帮助与参考 / 使用指南 / 项目参考 | 展开参考菜单，通过其中链接阅读本指南。 |
| Material / Processing / Run | 素材 / 处理 / 运行 | 跳转至输入、设置和运行前检查部分。 |
| Add folder / Refresh library | 添加目录 / 刷新素材库 | 历史添加目录和刷新素材列表操作，当前禁用。 |
| Recipe / Import recipe / Export recipe / Undo | 处理配置 / 导入 / 导出 / 撤销 | 菜单展示配置导入、导出及草稿撤销；操作禁用，编辑须用配置命令行。 |
| Target / Workflow | 目标天体 / 工作流程 | 分别表示天体名称与处理路径；两栏均禁用。 |
| Linear preparation / Scientific PixInsight finishing / Rendered RGB · HDR experiment · unavailable | 线性图像准备 / PixInsight后期 / 渲染RGB HDR实验（不可用） | 历史流程选项；显示RGB实验明确标为不可用。 |
| Acquisition / Mono camera · separate filters / One-shot color · broadband / One-shot color · HO + SO pair / Supplied channels / masters | 采集方式 / 单色相机分滤镜 / 彩色相机宽带 / 彩色相机HO与SO组合 / 已提供通道或主图 | 区分输入素材的采集方式；本版不可修改。 |
| Output palette / RGB / LRGB / HOO / SHO / OSC / Mono | 输出配色 / RGB / LRGB / HOO / SHO / OSC / Mono | 表示输出通道：R/G/B、独立L及RGB、Hα/OIII/OIII、SII/Hα/OIII、彩色主图或单通道。 |
| Input channels / Get a suggestion | 输入通道 / 获取建议 | 历史输入选择与推荐区域为空，操作禁用。 |
| Source evidence & declarations / Source / state evidence | 来源依据与声明 / 来源及状态依据 | 展开说明可阅读记录处理历史、明确未知项的要求；文本输入禁用。 |
| Adjust settings / Complete recipe · advanced editor | 调整设置 / 完整配置·高级编辑器 | 可展开高级部分阅读说明；设置和JSON编辑器禁用。 |
| Load current draft / Apply recipe edits | 加载当前草稿 / 应用配置编辑 | 历史草稿加载与修订操作；本版使用命令行。 |
| Review & run / Run name / Review & edit / Auto-run | 检查并运行 / 运行名称 / 检查并编辑 / 自动运行 | 历史布局展示运行名称，以及检查计划或验证后运行的选项；控件禁用。 |
| Validate workflow / Start processing | 验证流程 / 开始处理 | 历史验证与处理按钮；均不会在此离线页启动任务。 |
| Current plan / Planned path | 当前计划 / 计划路径 | 本版未加载计划数据。 |
| Offline source review / Historical layout · no draft loaded / Library not connected | 离线源码查看 / 历史布局·未加载草稿 / 素材库未连接 | 说明当前是离线布局，没有当前草稿，也未连接素材库。 |
| Needs validation / A current validation is required before processing | 需要验证 / 处理前须有当前验证 | 这些是保留的运行前标签，并非离线页面执行验证后给出的结果。 |
| Originals stay in place. Every result gets a fresh run folder. | 原件保持原位，每份结果使用新运行目录 | 表示历史流程的输入保护规则；当前离线页面不生成处理结果。 |

查看已保存配置时，从仓库根目录运行`python3 -B scripts/inspect_recipe.py tests/fixtures/synthetic_hoo_recipe.json --summary`开始。有关本地输入和原生工具，见[配置说明](CONFIGURATION.md#chinese)。
