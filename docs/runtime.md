# 运行环境与故障排查 · Runtime and troubleshooting

[首页 / Home](../README.md) · [下载 0.8.0-beta.2 / Download](https://github.com/panshangru-netizen/TrackWorm/releases/tag/v0.8.0-beta.2) · [中文操作指南](guide.zh-CN.md) · [English user guide](guide.en.md)

## macOS Apple Silicon

需要 **Apple Silicon 与 macOS 14 或更新系统**。解压 `TrackWorm-*-macOS-arm64.zip`，把 `TrackWorm.app` 拖到「应用程序」，然后打开。工作台使用系统 WebKit，Python 和建模依赖随包提供。内置梧桐山样区支持离线构建。GitHub 预览包使用临时签名，未做 Apple 公证。若 Gatekeeper 阻止首次运行，先核对发布页提供的 SHA-256，再在「系统设置 → 隐私与安全性」选择本次的「仍要打开」。

Requires **Apple Silicon and macOS 14 or later**. Unzip the archive, move the app to Applications and open it. The app bundles Python and its build dependencies and uses system WebKit. The bundled Wutong sample builds offline. Preview bundles are ad-hoc signed and lack Apple notarization. If Gatekeeper blocks the first launch, verify the published SHA-256, then use **System Settings → Privacy & Security → Open Anyway** for this app.

```sh
shasum -a 256 -c TrackWorm-0.8.0-beta.2-macOS-arm64.zip.sha256
```

编辑、三维预览、`.twproj`、AC ZIP、OBJ 和 FBX 导出都在 Mac 上运行。用 Windows 版 Assetto Corsa 和 Content Manager 试跑。已有可写的 Windows 游戏目录时可以手动指定。AI 工作台的 API 密钥用于当前会话。 / Build, preview and export on the Mac. For an in-game run, use Assetto Corsa and Content Manager on Windows. A mounted Windows installation can be selected as the track destination. API keys entered in the AI workbench last for the current session.

从源码打包需要 Xcode Command Line Tools 和原生 ARM64 Python 3.14。 / A source build requires the Xcode Command Line Tools and native ARM64 Python 3.14.

```sh
python3.14 -m venv .venv
.venv/bin/python -m pip install --only-binary=:all: -r requirements-macos.txt
.venv/bin/python scripts/build-macos.py
.venv/bin/python scripts/verify-macos.py dist/*-macOS-arm64.zip
```

GitHub Actions 用 Apple Silicon runner 跑测试、打包、校验签名与架构，并从 ZIP 解压后离线构建双向赛道。推送 `v*-macos.*` 标签会在同一仓库发布通过验证的 ZIP 和校验文件。 / Actions tests the source, verifies the archived ARM64 app and builds a round-trip offline. Pushing a matching tag publishes the verified ZIP and checksum in that repository.

### 我该下载哪个文件？ · Which file should I download?

| 文件 / File | 怎么用 / When to choose it |
| --- | --- |
| **TrackWorm-0.8.0-beta.2-Setup.exe** | Windows 10/11 x64 普通用户首选。安装在当前用户的应用目录，建立开始菜单入口，并检查窗口运行环境。Per-user installation with shortcuts and a desktop runtime check. |
| **TrackWorm-0.8.0-beta.2.exe** | 同样的编辑器，双击启动。电脑已有 WebView2、Edge 或 Chrome 时适用。Portable editor for a PC with a supported window host already installed. |
| **TrackWorm-0.8.0-beta.2-Source.zip** | 与发布版匹配的源码，含样例、测试、打包脚本及捆绑的第三方源码。Matching source for the released binaries, with examples, tests, packaging scripts and vendored sources. |

Release 页面列有三个附件的 SHA-256。打开 PowerShell，将下面的文件名换成下载的实际文件名，即可核验。The release notes list a checksum for each asset. Compare it with the result of this command.

```powershell
Get-FileHash .\TrackWorm-0.8.0-beta.2-Setup.exe -Algorithm SHA256
```

### 运行库按功能划分 · Requirements by task

| 想做什么 / Task | 已经包含 / Included | 电脑需提供 / On your PC |
| --- | --- | --- |
| 打开工作台 / Open the editor | Python 运行时、界面文件、WebView2 宿主程序。Python runtime, frontend and window host. | Windows 10/11 x64，WebView2、Edge、Chrome 三者之一。One of these three window engines. |
| 离线试做 / Build the sample offline | 梧桐山样区的地图和高程、Leaflet、几何处理和图像处理库，以及本地 KN5、OBJ、FBX 导出器。Wutong sample, map UI, geometry and image libraries, native exporters. | 本机可写的工程目录。A writable project folder. |
| 构建其他地区 / Build another region | 在线取数和缓存、本地文件读取。Network clients, cache and local import. | 可达的地图与高程服务，或覆盖选区的本地 OSM 路网和 HGT 高程文件。Reachable services or local road and elevation coverage. |
| 安装赛道、使用本地材质 / Install a track or sample local assets | Steam 游戏库检测、磁盘扫描、手动选目录。Steam library detection, drive scanning and manual selection. | 已安装 Assetto Corsa，目标目录可写。本机素材继续受其许可约束。An installed, writable game and appropriate rights for reused assets. |
| 打开练习 / Open practice | 安装状态检查与 CM 联动。Installation check and CM integration. | 已安装并配置 Content Manager，先安装生成的赛道。Install and configure CM, then install the generated track before opening practice. |
| 回导编辑过的 FBX / Reimport edited FBX | 配方、原工程与模型转换工具。Template-aware mesh import. | Blender 和原始 `.twproj`。保留模型坐标、名称和单位。Supply Blender and the original project, preserving coordinates, names and units. |
| 使用 AI 工作台 / Use the AI workbench | 本地工程操作、参数差异预览及确认流程。Local project tools with change review. | 云端服务使用自己的 API 凭据并按其规则计费；本地方式需自行运行所选模型服务。Bring your provider credentials or run a supported local model service. |

**全新离线电脑。** 在联网电脑上下载微软 **Evergreen Standalone Installer x64**，把 `MicrosoftEdgeWebView2RuntimeInstallerX64.exe` 与 TrackWorm Setup 放在同一目录，再运行 Setup。安装包会验证旁置的微软程序。TrackWorm Setup 内置的 WebView2 引导程序可联网下载完整运行库。已装兼容窗口引擎的机器可以直接使用。

**Fresh offline PC.** Copy the Microsoft x64 standalone installer beside TrackWorm Setup using the filename above. Setup validates the companion installer. Its built-in WebView2 bootstrapper needs Internet access when the full runtime is missing and no compatible host is available. [Microsoft WebView2](https://developer.microsoft.com/en-us/microsoft-edge/webview2/#download-section) · [Setup logic](../windows/setup.iss)

### 常见情况 · Troubleshooting

| 看到什么 / Symptom | 先检查什么 / First check |
| --- | --- |
| 安装后没有工作台窗口 / Editor window fails to open | 运行 Setup 检查窗口组件，离线环境可按上面的办法安装 WebView2。Run Setup to check for a window host or use the offline runtime above. |
| Overpass 502 或没有路 / No roads or Overpass 502 | 先生成梧桐山样例验证本地建模，再缩小线上选区或换成本地 OSM。检查道路范围是否覆盖 A/B 与途经点。Build the local sample, then try a smaller region or a local OSM extract covering the endpoints and stops. |
| 地形空缺或桥面高度可疑 / Missing terrain or doubtful bridge heights | 检查高程文件覆盖及来源记录。用实测 GPX/CSV 对照道路纵剖面，桥面和隧道尤其需要核对。Check coverage and source records, then compare the profile with measured points around bridges or tunnels. |
| CM 找不到赛道 / CM cannot find the track | 先选含 `acs.exe` 与 `content/tracks` 的游戏根目录。安装完成后再打开同一布局练习。Select the game root, install the track and open the matching layout. |
| 查看布局对应的小地图 / Check the minimap for a layout | 打开 AC ZIP，找到布局文件夹里的 `map.png` 与 `data/map.ini`，再去 CM 选同名布局练习。双向路线的去程和返程各有一套图。Open the layout folder in the AC ZIP and look for `map.png` and `data/map.ini`, then choose that layout in CM. Outbound and return layouts have separate maps. |
| 工程库位置与另一台电脑不同 / Projects live somewhere else | 新安装默认使用“文档/TrackWorm/Projects”。升级会识别已有工程库，也可用 `TRACKWORM_OUTPUT` 显式指定。New installs use Documents/TrackWorm/Projects. Upgrades can retain older libraries, and the environment variable overrides the location. |

### 从源码运行或构建 · Source and build dependencies

Windows 打包脚本以 Python 3.12 x64 为基准。运行源码按 `requirements-core.txt` 安装 Shapely 与 Pillow 及其依赖；打包按 `requirements-build.txt` 安装固定版本的 NumPy、PyInstaller 和 hooks。桌面宿主构建使用 Windows .NET Framework 编译器及经校验的 WebView2 SDK。构建 Setup 时额外提供 Inno Setup 编译器。  
The release build uses Python 3.12 x64. Core and packaging requirements are pinned separately. Building the native window host uses the Windows .NET Framework compiler and the verified WebView2 SDK. Building the installer also requires Inno Setup. The Windows binaries already contain the application runtime. [Core requirements](../requirements-core.txt) · [Packaging requirements](../requirements-build.txt) · [Build script](../scripts/build-windows.ps1) · [Source quick start](guide.en.md#run-from-source)
