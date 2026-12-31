# GitHub 发布检查单

## 当前许可状态

根目录 [LICENSE](LICENSE) 是 GNU 官方未修改的 AGPL-3.0 正文。除第三方文件外，仓库中的原创代码和文档按 AGPL-3.0-only 发布；[NOTICE](NOTICE) 和 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md) 记录适用范围与例外。`LICENSES/` 补充便携包中 Qt/PySide6 选择的 GPL-3.0-only 与 LGPL-3.0-only 正文；内置字体旁保留各自完整许可。

当前运行时依赖的许可证与 AGPL-3.0 可共存：PySide6/Qt 应使用其 LGPLv3 许可选项并遵守动态链接再分发义务；其余运行时依赖采用 BSD、MIT、Apache-2.0、MPL-2.0 或上游随包许可。该结论不替代对以后新增依赖和资源的复核。

## 首次公开前

1. 在 GitHub 仓库设置中选择 `AGPL-3.0`，并确认根目录 `LICENSE`、`NOTICE`、`THIRD_PARTY_NOTICES.md` 均被提交。
2. 在仓库简介或首个 Release 填写可访问的源码地址。若服务通过局域网或公网提供给其他用户，必须依 AGPL 第 13 条向这些用户提供对应源码；建议在服务页面、部署说明或关于页直接链接到对应的 Git tag/commit。
3. 检查 `.gitignore` 已生效：不得提交 `vendor/`、`runtime/`、`node_modules/`、数据库、日志、截图、导出的 Excel、Cookie、身份码、直播密钥或用户数据。公开仓库的 `config/` 只允许经过审查的 `config/theme/` 和 `config/README.md`。
4. 核对所有新增字体、图片、主题和图标都具有可公开再分发的许可，并保留各自的许可文本。
5. 以 `requirements.txt` 在干净 Python 3.12 环境重新安装并运行启动检查。

## 便携式 Windows 包

若发布包内含 `vendor/` 或 Qt/PySide6 二进制文件，除本项目 AGPL 外还必须随包保留全部第三方许可证、版权声明及其要求的源码/获取方式；至少包括 `LICENSES/`、`web/font/` 中的字体许可证以及 `vendor/` 内随包许可证。Qt 的 LGPL 分发义务见 <https://www.qt.io/development/open-source-lgpl-obligations>。

本文件是发布操作检查单，不构成法律意见；涉及平台条款、商业素材或新引入资源时，应由权利人或专业人士作最终确认。
