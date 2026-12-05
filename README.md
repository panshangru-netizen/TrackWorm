# TrackWorm · 把真实道路做成神力科莎赛道 / Real roads in Assetto Corsa

想在《神力科莎》里开一趟常走的山路，或者把附近一片街区做成自由漫游地图？在世界地图上选好路线或范围，TrackWorm 就能用当地的道路和高程数据生成一版可编辑的赛道。编辑器支持 Windows x64 和 Apple Silicon Mac。先看走线、试跑，再手动修路宽、坡度和树木，也可以请 Agent 拟好改动。做城区时可以分片圈选，先把熟悉的一块跑起来，后续再做相邻区域。

Pick a road you know on the world map. TrackWorm uses the area’s roads and elevation to build a first draft for Assetto Corsa on Windows x64 or Apple Silicon. Preview it, take a drive and refine the track. Edit widths, grades and vegetation by hand, or ask an agent to draft the changes for you to review. For a city, work district by district: draw an area, build its connected roads, then explore the branches in free roam.

[![Windows x64 beta.2 download](https://img.shields.io/badge/Windows_x64-v0.8.0--beta.2-0969DA)](https://github.com/panshangru-netizen/TrackWorm/releases/tag/v0.8.0-beta.2) [![PolyForm Noncommercial 1.0.0](https://img.shields.io/badge/License-PolyForm_Noncommercial_1.0.0-2DA44E)](LICENSE)

[下载 / Downloads](https://github.com/panshangru-netizen/TrackWorm/releases/tag/v0.8.0-beta.2) · [中文指南](docs/guide.zh-CN.md) · [English guide](docs/guide.en.md) · [运行环境 / Requirements](docs/runtime.md) · [Agent Skill / 本地接口](trackbench/studio/data/skills/trackworm/SKILL.md)

Apple Silicon 用户可从带有 macOS 构建的预览 Release 或 Actions 下载 `*-macOS-arm64.zip`。解压后打开 `TrackWorm.app`，需要 macOS 14 或更新系统。 / On Apple Silicon, download the ZIP from a macOS preview release or Actions. Unzip and open the included app on macOS 14 or later. [macOS 安装与构建 / macOS install and build](docs/runtime.md#macos-apple-silicon)

![TrackWorm 构建的山地道路与地形 / Mountain roads and terrain rendered from a TrackWorm build](docs/media/trackworm-terrain.webp)

## 🛠️ 手工编辑，或请 Agent 拟一版 · Edit by hand or work with an agent

**从界面开始。** 在「硬核模式 → AI 工作台」里选择工程、模型和要带入的文件。比如请它重新铺一版密度较低的路边植被，或先读工程配方，解释路宽和限坡设定。工作台会列出拟执行的操作、参数和文件差异。看过方案后，点击「确认应用到本机」。有构建任务时，可以跟踪进度、取消或打开结果。界面也能直接修改设置和 JSON 配方。

**From the editor.** Open **Expert mode → AI workbench**, then choose a project, model and the files to include. Ask for a recipe review or a change to vegetation density. Review the proposed operations and file or setting changes before choosing **Confirm apply locally**. You can follow build progress, cancel a job or open its result. The editor also lets you change settings and save a JSON recipe directly.

**从本地程序接入 / From a local tool.** Windows 运行 `TrackWorm.exe --studio-server`，macOS 运行 `./TrackWorm.app/Contents/MacOS/TrackWorm --studio-server`。使用终端显示的本机地址。 / Use the loopback URL printed by the command for your OS.

| 本地接口 / Endpoint | 用途和返回 / Purpose and response |
| --- | --- |
| `GET /api/projects?state=active` → `GET /api/ai/context?project_id={id}` | 选择工程，查看配方、可用文件、导出和最近构建。Choose a project and read its recipe, files, exports and most recent build. |
| `POST /api/ai/plan` | 用 `instruction` 和 `project_id` 提交要求。返回 `id`、`message`、`actions` 和 `changes`，可展示给用户审核。Send an instruction and project ID. The response includes the plan ID, explanation, actions and changes for review. |
| `POST /api/ai/apply` → `GET /api/jobs/{job.id}` | 用户确认后，提交 `{"id":"方案编号"}`。有任务时查询状态，再打开生成的工程。Once the user approves the plan, submit its ID and poll any returned job for the result. |

[Agent 操作 Skill / Agent instructions](trackbench/studio/data/skills/trackworm/SKILL.md) · [系统提示词 / System prompt](trackbench/studio/data/skills/trackworm/system-prompt.md) · [接口实现 / API implementation](trackbench/studio/assistant_api.py)

## 第一次试跑 · Your first drive

| 操作 | What to do |
| --- | --- |
| 下载 Windows x64 Setup，或在已有 WebView2、Edge 或 Chrome 的电脑上打开便携版。 | Download Setup, or open the portable EXE on a PC with WebView2, Edge or Chrome. |
| 打开「简明模式 → A/B 路线 → 使用样例」，选「快速」开始。梧桐山离线样区随程序提供。 | Go to **Simple mode → A/B route → Use sample** and choose **Quick**. The Wutong Mountain area ships with the app and builds offline. |
| 在三维预览查看道路和纵剖面。需要返程时选独立返程布局。构建完成后，可以另存一份再改。 | Orbit the preview and check the elevation profile. Add a separate return layout if you want one, and save another copy before experimenting. |
| 点「安装到 AC」。程序会查找 Steam 游戏库，也可以扫描本机磁盘或手动选游戏目录。装好后在 Content Manager 选对应布局开练习。 | Choose **Install to AC**. TrackWorm can find Steam libraries, scan local drives or use a folder you select. Open the installed layout in Content Manager for practice. |

## 选一条路，或做一片街区 · Build a route or a district

- **A/B 路线 / Point to point.** 从起点开到终点，可以加途经点、算独立返程，或在路口逐点指定路线。Build between two endpoints, add stops or a separate return, or guide the route by marking junctions in order.
- **区域路网 / Free roam.** 用矩形或多边形圈出一片街区，把选区内可通行的路做出来。可以标一条主路线，同时保留周边支路。Draw a rectangle or polygon to build eligible roads across the area. You can mark a main route and still drive the surrounding branches.
- **纯地形 / Terrain.** 需要山体当场景底稿时，圈选范围后生成并导出地形网格。Draw an area to export a landscape mesh for further 3D work.

OpenStreetMap 提供道路和标签，高程栅格给出地形起伏，程序在本机生成路面、地形、护栏和植被。路宽优先使用地图记录，资料缺少时结合相邻路段、车道数和道路等级估算。可以导入 GPX 或 CSV 测点来修正纵剖面。成果可存为 `.twproj`，导出带 KN5、出生点、小地图和 CM 封面的 AC ZIP，也可导出 OBJ、FBX 继续编辑。

OpenStreetMap supplies the road graph and tags, and elevation tiles shape the terrain. The local builder creates the road, ground, guardrails and vegetation. It prefers recorded road widths and estimates gaps from nearby segments, lanes and road class. Import GPX or CSV measurements to refine the profile. Save the editable `.twproj`, package a game-ready ZIP with KN5, spawn points, minimaps and CM artwork, or export OBJ and FBX for further editing. [构建过程与源码入口 / Inside a build](docs/inside-a-build.md)

## 一个能复现的双向样例 · Reproduce a two-way build

离线源码样例 **Sample Hills** 用合成路网和高程实际生成了去程 **304.56 m**、返程 **612.11 m**，工程网格有 **40,123 个面**。输出包含分别带小地图的两套游戏布局，以及 FBX 和 OBJ。也可以从桌面内置的梧桐山样区试做一段真实道路。

The offline **Sample Hills** fixture produced a **304.56 m** outbound route, a **612.11 m** return and a **40,123-face** mesh. It exported two game layouts with their own minimaps, plus FBX and OBJ. For a first build on real roads, try the Wutong Mountain area bundled with the editor. [复现命令和产物 / Commands and outputs](docs/inside-a-build.md)

![Sample Hills 去程的游戏封面和小地图 / Generated cover and minimap for the Sample Hills outbound layout](docs/media/sample-hills-cover.png)

## 🤝 带一段你熟悉的路来 · Bring a road you know

知道哪个岔口该接上、哪段坡该再缓一点，欢迎发 Issue。带上位置、你走的路线和一张图，就能让其他人按同一段路复现。也欢迎用 Pull Request 改建模、编辑器、文档、翻译、测试或 Agent 的操作流程。

Found a junction that should connect, or a hill that looks wrong? Open an issue with the location, route and a screenshot so someone else can build the same stretch. Pull requests for geometry, editor tools, docs, translations, tests and agent workflows are welcome. [提 Issue / Open an issue](https://github.com/panshangru-netizen/TrackWorm/issues/new) · [Pull Requests](https://github.com/panshangru-netizen/TrackWorm/pulls)

原创代码和素材按 PolyForm Noncommercial 1.0.0 提供，可用于非商业项目，也可阅读和修改源码。第三方软件、地理数据与素材沿用各自许可。Original code and assets are available to read, modify and use for noncommercial work under PolyForm Noncommercial 1.0.0. Third-party components and data retain their own terms. [License](LICENSE) · [Notice](NOTICE) · [Scenery credits](trackbench/studio/data/SCENERY-CREDITS.md)

上方山地图片来自 TrackWorm 工程网格。道路数据 © OpenStreetMap contributors，高程来自 Mapzen Terrain Tiles。The terrain header was rendered from a TrackWorm mesh. Roads © OpenStreetMap contributors. Elevation derives from Mapzen Terrain Tiles. [OSM attribution](https://www.openstreetmap.org/copyright) · [Elevation sources](https://github.com/tilezen/joerd/blob/master/docs/data-sources.md)
