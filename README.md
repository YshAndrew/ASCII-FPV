# ASCII FPV · CITY RUSH

伪 3D 城市 FPV 飞行游戏：每一个像素都是一个 ASCII 字符。

- **`Index.html`**：原版网页 / 移动端版本（保持不变，浏览器直接打开即可）。
- **`terminal_fpv.py`**：终端版，**只用 Python 标准库**，无需安装任何第三方包。保留原版的程序化城市、建筑亮窗/屋顶、树木、雾效、飞行物理与飞行仪表，新增 **Gate Rush 穿环竞速**、自动改平、新手松手自动回正、本地记录保存。

## 快速开始

环境要求：**Python 3.8+**，Windows / Linux / macOS 均可。建议把终端窗口最大化（推荐至少 `80×26` 字符），使用等宽字体。

### Windows（PowerShell / CMD / Windows Terminal）

推荐用 **Windows Terminal** 或 PowerShell，Windows 10 及以上 CMD 也可以（程序会自动开启 VT 彩色转义支持）：

```powershell
python terminal_fpv.py
```

Windows 原生运行时会用 `GetAsyncKeyState` 读取真实按键状态，按住 `WASD` 就是连续控制、松开立即停。

### Linux / macOS

```bash
python3 terminal_fpv.py
# 或者赋予执行权限后直接运行
chmod +x terminal_fpv.py && ./terminal_fpv.py
```

也可以只下载 `terminal_fpv.py` 这一个文件运行，不依赖仓库里的其他文件。

## 两种玩法

### 1. FREE FLIGHT（自由飞行）

对应原版的经典玩法：在无限循环的街区中自由穿梭，躲避楼宇，尽量飞得更远。HUD 实时显示当前距离 `DIST` 和历史最远距离 `BEST`。坠地或撞楼后按 `R` / `Enter` 重生。

### 2. GATE RUSH（穿环竞速）

在街道上方按顺序穿越霓虹检查环：

- 当前目标环为**琥珀色 `@`**，下一个环为青色 `+`，再下一个为暗色 `.`；屏幕上有距离标签和偏离时的方向箭头。
- 初始倒计时 **45 秒**。穿过一环会增加时间（约 `+6.5s ~ +10s`，前期多后期略紧）并加分，连续穿环有连击加成。
- 前三个环就在起飞点正前方，先直穿熟悉手感，之后路线会在街道网格上转弯并改变高度。
- 如果穿环平面时偏出环外，会提示 `MISSED GATE - TURN BACK`，需要掉头从正面重穿；也可以按 `T` 跳过当前环（罚 5 秒、清空连击）。
- 倒计时归零或坠机后，按 `R` / `Enter` 重新开始，`Tab` 回主菜单。最高分与最多穿环数会自动保存。

## 操作按键

| 按键 | 功能 |
| --- | --- |
| `W` / `S` 或 `↑` / `↓` | 俯仰：低头 / 抬头（`±45°` 限制，沿用原版操作习惯） |
| `A` / `D` 或 `←` / `→` | 新手模式：左右转向；专家模式：左右滚转（配合坡度协调转弯） |
| `Z` / `X` | 油门加 / 减（目标速度 `10–50 m/s`） |
| `Space` | 一键自动改平（俯仰与滚转快速回到水平） |
| `M` | 切换 `NOVICE`（新手）/ `EXPERT`（专家）模式 |
| `R` | 重生 / 重开本局 |
| `T` | Gate Rush 中跳过当前检查环（罚 5 秒） |
| `H` | 显示 / 隐藏 HUD |
| `C` | 开关碰撞（关闭碰撞后贴地会被拉回，不会坠机） |
| `P` / `Esc` | 暂停 / 继续（暂停时 `Tab` 回主菜单） |
| `[` / `]` | 缩小 / 放大内部字符渲染分辨率（低性能电脑可调低） |
| `O` / `F1` | 设置面板（部分终端会拦截 F1，推荐用 `O`） |
| `Q` | 退出并恢复终端界面（`Ctrl+C` 也可退出） |
| `Tab` / 方向键 | 主菜单切换模式，`Enter` / `Space` 起飞 |

设置面板内快捷键：`M` 飞行模式、`I` 反转俯仰、`U` 反转滚转、`C` 碰撞、`H` HUD、`[` `]` 分辨率、`V` 配色方案（`256` / `truecolor` / `mono`）。

### Linux / macOS 长按手感说明

不同终端对“松键事件”的支持不一样：

- 支持 **Kitty Keyboard Protocol** 的终端（如 Kitty、WezTerm、Ghostty、Foot 等）：程序会自动请求真实按下/松开事件，长按体验接近 Windows。
- 普通终端只发送按键重复、不发送松键事件：程序采用 **0.18 秒保持窗口**，点按一次相当于微调一次俯仰/航向，按住时跟随系统自动重复连续控制。如果觉得松手后动作停得太快或太慢，可以用 `--hold` 调整：

```bash
python3 terminal_fpv.py --hold 0.24
```

## 常用启动参数

```bash
# 真彩色（显示效果最好，现代 Windows Terminal / iTerm2 / Linux 终端都支持）
python terminal_fpv.py --color truecolor

# 默认 256 色；老旧或极简终端可强制单色
python terminal_fpv.py --color mono

# 限制内部分辨率、调整视野或目标帧率
python terminal_fpv.py --max-cols 110 --max-rows 36 --fov 90 --fps 30

# 无头性能测试（不进入终端界面）
python terminal_fpv.py --benchmark 3

# 导出一张纯文本样帧
python terminal_fpv.py --dump-frame frame.txt --gate-demo
```

配色参数 `--color` 支持：`256`（默认）、`truecolor`、`mono`（等价 `--no-color`）。渲染场景最多默认占满 `128×44` 字符格并居中，避免超宽屏终端字符过多拖慢帧率；可用 `--max-cols` / `--max-rows` 修改。

## 本地记录文件

最高纪录保存在用户目录下的 `.asciifpv_terminal.json`（Windows 通常为 `C:\Users\<用户名>\.asciifpv_terminal.json`，Linux/macOS 为 `~/.asciifpv_terminal.json`），与游戏目录分离，不会产生仓库未跟踪文件。删除该文件即可清空记录。

## 运行测试

测试同样只依赖 Python 标准库：

```bash
python -m unittest discover -s tests -v
```

包含随机数/世界生成确定性、飞行物理与碰撞、竞速穿环/超时/漏环、不同终端尺寸下输出不换行、POSIX/Windows 按键解析（含模拟 Windows API），以及 POSIX 下的真实 PTY 交互、窗口缩放和终端属性恢复测试（Windows 上自动跳过 PTY 测试）。

## 实现简记

终端版把 `Index.html` 里的 `mulberry32` / `hash3`、24×24 街区生成、相机基向量与物理步进（固定 `1/120s` 子步）移植到纯 Python；渲染端使用近平面裁剪、透视校正 UV、存储 `1/z` 的 z-buffer 光栅化，并对可见建筑按距离前向排序减少过绘。材质亮度使用预计算 LUT，最终通过 ANSI 颜色与差分逐行刷新输出，因此在 128×44 字符格下也能纯标准库跑出几十 FPS。
