"""Windows UI verification with interactive controls at the active Qt scale."""
from __future__ import annotations

import ctypes
import json
import os
import tempfile
import traceback
from ctypes import wintypes
from pathlib import Path

from PIL import Image
from PySide6.QtCore import QEvent, QPoint, Qt, QTimer
from PySide6.QtGui import QContextMenuEvent, QTextLayout
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QFileDialog, QLineEdit, QProgressBar, QStyleOptionButton

from .controls import ExportDialog
from .jobs import ExportOptions
from .model import Board, Layout, Mark
from .theme import RESOURCES, app_icon
from .ui import CommandButton, Dialog, PopupMenu
from .verification import CTRL, KEY, LEFT, choose_combo, point, verification_desktop, wait_until, wheel
from .window import Window
from .window_frame import HTCAPTION, HTCLIENT, HTTOP, MonitorInfo, WM_NCHITTEST


class Audit:
    def __init__(self, app, window, directory):
        self.app, self.window, self.directory = app, window, directory
        self.checked = []

    def capture(self, widget, name):
        if name:
            assert widget.grab().save(str(self.directory / f"{name}.png"))

    def inspect_modal(self, attempt, validate):
        inspected = []
        errors = []
        tries = 0

        def visit():
            nonlocal tries
            window = QApplication.activeModalWidget() or QApplication.activePopupWidget()
            if window is None or not window.isVisible():
                window = next((item for item in QApplication.topLevelWidgets()
                               if isinstance(item, PopupMenu) and item.isVisible()), None)
            if window is None and tries < 30:
                tries += 1
                QTimer.singleShot(90, visit)
                return
            try:
                assert window and window.isVisible(), "未找到可见的弹窗"
                validate(window)
                inspected.append(True)
            except Exception:
                errors.append(traceback.format_exc())
            finally:
                if window is not None and window.isVisible():
                    window.close()

        QTimer.singleShot(90, visit)
        attempt()
        if not inspected and not errors:
            wait_until(self.app, lambda: bool(inspected or errors), "弹窗审查未完成", limit=4)
        assert inspected and not errors, errors

    def menu(self, widget, photo=None, status=None):
        def validate(menu):
            assert isinstance(menu, PopupMenu), type(menu)
            items = [item for item in menu.actions() if not item.isSeparator()]
            assert items and all(menu.actionGeometry(item).height() >= 27 for item in items)
            for item in items:
                assert menu.rect().contains(menu.actionGeometry(item))
            if status:
                assert [item.text() for item in items if item.isChecked()] == [status]
            QTest.mouseMove(menu, menu.actionGeometry(items[-1]).center())
            menu.setActiveAction(items[-1])
            self.capture(menu, photo)

        self.inspect_modal(widget, validate)

    def check_dropdown(self, combo, photo=None):
        self.app.processEvents()
        QTest.mouseClick(combo, LEFT, pos=combo.rect().center())
        self.app.processEvents()
        menu = combo.choice_menu
        assert menu.isVisible() and len(menu.actions()) == combo.count()
        assert [action.text() for action in menu.actions() if action.isChecked()] == [combo.currentText()]
        below = combo.mapToGlobal(QPoint(0, combo.height() + 4))
        area = combo.screen().availableGeometry()
        if below.y() + menu.height() <= area.bottom() + 1:
            assert abs(menu.geometry().top() - below.y()) <= 1, (menu.geometry(), below)
        else:
            assert menu.geometry().bottom() < combo.mapToGlobal(QPoint()).y()
        if below.x() + menu.width() <= area.right() + 1:
            assert abs(menu.geometry().left() - below.x()) <= 1, (menu.geometry(), below)
        pixels = menu.grab().toImage()
        assert pixels.pixelColor(0, 0).alpha() <= 5
        assert pixels.pixelColor(pixels.width() - 1, pixels.height() - 1).alpha() <= 5
        self.capture(menu, photo)
        return menu

    def aligned(self, widget, name):
        option = QStyleOptionButton()
        widget.initStyleOption(option)
        caption, picture, arrow, left = widget.content_metrics(option)
        assert left >= 5 and caption + picture + arrow + 2 * left == widget.width()
        assert widget.height() >= 30
        if arrow:
            assert 7 <= left + caption + picture + 13 <= widget.width() - 7
        self.checked.append(name)

    def fonts(self):
        body = self.window.import_button.font()
        for sample, family in (("ImageFlow 1340", "Segoe UI"), ("尺寸标注", "Microsoft YaHei UI")):
            layout = QTextLayout(sample, body)
            layout.beginLayout()
            layout.createLine().setLineWidth(420)
            layout.endLayout()
            assert {part.rawFont().familyName() for part in layout.glyphRuns()} == {family}
        self.checked.append("实际字形来源为 Segoe UI（英语和数字）、Microsoft YaHei UI（中文）")

    def resize_workspaces(self):
        window = self.window
        samples = ((960, 540), (1280, 720), (window.minimumWidth(), window.minimumHeight()))
        actual = []
        for width, height in samples:
            window.resize(width, height)
            self.app.processEvents()
            assert window.size().toTuple() == (width, height)
            dock = window.inspector_dock
            assert not window.canvas.geometry().intersects(dock.geometry())
            assert dock.rect().contains(window.export_button.mapTo(dock, window.export_button.rect().bottomRight()))
            actual.append([width, height])
        return actual

    def window_bar(self):
        window = self.window
        api = ctypes.WinDLL("user32")
        api.GetWindowRect.argtypes = (wintypes.HWND, ctypes.POINTER(wintypes.RECT))
        api.GetClientRect.argtypes = (wintypes.HWND, ctypes.POINTER(wintypes.RECT))
        api.ClientToScreen.argtypes = (wintypes.HWND, ctypes.POINTER(wintypes.POINT))
        api.SendMessageW.argtypes = (wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
        api.SendMessageW.restype = ctypes.c_ssize_t
        hwnd = int(window.winId())
        frame, origin = wintypes.RECT(), wintypes.POINT()
        api.GetWindowRect(hwnd, ctypes.byref(frame))
        api.ClientToScreen(hwnd, ctypes.byref(origin))
        assert abs(origin.y - frame.top) <= 1 and window.header.y() == 0
        assert sum(window.structure.itemAt(i).widget().property("bar") == "bottom"
                   for i in range(window.structure.count())) == 1
        scale = window.devicePixelRatioF()

        def hit(point):
            x, y = origin.x + round(point.x() * scale), origin.y + round(point.y() * scale)
            return api.SendMessageW(hwnd, WM_NCHITTEST, 0, ((y & 0xffff) << 16) | (x & 0xffff))

        assert hit(QPoint(window.width() // 2, 1)) == HTTOP
        blank = QPoint(window.width() // 2, window.header.height() // 2)
        assert hit(blank) == HTCAPTION
        for item in (window.caption_minimize, window.caption_maximize, window.caption_close):
            assert item.parentWidget() is window.header
            assert item.geometry().center().y() == window.help_button.geometry().center().y()
            assert hit(item.mapTo(window, item.rect().center())) == HTCLIENT
        window.caption_maximize.click()
        wait_until(self.app, window.isMaximized, "窗口没有最大化")
        QTest.qWait(80)
        assert window.caption_maximize.toolTip() == "还原窗口"
        native = window.native_frame.api
        monitor = MonitorInfo(size=ctypes.sizeof(MonitorInfo))
        assert native.GetMonitorInfoW(native.MonitorFromWindow(hwnd, 2), ctypes.byref(monitor))
        client = wintypes.RECT()
        work = monitor.work
        expected = (work.left, work.top, work.right, work.bottom)

        def fills_work_area():
            api.GetWindowRect(hwnd, ctypes.byref(frame))
            origin.x = origin.y = 0
            api.ClientToScreen(hwnd, ctypes.byref(origin))
            api.GetClientRect(hwnd, ctypes.byref(client))
            return ((frame.left, frame.top, frame.right, frame.bottom) == expected and
                    (origin.x, origin.y, origin.x + client.right, origin.y + client.bottom) == expected)

        wait_until(self.app, fills_work_area, f"窗口或客户区多出边缘，工作区 {expected}", limit=3)
        bottom_bar = window.structure.itemAt(window.structure.count() - 1).widget()
        assert bottom_bar.geometry().bottom() == window.centralWidget().rect().bottom()
        self.capture(window, "maximized")
        window.caption_maximize.click()
        wait_until(self.app, lambda: not window.isMaximized(), "窗口没有还原")
        window.caption_minimize.click()
        wait_until(self.app, window.isMinimized, "窗口没有最小化")
        window.showNormal()
        window.activateWindow()
        self.app.processEvents()
        self.checked.append("单层顶部和底部栏；最大化时 Windows 外框、内容和任务栏工作区边界一致")
        self.checked.append("窗口拖动/边缘缩放区域、最小化/最大化/还原/关闭")

    def native_dialogs(self, directory):
        win32 = ctypes.WinDLL("user32", use_last_error=True)
        win32.FindWindowW.restype = wintypes.HWND
        win32.FindWindowW.argtypes = (wintypes.LPCWSTR, wintypes.LPCWSTR)
        win32.PostMessageW.argtypes = (wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
        successes = []
        for title, action in (("ImageFlow QA 导入", QFileDialog.getOpenFileNames),
                              ("ImageFlow QA 项目", QFileDialog.getSaveFileName),
                              ("ImageFlow QA 输出", QFileDialog.getExistingDirectory)):
            requested = []
            poll = QTimer(interval=75)
            deadline = QTimer(interval=2400, singleShot=True)

            def close_native(title=title, requested=requested):
                handle = win32.FindWindowW(None, title)
                if handle:
                    requested.append(True)
                    win32.PostMessageW(handle, 0x0010, 0, 0)
                    poll.stop()

            def close_fallback():
                modal = QApplication.activeModalWidget()
                if isinstance(modal, QFileDialog):
                    modal.reject()

            poll.timeout.connect(close_native)
            deadline.timeout.connect(close_fallback)
            poll.start()
            deadline.start()
            try:
                action(self.window, title, str(directory))
            finally:
                poll.stop()
                deadline.stop()
            assert requested, f"未找到原生 Windows 对话框 {title}"
            successes.append(title)
        self.checked.extend(successes)

    def tutorials(self, panel):
        window, tours = self.window, self.window.tours
        tours.reset()
        tours.set_automatic(True)
        assert tours.current is None
        window.set_tool("measure")
        self.app.processEvents()
        assert tours.current[0] == "measure" and not tours.back.isEnabled()
        tours.next.click()
        assert tours.back.isEnabled() and tours.next.text() == "完成"
        tours.back.click()
        tours.skip.click()
        assert "measure" in tours.completed
        window.set_tool("measure")
        self.app.processEvents()
        assert tours.current is None
        window.set_tool("select")
        window.help_button.click()
        QTest.qWait(35)
        assert tours.center.isVisible() and tours.center.list.count() == len(tours.lessons)
        self.capture(tours.center, "help")
        tours.center.auto.click()
        assert not tours.automatic
        recovered = Window(window.data_root)
        assert not recovered.tours.automatic and "measure" in recovered.tours.completed
        recovered.dirty = False
        if recovered.file is None:
            recovered.recovery_timer.stop()
        recovered.close()
        tours.center.list.setCurrentRow(list(tours.lessons).index("text_rotate"))
        tours.center.play_one()
        assert tours.current[0] == "text_rotate" and tours.demo.clock.isActive()
        self.capture(window, "tutorial")
        tours.next.click()
        tours.next.click()
        assert tours.current is None
        tours.open_center()
        tours.center.play_all()
        visited = []
        for key in tours.lessons:
            wait_until(self.app, lambda: tours.current and tours.current[0] == key,
                       f"{key} 教程未显示", limit=3)
            assert not tours.popup.geometry().intersects(tours.ring.geometry()), key
            visited.append(key)
            tours.skip.click()
        assert tours.current is None and len(visited) == len(tours.lessons)
        tours.open_center()
        tours.center.reset()
        assert not tours.completed
        tours.center.close()
        self.checked.append(f"{len(visited)} 项教程、实际首用、上/下一步、跳过、完成、独立记忆、重播、复位和关闭")

    def controls(self, sources):
        window = self.window
        panel, canvas = window.inspector, window.canvas
        window.tours.set_automatic(False)
        assert not window.export_button.isEnabled()
        self.capture(window, "empty")
        window.add_boards([Board(str(image), Layout()) for image in sources])
        first, second, broken = window.project.boards
        first.marks.append(Mark(text="5 cm / 1.97 in", literal=True, x=.22, y=.51, x2=.78, y2=.46))
        second.marks.append(Mark(kind="text", text="商品 Product 1340", literal=True))
        window.pick_board(first.id)
        wait_until(self.app, lambda: not window.preview_running and window.preview_error(broken), "异常图片状态未出现")
        assert not window.undo_button.isDown() and window.undo_button.isEnabled()
        QTest.mouseMove(window.undo_button, window.undo_button.rect().center())
        QTest.mousePress(window.undo_button, LEFT, pos=window.undo_button.rect().center())
        assert window.undo_button.isDown()
        self.capture(window.undo_button, "pressed")
        QTest.mouseRelease(window.undo_button, LEFT, pos=QPoint(-12, -12))
        for theme in ("light", "dark"):
            window.set_theme(theme)
            panel.verticalScrollBar().setValue(0)
            self.app.processEvents()
            window.pick_mark(first.marks[0].id)
            assert panel.line_controls.isVisible() and panel.text_controls.isVisible()
            QTest.qWait(35)
            color_bottom = max(item.geometry().bottom() for item in panel.line_colors.values())
            assert color_bottom < panel.line_width.geometry().top()
            assert panel.line_width.geometry().bottom() < panel.line_pattern.geometry().top()
            assert panel.line_pattern.geometry().right() < panel.line_ending.geometry().left()
            for field in (panel.line_pattern, panel.line_ending):
                panel.ensureWidgetVisible(field)
                self.check_dropdown(field)
                field.hidePopup()
            self.capture(window, f"workspace-{theme}")
            self.aligned(window.import_button, f"工具栏居中 {theme}")
            self.menu(window.project_button.showMenu)
            self.menu(window.filter_button.showMenu, status="全部图片")
            panel.ensureWidgetVisible(panel.add)
            self.menu(panel.add.showMenu, f"mark-menu-{theme}")
            setting = next(b for b, name, _ in window.icon_buttons if name == "settings")
            self.menu(setting.showMenu, status="浅色" if theme == "light" else "深色")
            for check_status, caption in (("new", "未检查"), ("checked", "已检查"), ("adjust", "待调整")):
                first.status = check_status
                local = point(window, first, .65, .62)
                event = QContextMenuEvent(QContextMenuEvent.Reason.Mouse, local, canvas.viewport().mapToGlobal(local))
                self.menu(lambda: canvas.contextMenuEvent(event), f"status-{theme}" if check_status == "checked" else None,
                          status=caption)
            if window.cutout_enabled:
                panel.ensureWidgetVisible(panel.cut_mode)
                self.check_dropdown(panel.cut_mode, f"modes-{theme}")
                assert panel.cut_mode.count() == 3
                assert [panel.cut_mode.itemData(i) for i in range(3)] == ["smart", "product", "people"]
                panel.cut_mode.hidePopup()
            canvas.edit_mark(first.id, first.marks[0])
            self.app.processEvents()
            template = next(item for item in canvas.editor_box.findChildren(CommandButton) if item.text() == "模板")
            save = next(item for item in canvas.editor_box.findChildren(CommandButton) if item.text() == "保存")
            self.aligned(template, f"模板箭头及文字居中 {theme}")
            assert abs(template.geometry().center().y() - save.geometry().center().y()) <= 1
            assert abs(template.geometry().center().y() - canvas.editor.geometry().center().y()) <= 1
            assert canvas.editor_box.rect().contains(template.geometry())
            self.capture(canvas.editor_box, f"editor-{theme}")
            self.menu(template.showMenu, f"template-{theme}")
            canvas.editor.clear()
            self.menu(template.showMenu)
            for combo in canvas.measure_fields[1:4]:
                self.check_dropdown(combo)
                combo.hidePopup()
            canvas.cancel_inline()

        panel.ensureWidgetVisible(panel.ratio)
        ratio_menu = panel.ratio
        popup = self.check_dropdown(ratio_menu, "ratio-menu")
        assert ratio_menu.count() == 8
        custom = popup.actions()[ratio_menu.findData("custom")]
        QTest.mouseClick(popup, LEFT, pos=popup.actionGeometry(custom).center())
        self.app.processEvents()
        assert ratio_menu.currentData() == "custom"
        assert panel.custom_size.isVisible()
        original = panel.width.value()
        wheel(self.app, panel.width, panel.width.rect().center(), 120, Qt.KeyboardModifier.NoModifier)
        assert panel.width.value() == original
        choose_combo(ratio_menu, "shein")
        assert not panel.custom_size.isVisible()

        def color(dialog):
            assert isinstance(dialog, Dialog)
            line = dialog.findChild(QLineEdit)
            line.selectAll()
            QTest.keyClicks(line, "bad")
            assert not dialog.apply.isEnabled()
            line.selectAll()
            QTest.keyClicks(line, "#284EA2")
            assert dialog.apply.isEnabled()
            self.capture(dialog, "color")

        window.pick_board(second.id)
        window.pick_mark(second.marks[0].id)
        assert panel.text_controls.isVisible() and panel.line_controls.isHidden() and panel.align_label.isHidden()
        panel.ensureWidgetVisible(panel.mark_font)
        self.check_dropdown(panel.mark_font, "mark-font")
        panel.mark_font.hidePopup()
        panel.ensureWidgetVisible(panel.custom_colors["文字"])
        self.inspect_modal(panel.custom_colors["文字"].click, color)
        panel.ensureWidgetVisible(panel.custom)
        self.inspect_modal(panel.custom.click, color)

        def export(dialog):
            assert isinstance(dialog, ExportDialog)
            dialog.folder.clear()
            assert not dialog.apply_button.isEnabled()
            dialog.folder.setText(str(sources[0].parent / "output"))
            assert dialog.apply_button.isEnabled()
            dialog.format.setCurrentIndex(dialog.format.findData("PNG"))
            assert not dialog.quality.isEnabled()
            for combo in (dialog.scope, dialog.format, dialog.naming, dialog.collision):
                self.check_dropdown(combo)
                combo.hidePopup()
            self.capture(dialog, "export")

        self.inspect_modal(window.export_button.click, export)
        self.inspect_modal(window.permit_switch, lambda dialog: self.capture(dialog, "save-confirm"))
        self.inspect_modal(lambda: window.notice_dialog("无法打开项目", "图片路径不可用。", ["已经保留当前项目。"], True),
                           lambda dialog: self.capture(dialog, "error"))
        window.start_export("current", ExportOptions(str(sources[0].parent / "output")))
        assert window.export_ui[0].findChild(QProgressBar)
        self.capture(window.export_ui[0], "export-progress")
        self.inspect_modal(lambda: wait_until(self.app, lambda: window.last_export is not None, "审查导出超时"),
                           lambda dialog: self.capture(dialog, "export-result"))
        assert not window.last_export[1] and len(window.last_export[0].completed) == 1
        restart = Window(window.data_root)
        assert restart.export_options.folder == str(sources[0].parent / "output")
        restart.dirty = False
        restart.close()
        wrong = str(sources[0].parent / "已失效输出")
        check = ExportDialog(window, ExportOptions(wrong), 1, True, 1, remembered=wrong)
        assert not check.apply_button.isEnabled() and "重新选择" in check.folder_note.text()
        check.folder.setText(restart.export_options.folder)
        assert check.apply_button.isEnabled() and check.folder_note.isHidden()
        check.deleteLater()
        self.checked.append("导出目录重启记忆、旧路径失效提示、重新选择恢复导出")
        if window.cutout_enabled:
            panel.show_cut_progress(0, 1)
            panel.ensureWidgetVisible(panel.cut_progress_row)
            self.app.processEvents()
            assert panel.cut_progress.maximum() == 0 and panel.cut_progress.isVisible()
            assert panel.cut_progress_row.isAncestorOf(panel.cut_progress)
            self.capture(window, "cutout-progress")
            panel.show_cut_progress(2, 5)
            assert panel.cut_progress.value() == 2 and panel.cut_progress.maximum() == 5
            panel.show_cut_progress(cancelled=True)
            assert panel.cut_progress_label.text() == "正在停止…"
            panel.cut_progress_row.hide()
            self.checked.append("抠图按钮旁进度、单张不定进度、批量完成计数、停止提示")
        else:
            assert not hasattr(panel, "cut_mode") and not hasattr(panel, "repairs")
            self.checked.append("无抠图界面保留画布背景与完整批量导出交互")
        self.checked.append("图片网格正常/错误、按钮悬停/按下/禁用、检查菜单、下拉及模板、颜色、导出、确认与错误对话框")
        self.tutorials(panel)
        choose_combo(panel.ratio, "custom")
        window.pick_board(first.id)
        window.pick_mark(first.marks[0].id)
        window.caption_maximize.click()
        wait_until(self.app, window.isMaximized, "未能检查单页右栏")
        QTest.qWait(80)
        assert panel.line_controls.isVisible() and panel.text_controls.isVisible()
        panel.ensureWidgetVisible(panel.custom)
        assert panel.viewport().rect().contains(panel.custom.mapTo(panel.viewport(), panel.custom.rect().center()))
        self.capture(window, "one-page-sidebar")
        window.caption_maximize.click()
        wait_until(self.app, lambda: not window.isMaximized(), "窗口没有还原")
        self.checked_workspaces = self.resize_workspaces()
        dock, export = window.inspector_dock, window.export_button
        assert not canvas.geometry().intersects(dock.geometry())
        assert canvas.viewport().width() > 430 and panel.width.sizeHint().width() > 60
        assert export.isVisible() and export.height() >= 44 and export.iconSize().width() >= 22
        assert export.mapTo(dock, export.rect().topLeft()).y() > panel.geometry().bottom()
        assert export.geometry().width() >= 250
        assert all(item.text() for item in panel.photo_actions)
        scroll = panel.verticalScrollBar()
        scroll.setValue(0)
        original = export.mapTo(dock, QPoint())
        wheel(self.app, panel.viewport(), panel.viewport().rect().center(), -120, Qt.KeyboardModifier.NoModifier)
        self.app.processEvents()
        assert scroll.value() > 0 and export.mapTo(dock, QPoint()) == original
        panel.ensureWidgetVisible(panel.custom)
        self.app.processEvents()
        assert panel.viewport().rect().contains(panel.custom.mapTo(panel.viewport(), panel.custom.rect().center()))
        scroll.setValue(0)
        self.capture(window, "compact")
        self.checked.append("最大化与最小窗口中标注面板布局、右下角固定导出、单列设置可达")


def run(app, filename):
    destination = Path(filename).resolve()
    destination.parent.mkdir(parents=True, exist_ok=True)
    report = {"qt_platform": app.platformName(), "screenshots": str(destination.parent)}
    try:
        report["desktop"] = verification_desktop()
        with tempfile.TemporaryDirectory(prefix="ImageFlow-audit-") as name:
            folder = Path(name)
            photos = [folder / "商品前视图.png", folder / "商品侧视图.jpg", folder / "损坏图片.png"]
            Image.new("RGB", (500, 780), "#b9c8df").save(photos[0])
            Image.new("RGB", (720, 520), "#a6b1a7").save(photos[1])
            photos[2].write_bytes(b"Invalid PNG")
            window = Window(folder / "audit-settings")
            report["window_title"] = window.windowTitle()
            window.set_theme("light")
            window.show()
            window.activateWindow()
            app.processEvents()
            ratio = window.devicePixelRatioF()
            report["scale_percent"] = round(ratio * 100)
            report["viewport"] = list(window.size().toTuple())
            report["available_screen_logical_px"] = list(window.screen().availableGeometry().size().toTuple())
            expected = float(os.environ.get("IMAGEFLOW_QA_SCALE", ratio))
            assert abs(ratio - expected) < .005, (ratio, expected)
            assert window.windowIcon().pixmap(32).toImage() == app_icon().pixmap(32).toImage()
            with Image.open(RESOURCES / "app.ico") as ico:
                assert (16, 16) in ico.ico.sizes() and (256, 256) in ico.ico.sizes()
            audit = Audit(app, window, destination.parent)
            audit.fonts()
            audit.window_bar()
            audit.controls(photos)
            audit.native_dialogs(folder)
            window.dirty = False
            window.caption_close.click()
            assert not window.isVisible()
            report["checks"] = audit.checked
            report["additional_window_sizes"] = audit.checked_workspaces
            report["ok"] = True
    except Exception:
        report["error"] = traceback.format_exc()
        report["ok"] = False
    destination.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    return 0 if report["ok"] else 1
