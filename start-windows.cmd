@echo off
setlocal EnableExtensions DisableDelayedExpansion
pushd "%~dp0" || (echo [Error] Cannot open the project folder. & pause & exit /b 1)

set "JM_ERROR=Extract the full project ZIP into a writable folder first."
if not exist "web\static\index.html" goto :failed
if not exist "src\jmcomic\__init__.py" goto :failed

rem Keep the bootstrap tool, Python, and cached packages inside the project.
set "JM_RUNTIME=%CD%\web\.runtime"
set "JM_UV=%JM_RUNTIME%\uv-0.13.13.exe"
set "JM_VENV=%CD%\web\.venv"
set "JM_PYTHON=%JM_VENV%\Scripts\python.exe"
set "UV_CACHE_DIR=%JM_RUNTIME%\cache"
set "UV_PYTHON_INSTALL_DIR=%JM_RUNTIME%\python"
set "UV_PYTHON_NO_REGISTRY=1"
set "UV_PYTHON_INSTALL_BIN=0"
set "PYTHONHOME="
set "PYTHONPATH="

if exist "%JM_UV%" goto :prepare_venv
set "JM_ARCH=%PROCESSOR_ARCHITECTURE%"
if defined PROCESSOR_ARCHITEW6432 set "JM_ARCH=%PROCESSOR_ARCHITEW6432%"
set "JM_ERROR=This launcher requires 64-bit Windows on x64 or ARM64."
if /i "%JM_ARCH%"=="AMD64" (
    set "JM_UV_TARGET=x86_64-pc-windows-msvc"
    set "JM_UV_SHA256=b656d0fee47bfac6d2656743c74131b248aaadcfa7359fa0b0c05b07d8ed576a"
) else if /i "%JM_ARCH%"=="ARM64" (
    set "JM_UV_TARGET=aarch64-pc-windows-msvc"
    set "JM_UV_SHA256=c01879cbb34ff21add63abe9a3ff44ce164eebf630b559b9a0fc3776604a86b9"
) else (
    goto :failed
)

echo [Setup] Downloading the portable environment manager...
set "JM_ERROR=Could not download or verify uv. Check your internet connection and try again."
set "JM_UV_URL=https://github.com/astral-sh/uv/releases/download/0.13.13/uv-%JM_UV_TARGET%.zip"
set "JM_UV_TEMP=%JM_RUNTIME%\bootstrap-%RANDOM%-%RANDOM%"
mkdir "%JM_UV_TEMP%" || goto :failed
set "JM_UV_ZIP=%JM_UV_TEMP%\uv.zip"
powershell.exe -NoLogo -NoProfile -NonInteractive -Command "$ErrorActionPreference = 'Stop'; Invoke-WebRequest -UseBasicParsing -Uri $env:JM_UV_URL -OutFile $env:JM_UV_ZIP"
if errorlevel 1 goto :cleanup_failed
powershell.exe -NoLogo -NoProfile -NonInteractive -Command "$ErrorActionPreference = 'Stop'; if ((Get-FileHash -LiteralPath $env:JM_UV_ZIP -Algorithm SHA256).Hash -ne $env:JM_UV_SHA256) { throw 'Unexpected uv archive checksum.' }; Expand-Archive -LiteralPath $env:JM_UV_ZIP -DestinationPath $env:JM_UV_TEMP"
if errorlevel 1 goto :cleanup_failed
if not exist "%JM_UV%" (
    move /Y "%JM_UV_TEMP%\uv.exe" "%JM_UV%" >nul || goto :cleanup_failed
)
rmdir /S /Q "%JM_UV_TEMP%"

:prepare_venv
if not exist "%JM_PYTHON%" goto :create_venv
"%JM_PYTHON%" -c "import sys; sys.exit(sys.version_info[:2] != (3, 13))" >nul 2>&1
if not errorlevel 1 goto :install_packages

:create_venv
echo [Setup] Preparing a project-local Python 3.13 environment...
set "JM_ERROR=Could not prepare Python. Check your internet connection and project folder permissions."
"%JM_UV%" --no-config venv --clear --managed-python --python 3.13 "%JM_VENV%" || goto :failed

:install_packages
echo [Setup] Checking application dependencies...
set "JM_ERROR=Could not install dependencies. Check your internet connection and try again."
"%JM_UV%" --no-config pip install --python "%JM_PYTHON%" -r pyproject.toml -r "web\requirements.txt" || goto :failed

rem Bind to localhost so this launcher does not expose the server to the LAN.
set "JMCOMIC_SERVER_HOST=127.0.0.1"
set "JM_ERROR=The server stopped with an error. Check the message above."
cd web || goto :failed
echo [Start] Open http://127.0.0.1:5000 in your browser. Press Ctrl+C to stop.
"%JM_PYTHON%" -X utf8 app.py || goto :failed
popd
exit /b 0

:cleanup_failed
rmdir /S /Q "%JM_UV_TEMP%"
:failed
echo [Error] %JM_ERROR%
popd
pause
exit /b 1
