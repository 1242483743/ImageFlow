import ctypes
import sys

from PySide6.QtWidgets import QApplication

from imageflow import __version__


def main(cutout_enabled=True):
    if cutout_enabled and len(sys.argv) == 3 and sys.argv[1] == "--cutout-worker":
        from imageflow.cutout_worker import run_worker
        return run_worker(sys.argv[2])

    from imageflow.theme import app_icon
    from imageflow.typography import install_typography
    from imageflow.window import Window

    app_name = "ImageFlow" if cutout_enabled else "ImageFlowLite"
    if sys.platform == "win32":
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(app_name + ".Desktop")
    app = QApplication(sys.argv[:1])
    app.setApplicationName(app_name)
    app.setApplicationDisplayName("ImageFlow")
    app.setOrganizationName("ImageFlow")
    app.setApplicationVersion(__version__)
    app.setProperty("cutoutEnabled", cutout_enabled)
    app.setWindowIcon(app_icon())
    app.setStyle("Fusion")
    install_typography(app)
    if len(sys.argv) == 3 and sys.argv[1] == "--self-test":
        from imageflow.verification import run
        return run(app, sys.argv[2])
    if len(sys.argv) == 3 and sys.argv[1] == "--ui-audit":
        from imageflow.ui_audit import run
        return run(app, sys.argv[2])
    window = Window()
    window.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
