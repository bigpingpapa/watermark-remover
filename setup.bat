@echo off
echo ============================================
echo  TV Watermark Remover - Setup
echo ============================================
echo.
echo Installing core dependencies...
pip install customtkinter Pillow "opencv-python>=4.8.0" numpy

echo.
echo [Optional] Install LaMa for higher-quality inpainting?
echo This will download ~200 MB of model weights on first run.
set /p LAMA="Install LaMa? (y/n): "
if /i "%LAMA%"=="y" (
    pip install simple-lama-inpainting
)

echo.
echo Done! Run the app with:  python main.py
echo Or build an exe with:    build.bat
echo.
pause
