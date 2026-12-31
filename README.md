# 点歌姬

面向 Bilibili 直播间的本地点歌板，由 PySide6 桌面管理端、本地 Flask 服务和 OBS 浏览器源舞台组成。弹幕、Super Chat 与手动操作共用同一套队列和规则逻辑。

## 功能

- 两种弹幕读取方式：Bilibili 开放平台身份码、直播间房间号。设置页提供弹幕监视面板。
- 弹幕与 SC 点歌。支持冷却、黑名单、优先级、替换、暂停，以及按歌名或序号取消点歌。
- 队列管理：置顶、置底、暂离、手动排序，并显示身份、粉丝牌与 SC 标记。
- OBS/直播姬浏览器源舞台。标题、要求栏、队列、公告栏等分区可分别显示和排序，滚动方式、字体与主题可调。
- 可选扫码登录，用于读取未脱敏的直播间用户信息。登录凭据只保存在本机，可在“直播间”页删除。
- 歌单 Excel 导入导出。
- `tools/` 提供弹幕注入模拟器和隔离数据目录的自测试脚本。

## 环境要求

- Windows x64
- CPython 3.12

## 启动

项目支持两种依赖来源。便携式发布包可使用根目录 `vendor/`（内置依赖，无需安装第三方包）；GitHub 源码副本不携带该目录：

```powershell
python main.py
```

也可以改用当前 Python 环境的依赖：

```powershell
python -m pip install -r requirements.txt
python main.py --system-deps
```

不需要桌面界面时（例如只提供浏览器源）：

```powershell
python main.py --no-gui --system-deps
```

Windows 下可以直接双击 `启动点歌姬.bat`。它优先使用 Python Launcher 的 3.12 解释器，未安装时回退到 `python`。程序按自身所在目录定位资源与默认数据目录，从快捷方式或其他目录启动都不受影响。

## OBS / 直播姬浏览器源

浏览器源地址使用本机服务实际监听的端口，可在桌面端“设置 → 直播间”中查看：

```text
http://127.0.0.1:<实际端口>/stage
```

端口被占用时程序会尝试其他可用端口；舞台外观在“皮肤”页配置。

## 目录说明

```text
app/       点歌业务、SQLite、配置、Bilibili 接入与 Flask API
gui/       PySide6 桌面管理界面
web/       OBS 浏览器源页面、脚本、样式与内置字体
tools/     弹幕/SC 注入工具与隔离自测试脚本
docs/      运行与维护说明
config/    本机运行数据；公开仓库仅保留已审查的主题定义
vendor/    可选的便携式依赖目录（公开源码不提交）
```

各模块职责见 [项目结构.md](项目结构.md)，运行细节见 [docs/运行说明.md](docs/运行说明.md)。

## 数据与隐私

队列、配置、日志、登录状态和自定义资源默认存放在程序目录下的数据目录中，彼此隔离保存。历史记录与运行队列分别管理；清理日志不会删除点歌历史，历史可由管理端管理。

需要把数据放到便携盘或独立目录时，设置环境变量 `STAGE_DATA_DIR`。相对路径以程序根目录为基准，不受当前工作目录影响。

请勿将 Cookie、身份码、房间密钥、用户数据或数据库提交到仓库、Issue 或日志附件中。GitHub 安全源码副本不包含 `vendor/`、数据库、日志、导出表格与用户数据；其中仅保留经过审查的 `config/theme/` 自定义主题定义。

## 许可

未另行标注许可证的原创代码和文档采用 [GNU Affero General Public License v3.0](LICENSE)（AGPL-3.0-only）。第三方 Python 依赖、Qt/PySide6、内置字体以及用户自行添加的资源仍适用各自许可证，不因本项目采用 AGPL 而被重新授权。

将本程序作为网络服务提供给其他用户时，需要按 AGPL 第 13 条向这些用户提供运行版本的对应源代码。第三方组件清单见 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)，许可适用范围见 [NOTICE](NOTICE)，Qt/PySide6 相关的 GPL/LGPL 完整文本见 [LICENSES](LICENSES)，便携包与发布注意事项见 [PUBLISHING.md](PUBLISHING.md)。

## 反馈

提交 Issue 或 PR 前请阅读 [CONTRIBUTING.md](CONTRIBUTING.md)。请勿提交无权公开的代码或资源，也不要附上直播凭据、Cookie、日志和用户数据库。
