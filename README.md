# 百鬼爬塔助手

基于图像识别与系统级模拟点击的 PC 端自动爬塔小工具，使用 Python + OpenCV + tkinter 实现。

> 本仓库仅包含程序源码，不包含任何游戏素材、模板图片、截图、日志或账号信息。

## 功能特点

- **界面识别**：通过模板匹配判断当前界面（准备 / 战斗 / 结算 / 各类弹窗），无需读写游戏内存或修改网络封包
- **自动循环**：按配置自动执行挑战、战斗等待、结算确认等流程，支持局数上限与时长上限
- **图形界面**：可视化配置参数、框选录制模板素材、测试识别分数，支持多方案切换
- **运行记录**：自动保存日志与异常截图，便于排查；提供「仅识别不点击」的调试模式
- **无人值守保护**：支持停止条件、误判保护与通知提示

## 环境要求

- Windows 10 / 11 x64
- 从源码运行：Python 3.13（64 位，官方安装版，含 tkinter）
- 游戏以管理员权限运行时，本程序也需以管理员权限启动

## 快速开始（源码）

```bash
python -m pip install -r requirements.txt
python gui.py
```

无界面命令行入口：

```bash
python main.py --count 3      # 只跑 3 局
python main.py --dry-run      # 只识别不点击，打印匹配分数
python test_pc_env.py         # 检查截图 / 点击 / 权限是否正常
```

首次启动会在程序目录自动生成 `config.yaml`、`profiles/`、`assets/`、`logs/`、`captures/`。
**模板素材需自行准备**：在界面中选择方案 →「抓图」框选游戏界面特征区域保存即可，具体说明见 `assets/README.txt`。

## 下载使用（Release）

在 Releases 页面下载最新版本的 `*-win64.zip`，解压后双击 `百鬼爬塔助手.exe` 运行（会请求管理员权限）。
压缩包内只有程序本体，首次启动会自动生成运行所需的配置与数据目录。

## 打包

本地打包（需要 `requirements-build.txt` 中的 PyInstaller）：

```bat
build.bat
```

产物位于 `dist\百鬼爬塔助手\`。推送 `v*` 标签或手动触发 `Build Windows Package` 工作流，也可在 GitHub Actions 的 Windows 环境自动打包并发布 Release。

## 目录结构

```text
gui.py / main.py        图形界面与命令行入口
src/                    核心逻辑（识别、状态机、配置、日志、窗口操作等）
packaging/              打包配置、图标、发布脚本
tests/                  单元测试
assets/README.txt       模板素材说明（本仓库不含素材图）
```

## 测试

```bash
python -m unittest discover -s tests -v
```

## 声明

- 本项目仅供个人学习、自动化技术交流与自用，请勿用于商业用途或破坏公平性的行为。
- 使用前请阅读并遵守你所在游戏平台的用户协议；因使用本工具产生的一切后果由使用者自行承担。
- 本项目只进行屏幕图像识别与系统级键鼠模拟，不读取或修改游戏内存、不拦截或修改网络数据。
