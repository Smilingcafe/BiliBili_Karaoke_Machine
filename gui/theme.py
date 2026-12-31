# 点歌姬 GUI 全局主题：色板常量 + QSS 样式表（浅色现代风，对比度≥4.5:1/控件≥3:1）。

# ---- 色板 ----
BG = "#F4F5FA"
SIDEBAR = "#232936"
CARD = "#FFFFFF"
BORDER = "#E5E7EF"
PRIMARY = "#635BFF"
PRIMARY_HOVER = "#4F46E5"
PRIMARY_DOWN = "#4338CA"
TEXT = "#1B1F2A"
TEXT_SECONDARY = "#4B5563"   # 次级文字（白底 ~7.9:1，达标 4.5:1）
SUCCESS = "#10B981"
DANGER = "#EF4444"
DANGER_HOVER = "#DC2626"
WARNING = "#F59E0B"
INFO = "#3B82F6"
HOVER = "#F8F9FC"

# 徽章色（小字≥3:1；深底亮字或亮底深字搭配）
BADGE_LIVE = "#F33238"   # LIVE（白字 ~3.5:1）
BADGE_TOP = "#F1466E"    # 置顶（白字 ~3.2:1）
BADGE_HALT = "#DAA137"   # 暂离（深字 #3A2E05 ~7:1）
BADGE_LOCK = "#9CA3AF"   # 锁定（深字 #374151 ~4.6:1）
BADGE_SC = "#DB2777"     # SC（白字 ~3.9:1）
BADGE_GUARD = "#3B82F6"  # 大航海（白字 ~3.7:1）
BADGE_MEDAL = "#F59E0B"  # 粉丝牌（深字 #7C5200 ~7:1）

# ---- 全局 QSS ----
QSS = """
QWidget {
    font-family: "Microsoft YaHei UI", "Segoe UI";
    font-size: 13px;
    color: #1B1F2A;
    background: transparent;
}
QMainWindow, #root { background: #F4F5FA; }
QWidget#page { background: #F4F5FA; }

/* 侧边栏 */
#sidebar { background: #232936; }
#logo { color: #FFFFFF; font-size: 20px; font-weight: bold; }
#sidebarHint { color: #8A91AC; font-size: 11px; }
#navBtn {
    color: #A5ABC4; text-align: left; padding: 10px 14px;
    border-radius: 8px; border: none; background: transparent; font-size: 14px;
}
#navBtn:hover { background: rgba(255,255,255,0.06); color: #FFFFFF; }
#navBtn:checked { background: #454587; color: #FFFFFF; font-weight: 600; }
#sidebarVersion { color: #8A91AC; font-size: 11px; }

/* 顶部状态栏 */
#pageTitle { font-size: 24px; font-weight: 600; color: #202634; }
#appHeader { background: #F4F5FA; }
#chipRoom {
    font-size: 13px; padding: 4px 12px;
    background: #FFFFFF; border: 1px solid #E5E7EF; border-radius: 12px;
}

/* 卡片 */
#card { background: #FFFFFF; border: 1px solid #E5E7EF; border-radius: 8px; }
#cardTitle { font-size: 14px; font-weight: 600; color: #1B1F2A; }
#hint { color: #4B5563; font-size: 13px; }
#sectionLabel { color: #4B5563; font-size: 13px; font-weight: 600; }
#statValue { font-size: 17px; font-weight: 600; }
#statCaption { color: #4B5563; font-size: 13px; }

/* 错误横幅（非阻塞：浅红底 + 深红字，低高度） */
#banner { background: #FDF6F6; border: 1px solid #FBDBDB; border-radius: 9px; }
#bannerLabel { color: #B91C1C; font-size: 13px; }
#savedLabel { color: #10B981; font-size: 13px; }

/* 按钮（hover/active 高对比：背景明显变化、文字保持深色可读） */
QPushButton {
    background: #FFFFFF; border: 1px solid #E5E7EF; border-radius: 8px;
    padding: 6px 14px; color: #1B1F2A;
}
QPushButton:hover { border-color: #6366F1; background: #EDF0F9; color: #1B1F2A; }
QPushButton:pressed { background: #DDE3F8; color: #1B1F2A; }
QPushButton:focus { outline: none; border: 1px solid #6366F1; }
QPushButton:disabled { color: #9AA1B2; border-color: #EDEFF5; background: #FAFBFC; }
QPushButton[class~="primary"] { background: #6366F1; border: none; color: #FFFFFF; }
QPushButton[class~="primary"]:hover { background: #4F46E5; color: #FFFFFF; }
QPushButton[class~="primary"]:pressed { background: #4338CA; }
QPushButton[class~="danger"] { background: #EF4444; border: none; color: #FFFFFF; }
QPushButton[class~="danger"]:hover { background: #DC2626; color: #FFFFFF; }
QPushButton[class~="success"] { background: #10B981; border: none; color: #FFFFFF; }
QPushButton[class~="success"]:hover { background: #059669; color: #FFFFFF; }
/* 状态态（浅紫底 + indigo 字，非实底）：与操作实底按钮形成「状态=浅、操作=实」层级 */
QPushButton[class~="passive"] { background: #EEF2FF; border: none; color: #4F46E5; font-weight: 600; }
QPushButton[class~="passive"]:hover { background: #E0E7FF; color: #4338CA; }
QPushButton[class~="danger-ghost"] { background: #FFFFFF; color: #DC2626; border: 1px solid #FECACA; }
QPushButton[class~="danger-ghost"]:hover { background: #FEF2F2; border-color: #EF4444; }
QPushButton[class~="ghost"] { background: #FFFFFF; border: 1px solid #E5E7EF; }
QPushButton[class~="ghost"]:hover { border-color: #6366F1; background: #EDF0F9; }
QPushButton[class~="link"] { background: transparent; border: none; color: #4F46E5; padding: 3px 8px; }
QPushButton[class~="link"]:hover { color: #4338CA; background: #EEF2FF; border-radius: 6px; }
QPushButton[class~="link-danger"] { background: transparent; border: none; color: #EF4444; padding: 3px 8px; }
QPushButton[class~="link-danger"]:hover { background: #FEF2F2; border-radius: 6px; }
QPushButton[class~="mini"] { padding: 3px 10px; font-size: 13px; }

/* 队列行操作工具条（展开态）：整行浅色底 + 顶部细分隔线，按钮均分布局 */
QWidget#rowActions {
    background: #F6F8FD; border-top: 1px solid #E5E7EF;
    border-radius: 0 0 8px 8px;
}
QWidget#rowActions QPushButton { min-width: 52px; }

/* 设置页左导航按钮（胶囊，悬停高对比、选中 indigo 实底） */
#secNavBtn {
    text-align: left; padding: 8px 14px; border-radius: 8px;
    border: none; background: transparent; color: #4B5563; font-size: 13px;
}
#secNavBtn:hover { background: #E7EBF8; color: #1B1F2A; }
#secNavBtn:checked { background: #E9E8FF; color: #4940CB; font-weight: 600; }

/* 输入控件 */
QLineEdit, QPlainTextEdit, QTextEdit, QSpinBox, QDoubleSpinBox, QComboBox, QDateTimeEdit {
    background: #FFFFFF; border: 1px solid #E5E7EF; border-radius: 8px;
    padding: 6px 10px; selection-background-color: #6366F1; selection-color: #FFFFFF;
    placeholder-text-color: #6B7280;
}
QLineEdit:focus, QPlainTextEdit:focus, QTextEdit:focus,
QSpinBox:focus, QDoubleSpinBox:focus, QComboBox:focus, QDateTimeEdit:focus { border: 1px solid #6366F1; }
QLineEdit:disabled, QSpinBox:disabled, QDoubleSpinBox:disabled { background: #FFFFFF; color: #6B7280; }
QLabel#inputUnit { color: #4B5563; font-size: 12px; font-weight: 600; background: transparent; }
QComboBox::drop-down { border: none; width: 22px; }
QComboBox QAbstractItemView, QComboBox QAbstractItemView::viewport {
    background: #FFFFFF; color: #1B1F2A; border: 1px solid #E5E7EF; border-radius: 8px;
    selection-background-color: #EEF2FF; selection-color: #4F46E5; outline: 0; padding: 4px;
}
QComboBox QAbstractItemView::item {
    background: #FFFFFF; color: #1B1F2A; min-height: 26px; padding: 4px 10px;
}
QComboBox QAbstractItemView::item:hover { background: #F1F3FF; color: #3730A3; }
QComboBox QAbstractItemView::item:selected { background: #6366F1; color: #FFFFFF; }
QSpinBox::up-button, QSpinBox::down-button,
QDoubleSpinBox::up-button, QDoubleSpinBox::down-button { border: none; width: 16px; background: transparent; }
QDateTimeEdit::drop-down { border: none; width: 22px; }

/* 外观参数滑块：24px 的深色手柄与 8px 轨道分层明确；避免浅色小圆点在
   白色设置页中难以定位。右侧数值框提供精确值，不需要目测滑块位置。 */
QSlider {
    min-height: 30px;
}
QSlider::groove:horizontal {
    height: 8px; border-radius: 4px; background: #D7DBE8;
    border: 1px solid #C4CADB;
}
QSlider::sub-page:horizontal { border-radius: 4px; background: #6366F1; }
QSlider::add-page:horizontal { border-radius: 4px; background: #E7EAF2; }
QSlider::handle:horizontal {
    width: 20px; height: 20px; margin: -7px 0;
    border-radius: 10px; border: 3px solid #FFFFFF; background: #3730A3;
}
QSlider::handle:horizontal:hover { background: #4F46E5; border-color: #EEF2FF; }
QSlider::handle:horizontal:pressed { background: #312E81; border-color: #C7D2FE; }
QSlider:focus::groove:horizontal { border: 2px solid #818CF8; }

/* 复选框 / 单选框 */
QCheckBox { spacing: 6px; }
QCheckBox::indicator, QRadioButton::indicator {
    width: 16px; height: 16px; border-radius: 4px; border: 1px solid #D8DBE6; background: #FFFFFF;
}
QRadioButton::indicator { border-radius: 8px; }
QCheckBox::indicator:hover, QRadioButton::indicator:hover { border-color: #6366F1; }
QCheckBox::indicator:checked, QRadioButton::indicator:checked { background: #6366F1; border-color: #6366F1; }

/* 列表 */
QListWidget, QTreeWidget {
    background: #FFFFFF; border: 1px solid #E5E7EF; border-radius: 8px; outline: 0;
}
QListWidget::item { border-bottom: 1px solid #F0F1F6; padding: 2px; }
QListWidget::item:selected { background: #E0E7FF; color: #3730A3; }
QListWidget::item:hover { background: #EEF2FF; color: #1B1F2A; }

/* 表格 */
QTableWidget, QTableView {
    background: #FFFFFF; border: 1px solid #E5E7EF; border-radius: 8px;
    gridline-color: transparent; outline: 0; alternate-background-color: #FAFBFF;
}
QTableWidget::item, QTableView::item { padding: 4px 8px; border: none; }
QTableWidget::item:hover, QTableView::item:hover { background: #EEF2FF; }
QTableWidget::item:selected, QTableView::item:selected { background: #E0E7FF; color: #3730A3; }
QHeaderView::section {
    background: #F8F9FC; color: #4B5563; font-size: 13px; font-weight: 600;
    border: none; border-bottom: 1px solid #E5E7EF; padding: 7px 8px;
}
QTableCornerButton::section { background: #F8F9FC; border: none; }

/* Tab */
QTabWidget::pane { border: none; background: transparent; }
QTabBar::tab {
    background: transparent; color: #4B5563; padding: 8px 18px;
    border: none; border-bottom: 2px solid transparent; font-size: 13px;
}
QTabBar::tab:selected { color: #6366F1; border-bottom: 2px solid #6366F1; font-weight: 600; }
QTabBar::tab:hover { color: #4338CA; background: #EEF2FF; border-radius: 8px 8px 0 0; }

/* 滚动区 */
QScrollArea { background: transparent; border: none; }
QScrollBar:vertical { background: transparent; width: 8px; margin: 0; }
QScrollBar::handle:vertical { background: #D9DCE6; border-radius: 4px; min-height: 30px; }
QScrollBar::handle:vertical:hover { background: #C3C8D8; }
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0; }
QScrollBar:horizontal { background: transparent; height: 8px; }
QScrollBar::handle:horizontal { background: #D9DCE6; border-radius: 4px; min-width: 30px; }
QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal { width: 0; }

/* 旧 #secNav（QListWidget 导航）已由 #secNavBtn 按钮组取代，样式随文件保存不再引用 */

/* 标准对话框：统一使用浅色 Qt 控件，避免系统深色原生控件和深色文字混用。 */
QDialog { background: #F4F5FA; color: #1B1F2A; }
QMessageBox { background: #FFFFFF; color: #1B1F2A; }
QMessageBox QLabel, QColorDialog QLabel, QInputDialog QLabel, QFileDialog QLabel {
    color: #1B1F2A; background: transparent;
}
QMessageBox QPushButton, QColorDialog QPushButton, QInputDialog QPushButton, QFileDialog QPushButton {
    min-width: 72px; background: #FFFFFF; color: #1B1F2A;
    border: 1px solid #E5E7EF; border-radius: 8px; padding: 6px 14px;
}
QMessageBox QPushButton:hover, QColorDialog QPushButton:hover,
QInputDialog QPushButton:hover, QFileDialog QPushButton:hover {
    background: #EDF0F9; color: #1B1F2A; border-color: #6366F1;
}
QColorDialog, QInputDialog, QFileDialog { background: #F4F5FA; color: #1B1F2A; }
QToolTip { background: #1B1F2A; color: #FFFFFF; border: none; padding: 5px 8px; }
QSplitter::handle { background: transparent; }
QMenu {
    background: #FFFFFF; border: 1px solid #E5E7EF; border-radius: 8px; padding: 4px;
}
QMenu::item { padding: 6px 20px; border-radius: 6px; }
QMenu::item:selected { background: #EEF2FF; color: #4F46E5; }
QMenu::item:disabled { color: #9AA1B2; }
#queuePanel { background: #FFFFFF; border: 1px solid #E5E7EF; border-radius: 8px; }
#queueHeader { background: #F8F9FC; border-bottom: 1px solid #E5E7EF; }
#queueHeader QLabel { font-size: 12px; color: #657087; font-weight: 600; }
QListWidget#queueList { border: none; border-radius: 0; }
QListWidget#queueList::item { padding: 0; border-bottom: 1px solid #EFF1F6; }
QListWidget#queueList::item:hover { background: #F5F6FC; }
QListWidget#queueList::item:selected { background: #EAE9FF; }
QLabel#queueFooter { color: #778198; font-size: 11px; padding: 3px 10px; }
"""
