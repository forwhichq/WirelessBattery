# WirelessBattery · 无线设备电量条

在任务栏左端显示一条电量条，鼠标、键盘、耳机各自一块，一眼看到剩多少电。

针对 **MCHOSE G3 A（迈从 G3）** 调校，任何 Windows 能读到电量的蓝牙设备都能自动纳入。

> 只支持 Windows 10 1809+ / Windows 11。读取走的是 WinRT BLE 的 GATT 电池服务
> （`0x180F` / `0x2A19`），不是经典蓝牙 API。

## 下载

**[⬇ 下载 WirelessBattery.exe](https://github.com/forwhichq/WirelessBattery/releases/latest)**

单文件，**无需安装 Python 或任何依赖**，双击即用。

> 未做代码签名，首次运行 SmartScreen 可能提示「未知发布者」，
> 点「更多信息」→「仍要运行」即可。

## 怎么用

程序装在 **`D:\Programs\WirelessBattery\WirelessBattery.exe`**。
直接双击，或者在开始菜单搜索框里输入 `wirelessbattery` —— 会显示成「应用程序」，
图标是那个蓝色电池。

**不会留下任何控制台窗口，也不会闪黑框**。

电量条长这样：`🖱 85%  ⌃ 62%  🎧 18%`

### 开始菜单为什么能搜到

靠两条路，各有各的作用。

**① 开始菜单快捷方式（主路，支持模糊匹配）**

```
%APPDATA%\Microsoft\Windows\Start Menu\Programs\WirelessBattery.lnk
```

搜索会把开始菜单里的 `.lnk` 当成「应用」索引，匹配规则宽松：
打前缀（`wirelessbatt`）、打单词（`battery`）、甚至搜备注里的中文（`电量`）都能命中。

**② `App Paths` 注册表（备用，撑住 `Win+R`）**

```
HKCU\Software\Microsoft\Windows\CurrentVersion\App Paths\WirelessBattery.exe
  (默认) = D:\Programs\WirelessBattery\WirelessBattery.exe
  Path   = D:\Programs\WirelessBattery
```

它的作用是让 `Win+R` 里直接敲 `wirelessbattery` 就能启动。
但**它的搜索匹配是按完整文件名来的，不做前缀、不做容错**——
只靠这条时，少打一个字母就搜不到。这才是"必须打全名"的根因。

> **踩过的坑：不要手拼 `.lnk` 二进制。**
> 按 MS-SHLLINK 拼出来的文件结构看着全对（`HeaderSize=0x4C`、CLSID、LinkFlags 都能对上），
> 但 `IDList` 段构造不出来——留空（`IDListSize=0`）会被 Shell 判定为无效文件，
> `ShellExecute` 直接返回 `WinError 1155 没有应用程序与此操作的指定文件有关联`。
> 对比系统里正常的 `Cursor.lnk`，它的 `IDListSize=227`。
>
> 正确做法是调 `IShellLink` 让系统自己生成。`WScript.Shell` / `Shell.Application`
> 可能被安全策略拦，这时可以用 ctypes 直接调 COM：
>
> ```python
> ctypes.windll.ole32.CoInitialize(None)      # 必须先做，否则 CoCreateInstance 报
>                                             # 0x800401F0 CO_E_NOTINITIALIZED
> # CoCreateInstance(CLSID_ShellLink, ..., IID_IShellLinkW)
> # SetPath / SetWorkingDirectory / SetDescription / SetIconLocation
> # QueryInterface(IID_IPersistFile) -> Save(path, TRUE)
> ```
>
> 生成的 `.lnk` 约 619 字节，`IDListSize` 约 369 字节，`ShellExecute` 可正常启动。

**换位置要同步改**：`App Paths` 两个值、`.lnk` 的目标路径、以及开机自启的注册表项。
少改一处就会出现"搜得到但打不开"或者"启动的是旧版本"。

### 为什么用 exe 而不是直接双击 .pyw

Windows 默认把 `.pyw` 关联到 `C:\WINDOWS\pyw.exe`，而 Win11 会把这个启动器托管进
**Windows Terminal**——双击时先闪一个黑框/终端窗口，脚本还没跑起来窗口就已经存在了，
代码里再怎么 `detach` 也拦不住。

exe 是独立的 GUI 子系统程序，双击直接进程序本体，不经过任何解释器启动器，
从根上就没有这个问题。**不需要改系统文件关联**。

源码版 `WirelessBattery.pyw` 仍然保留，方便改代码后重新打包。

### 重新打包

```bash
PYTHONPATH=lib python -m PyInstaller --noconfirm --clean --onefile --windowed \
    --name WirelessBattery \
    --icon "$(pwd)/icon.ico" \
    --add-data "$(pwd)/icon.ico;." \
    --paths lib --distpath dist \
    --workpath build/work --specpath build WirelessBattery.pyw
```

- `--windowed` 生成 GUI 子系统程序，这是不弹黑框的关键
- `--icon` 设的是 **exe 文件本身**的图标；`--add-data` 是把 `icon.ico` 一起打进包里，
  运行时从 `sys._MEIPASS` 读出来给窗口用（`root.iconphoto`）。两个都要，少一个就会出现
  "文件图标是电池、窗口标题栏还是 Tk 羽毛"的情况
- `--icon` 和 `--add-data` **都必须给绝对路径**。因为用了 `--specpath build`，
  PyInstaller 会把相对路径解析到 `build/` 下面，写 `--icon icon.ico` 会报
  `Icon input file ... build\icon.ico not found`，而且会静默留下一个 300KB 的残缺 exe
- `--paths lib` 让打包时优先用项目内置的 PIL / winrt，而不是全局装的那份
- `lib/winrt/__pyinstaller` 是 winrt 自带的 PyInstaller hook，依赖会被自动收集
- 产物约 33MB。onefile 模式在任务管理器里会看到**两个**进程：外层是解压引导器
  （约 12MB），内层才是程序本体（约 55MB），这是正常机制，不是多开。
  介意的话把 `--onefile` 换成 `--onedir`，就只有单进程、启动也更快，代价是一个文件夹。

打包后**务必确认 exe 大小约 33MB**——中途失败时会留下几百 KB 的残缺文件，
而且退出码不一定是非 0。

### 图标

`icon.ico` 是多尺寸图标（16/24/32/48/64/128/256），蓝色圆角底 + 白色电池 + 无线波纹。
16/24px 用了单独一套更粗的参数（电池更胖、描边更粗），否则缩到 16px 会糊成一条白线。
48px 以上才画无线波纹，小尺寸省略以免拥挤。

改图标只要替换 `icon.ico` 再重新打包。想重新生成，参考生成脚本里 `make(size)` 的画法即可。

| 颜色 | 含义 |
|---|---|
| 正常色 | 已连接，实时值 |
| 红色 | 低于提醒阈值（默认 20%），并弹一次提醒 |
| 灰色 | 一个设备都没连上时（休眠/超出范围），显示的是**上次已知值** |
| `?` | 从未读到过电量 |

> 只要有设备连着，**没连的设备就不显示**。原因见下面「僵尸配对记录」。

右键电量条弹出菜单：立即刷新 / 设备详情 / 停靠方式 / 低电量提醒阈值 + 弹窗提醒开关 /
开机自动启动 / 打开历史记录 / 退出。菜单是自绘面板，点屏幕任何其他地方、再按一次右键、
或点电量条本身都会收起。

> **低电量弹窗默认是关的。** 电量条本身就是常驻提示，再弹一个窗口属于重复打扰。
> 想要的话在菜单里勾上「弹窗提醒」，值存在 `HKCU\Software\WirelessBattery\Notify`。

> 为什么不用 `tk.Menu`：`tk_popup()` 会进入模态事件循环把主线程卡住，
> 里面排的 `after()` 回调根本跑不起来，"点别处关不掉"就是这么来的。
> 改成 `Toplevel` + `Canvas` 自己画之后主线程始终空闲，轮询才能正常工作。
>
> 另外注意：事件只绑在 Toplevel 上。label 的 bindtags 里带着 toplevel，
> 两边都绑会导致同一个回调执行两次——右键就会"刚打开立刻又被关掉"。

## 数据来源

两条路，优先用第一条：

1. **WinRT BLE GATT**（权威）
   - `BluetoothLEDevice.connection_status` → 设备到底连没连
   - 电池服务 `0x180F` / 特征 `0x2A19` → 直接向设备要电量
   - 这条路读的是设备自己上报的值，不是 Windows 缓存
2. **PnP 设备属性**（兜底）
   - `DEVPKEY_Bluetooth_Battery` = `{104EA319-...}` PID 2，用于枚举"哪些设备带电池"

判定逻辑：只有 `connection_status == Connected` 且成功读到 GATT 值，才算实时；
否则一律降级为灰色 + 上次已知值，不会拿旧数据冒充实时。

## 停靠方式

- **贴进任务栏**（默认）：窗口用 TopMost 精确盖在任务栏左端那个位置（x=8、垂直居中），
  看起来就是长在任务栏里。**注意它不是 `SetParent` 子窗口**——Win11 的 XAML 任务栏
  会吞掉子窗口的鼠标消息，那样右键和拖动全失效，而且一截图任务栏被隐藏、子窗口会跟着消失。
  独立窗口则一切正常，还能防止被截图/全屏带没。
- **悬浮在任务栏上方**：浮在任务栏上边缘 8px 处，可拖动，位置会记住。

两者在右键菜单「停靠方式」里随时切换。任务栏本身也是 TopMost，点它之后会压到电量条上面，
所以有两条防线：

1. **前台切换钩子**（`ForegroundHook`）：`SetWinEventHook` 监听 `EVENT_SYSTEM_FOREGROUND`，
   任务栏一被激活就立刻把窗口抬回最前，延迟通常 <20ms。钩子跑在独立线程、带自己的消息循环，
   不依赖 Tk 的消息泵。
2. **定时兜底**（`KEEP_TOP_MS = 150`）：万一钩子没生效，最多 150ms 后也会抬回来。

实测点任务栏后电量条被遮住的时长：2.5s 轮询时约 1 秒，只靠 150ms 轮询时约 77ms，
加上钩子之后按 12ms 粒度采样**一次都没抓到**。

## 多设备

自动扫描所有带电池属性的蓝牙设备，按名称识别类型：

- 含 mouse / 鼠标 / mchose → 鼠标图标
- 含 keyboard / 键盘 / keychron → 键盘图标
- 含 headset / 耳机 / buds / bowie / soundcore 等 → 耳机图标
- 其他 → 通用圆点

新设备配对后 60 秒内会自动出现，不用重启。

### 僵尸配对记录

Windows 会给每一对过的 BLE 设备留一个 PnP 节点，节点上带着**最后一次读到的电量**。
旧节点再也不会更新，但属性还在，于是会被枚举出来。

实测这台 MCHOSE G3 A 就有两条：

```
MCHOSE G3 A   c05268537e22   100%   未连接     ← 早先配对留下的僵尸
MCHOSE G3 A   c01168537e22    21%   已连接     ← 当前真的在用
```

两个地址只有第二字节不同（`0x52` vs `0x11`），剩下的 `68:53:7e:22` 完全一样。
不处理的话电量条上会出现两个同名条目，而且一个永远是 100%——看起来就像
"电量一直在 100 和 20 之间跳"。

`prune_devices()` 的处理顺序：

1. 用 `_same_physical()` 把同一台设备的多条记录归成一组。判据是**名字相同**，
   且满足下面任一：低 4 字节地址相同，或一个连着一个没连
2. 每组只留已连接的那条
3. 只要还有设备连着，没连的一律不显示。一个都没连时才全部保留（灰色）

另外断开连接时不会退回 PnP 里那个陈旧缓存，而是用 `App._real` 记下的
**上次真从 GATT 读到的值**兜住，避免断开瞬间显示成 100%。

### 电量抖动

`0x2A19` 只报 0~100 的整数，鼠标按电压估电量，负载一变读数就跳。
实测这只鼠标在低电量时会在 **17~21 之间来回**，逐条显示的话数字一直在闪。

`App._organize()` 用**滑动中位数**（窗口 `SMOOTH_WINDOW = 7`，约 7 分钟）：
每台设备保留最近 7 个原始读数，取中位数作为显示值。

为什么不用"只降不升"：那个方案有个致命缺陷——它把抖动的最低点当成真值采信，
之后回升又要求攒够 5 个点，而抖动幅度只有 4 点，于是显示值会**一路下探到 17
然后永久卡死**，可真实电量一直是 20 左右。程序重启后重新采信当前读数，又跳回 21
——用户看到的就是"电量自己跳上跳下"。用真实序列复现过：

```
原始: 20 21 20 21 19 18 19 20 21 19 20 17 19 20 21 20 17 21 20 20 20 17 18 19 19 20 20 19 21
旧算法: 20 20 20 20 20 20 20 20 20 19 19 19 19 20 20 20 20 20 20 20 20 20 20 20 19 19 19 19 19
        ↑ 卡在 17 不再回升
中位数: 20 20 20 20 20 20 20 20 20 20 19 19 19 19 20 20 20 20 20 20 20 20 20 20 20 19 19 19 19
```

中位数对上下抖动同时免疫，也不会单向下探；真掉电/真充电时整窗跟着平移，
只滞后约半窗（3~4 个点）。

启动时 `_seed_window()` 会从 CSV 尾部取最近的读数预热窗口，避免开头几轮跟着原始值抖。
但它只用 **30 分钟以内**的数据——程序关了几天再打开，CSV 末尾那几条早过时了，
拿它预热反而会让显示值从旧值慢慢爬。

界面用平滑后的 `Device.shown`，写进 CSV 的仍是原始 `Device.level`——
原始数据留作诊断，展示值负责好看。

## 历史记录

右键菜单「打开历史记录」会弹一个窗口，里面是**电量曲线 + 掉电速率估算**，
不是让你自己翻 CSV。

窗口内容：

- 折线图：每台设备一条线，横轴时间、纵轴电量，取最近 7 天
- 统计行：当前电量 / 每小时掉几个点 / **预计还能用多久**
- 数据不足（记录少于 6 条、跨度不到 1 小时、或电量从没掉过）时，图上会提示
  「数据还不够，继续记录 24 小时后才能看出趋势」
- 左下角「打开数据文件夹」仍可跳到原始 CSV

掉电速率的算法分两步：

1. 先取**最后一段连续不增**的区间，这个最贴合"最近一次充满之后用了多少"
2. 这段退化成单点（设备刚充过电、或读数抖动让最后一点比前一点高）时，
   退回**最小二乘回归**，用整段数据估平均速率

第 2 步必须用回归而不是"把相邻下降量累加"——后者会把读数抖动全当成真实掉电。
实测过：±0.8% 的抖动能让 1.2%/小时 算成 2.1%/小时。

读 CSV 时还有两道清洗，否则曲线和速率都会被脏数据带偏：

- `_trim_stale()`：切掉设备重新配对之前那段假数据。设备第一次被 WinRT 看到时，
  第一轮读到的是 PnP 缓存里的陈旧电量（实测 100），十几秒后第二轮才拿到真值（20）。
  两点画在一起就是一条从 100 直落 20 的断崖，速率会被算成 **每小时 40%**。
  判据：相邻两点间隔不到 5 分钟、却掉了 30 个点以上
- `_smooth_series()`：用和电量条同一套滑动中位数把曲线压平，否则历史里还是锯齿。
  注意顺序是**先平滑再抽稀**——反过来做的话，抽稀后 7 个点可能横跨好几个小时，
  会把真实掉电一起抹平

同一个名字只保留**最后还在更新的那个地址**，这样僵尸节点的那 71 条假记录不会
在图上多出一条一直停在 100% 的水平线。

数据文件 `%LOCALAPPDATA%\WirelessBattery\history.csv`：

```
time,addr,name,level
2026-12-12 16:36:16,c05268537e22,MCHOSE G3 A,100
```

每 5 分钟或电量变化时记一条，跑几天就能看出这只鼠标的 GATT 上报到底准不准、
掉电速度是多少。

## 已知限制

- **接收器（2.4G）模式读不到电量**。你的接收器是 `258A:013B`（SinoWealth 方案），
  系统层面没有暴露电池属性，只能靠厂商私有 HID 协议。此时显示灰色"上次已知值"。
- **僵尸配对记录删不掉**。程序只能忽略它们，不会去删系统里的 PnP 节点
  （那需要管理员权限，而且删错会连带删掉正在用的配对）。
  想彻底清掉：设置 → 蓝牙和设备 → 找到多余的那条 MCHOSE G3 A → 删除设备。
- **电量精度只有 1%**。`0x180F` 里只有 `0x2A19` 一个特征值，没有 `0x2BED`
  （Battery Level Status，那个能给 mWh 剩余容量和充放电速率）。
  满电区间可能长时间停在 100%，这不是读数错误，是固件的上报粒度。
- 嵌入任务栏依赖 `Shell_TrayWnd` 存在；任务栏重启（explorer 崩溃）后需重启本程序。
- 低电量提醒是自制弹窗，不走系统通知中心，不会进通知历史。**默认关闭**。
- 阈值提醒每个电量档只弹一次，充回阈值+10% 以上后重新武装。

## 文件

```
D:\Programs\WirelessBattery\WirelessBattery.exe   实际在跑的程序（约 33MB，无控制台）
dist/WirelessBattery.exe                          打包产物，重新打包后需要手动复制过去
WirelessBattery.pyw        主程序源码（单文件，无托盘图标，全部操作走右键菜单）
icon.ico                   程序图标（多尺寸，打包时嵌入 exe）
lib/                       内置依赖：Pillow、winrt-*（不污染全局 Python）
build/                     打包中间产物，可删，下次打包会重建
```

重新打包之后要**手动覆盖** `D:\Programs\WirelessBattery\WirelessBattery.exe` 并重启程序，
`dist/` 里的只是构建产物。

源码版和 exe 版**共用同一份配置和历史**（注册表 `HKCU\Software\WirelessBattery`、
`%LOCALAPPDATA%\WirelessBattery`），也共用同一个单实例锁，所以同时只能跑一个。

命令行（调试用）：

```
python WirelessBattery.pyw --diag      打印所有设备的电量/连接状态/类型
python WirelessBattery.pyw --render D  渲染电量条预览图到 D 目录
python WirelessBattery.pyw --dock float|taskbar   临时指定停靠方式
python WirelessBattery.pyw --no-detach 不脱离控制台（调试）
```

## 卸载

1. 右键电量条 → 退出
2. 若开过自启：右键 → 开机自动启动（取消勾选）
3. 删除 `D:\Programs\WirelessBattery` 整个文件夹
4. 删注册表：`HKCU\Software\WirelessBattery`、
   `HKCU\Software\Microsoft\Windows\CurrentVersion\App Paths\WirelessBattery.exe`
   （不删这条的话开始菜单会留一个搜得到但打不开的条目）
5. 数据可留可删：`%LOCALAPPDATA%\WirelessBattery`（里面有 history.csv）

## 从源码运行

```bash
git clone https://github.com/forwhichq/WirelessBattery.git
cd WirelessBattery
pip install -r requirements.txt
python WirelessBattery.pyw
```

仓库里**不含 `lib/`**（13MB 第三方依赖，已写进 `.gitignore`），
依赖由 `requirements.txt` 安装。版本必须成套装全——winrt 各包版本错配会导致导入失败，
不要逐个 `--upgrade`。

重新打包 exe：

```bash
pip install pyinstaller
pyinstaller --noconfirm --clean --onefile --windowed \
    --name WirelessBattery \
    --icon icon.ico --add-data "icon.ico;." \
    WirelessBattery.pyw
```

## License

[MIT](LICENSE)
