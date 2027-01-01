# BiliBili点歌姬

面向 Bilibili 直播间的本地点歌板，由 PySide6 桌面管理端、本地 Flask 服务和 OBS 浏览器源舞台组成。弹幕、Super Chat 与手动操作共用同一套队列和规则逻辑。

## 功能

- 两种弹幕读取方式：直播间房间号、Bilibili 开放平台身份码。身份码方式需要在设置中填写自己的开放平台开发者凭据，程序不内置开发者密钥。设置页提供弹幕监视面板。
- 弹幕、SC 与手动点歌。支持冷却、黑名单、身份资格、替换、暂离，以及按歌名或序号取消点歌；SC 可分别设置是否无视点歌总开关及队列/个人上限。
- 粉丝牌资格限定为当前直播间主播的粉丝牌，可设置最低等级及是否必须点亮；大航海资格可独立设置。
- 队列管理：置顶、置底、组内拖动排序、开始/完成演唱、锁定、删除、取消及撤销。锁定歌曲仍可排序，但不能删除、取消或改变演唱状态；歌名与点歌人 ID 支持快捷复制。
- 数据管理：演唱历史、按歌曲/用户查看、历史导入、分页和统计数据。统计包含 SC 点歌数量，不统计 SC 总金额；队列页的已唱展示计数可单独清空，不删除历史。
- OBS/直播姬浏览器源舞台。标题、要求栏、队列、多个公告等分区可分别显示和排序，滚动方式、字体、颜色与主题可调。歌曲变化时保持滚动位置，首次滚动前使用配置的停留延迟。
- 主题保存完整舞台外观，包括公告文字；主题可在独立编辑界面和预览端口中编辑，不影响当前舞台。分享主题前请自行清空个人文字与资源。
- 房间号模式可选扫码登录，以改善平台允许返回的用户信息完整性；不保证平台隐藏的信息能够取得。登录凭据只保存在本机，可在“直播间”页删除。
- 歌单 Excel 导入导出。

## 环境要求

- 已验证的运行环境：Windows x64、CPython 3.12。
- 便携版内置 Python 运行时及必要依赖，不要求电脑另行安装 Python。
- 源码版需要准备 Python 和 `requirements.txt` 中的依赖；其他系统或 Python 版本不在当前便携包的验证范围内。

## 下载与启动

### Windows 单文件版

从 [Releases](https://github.com/Smilingcafe/BiliBili_Karaoke_Machine/releases) 下载 Windows x64 的 `.exe` 附件，放入单独的可写文件夹，双击启动，无需安装 Python。首次运行会在程序旁创建 `config` 文件夹。更新前请退出程序，替换 EXE 并保留 `config` 文件夹。分享时只发送 EXE。

### 旧版便携 ZIP

从 [Releases](https://github.com/Smilingcafe/BiliBili_Karaoke_Machine/releases) 下载名称包含 `portable` 的 Windows ZIP 附件，完整解压到可写目录，双击 `启动点歌姬.bat`。

便携包包含 `runtime/` 与 `vendor/`，启动脚本使用包内 `runtime/python.exe`，不需要安装全局 Python，也不会自动向全局环境安装依赖。不要单独移动启动脚本、运行时或依赖目录。校验附件可用于检查 ZIP 完整性。

GitHub 自动生成的 **Source code (zip/tar.gz)** 是源码包，不包含 `runtime/` 或 `vendor/`，不是解压即用的便携版。私密仓库的下载需要有访问权限的账号。

### 源码版

在源码根目录执行以下命令。建议使用独立虚拟环境，避免影响全局依赖：

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe main.py --system-deps
```

不需要桌面界面时（例如只提供浏览器源）：

```powershell
.\.venv\Scripts\python.exe main.py --no-gui --system-deps
```

源码版的 `启动点歌姬.bat` 使用 Python Launcher 的 3.12 解释器，没有 Launcher 时回退到 `python`；它不会自动选择上面的 `.venv`。使用虚拟环境时请按示例命令启动。

程序按自身所在目录定位资源与默认数据目录，从快捷方式或其他目录启动不改变数据位置。同一目录重复启动会拒绝创建第二个实例并尝试唤起已有 GUI；不同目录的副本使用各自数据目录，可分别运行。

## OBS / 直播姬浏览器源

浏览器源地址使用本机服务实际监听的端口，可在桌面端“设置 → 直播间”中查看：

```text
http://127.0.0.1:<实际端口>/stage
```

管理 GUI 使用独立的本机可用端口；舞台端口可以在“设置 → 直播间”中自定义，被占用时会自动避让。请以界面显示的实际舞台地址为准，不要假定端口始终为 `32768`。也可用 `--port` 指定本次启动的首选舞台端口。

舞台外观主要在“设置 → 点歌板外观”调整，“皮肤”页用于主题管理与编辑。项目不再提供独立的 `/recent` 点歌历史浏览器源。

## 目录说明

```text
app/       点歌业务、SQLite、配置、Bilibili 接入与 Flask API
gui/       PySide6 桌面管理界面
web/       OBS 浏览器源页面、脚本、样式与内置字体
docs/      运行与维护说明
config/    本机运行数据；源码仓库仅保留说明与已审查的主题定义
runtime/   便携版内置 Python（源码不提交）
vendor/    便携版内置依赖（源码不提交）
```

各模块职责见 [项目结构.md](项目结构.md)。`docs/` 中包含更详细的维护资料；涉及下载和启动时，以本页对源码版、便携版的区分为准。

## 数据与隐私

队列、配置、日志、登录状态和自定义资源默认存放在程序目录的 `config/` 中。当前队列使用 `queue.db`，历史使用 `history.db`；首次启动自动创建缺失的运行数据库。清理日志不会删除点歌历史，历史可由管理端管理。

需要把数据放到便携盘或独立目录时，设置环境变量 `STAGE_DATA_DIR`。相对路径以程序根目录为基准，不受当前工作目录影响。

全新便携包不含个人运行数据，首次使用需要设置直播间和登录信息。

更新已有程序前请备份 `config/`。增量包用于保留用户数据的程序更新；完整便携包用于全新解压，不要用其中的同名主题覆盖自己的主题。不要让多个副本共享同一个 `STAGE_DATA_DIR`，否则它们不再是数据隔离的实例。

请勿将 Cookie、身份码、开发者密钥、用户数据或数据库提交到仓库、Issue 或日志附件中。源码副本不包含 `runtime/`、`vendor/`、数据库、日志、导出表格与用户数据；仅保留经过审查的 `config/theme/` 主题定义。删除主题会删除对应的整个主题文件夹，操作前请备份需要保留的资源。

## 许可

未另行标注许可证的原创代码和文档采用 [GNU Affero General Public License v3.0](LICENSE)（AGPL-3.0-only）。第三方 Python 依赖、Qt/PySide6、内置字体以及用户自行添加的资源仍适用各自许可证，不因本项目采用 AGPL 而被重新授权。

将本程序作为网络服务提供给其他用户时，需要按 AGPL 第 13 条向这些用户提供运行版本的对应源代码。第三方组件清单见 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)，许可适用范围见 [NOTICE](NOTICE)，Qt/PySide6 相关的 GPL/LGPL 完整文本见 [LICENSES](LICENSES)，便携包与发布注意事项见 [PUBLISHING.md](PUBLISHING.md)。

## 反馈

提交 Issue 或 PR 前请阅读 [CONTRIBUTING.md](CONTRIBUTING.md)。请勿提交无权公开的代码或资源，也不要附上直播凭据、Cookie、日志和用户数据库。
