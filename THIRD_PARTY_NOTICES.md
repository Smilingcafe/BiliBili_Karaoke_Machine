# 第三方组件与声明

本文件列出当前源码构建/运行会安装或可选分发的第三方组件。它们不因项目采用 AGPL-3.0 而被重新授权；应继续适用各自的许可证。源码仓库通过 `requirements.txt` 安装 Python 依赖，默认不提交 `vendor/`。

## Python 运行时

| 组件 | 锁定版本 | 许可证/声明 |
| --- | ---: | --- |
| PySide6_Essentials、shiboken6 | 6.11.2 | 本项目的便携包选择 LGPL-3.0-only 选项；完整 LGPL 与 GPL 正文见 `LICENSES/`，Qt/PySide6 的二进制分发须另行遵守其 LGPL 义务。 |
| Flask、click、idna、MarkupSafe、Werkzeug | 3.1.3 / 8.5.0 / 3.19 / 3.0.3 / 3.1.8 | BSD-3-Clause |
| requests、websocket-client | 2.34.2 / 1.9.0 | Apache-2.0 |
| openpyxl、Brotli、charset-normalizer、et_xmlfile、urllib3 | 3.1.5 / 1.2.0 / 3.5.1 / 2.0.0 / 2.7.0 | MIT |
| certifi | 2026.7.22 | MPL-2.0 |
| qrcode | 8.2 | BSD |
| blinker | 1.9.0 | MIT |
| colorama、itsdangerous、Jinja2 | 0.4.6 / 2.2.0 / 3.1.6 | BSD-3-Clause |

依赖版本以 [requirements.txt](requirements.txt) 为准。安装器从 PyPI 获取的包会携带其对应的许可证元数据；若制作含二进制依赖的离线/便携包，必须将这些许可证一并随包提供。

## 内置字体

- `web/font/ZCOOLKuaiLe-Regular.ttf`：SIL Open Font License 1.1；完整文本保留在同目录 `OFL-1.1.txt`。
- `web/font/HarmonyOS_Sans_SC_Regular.ttf`：适用随文件 `HarmonyOS-Sans-LICENSE.txt` 保留的完整 HarmonyOS Sans Fonts License Agreement；该许可允许将**未修改**字体随软件嵌入、捆绑和再分发，但要求显著告知、保留协议，并禁止单独分发或修改字体。

两款字体通过基础舞台 CSS 的 `@font-face` 注册，可在“自定义字体”中选择；它们不因本项目采用 AGPL-3.0 而被重新授权。仓库不再附带含图片的内置主题。

## 测试工具

- `tools/弹幕模拟器.py` 是独立的手动弹幕/SC 注入工具；`tools/自测试.py` 使用临时数据目录完成项目自测试。两者都不属于程序运行时依赖，也不要求额外第三方包。

## Qt/PySide6 提示

桌面程序使用 PySide6/Qt 动态库。若分发预装二进制的应用包，需显著告知用户其 LGPL 权利，并按上游要求提供对应源码或明确的取得方式。便携包必须保留 `LICENSES/GPL-3.0-only.txt`、`LICENSES/LGPL-3.0-only.txt` 及 `vendor/` 内各包自带的许可证文件。Qt 的官方说明：<https://www.qt.io/development/open-source-lgpl-obligations>。
