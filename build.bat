@echo off
setlocal
cd /d "%~dp0"

echo ============================================================
echo  百鬼爬塔助手 · 一键打包（PyInstaller --onedir 绿色目录）
echo ============================================================
echo.

rem ---------------------------------------------------------------- 找 Python
set "PY="
if defined TOWER_PYTHON set "PY=%TOWER_PYTHON%"
if not defined PY for %%I in (python.exe) do if not defined PY set "PY=%%~$PATH:I"
if not defined PY goto :nopython

echo [1/5] 检查 Python 与运行依赖...
"%PY%" -c "import tkinter, cv2, numpy, mss, yaml" >nul 2>nul
if errorlevel 1 goto :baddeps
"%PY%" -c "import sys; print('      Python ' + sys.version.split()[0] + '  ' + sys.executable)"

echo [2/5] 检查 PyInstaller...
"%PY%" -c "import PyInstaller" >nul 2>nul
if not errorlevel 1 goto :havepyi
echo      未安装，正在安装构建依赖（requirements-build.txt）...
"%PY%" -m pip install -r requirements-build.txt
if errorlevel 1 goto :badpyi
:havepyi
"%PY%" -c "import PyInstaller; print('      PyInstaller ' + PyInstaller.__version__)"

echo [3/5] 备份上一次 dist 里的用户数据...
"%PY%" "packaging\stage_dist.py" --backup
if errorlevel 1 goto :stagefail

echo [4/5] 打包中（首次约 1~2 分钟，别关窗口）...
"%PY%" -m PyInstaller "tower.spec" --noconfirm --clean --log-level=WARN
if errorlevel 1 goto :buildfail

echo [5/5] 铺设初始数据目录（config.yaml / profiles / logs ...）...
"%PY%" "packaging\stage_dist.py"
if errorlevel 1 goto :stagefail

echo.
echo ============================================================
echo  打包完成
echo    dist\百鬼爬塔助手\百鬼爬塔助手.exe   双击运行（会弹 UAC）
echo    dist\百鬼爬塔助手\config.yaml       参数都在这儿，记事本可改
echo  自检：dist\百鬼爬塔助手\百鬼爬塔助手.exe --selftest
echo ============================================================
goto :done

rem ---------------------------------------------------------------- 出错分支
:nopython
echo [错误] 没找到可用的 Python。
echo        设置 TOWER_PYTHON 环境变量指向 python.exe，或把 python 加进 PATH 后重试。
goto :fail

:baddeps
echo [错误] 这个 Python 跑不了项目依赖（tkinter / cv2 / numpy / mss / yaml 至少缺一个）。
echo        先执行： "%PY%" -m pip install -r requirements.txt
echo        若提示缺 tkinter，说明这是精简版 Python，请换官方安装版（勾选 tcl/tk）。
goto :fail

:badpyi
echo [错误] PyInstaller 安装失败，检查网络或 pip 源后重试。
goto :fail

:buildfail
echo [错误] PyInstaller 打包失败，往上翻日志看第一个 ERROR。
echo        常见原因：文件被占用（先关掉正在运行的旧版程序 / 杀软正在扫描）。
goto :fail

:stagefail
echo [错误] 初始数据目录铺设失败，见上方输出。
goto :fail

:fail
if /i not "%~1"=="--no-pause" pause
exit /b 1

:done
if /i not "%~1"=="--no-pause" pause
exit /b 0
