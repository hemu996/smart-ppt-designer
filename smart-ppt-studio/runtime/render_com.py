"""Export a read-only local copy through Windows PowerPoint."""
import shutil
import sys
import tempfile
from pathlib import Path


def export(source, output):
    import win32com.client

    base = Path(tempfile.gettempdir())
    if not str(base).isascii():
        base = Path(base.anchor) / "Temp"
        base.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="spps_render_", dir=base) as folder:
        local = Path(folder) / ("deck" + source.suffix)
        shutil.copyfile(source, local)
        app = win32com.client.Dispatch("PowerPoint.Application")
        presentation = app.Presentations.Open(str(local), ReadOnly=True, WithWindow=False)
        try:
            for i in range(1, presentation.Slides.Count + 1):
                frame = Path(folder) / f"p{i:02}.png"
                presentation.Slides(i).Export(str(frame), "PNG", 1280)
                shutil.copyfile(frame, output / frame.name)
        finally:
            presentation.Close()


if __name__ == "__main__":
    export(Path(sys.argv[1]), Path(sys.argv[2]))
