import sys
import os

# PyInstaller path fixup — makes resource_path() available if needed later
if getattr(sys, "frozen", False):
    os.chdir(os.path.dirname(sys.executable))

# Windows DPI awareness (must happen before any tkinter import)
try:
    import ctypes
    ctypes.windll.shcore.SetProcessDpiAwareness(2)
except Exception:
    pass

from app import App

if __name__ == "__main__":
    app = App()
    app.mainloop()
