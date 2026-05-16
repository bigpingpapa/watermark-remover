@echo off
echo ============================================
echo  TV Watermark Remover - Build EXE
echo ============================================
echo.

echo Installing PyInstaller...
pip install pyinstaller

echo.
echo Building exe (this may take a minute)...
pyinstaller ^
  --onefile ^
  --windowed ^
  --name "TV Watermark Remover" ^
  --collect-data customtkinter ^
  --collect-data tkinterdnd2 ^
  --hidden-import PIL._tkinter_finder ^
  --hidden-import cv2 ^
  main.py

echo.
if exist "dist\TV Watermark Remover.exe" (
    echo SUCCESS! Exe is at:  dist\TV Watermark Remover.exe
) else (
    echo Build may have failed. Check output above.
)
echo.
pause
