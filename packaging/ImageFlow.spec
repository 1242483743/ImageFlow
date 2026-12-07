from pathlib import Path
import os

from PyInstaller.utils.hooks import collect_dynamic_libs

project = Path(SPECPATH).parent
resources = project / "imageflow" / "resources"
lite = os.environ.get("IMAGEFLOW_BUILD_EDITION") == "no-cutout"
entry = project / ("main_lite.py" if lite else "main.py")
name = "ImageFlowLite" if lite else "ImageFlow"

data = [
    (str(path), str(Path("imageflow/resources") / path.parent.relative_to(resources)))
    for path in resources.rglob("*")
    if path.is_file() and (not lite or path.suffix != ".onnx")
]
excludes = ["imageflow.cutout", "imageflow.cutout_worker", "imageflow.subject",
            "cv2", "numpy", "onnxruntime"] if lite else []
analysis = Analysis([str(entry)], pathex=[str(project)],
                    binaries=[] if lite else collect_dynamic_libs("onnxruntime"),
                    datas=data, excludes=excludes)

# OpenCV is used for still-image inference and mask processing only.
analysis.binaries = [
    entry for entry in analysis.binaries
    if not Path(entry[0]).name.lower().startswith("opencv_videoio_ffmpeg")
]

pyz = PYZ(analysis.pure)
exe = EXE(pyz, analysis.scripts, analysis.binaries, analysis.datas, [],
          name=name, console=False, icon=str(resources / "app.ico"))
