"""Application shell, selection, persistence and background work coordination."""
from __future__ import annotations

import json
from copy import deepcopy
from dataclasses import asdict, replace
from pathlib import Path
from threading import Event

from PySide6.QtCore import QByteArray, QEvent, QMimeData, QPointF, QSettings, QSize, QStandardPaths, Qt, QTimer, Slot
from PySide6.QtGui import QBrush, QColor, QIcon, QImage, QPalette
from PySide6.QtWidgets import (
    QAbstractSpinBox, QApplication, QButtonGroup, QDialog, QFileDialog, QFrame,
    QHBoxLayout, QLineEdit, QMainWindow, QPlainTextEdit, QProgressBar, QSizePolicy, QTextEdit, QToolButton,
    QVBoxLayout, QWidget,
)

from .canvas import Canvas, KEY, MOD
from .controls import ExportDialog, Inspector, ZoomSlider, button, label
from .jobs import ExportOptions, Jobs, PreviewCache, export_batch
from .model import (Board, History, PRESETS, Pose, Project, STATUSES, Style, read_mark,
                    atomic_write, dimensions, from_fields, scan_paths, uid)
from .render import SOURCE_LIMIT, picture_size, read_picture, rotate_photo
from .theme import DARK, LIGHT, app_icon, checker, icon, stylesheet, titlebar
from .ui import CommandButton, Dialog, MenuToolButton, PopupMenu
from .tutorial import Tours
from .typography import ui_font
from .window_frame import WindowsFrame

MIME_TYPE = "application/x-imageflow-selection"
IMAGE_FILTER = "图片 (*.jpg *.jpeg *.png *.webp *.bmp)"


def save_clipboard_image(image, location):
    location.parent.mkdir(parents=True, exist_ok=True)
    if not image.save(str(location), "PNG"):
        raise OSError("无法保存剪贴板图片。")
    return [str(location)]


class Window(QMainWindow):
    def __init__(self, data_root=None):
        super().__init__()
        self.setWindowTitle(QApplication.applicationDisplayName())
        self.cutout_enabled = QApplication.instance().property("cutoutEnabled") is not False
        self.setAcceptDrops(True)
        self.setMinimumSize(840, 430)
        available = QApplication.primaryScreen().availableGeometry()
        self.resize(min(1440, available.width() - 30), min(900, available.height() - 48))
        self.data_root = Path(data_root or QStandardPaths.writableLocation(
            QStandardPaths.StandardLocation.AppLocalDataLocation))
        self.recovery = self.data_root / "recovery.json"
        self.settings = QSettings(str(self.data_root / "preferences.ini"), QSettings.Format.IniFormat)
        self.project = Project()
        self.clipboard = QApplication.clipboard()
        self.file = None
        self.dirty = False
        self.project_epoch = 0
        self.selection = set()
        self.current_id = None
        self.mark_id = None
        self.styles = {kind: self.load_setting(f"style/{kind}", Style, Style())
                       for kind in ("measure", "text")}
        self.templates = self.settings.value("markTemplates", ["尺寸见图", "Size Guide"], list)
        self.export_options = self.load_setting("export", ExportOptions, ExportOptions())
        recovered = self.restore_recovery()
        self.history = History(self.project)
        self.colors = LIGHT
        self.checker = QBrush()
        self.icon_buttons = []
        self.preview_cache = PreviewCache()
        self.preview_wanted = []
        self.preview_running = set()
        self.preview_errors = {}
        self.previews = Jobs(1, self)
        self.previews.finished.connect(self.preview_done)
        self.jobs = Jobs(1, self)
        self.jobs.finished.connect(self.job_done)
        self.jobs.progress.connect(self.export_progress)
        self.cutouts = None
        if self.cutout_enabled:
            from .cutout_worker import CUTOUT_MODES, CutoutJob

            self.cutout_modes = CUTOUT_MODES
            self.cutout_mode = self.settings.value("cutout/mode", "smart", str)
            if self.cutout_mode not in self.cutout_modes.values():
                self.cutout_mode = "smart"
            self.cutouts = CutoutJob(self)
            self.cutouts.finished.connect(self.cutout_done)
            self.cutouts.progress.connect(self.cutout_progress)
        self.cancel_export = None
        self.export_ui = None
        self.last_export = None
        self.closing_after_export = False
        self.recovery_timer = QTimer(self, interval=550, singleShot=True)
        self.recovery_timer.timeout.connect(self.autosave)
        self.native_frame = WindowsFrame(self)
        self.build()
        self.tours = Tours(self)
        self.inspector.verticalScrollBar().valueChanged.connect(self.tours.place)
        self.theme_mode = self.settings.value("theme", "system")
        QApplication.instance().styleHints().colorSchemeChanged.connect(self.apply_theme)
        self.apply_theme()
        self.native_frame.apply()
        QApplication.instance().installEventFilter(self)
        saved_geometry = self.settings.value("window/geometry")
        if isinstance(saved_geometry, QByteArray):
            self.restoreGeometry(saved_geometry)
        self.canvas.set_zoom(self.settings.value("workspace/zoom", 100, int))
        self.sync(reflow=True)
        if recovered:
            self.notify(f"已恢复自动保存的项目 · {len(self.project.boards)} 张图片")
        elif self.recovery.exists():
            self.notify("自动恢复文件无法读取。")

    def load_setting(self, key, cls, default):
        try:
            return from_fields(cls, json.loads(self.settings.value(key, "{}")))
        except (TypeError, ValueError):
            return default

    def store_setting(self, key, value):
        self.settings.setValue(key, json.dumps(asdict(value), ensure_ascii=False))

    def build(self):
        base = QWidget()
        self.setCentralWidget(base)
        self.structure = QVBoxLayout(base)
        self.structure.setContentsMargins(0, 0, 0, 0)
        self.structure.setSpacing(0)
        self.create_top()
        middle = QWidget()
        layout = QHBoxLayout(middle)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        self.structure.addWidget(middle, 1)
        self.canvas = Canvas(self)
        self.tool_group = QButtonGroup(self)
        self.tool_group.setExclusive(True)
        layout.addWidget(self.create_rail())
        layout.addWidget(self.create_workspace(), 1)
        layout.addWidget(self.create_inspector_dock())
        self.create_bottom()

    def create_workspace(self):
        workspace = QWidget()
        stack = QVBoxLayout(workspace)
        stack.setContentsMargins(0, 0, 0, 0)
        stack.setSpacing(0)
        self.focus_toolbar, actions = self.bar("focus")
        actions.setContentsMargins(14, 6, 14, 6)
        self.focus_button = self.toolbar_button("previous", "返回总览", "返回多画板总览  Esc",
                                               lambda: self.canvas.set_focus(), compact=True)
        actions.addWidget(self.focus_button)
        actions.addStretch()
        self.focus_toolbar.hide()
        stack.addWidget(self.focus_toolbar)
        stack.addWidget(self.canvas, 1)
        return workspace

    def create_inspector_dock(self):
        dock = QFrame()
        self.inspector_dock = dock
        stack = QVBoxLayout(dock)
        stack.setContentsMargins(0, 0, 0, 0)
        stack.setSpacing(0)
        self.inspector = Inspector(self)
        stack.addWidget(self.inspector, 1)

        footer = QFrame()
        footer.setObjectName("inspectorFooter")
        action = QVBoxLayout(footer)
        action.setContentsMargins(12, 8, 12, 8)
        self.export_button = self.toolbar_button("export", "批量导出", "批量导出  Ctrl+Shift+S",
                                                 self.export_dialog, primary=True)
        self.export_button.setProperty("exportAction", True)
        self.export_button.setIconSize(QSize(23, 23))
        self.export_button.setFixedHeight(44)
        action.addWidget(self.export_button)
        stack.addWidget(footer)
        return dock

    def bar(self, place, direction=QHBoxLayout):
        frame = QFrame()
        frame.setProperty("bar", place)
        layout = direction(frame)
        layout.setContentsMargins(12, 7, 12, 7)
        layout.setSpacing(7)
        return frame, layout

    def toolbar_button(self, image, text, tooltip, action=None, primary=False, toggle=False, compact=False):
        item = CommandButton(text) if text else MenuToolButton()
        if isinstance(item, QToolButton):
            item.setProperty("flat", True)
            item.setFixedSize(32, 32)
        item.setProperty("primary", primary)
        item.setProperty("compact", compact)
        item.setIconSize(QSize(16 if compact else 19, 16 if compact else 19))
        item.setCheckable(toggle)
        item.setToolTip(tooltip)
        item.setAccessibleName(tooltip)
        item.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        if action:
            item.clicked.connect(action)
        self.icon_buttons.append((item, image, primary))
        return item

    def create_top(self):
        header, line = self.bar("top")
        self.header = header
        line.setContentsMargins(11, 9, 13, 9)
        line.setSpacing(8)
        self.structure.addWidget(header)
        brand = self.toolbar_button("brand", "", "ImageFlow 项目菜单")
        brand.setText("ImageFlow")
        brand.setFont(ui_font("brand"))
        brand.setProperty("brand", True)
        brand.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        brand.setFixedSize(132, 35)
        brand.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        menu = PopupMenu(brand)
        for title, action in (("新建项目", self.new_project), ("打开项目…", self.open_project),
                              ("保存项目  Ctrl+S", lambda: self.save_project()),
                              ("项目另存为…", lambda: self.save_project(force=True)),
                              ("导入文件夹…", self.import_folder)):
            menu.addAction(title, action)
        brand.setMenu(menu)
        self.project_button = brand
        line.addWidget(brand)
        line.addSpacing(5)
        self.import_button = self.toolbar_button("import", "导入图片", "导入图片  Ctrl+O", self.import_dialog)
        line.addWidget(self.import_button)
        line.addSpacing(5)
        self.undo_button = self.toolbar_button("undo", "", "撤销  Ctrl+Z", lambda: self.undo(-1))
        self.redo_button = self.toolbar_button("redo", "", "重做  Ctrl+Y", lambda: self.undo(1))
        line.addWidget(self.undo_button)
        line.addWidget(self.redo_button)
        line.addStretch()
        self.help_button = self.toolbar_button("help", "", "教程中心", self.open_tutorials)
        line.addWidget(self.help_button)
        line.addSpacing(3)
        for name, glyph, tooltip, action in (
            ("minimize", "minus", "最小化窗口", self.showMinimized),
            ("maximize", "maximize", "最大化窗口", self.toggle_window_size),
            ("close", "close", "关闭窗口", self.close),
        ):
            item = self.toolbar_button(glyph, "", tooltip, action)
            item.setFixedSize(35, 32)
            item.setIconSize(QSize(15, 15))
            item.setProperty("captionControl", True)
            setattr(self, f"caption_{name}", item)
            line.addWidget(item)

    def toggle_window_size(self):
        if self.isMaximized():
            self.showNormal()
        else:
            self.showMaximized()

    def update_caption_action(self):
        maximized = self.isMaximized()
        item = self.caption_maximize
        item.setIcon(icon("restore_window" if maximized else "maximize", self.colors["ink"]))
        title = "还原窗口" if maximized else "最大化窗口"
        item.setToolTip(title)
        item.setAccessibleName(title)

    def changeEvent(self, event):
        super().changeEvent(event)
        if event.type() == QEvent.Type.WindowStateChange and hasattr(self, "caption_maximize"):
            self.update_caption_action()

    def nativeEvent(self, kind, address):
        frame = getattr(self, "native_frame", None)
        if frame is not None:
            handled, result = frame.event(kind, address)
            if handled:
                return handled, result
        return super().nativeEvent(kind, address)

    def create_rail(self):
        rail, layout = self.bar("rail", QVBoxLayout)
        layout.setContentsMargins(8, 12, 8, 8)
        layout.setSpacing(7)
        self.tools = {}
        for key, image, title in (("select", "pointer", "选择与移动  V"),
                                  ("measure", "ruler", "尺寸标注  D"),
                                  ("text", "text", "文字标注  T")):
            item = self.toolbar_button(image, "", title, lambda _, name=key: self.set_tool(name), toggle=True)
            item.setProperty("railTool", True)
            item.setFixedSize(35, 35)
            self.tools[key] = item
            self.tool_group.addButton(item)
            layout.addWidget(item)
        self.tools["select"].setChecked(True)
        layout.addStretch()
        return rail

    def create_bottom(self):
        bar, line = self.bar("bottom")
        line.setContentsMargins(13, 2, 10, 2)
        line.setSpacing(8)
        self.structure.addWidget(bar)
        self.project_label = label("未命名项目", muted=True)
        self.project_label.setMaximumWidth(160)
        line.addWidget(self.project_label)
        self.status = label("", muted=True)
        line.addWidget(self.status)
        self.hint = label("", muted=True)
        self.hint.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        line.addWidget(self.hint, 1)
        self.filter_button = self.toolbar_button("filter", "", "按检查状态筛选", toggle=True)
        self.filter_button.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        status_menu = PopupMenu(self.filter_button)
        self.status_filters = {}
        for title, value in {"全部图片": "all", **STATUSES}.items():
            action = status_menu.addAction(title)
            action.setCheckable(True)
            action.triggered.connect(lambda _=False, chosen=value: self.change_filter(chosen))
            self.status_filters[value] = action
        self.filter_button.setMenu(status_menu)
        self.status_filters["all"].setChecked(True)
        line.addWidget(self.filter_button)
        theme = self.toolbar_button("settings", "", "界面主题")
        theme.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        theme_menu = PopupMenu(theme)
        self.theme_actions = {}
        for title, value in (("跟随系统", "system"), ("浅色", "light"), ("深色", "dark")):
            action = theme_menu.addAction(title)
            action.triggered.connect(lambda _=False, chosen=value: self.set_theme(chosen))
            action.setCheckable(True)
            self.theme_actions[value] = action
        theme.setMenu(theme_menu)
        line.addWidget(theme)
        line.addSpacing(5)
        line.addWidget(self.toolbar_button("minus", "", "缩小预览", lambda: self.canvas.set_zoom(self.canvas.zoom - 10)))
        self.zoom_slider = ZoomSlider(Qt.Orientation.Horizontal)
        self.zoom_slider.setRange(48, 240)
        self.zoom_slider.setValue(100)
        self.zoom_slider.setFixedWidth(96)
        self.zoom_slider.setAccessibleName("工作区缩放")
        self.zoom_slider.valueChanged.connect(self.canvas.set_zoom)
        line.addWidget(self.zoom_slider)
        line.addWidget(self.toolbar_button("plus", "", "放大预览", lambda: self.canvas.set_zoom(self.canvas.zoom + 10)))
        self.zoom_label = button("100%", lambda: self.canvas.set_zoom(100), flat=True)
        self.zoom_label.setFixedSize(42, 28)
        self.zoom_label.setToolTip("恢复到默认预览大小")
        line.addWidget(self.zoom_label)

    def set_theme(self, mode):
        self.theme_mode = mode
        self.settings.setValue("theme", mode)
        self.apply_theme()

    def apply_theme(self, *_):
        dark = self.theme_mode == "dark" or (self.theme_mode == "system"
               and QApplication.instance().styleHints().colorScheme() == Qt.ColorScheme.Dark)
        self.colors = DARK if dark else LIGHT
        palette = QPalette()
        for role, key in ((QPalette.ColorRole.Window, "window"), (QPalette.ColorRole.Base, "field"),
                          (QPalette.ColorRole.Text, "ink"), (QPalette.ColorRole.ButtonText, "ink"),
                          (QPalette.ColorRole.WindowText, "ink"), (QPalette.ColorRole.Button, "field"),
                          (QPalette.ColorRole.Highlight, "accent"), (QPalette.ColorRole.HighlightedText, "accent_ink")):
            palette.setColor(role, QColor(self.colors[key]))
        self.setPalette(palette)
        self.setStyleSheet(stylesheet(self.colors))
        self.checker = QBrush(checker(self.colors))
        self.status_glyphs = {key: icon(name, self.colors["muted"])
                              for key, name in (("checked", "check"), ("adjust", "review"))}
        self.setWindowIcon(app_icon())
        for item, image, primary in self.icon_buttons:
            enabled_icon = icon(image, self.colors["accent_ink" if primary else "ink"])
            disabled_icon = icon(image, self.colors["inactive"])
            enabled_icon.addPixmap(disabled_icon.pixmap(item.iconSize()), QIcon.Mode.Disabled)
            item.setIcon(enabled_icon)
        self.update_caption_action()
        for key, action in self.theme_actions.items():
            action.setChecked(key == self.theme_mode)
        titlebar(self, dark)
        if self.tours.center:
            self.tours.center.refresh()
        self.canvas.viewport().update()

    def open_tutorials(self):
        self.tours.open_center()

    def guide(self, topic, widget=None, point=None):
        if self.isVisible():
            self.tours.first(topic, widget, point)

    def guide_target(self, topic):
        pane = self.inspector
        widgets = {
            "import": self.import_button, "paste": self.import_button, "ratio": pane.ratio,
            "photo_scale": self.zoom_slider, "photo_rotate": pane.photo_actions[0],
            "photo_flip": pane.photo_actions[2], "photo_center": pane.photo_actions[4],
            "batch": pane.photo_actions[0], "background": pane.backgrounds["transparent"],
            "measure": self.tools["measure"], "units": self.canvas.editor_box or self.tools["measure"],
            "line_style": pane.line_controls if pane.line_controls.isVisible() else pane.add,
            "text": self.tools["text"], "project_save": self.project_button, "export": self.export_button,
        }
        if self.cutout_enabled:
            widgets.update(batch=pane.cut, cut_smart=pane.cut_mode, cut_product=pane.cut_mode,
                           cut_people=pane.cut_mode, erase_mask=pane.repairs["erase_mask"],
                           restore_mask=pane.repairs["restore_mask"])
        return widgets.get(topic, self.canvas.viewport())

    def guide_point(self, topic):
        cell = self.canvas.cells.get(self.current_id)
        if cell is None:
            return None
        mark = self.current_mark()
        if mark and topic == "text_rotate":
            point = self.canvas.rotation_grip(cell, mark)
        elif mark and topic == "text_scale":
            point = self.canvas.mark_grips(cell, mark)[-1][1]
        elif topic == "photo_drag":
            point = cell.rect.center()
        else:
            return None
        return point - QPointF(0, self.canvas.verticalScrollBar().value())

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if hasattr(self, "tours") and self.tours.current:
            QTimer.singleShot(0, self.tours.place)

    def set_tool(self, tool):
        self.tools[tool].setChecked(True)
        self.canvas.select_tool(tool)
        if tool in ("measure", "text"):
            self.mark_id = None
            if self.canvas.original:
                self.toggle_original(False)
        self.canvas.setFocus()
        self.selection_changed()
        lesson = {"measure": "measure", "text": "text", "erase_mask": "erase_mask", "restore_mask": "restore_mask"}
        if tool in lesson:
            self.guide(lesson[tool], self.tools[tool])

    def toggle_original(self, on):
        self.canvas.original = on
        self.canvas.cancel_inline()
        self.canvas.cancel_gesture()
        self.canvas.request_previews()
        self.selection_changed()

    def change_filter(self, selected):
        self.canvas.filter = selected
        self.filter_button.setChecked(selected != "all")
        for status, action in self.status_filters.items():
            action.setChecked(status == selected)
        if self.canvas.focus_id:
            self.canvas.set_focus()
        else:
            self.canvas.reflow()
        self.update_status()

    def zoom_changed(self, value):
        self.zoom_slider.blockSignals(True)
        self.zoom_slider.setValue(value)
        self.zoom_slider.blockSignals(False)
        self.zoom_label.setText(f"{value}%")
        self.settings.setValue("workspace/zoom", value)
        self.guide("photo_scale", self.zoom_slider)

    def notify(self, text):
        self.hint.setText(text)
        QTimer.singleShot(4800, lambda: self.hint.clear() if self.hint.text() == text else None)

    def update_status(self):
        count = len(self.project.boards)
        checked = sum(board.status == "checked" for board in self.project.boards)
        adjusted = sum(board.status == "adjust" for board in self.project.boards)
        errors = sum(bool(self.preview_error(board)) for board in self.project.boards)
        self.status.setText(f"{count} 张图片 · 已选 {len(self.selection)}"
                            + (f" · 已检查 {checked} · 待调整 {adjusted}" if checked or adjusted else "")
                            + (f"     读取失败 {errors}" if errors else ""))
        self.focus_toolbar.setVisible(bool(self.canvas.focus_id))

    def current_board(self):
        return next((item for item in self.project.boards if item.id == self.current_id), None)

    def current_mark(self):
        board = self.current_board()
        return next((item for item in board.marks if item.id == self.mark_id), None) if board else None

    def pick_board(self, board_id):
        if self.current_id == board_id and board_id in self.selection:
            return
        previous = self.current_id
        self.current_id = board_id
        if board_id not in self.selection:
            self.selection = {board_id}
        if previous != board_id:
            self.mark_id = None
        self.selection_changed()

    def set_selection(self, ids, update_panel=True):
        previous = self.current_id
        self.selection = set(ids)
        if previous not in self.selection:
            self.current_id = next((item.id for item in self.project.boards if item.id in self.selection), None)
            self.mark_id = None
        if update_panel:
            self.selection_changed()
            if len(self.selection) > 1:
                self.guide("multi")
        else:
            self.update_status()

    def toggle_board(self, board_id, extend):
        if extend and self.current_id:
            ids = [item.board.id for row_ in self.canvas.rows for item in row_]
            if self.current_id in ids and board_id in ids:
                low, high = sorted((ids.index(self.current_id), ids.index(board_id)))
                self.set_selection(self.selection | set(ids[low:high + 1]))
                return
        self.set_selection(self.selection ^ {board_id})
        if board_id in self.selection:
            self.pick_board(board_id)

    def pick_mark(self, mark_id):
        if self.mark_id != mark_id:
            self.mark_id = mark_id
            self.selection_changed()

    def selection_changed(self):
        self.inspector.refresh()
        self.update_status()
        self.canvas.viewport().update()

    def sync(self, reflow=False):
        ids = {item.id for item in self.project.boards}
        if self.selection - ids:
            self.set_selection(self.selection & ids, update_panel=False)
        self.undo_button.setEnabled(self.history.can_undo)
        self.redo_button.setEnabled(self.history.can_redo)
        self.export_button.setEnabled(bool(self.project.boards) and self.cancel_export is None
                                      and not self.cutout_busy)
        text = self.file.stem if self.file else "未命名项目"
        self.project_label.setText(self.project_label.fontMetrics().elidedText(
            text + (" *" if self.dirty else ""), Qt.TextElideMode.ElideMiddle, 148))
        self.project_label.setToolTip(str(self.file or ""))
        if reflow:
            self.canvas.reflow()
        self.selection_changed()

    def commit(self, reflow=False, merge=False):
        if self.history.commit(self.project, merge=merge):
            self.dirty = True
            self.recovery_timer.start()
        self.sync(reflow)

    def undo(self, step):
        self.canvas.wheel_zoom = None
        self.canvas.cancel_inline()
        self.canvas.cancel_gesture()
        state = self.history.step(step)
        if state is not None:
            self.project = state
            if not any(board.mask for board in state.boards):
                self.canvas.original = False
            self.dirty = True
            self.mark_id = None
            self.recovery_timer.start()
            self.sync(True)

    def set_ratio(self, name, focus=False):
        size = PRESETS.get(name, self.project.layout.size)
        self.set_dimensions(*size, name)
        if name == "custom" and focus:
            self.inspector.width.setFocus()
            self.inspector.width.selectAll()

    def set_dimensions(self, width, height, ratio):
        try:
            dimensions(width, height)
        except ValueError as error:
            self.notify(str(error))
            self.sync()
            return
        self.project.layout = replace(self.project.layout, width=width, height=height)
        self.project.ratio = ratio
        for board in self.project.boards:
            board.layout = replace(board.layout, width=width, height=height)
        self.commit(True)
        self.guide("ratio", self.inspector.ratio)

    def target_boards(self, all_if_empty=False):
        if not self.selection and all_if_empty:
            return self.project.boards
        return [board for board in self.project.boards if board.id in self.selection]

    def active_background(self):
        board = self.current_board()
        return board.layout.background if board else self.project.layout.background

    def set_background(self, color):
        if not self.selection:
            self.project.layout.background = color
        for board in self.target_boards(all_if_empty=True):
            board.layout.background = color
        self.commit()
        self.guide("background", self.inspector.backgrounds.get(color, self.inspector.custom))
        self.guide_batch()

    def rotate(self, degrees):
        sizes = {}
        for board in self.target_boards():
            if board.marks and board.source not in sizes:
                sizes[board.source] = picture_size(board.source)
            rotate_photo(board, (board.pose.angle + degrees) % 360, sizes.get(board.source))
        self.commit()
        self.guide("photo_rotate", self.inspector.photo_actions[int(degrees > 0)])
        self.guide_batch()

    def reset_pose(self):
        for board in self.target_boards():
            if board.pose.angle % 360 and board.marks:
                rotate_photo(board, 0, picture_size(board.source))
            board.pose = Pose()
        self.commit()
        self.guide("photo_center", self.inspector.photo_actions[6])
        self.guide_batch()

    def flip(self, axis):
        for board in self.target_boards():
            # The operation is relative to the screen, even after a quarter turn.
            local = axis
            if board.pose.angle % 90:
                board.pose.angle = (-board.pose.angle) % 360
            elif round(board.pose.angle / 90) % 2:
                local = "flip_y" if axis == "flip_x" else "flip_x"
            setattr(board.pose, local, not getattr(board.pose, local))
        self.commit()
        self.guide("photo_flip", self.inspector.photo_actions[2 + int(axis == "flip_y")])
        self.guide_batch()

    def center(self, axis):
        for board in self.target_boards():
            setattr(board.pose, axis, .5)
        self.commit()
        self.guide("photo_center", self.inspector.photo_actions[4 + int(axis == "y")])
        self.guide_batch()

    def guide_batch(self):
        if len(self.selection) > 1:
            self.guide("batch")

    def set_board_status(self, status):
        for board in self.target_boards():
            board.status = status
        self.commit(True)

    def set_mark_color(self, color, line=False):
        facing = QColor(color)
        outline = "#171717" if facing.lightness() > 165 else "#ffffff"
        changes = {"line_color": color, "line_stroke": outline} if line else {"color": color, "stroke": outline}
        self.change_mark_style(**changes)

    def change_mark_style(self, **changes):
        mark = self.current_mark()
        keys = [mark.kind] if mark else ("measure",)
        for kind in keys:
            style = replace(self.styles[kind], **changes)
            self.styles[kind] = style
            self.store_setting(f"style/{kind}", style)
        if mark:
            mark.style = replace(mark.style, **changes)
            self.commit()
        else:
            self.inspector.refresh()

    def remember_font(self, mark):
        size = max(8, min(900, round(mark.style.size * mark.font_scale)))
        style = replace(self.styles[mark.kind], size=size)
        self.styles[mark.kind] = style
        self.store_setting(f"style/{mark.kind}", style)

    def reset_label_alignment(self):
        if (mark := self.current_mark()) and mark.kind == "measure":
            mark.text_position = mark.line_text_offset = mark.rotation = None
            mark.label_x = mark.label_y = 0
            self.commit()

    def edit_annotation(self):
        if mark := self.current_mark():
            self.canvas.edit_mark(self.current_id, mark)

    def delete_annotation(self):
        if mark := self.current_mark():
            self.current_board().marks.remove(mark)
            self.mark_id = None
            self.commit()

    def save_template(self, value):
        if value and value not in self.templates:
            self.templates = [value, *self.templates][:20]
            self.settings.setValue("markTemplates", self.templates)
        if value:
            self.notify("标注文案已保存为模板")

    @property
    def cutout_busy(self):
        return self.cutouts is not None and self.cutouts.active

    def has_cutout(self):
        return any(board.mask for board in self.target_boards(all_if_empty=True))

    def set_cutout_mode(self, mode):
        if self.cutout_enabled and mode in self.cutout_modes.values():
            self.cutout_mode = mode
            self.settings.setValue("cutout/mode", mode)
            self.guide("cut_" + mode, self.inspector.cut_mode)

    def start_cutout(self):
        if self.cutouts is None:
            return
        if self.cutouts.active:
            self.inspector.show_cut_progress(cancelled=True)
            self.hint.setText("正在停止抠图…")
            self.cutouts.cancel()
            return
        if self.cancel_export is not None:
            return
        targets = [(board.id, board.source) for board in self.target_boards(all_if_empty=True)]
        if not targets:
            self.notify("请先导入图片")
            return
        self.set_tool("select")
        self.toggle_original(False)
        self.inspector.show_cut_progress(0, len(targets), stage="启动本地抠图")
        QTimer.singleShot(0, self.reveal_cut_progress)
        self.hint.setText(f"正在启动本地抠图 · {len(targets)} 张")
        self.cutouts.start(self.project_epoch, targets, self.data_root / "masks", self.cutout_mode)
        self.guide("cut_" + self.cutout_mode, self.inspector.cut_mode)
        if len(targets) > 1:
            self.guide("batch", self.inspector.cut)
        self.sync()

    def reveal_cut_progress(self):
        if self.inspector.cut_progress_row.isVisible():
            self.inspector.ensureWidgetVisible(self.inspector.cut_progress_row)

    @Slot(int, int, str)
    def cutout_progress(self, completed, total, stage):
        if not self.cutouts.cancelled:
            self.inspector.show_cut_progress(completed, total, stage=stage)
            action = f"正在{stage}" if stage else "正在抠图"
            self.hint.setText(f"{action} · 已处理 {completed}/{total} 张")

    @Slot(object, object, str, bool)
    def cutout_done(self, epoch, result, error, cancelled):
        if epoch != self.project_epoch:
            self.sync()
            return
        masks, errors = result
        count = 0
        people = 0
        reviewed = 0
        interrupted = 0
        for board in self.project.boards:
            match = masks.get(board.id)
            if match and match[0] == board.source:
                decision = match[1]
                if decision.outcome != "interrupted":
                    board.mask = decision.mask
                if decision.outcome in ("review", "interrupted"):
                    board.status = "adjust"
                    reviewed += decision.outcome == "review"
                    interrupted += decision.outcome == "interrupted"
                else:
                    count += 1
                    people += decision.outcome == "people"
        if count or reviewed or interrupted:
            self.commit()
            self.canvas.request_previews()
        else:
            self.sync()
        status = f"抠图已停止 · {error}" if error else f"{'已停止，' if cancelled else ''}已抠图 {count} 张"
        if error and count:
            status += f" · 已完成 {count} 张"
        if people:
            status += f" · 保留人物 {people} 张"
        if reviewed:
            status += f" · {reviewed} 张保留原图并待调整"
        if interrupted:
            status += f" · {interrupted} 张处理超时或中断，待调整"
        self.notify(status)
        self.hint.setToolTip("\n".join(errors) or error)

    def restore_cutout(self):
        if self.cutout_busy:
            return
        self.set_tool("select")
        for board in self.target_boards(all_if_empty=True):
            board.mask = ""
        if not any(board.mask for board in self.project.boards):
            self.canvas.original = False
        self.commit()
        self.canvas.request_previews()

    def finish_mask_stroke(self, board, edit):
        destination = self.data_root / "masks" / f"repair-{uid()}.png"
        try:
            edit.save(destination)
        except (OSError, ValueError) as error:
            self.notify(f"遮罩未保存 · {error}")
            return
        board.mask = str(destination)
        cell = self.canvas.cells.get(board.id)
        if cell:
            level = self.canvas.preview_level(cell)
            original = self.picture(board.source, level)
            if original is edit.source and self.preview_cache.get((board.source, level, "")) is original:
                self.preview_cache.put((board.source, level, board.mask), edit.preview)
        self.commit()
        self.canvas.request_previews()

    def reorder(self, source, destination):
        boards = self.project.boards
        start = next(index for index, board in enumerate(boards) if board.id == source)
        end = next(index for index, board in enumerate(boards) if board.id == destination)
        board = boards.pop(start)
        boards.insert(end, board)
        self.commit(True)

    def delete_selection(self):
        if self.current_mark():
            self.delete_annotation()
        elif self.selection:
            self.project.boards = [item for item in self.project.boards if item.id not in self.selection]
            self.selection.clear()
            self.current_id = None
            self.commit(True)

    def copy(self):
        if mark := self.current_mark():
            payload = {"mark": asdict(mark)}
        else:
            boards = [item for item in self.project.boards if item.id in self.selection]
            if not boards:
                return
            payload = {"project": Project(self.project.layout, boards).snapshot().decode("utf-8")}
        mime = QMimeData()
        mime.setData(MIME_TYPE, json.dumps(payload, ensure_ascii=False).encode("utf-8"))
        self.clipboard.setMimeData(mime)
        self.notify("已复制标注" if "mark" in payload else "已复制画板")

    def paste(self):
        clipboard = self.clipboard
        mime = clipboard.mimeData()
        if mime is None:
            return
        if mime.hasImage() or mime.hasUrls() or mime.hasFormat(MIME_TYPE):
            self.guide("paste")
        if mime.hasFormat(MIME_TYPE):
            try:
                data = json.loads(bytes(mime.data(MIME_TYPE)))
                if "mark" in data:
                    if board := self.current_board():
                        mark = read_mark(data["mark"]).clone()
                        mark.offset_x += .022
                        mark.offset_y += .022
                        if mark.text_position is not None:
                            x, y = mark.text_position
                            mark.text_position = (x + .022, y + .022)
                        board.marks.append(mark)
                        self.mark_id = mark.id
                        self.commit()
                elif "project" in data:
                    boards = Project.restore(data["project"].encode("utf-8")).boards
                    self.add_boards([board.clone() for board in boards])
            except (TypeError, ValueError, KeyError) as error:
                self.notify(f"无法粘贴 · {error}")
        elif mime.hasUrls() and any(url.isLocalFile() for url in mime.urls()):
            self.import_paths([url.toLocalFile() for url in mime.urls() if url.isLocalFile()], teach=False)
        elif mime.hasImage():
            image = clipboard.image()
            if image.width() * image.height() > SOURCE_LIMIT:
                self.notify("剪贴板图片超过 4800 万像素的安全上限。")
            elif not image.isNull():
                path = self.data_root / "clipboard" / f"剪贴板-{uid()[:12]}.png"
                self.jobs.submit(("import", self.project_epoch), save_clipboard_image, QImage(image), path)
                self.notify("正在载入剪贴板图片…")

    def import_dialog(self):
        files, _ = QFileDialog.getOpenFileNames(self, "导入商品图片", self.last_folder(), IMAGE_FILTER)
        if files:
            self.settings.setValue("import/folder", str(Path(files[0]).parent))
            self.import_paths(files)

    def import_folder(self):
        folder = QFileDialog.getExistingDirectory(self, "导入图片文件夹", self.last_folder())
        if folder:
            self.settings.setValue("import/folder", folder)
            self.import_paths([folder])

    def last_folder(self):
        return self.settings.value("import/folder", str(Path.home()))

    def import_paths(self, paths, teach=True):
        if paths:
            self.jobs.submit(("import", self.project_epoch), scan_paths, paths)
            self.notify("正在查找图片…")
            if teach:
                self.guide("import", self.import_button)

    def add_boards(self, boards):
        if not boards:
            self.notify("没有找到支持的图片文件")
            return
        self.project.boards.extend(boards)
        self.commit(True)
        self.notify(f"已添加 {len(boards)} 张图片")

    def dragEnterEvent(self, event):
        if event.mimeData().hasUrls() and any(url.isLocalFile() for url in event.mimeData().urls()):
            event.acceptProposedAction()

    def dropEvent(self, event):
        paths = [url.toLocalFile() for url in event.mimeData().urls() if url.isLocalFile()]
        self.import_paths(paths)
        event.acceptProposedAction()

    def picture(self, source, level, mask=""):
        return self.preview_cache.get((source, level, mask)) or self.preview_cache.get((source, 480, mask))

    def preview_error(self, board):
        key = (board.source, "" if self.canvas.original else board.mask)
        return self.preview_errors.get(key, "")

    def request_previews(self, wanted):
        self.preview_wanted = list(dict.fromkeys(wanted))
        self.schedule_preview()

    def schedule_preview(self):
        if self.preview_running:
            return
        for key in self.preview_wanted:
            if (key[0], key[2]) not in self.preview_errors and not self.preview_cache.get(key):
                self.preview_running.add(key)
                self.previews.submit(key, read_picture, *key)
                return

    @Slot(object, object, str)
    def preview_done(self, key, picture, error):
        self.preview_running.discard(key)
        if error:
            self.preview_errors[(key[0], key[2])] = error
            self.update_status()
        else:
            self.preview_cache.put(key, picture)
        self.canvas.viewport().update()
        self.schedule_preview()

    def restore_recovery(self):
        if self.recovery.is_file():
            try:
                data = json.loads(self.recovery.read_bytes())
                self.project = Project.restore(data["project"].encode("utf-8"))
                self.file = Path(data["file"]) if data["file"] else None
                self.dirty = True
                return True
            except (OSError, TypeError, KeyError, ValueError):
                pass
        return False

    def autosave(self):
        if not self.dirty:
            return
        try:
            data = {"file": str(self.file) if self.file else None,
                    "project": self.project.snapshot().decode("utf-8")}
            atomic_write(self.recovery, json.dumps(data, ensure_ascii=False).encode("utf-8"))
        except (OSError, ValueError) as error:
            self.notify(f"自动保存失败 · {error}")

    def clear_autosave(self):
        self.recovery_timer.stop()
        try:
            self.recovery.unlink(missing_ok=True)
        except OSError as error:
            self.notify(f"无法清理自动恢复文件 · {error}")

    def save_project(self, force=False):
        target = self.file
        if force or not target:
            name, _ = QFileDialog.getSaveFileName(self, "保存 ImageFlow 项目",
                                                  str(target or Path.home() / "商品图片.imageflow"),
                                                  "ImageFlow 项目 (*.imageflow)")
            if not name:
                return False
            target = Path(name)
            if target.suffix.lower() != ".imageflow":
                target = Path(f"{target}.imageflow")
        return self.save_to(target)

    def save_to(self, target):
        try:
            atomic_write(target, self.project.snapshot())
        except (OSError, ValueError) as error:
            self.notice_dialog("保存失败", str(error), warning=True)
            return False
        self.file, self.dirty = target, False
        self.clear_autosave()
        self.sync()
        self.notify("项目已保存")
        self.guide("project_save", self.project_button)
        return True

    def permit_switch(self):
        if not self.dirty:
            return True
        dialog = Dialog(self, "保存项目", "当前项目包含未保存的编辑。", "review")
        dialog.footer((("取消", dialog.reject, False), ("放弃编辑", lambda: dialog.done(2), False),
                       ("保存", dialog.accept, True)))
        result = dialog.exec()
        if result == QDialog.DialogCode.Accepted:
            return self.save_project()
        return result == 2

    def replace_project(self, project, path=None):
        self.canvas.cancel_inline()
        self.canvas.cancel_gesture()
        self.project_epoch += 1
        if self.cutouts is not None:
            self.cutouts.cancel()
        self.project, self.file = project, path
        self.history = History(project)
        self.dirty = False
        self.current_id = self.mark_id = None
        self.selection.clear()
        self.preview_errors.clear()
        self.clear_autosave()
        self.canvas.original = False
        self.change_filter("all")
        self.canvas.set_focus()
        self.canvas.verticalScrollBar().setValue(0)
        self.sync(True)

    def new_project(self):
        if self.permit_switch():
            self.replace_project(Project())

    def open_project(self):
        name, _ = QFileDialog.getOpenFileName(self, "打开 ImageFlow 项目",
                                               str(self.file.parent if self.file else Path.home()),
                                               "ImageFlow 项目 (*.imageflow)")
        if name and self.permit_switch():
            path = Path(name)
            try:
                project = Project.restore(path.read_bytes())
            except (OSError, TypeError, ValueError, KeyError) as error:
                self.notice_dialog("无法打开项目", str(error), warning=True)
                return
            self.replace_project(project, path)

    def export_dialog(self):
        if self.cancel_export is not None or self.cutout_busy or not self.project.boards:
            return
        initial = replace(self.export_options)
        source_folder = Path(self.project.boards[0].source).parent
        remembered = initial.folder
        if not remembered:
            initial.folder = str(source_folder / "ImageFlow 导出")
        dialog = ExportDialog(self, initial, len(self.selection), self.current_board() is not None,
                              len(self.project.boards), remembered=remembered, browse_root=source_folder)
        self.guide("export", self.export_button)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            options = dialog.options()
            self.start_export(dialog.scope.currentData(), options)

    def start_export(self, scope, options, interactive=True):
        if self.cancel_export is not None or self.cutout_busy:
            return
        boards = [item for item in self.project.boards
                  if scope == "all" or scope == "current" and item.id == self.current_id
                  or scope == "selected" and item.id in self.selection]
        if not boards:
            self.notify("当前范围没有可导出的画板")
            return
        if interactive:
            self.export_options = options
            self.store_setting("export", options)
            self.settings.sync()
        self.last_export = None
        self.cancel_export = Event()
        self.export_interactive = interactive
        if interactive:
            dialog = Dialog(self, "正在批量导出", glyph_name="export")
            dialog.setMinimumWidth(410)
            dialog.setWindowFlag(Qt.WindowType.WindowCloseButtonHint, False)
            status = label("准备导出…")
            progress = QProgressBar()
            progress.setRange(0, len(boards))
            dialog.body.addWidget(status)
            dialog.body.addWidget(progress)
            dialog.footer((("取消导出", lambda: self.request_export_cancel(status), False),))
            self.export_ui = (dialog, status, progress)
            dialog.show()
        self.jobs.submit(("export", 0), export_batch, deepcopy(boards),
                         [item.source for item in self.project.boards],
                         options, self.cancel_export, self.jobs.progress.emit)
        self.sync()

    def request_export_cancel(self, status):
        if self.cancel_export:
            self.cancel_export.set()
            status.setText("正在取消…")

    @Slot(int, int, str)
    def export_progress(self, index, total, filename):
        if self.export_ui and not self.cancel_export.is_set():
            _, status, bar = self.export_ui
            bar.setValue(index - 1)
            text = status.fontMetrics().elidedText(filename, Qt.TextElideMode.ElideMiddle, 275)
            status.setText(f"{index} / {total} · {text}")

    @Slot(object, object, str)
    def job_done(self, ticket, result, error):
        kind, epoch = ticket
        if kind == "import":
            if epoch != self.project_epoch:
                return
            if error:
                self.notify(f"导入失败 · {error}")
            else:
                self.add_boards([Board(path, deepcopy(self.project.layout)) for path in result])
            return
        if self.export_ui:
            self.export_ui[0].deleteLater()
            self.export_ui = None
        self.cancel_export = None
        self.last_export = (result, error)
        self.sync()
        if self.closing_after_export:
            self.closing_after_export = False
            self.close()
        elif self.export_interactive:
            self.export_result(result, error)

    def export_result(self, result, error):
        if error:
            self.notice_dialog("导出失败", error, warning=True)
            return
        downsized = [item for item in result.completed if item[2] is not None and item[2] < self.export_options.quality]
        summary = (f"已导出 {len(result.completed)} 张，跳过 {result.skipped} 张，"
                   f"失败 {len(result.errors)} 张。")
        if result.cancelled:
            summary = "导出已取消。\n" + summary
        if downsized:
            summary += f"\n{len(downsized)} 张为满足 3 MB 限制降低了压缩质量，像素尺寸未改变。"
        details = result.errors + [f"{Path(item[0]).name} · {item[1]:,} B · {item[2]}%"
                                   for item in downsized]
        self.notice_dialog("批量导出结果", summary, details, bool(result.errors))

    def notice_dialog(self, title, description, details=(), warning=False):
        dialog = Dialog(self, title, description, "review" if warning else "check")
        if details:
            listing = QPlainTextEdit("\n".join(details), readOnly=True)
            listing.setMaximumHeight(125)
            dialog.body.addWidget(listing)
        dialog.footer((("关闭", dialog.accept, True),))
        dialog.exec()

    def eventFilter(self, obj, event):
        if event.type() not in (QEvent.Type.KeyPress, QEvent.Type.KeyRelease):
            return False
        if not isinstance(obj, QWidget) or obj.window() != self:
            if event.type() == QEvent.Type.KeyRelease and event.key() == KEY.Key_Space and self.canvas.space:
                self.canvas.space = False
                self.canvas.update_cursor()
            return False
        key, flags = event.key(), event.modifiers()
        if event.type() == QEvent.Type.KeyRelease:
            if key == KEY.Key_Space and self.canvas.space and not event.isAutoRepeat():
                self.canvas.space = False
                self.canvas.update_cursor()
                return True
            return False
        focus = QApplication.focusWidget()
        if isinstance(focus, (QLineEdit, QTextEdit, QPlainTextEdit, QAbstractSpinBox)):
            return False
        ctrl, shift = bool(flags & MOD.ControlModifier), bool(flags & MOD.ShiftModifier)
        if ctrl and not flags & MOD.AltModifier:
            actions = {KEY.Key_O: self.import_dialog, KEY.Key_V: self.paste, KEY.Key_C: self.copy,
                       KEY.Key_A: lambda: self.set_selection(set(self.canvas.cells)),
                       KEY.Key_Z: lambda: self.undo(1 if shift else -1), KEY.Key_Y: lambda: self.undo(1),
                       KEY.Key_S: self.export_dialog if shift else self.save_project}
        elif flags & (MOD.AltModifier | MOD.MetaModifier):
            return False
        else:
            actions = {KEY.Key_V: lambda: self.set_tool("select"), KEY.Key_D: lambda: self.set_tool("measure"),
                       KEY.Key_T: lambda: self.set_tool("text"), KEY.Key_Delete: self.delete_selection,
                       KEY.Key_Escape: self.escape, KEY.Key_Space: self.press_space}
        if key in actions:
            if not event.isAutoRepeat():
                actions[key]()
            return True
        return False

    def press_space(self):
        self.canvas.space = True
        self.canvas.update_cursor()

    def escape(self):
        if self.canvas.editor is not None:
            self.canvas.cancel_inline()
            return
        if self.canvas.cancel_gesture():
            return
        if self.tours.current:
            self.tours.finish()
            return
        if self.canvas.focus_id:
            self.canvas.set_focus()
        elif self.canvas.tool != "select":
            self.set_tool("select")
        elif self.mark_id:
            self.pick_mark(None)
        else:
            self.set_selection(set())

    def closeEvent(self, event):
        if self.cancel_export is not None:
            dialog = Dialog(self, "退出 ImageFlow", "取消进行中的导出并退出？", "review")
            dialog.footer((("继续导出", dialog.reject, False), ("取消导出并退出", dialog.accept, True)))
            if dialog.exec() == QDialog.DialogCode.Accepted:
                self.closing_after_export = True
                self.cancel_export.set()
            event.ignore()
            return
        if not self.permit_switch():
            event.ignore()
            return
        self.project_epoch += 1
        if self.cutouts is not None:
            self.cutouts.close()
        self.clear_autosave()
        self.settings.setValue("window/geometry", self.saveGeometry())
        self.settings.sync()
        QApplication.instance().removeEventFilter(self)
        self.preview_wanted = []
        self.previews.pool.clear()
        self.jobs.pool.clear()
        event.accept()
