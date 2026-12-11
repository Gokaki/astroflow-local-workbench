# Attribution and licenses

[English](#english) · [日本語](#japanese) · [中文](#chinese)

<a id="english"></a>

The project's own distribution license remains to be selected.

PixInsight is developed by Pleiades Astrophoto and its contributors. The automatic STF and mosaic-rendering code retain its attribution. The mosaic renderer reads an installed vendor engine, checks its source identity and includes the upstream license in generated scripts. Install PixInsight and any commercial extensions under their respective licenses. Vendor application source is kept outside this package.

Siril and GraXpert are separate local applications. Their executables and model weights are not included. BlurXTerminator, NoiseXTerminator and StarXTerminator references describe optional support in the historical adapters; using those routes requires the appropriate local extension, model and license.

The Python checks use NumPy, Astropy, SciPy, Pillow, astropy-healpix and Requests. The optional XISF reader requires the pinned version and source identity described in [configuration](docs/CONFIGURATION.md). Install dependencies in your own Python environment and provide compatible local catalogs.

`app/native/lanczos4.c` is the retained project analytic sampler. It has its own numerical behavior, described in the source header; bitwise equivalence to Siril or OpenCV is not established. Include this source in the project's ownership and license review.

<a id="japanese"></a>

## 日本語

### 著作者表記とライセンス

プロジェクト自身の配布ライセンスは未選定です。

PixInsightはPleiades Astrophotoとその貢献者が開発しています。自動STFとモザイク描画コードは著作者表記を保持します。モザイク生成器はインストール済みのベンダーエンジンを読み、そのソースの識別情報を確認し、生成スクリプトに上流ライセンスを含めます。PixInsightと商用拡張はそれぞれのライセンスに従って導入してください。ベンダーアプリケーションのソースは本パッケージの外に置きます。

SirilとGraXpertは別個のローカルアプリケーションで、実行ファイルとモデル重みは含めません。BlurXTerminator、NoiseXTerminator、StarXTerminatorへの参照は、過去のアダプターで任意に使える経路を示すものです。その使用には対応するローカル拡張、モデル、ライセンスが必要です。

Pythonの検査はNumPy、Astropy、SciPy、Pillow、astropy-healpix、Requestsを使います。任意のXISF読取りには[設定](docs/CONFIGURATION.md)に記載した固定版とソースの識別情報が必要です。自分のPython環境に依存関係を導入し、互換性のあるローカルカタログを用意してください。

`app/native/lanczos4.c`はプロジェクトに残した解析的サンプリングカーネルです。数値動作はソース冒頭に説明しています。SirilまたはOpenCVとビット単位で同じ結果になることは確認されていません。このソースもプロジェクトの権利帰属とライセンスの確認対象に含めてください。

<a id="chinese"></a>

## 中文

### 署名与许可

项目自身的分发许可证尚未选定。

PixInsight由Pleiades Astrophoto及其贡献者开发。自动STF和拼接渲染代码保留相应署名。拼接生成器读取已安装的厂商引擎，核对源码身份，并在生成脚本中包含上游许可。PixInsight及商用扩展须按各自许可安装。厂商应用源码保留在本包之外。

Siril和GraXpert是独立的本地应用，本包不含其可执行文件或模型权重。BlurXTerminator、NoiseXTerminator和StarXTerminator相关引用说明历史适配器中的可选支持；运行这些流程需要适当的本地扩展、模型和许可。

Python检查使用NumPy、Astropy、SciPy、Pillow、astropy-healpix和Requests。可选XISF读取器要求[配置说明](docs/CONFIGURATION.md)中的固定版本和源码身份。请在自己的Python环境中安装依赖，并提供兼容的本地星表。

`app/native/lanczos4.c`是保留的项目解析采样核，数值行为见源码头部，尚未证实与Siril或OpenCV逐位相同。应将该源码纳入项目的所有权与许可审查。
