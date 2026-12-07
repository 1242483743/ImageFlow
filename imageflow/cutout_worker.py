"""Run the local models out of process so native calls cannot block the editor."""
from __future__ import annotations

import json
import sys
from dataclasses import asdict, dataclass
from pathlib import Path
from tempfile import TemporaryDirectory

from PySide6.QtCore import QObject, QProcess, QTimer, Signal

CUTOUT_MODES = {"智能抠图": "smart", "仅保留商品": "product", "保留人物": "people"}


@dataclass
class CutoutResult:
    mask: str
    outcome: str
    note: str = ""


def run_worker(request_path):
    path = Path(request_path)
    with path.with_name("progress.jsonl").open("wb") as stream:
        def send(kind, index, data):
            stream.write(json.dumps([kind, index, data], ensure_ascii=False).encode("utf-8") + b"\n")
            stream.flush()

        send("stage", 0, "启动本地抠图")
        try:
            from .cutout import cutout_items

            request = json.loads(path.read_text(encoding="utf-8"))
            for index, decision in cutout_items(request["sources"], Path(request["folder"]), request["mode"],
                                                lambda index, label: send("stage", index, label)):
                send("result", index, asdict(decision))
        except Exception as error:
            send("error", 0, str(error) or type(error).__name__)
            return 1
    return 0


class CutoutJob(QObject):
    progress = Signal(int, int, str)
    finished = Signal(object, object, str, bool)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.directory = None
        self.cancelled = False
        self.process = QProcess(self)
        self.process.finished.connect(self.finish)
        self.process.errorOccurred.connect(self.process_error)
        self.poller = QTimer(self, interval=120)
        self.poller.timeout.connect(self.read_progress)
        self.watchdog = QTimer(self, interval=180_000, singleShot=True)
        self.watchdog.timeout.connect(self.timed_out)

    @property
    def active(self):
        return self.directory is not None

    def command(self, request_path):
        arguments = ["--cutout-worker", str(request_path)]
        executable = Path(sys.executable)
        if not getattr(sys, "frozen", False):
            arguments.insert(0, str(Path(__file__).resolve().parents[1] / "main.py"))
            windowless = executable.with_name("pythonw.exe")
            if windowless.is_file():
                executable = windowless
        return str(executable), arguments

    def start(self, epoch, targets, folder, mode):
        directory = None
        try:
            directory = TemporaryDirectory(prefix="ImageFlow-cutout-", ignore_cleanup_errors=True)
            request = Path(directory.name) / "request.json"
            request.write_text(json.dumps({"sources": [source for _, source in targets],
                                           "folder": str(folder), "mode": mode}), encoding="utf-8")
        except OSError as error:
            if directory is not None:
                directory.cleanup()
            self.finished.emit(epoch, ({}, []), f"无法准备本地抠图：{error}", False)
            return
        self.directory = directory
        self.targets = targets
        self.epoch = epoch
        self.log = request.with_name("progress.jsonl")
        self.offset = 0
        self.current = 0
        self.results, self.errors = {}, []
        self.cancelled = False
        self.error = ""
        self.poller.start()
        self.watchdog.start()
        executable, arguments = self.command(request)
        self.process.start(executable, arguments)

    def add_result(self, index, decision):
        board_id, source = self.targets[index - 1]
        self.results[board_id] = source, decision
        if decision.note:
            self.errors.append(f"{Path(source).name} · {decision.note}")

    def read_progress(self):
        try:
            with self.log.open("rb") as content:
                content.seek(self.offset)
                chunk = content.read()
        except OSError:
            return
        lines = chunk.split(b"\n")[:-1]
        if lines:
            self.watchdog.start()
        for line in lines:
            self.offset += len(line) + 1
            kind, index, data = json.loads(line)
            if kind == "stage":
                self.current = index
                self.progress.emit(len(self.results), len(self.targets), data)
            elif kind == "result":
                self.add_result(index, CutoutResult(**data))
                self.current = 0
                self.progress.emit(index, len(self.targets), "")
            elif kind == "error" and not self.error:
                self.error = data

    def cancel(self):
        if self.active:
            self.cancelled = True
            self.process.kill()

    def timed_out(self):
        self.error = "本地抠图长时间没有进展，已停止处理。"
        self.process.kill()

    def process_error(self, error):
        if error == QProcess.ProcessError.FailedToStart:
            self.error = "无法启动本地抠图进程。"
            self.finish(-1)

    def finish(self, exit_code, _exit_status=None):
        if not self.active:
            return
        self.read_progress()
        self.poller.stop()
        self.watchdog.stop()
        if not self.cancelled and (exit_code or len(self.results) != len(self.targets)):
            self.error = self.error or "本地抠图进程意外退出，可重新尝试。"
            if self.current:
                self.add_result(self.current, CutoutResult("", "interrupted", self.error))
        directory, self.directory = self.directory, None
        directory.cleanup()
        self.finished.emit(self.epoch, (self.results, self.errors), "" if self.cancelled else self.error,
                           self.cancelled)

    def close(self):
        if self.active:
            self.cancel()
            self.process.waitForFinished(1000)
