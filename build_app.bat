@echo off
cd /d "%~dp0"

set "PYTHON_EXE=C:\Users\sshog\AppData\Local\Python\pythoncore-3.15-64\python.exe"
set "APP_NAME=PithkasAchievementViewer"
set "SCRIPT_NAME=PithkaViewer.py"

echo Cleaning up old build folder, zip, and __pycache__...
if exist "%APP_NAME%" rmdir /s /q "%APP_NAME%"
if exist "%APP_NAME%.zip" del /q "%APP_NAME%.zip"
if exist "__pycache__" rmdir /s /q "__pycache__"

set "ICON_ARGS="
if exist "app_icon.ico" (
    set "ICON_ARGS=--icon="app_icon.ico" --add-data "app_icon.ico;.""
)

set "VER_ARGS="
if exist "version_info.txt" (
    set "VER_ARGS=--version-file=version_info.txt --add-data=version_info.txt;."
)

echo Building %APP_NAME% (--onedir)...
"%PYTHON_EXE%" -m PyInstaller --noconfirm --onedir --windowed ^
    --collect-all pythonnet ^
    --collect-all clr_loader ^
    --collect-all webview ^
    --hidden-import clr ^
    --paths "." ^
    --distpath "." ^
    --name "%APP_NAME%" %ICON_ARGS% %VER_ARGS% "%SCRIPT_NAME%"

if errorlevel 1 (
    echo.
    echo [ERROR] Build failed! Check the messages above.
    pause
    exit /b 1
)

echo.
if exist "READ_ME.txt" (
    echo Copying READ_ME.txt to %APP_NAME% folder...
    copy /Y "READ_ME.txt" "%APP_NAME%\READ_ME.txt"
)
if exist "%APP_NAME%.txt" (
    echo Copying %APP_NAME%.txt to %APP_NAME% folder...
    copy /Y "%APP_NAME%.txt" "%APP_NAME%\%APP_NAME%.txt"
)

echo.
echo Creating %APP_NAME%.zip...
"%PYTHON_EXE%" -c "import shutil; shutil.make_archive('%APP_NAME%', 'zip', root_dir='.', base_dir='%APP_NAME%')"

echo.
echo Cleaning up temporary PyInstaller files and __pycache__...
if exist "build" rmdir /s /q "build"
if exist "%APP_NAME%.spec" del /q "%APP_NAME%.spec"
if exist "__pycache__" rmdir /s /q "__pycache__"

echo.
echo ============================================
echo Build complete!
echo  - Folder: %APP_NAME%\
echo  - Zip:    %APP_NAME%.zip
echo ============================================
pause
