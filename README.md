# Edge Tunnel

Windows 桌面工具，按 Microsoft Edge 配置文件选择网络出口。可以使用 Windows OpenSSH 动态转发，或接入已有的本地 SOCKS5 / HTTP 代理。桌面管理器通过进程管道和 Python 通信，无需启动管理网站。

## 第一次运行

准备 Windows 11 x64、.NET Framework 4.8、WebView2 Runtime、Edge、Windows OpenSSH 客户端、curl、PowerShell 7 和 Python 3.13。请先打开一次 Edge 创建配置文件。

在仓库根目录运行以下 PowerShell 命令。Pillow 用于生成应用图标，构建脚本会从 NuGet 下载固定版本的 WebView2 SDK 并检查 SHA-256。

```powershell
python -m pip install Pillow
python -B -m unittest test_manager
./build.ps1 -Shortcut
```

构建会运行隐藏窗口自检。通过后，双击桌面上的 **Edge Tunnel**。默认安装目录为 `%LOCALAPPDATA%\EdgeTunnel\1.3`。构建前请退出旧管理器。程序从源码目录加载界面和 Python 后台，移动目录后需要重新构建。

## 添加节点并分配给 Edge

1. 在 Windows OpenSSH 中配置自己的服务器，独立核对主机指纹，确保密钥登录和 TCP 转发可用。程序使用严格指纹检查和非交互式认证。
2. 打开 **添加节点**。可以搜索用户 SSH 配置中直接声明的 Host，也可以手动输入服务器地址。选中后使用 `ssh -G` 解析实际参数。只在 Include 文件中定义的别名不会单独列出。
3. 私钥栏留空会沿用 OpenSSH 配置。手动选择后，可点 **恢复自动**。服务器地址与出口 IP 不同，或服务器使用域名时，单独填写出口 IP。
4. 点击 **验证并保存**，再到 **节点管理** 点击 **连接**。SSH 验证使用临时隧道。已有的 HTTP 或 SOCKS5 代理由相应客户端启动。
5. 正常退出目标 Edge 配置窗口，在 **浏览器配置** 中选择节点并应用。程序会检查占用和文件变化，备份原代理字段后修改该配置的 Preferences。重新打开后可检测实际出口。恢复普通连接时选 **跟随系统**。

关闭窗口会最小化到托盘。退出管理器会停止由它启动的附加 SSH 隧道，已绑定的 Edge 配置可能因此暂时无法联网。配置文件的代理也可能被组织策略或代理扩展覆盖。

## 监测和隐私

- 管理器运行时约每 3 秒检查本地端口，约每分钟通过各监听节点访问 ChatGPT 的 trace 接口，检查实际出口。首次失败约 15 秒后复查。验证耗时包含 HTTPS 请求，不代表模型响应速度。
- 出口不符、连续两次出口验证失败或连续两次发现端口消失时，会尝试发送 Windows 托盘通知。连续时长是本次运行期间的采样估计。
- 浏览器检测页会访问外部 IP 查询服务，包括 ipify 和 Ping0。使用前请确认接受由这些服务看到请求出口 IP。
- 首次保存会创建本机专用的 `edge/nodes.json`。密钥路径映射和代理备份位于 `%LOCALAPPDATA%\EdgeTunnel`。请勿上传这些文件、SSH 配置、私钥、订阅、浏览器资料或运行日志。

## 可选入口

**命令行**　用 `./vps.cmd list` 查看本地节点编号。以下示例将节点编号作为第一个参数传给相应子命令。

```powershell
./vps.cmd list
$node = Read-Host '输入节点编号'
./vps.cmd connect $node
# connect 占用当前窗口时，在另一窗口设置 $node 后执行下列命令
./vps.cmd check $node
./vps.cmd edge-check --node $node
```

**Edge 扩展**　保存首个节点后，可在 Edge 扩展管理页面开启开发人员模式，加载本仓库的 `edge` 目录。扩展需要 proxy 权限。请在同一配置中选择一种代理管理方式，避免扩展覆盖桌面管理器的设置。

**独立主隧道**　前置线路功能兼容已有的独立后台，依赖本机单独配置的主节点、Mihomo 和受支持的 Clash Verge 订阅格式。仓库不附带这些配置或订阅。普通 SSH 节点不依赖此功能。构建不会安装或替换独立后台，也不会自动创建登录启动任务。
