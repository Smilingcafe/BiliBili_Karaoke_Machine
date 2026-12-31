# 点歌姬维护交接

更新日期：2026-09-19。

## 当前布局

程序文件已直接放在仓库根目录：`main.py`、`app/`、`gui/`、`web/`、`docs/` 与可选的 `vendor/` 并列；`tools/` 包含 `弹幕模拟器.py`（手动注入弹幕和 SC）、`自测试.py`（临时数据业务回归）和 `界面自测试.py`（临时数据离屏 GUI 回归）。本轮桌面改版和验证边界见 `docs/GUI改版说明.md`。

详尽的目录职责见 [项目结构.md](项目结构.md)，日常运行和依赖安装见 [docs/运行说明.md](docs/运行说明.md)，发布前检查见 [PUBLISHING.md](PUBLISHING.md)。

## 运行与数据隔离

```powershell
python main.py
python main.py --no-gui --system-deps
```

- 默认数据目录：程序根目录的 `config\`。
- 调试时请隔离数据：`$env:STAGE_DATA_DIR = "$env:TEMP\stage-test"`。
- `--system-deps` 使用当前 Python 环境的依赖；省略它时，若根目录存在 `vendor/`，程序优先使用该目录。
- 主服务会维护单实例锁；第二次启动会尝试打开正在运行的管理页。

## 关键模块

- `app/blive.py`：Bilibili 开放平台和房间号弹幕通道、心跳、压缩包解码与消息归一化。
- `app/manager.py`：点歌指令、资格判断、冷却、排序、合并、暂停和取消。
- `app/db.py`：SQLite 数据库与数据枚举。
- `app/api.py`：本地 REST/SSE、静态舞台资源和测试注入接口。
- `gui/pages/settings_page.py`：直播间连接、舞台外观和弹幕监视设置。
- `web/js/obs.js`：OBS/直播姬浏览器源的舞台、滚动和缩放渲染。

修改 `web/js/obs.js` 或 `web/css/obs.css` 后，应同步递增 `web/stage.html` 的资源版本参数，避免 OBS 使用缓存脚本。

## 许可与发布

仓库原创代码和文档采用 AGPL-3.0-only；完整许可证见 [LICENSE](LICENSE)。第三方 Python 包、Qt/PySide6、字体和主题资源继续适用各自许可证，详见 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md) 与 [LICENSES](LICENSES)。若对局域网或公网用户提供服务，部署者必须依 AGPL 第 13 条提供对应源码。
