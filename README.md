# edge-forge

给 Cloudflare 隧道节点和自有 VPS 节点做「入口优化」的两个小工具：
**CF 多地区优选** 和 **中转 / 自建反代**。生成器页面：https://edge.weibreeze.com
（填参数复制命令，在本地电脑 / 自己服务器上运行）。

## 两个模块

### 模块一：CF 多地区优选

原理一句话：Cloudflare 隧道节点的服务器地址可以填 Cloudflare 官方 IP 段里的任意 IP（SNI / Host 仍填隧道域名），所以在本地批量测这些 IP 到你家的延迟、查它们实际落到哪个机房（colo），就能按地区挑出当前最快的入口 IP。

- 扫描 Cloudflare 官方 IP 段，逐个测延迟，并通过 trace 接口确认落点机房；
- 按地区分组排名，顺序为：日本（NRT / KIX，首选）、韩国（ICN）、香港（HKG）、台湾（TPE）、新加坡（SIN）、荷兰（AMS）、德国（FRA）、美国（LAX / SJC）；
- 运营商标签选当前线路那家（一台机器一条线路只能测当前运营商，同一 IP
  在不同网络上落点和延迟可能完全不同）；
- 端口可多选：CF 的 HTTPS 端口有 443 / 2053 / 2083 / 2087 / 2096 / 8443 六个，
  不同端口在运营商处封锁 / 限速可能不同（443 被限速时换端口可能就快了）。
  默认六个全测（电脑版抽样 600×6=3600 个组合，手机 `--phone` 自动下调抽样）；
  只想测部分端口用 `--ports 443,8443` 选（如 `--ports 443` 只测 443，快约 6 倍）；
  每个 IP×端口组合分别测，报告排名带 IP:端口；
- 输出优选名单：把现有节点行的服务器地址换成优选 IP、端口换成测出的端口
  （分开填），SNI / Host 保持隧道域名，其余原样不动；
- 你的源站在哪台 VPS 不影响优选名单——优选的是「你家到 Cloudflare 边缘」的这一段，几台隧道的节点共用同一份优选结果；
- 手机关代理也能测：生成器页面有网页一键测（近似连接耗时，分不了地区），
  也有 a-Shell mini 脚本版（`cf-best.py --phone`，降并发防发热，地区分组完整），见教程「手机测速」一节。

注意：DMIT 的 IP 不能当 CF 优选 IP。优选 IP 必须是 Cloudflare 官方 IP 段内的地址；网上流传的 DMIT「优选 IP」其实是别人架在 DMIT 机器上的反代；模块二可以在你自己的机器上架同样的反代。

### 模块二：中转 / 自建反代

任何 VPS 都能当入口机（日本 / 韩国 / 荷兰小鸡、RN 都行，DMIT 只是线路好的选择，
没买也能用现有机器）。脚本 `scripts/relay.sh` 在入口机上用 realm 做端口转发，
两种模式可同时存在、互不覆盖：

- **中转（relay）**：入口机监听端口 → 现有节点服务器，TCP / UDP / 双开，
  适合直连节点借一台近的机器改善线路；
- **自建反代（reverse）**：入口机监听端口（默认 443）→ Cloudflare 边缘 IP:443，
  链路为手机 → 入口机 → Cloudflare → 隧道 → 落地 VPS。和网上公开反代 IP
  效果相同，区别是机器是自己的，不怕别人停服或看 SNI。目标 CF IP 填模块一
  测出的优选 IP 最好；
- POSIX sh，支持 Debian / Ubuntu / Alpine、amd64 / arm64；参数经环境变量
  `EF_MODE / EF_LISTEN / EF_TARGET / EF_TARGET_PORT / EF_PROTOCOL` 传入；
- 自动下载 realm（GitHub 官方仓库 zhboner/realm 的 release）、写配置
  （`/etc/edge-forge/relay.*` 与 `reverse.*` 分开存）、装 systemd 或 OpenRC
  服务并开机自启；
- 短码命令 `edge-forge` 显示两种部署信息，`edge-forge uninstall` 卸载全部
  （只删本项目文件 / 服务）；
- Surge 里只需把节点地址改成入口机 IP、端口改成监听端口，SNI / Host 保持
  隧道域名，其余参数不变。NAT 小鸡的监听端口必须用商家映射端口。

想买 DMIT 的话，模块一脚本带机房测速模式（`cf-best.py --dmit`），
先测东京 / 香港 / 洛杉矶再决定买哪个。

## 目录结构

```
edge-forge/
├── README.md            # 本文件
├── scripts/
│   ├── cf-best.py       # 本地运行：扫描 CF 官方段、按地区排名、输出优选 IP 名单（另含 DMIT 机房测速模式）
│   └── relay.sh         # 中转 / 自建反代安装 / 查看 / 卸载脚本（在入口机上运行）
└── docs/                # GitHub Pages 站点根目录（edge.weibreeze.com）
    ├── index.html       # 生成器页面
    ├── cf-best.py       # scripts/cf-best.py 的副本，供 edge.weibreeze.com/cf-best.py 直接下载（测试校验两处一致）
    ├── relay.sh         # scripts/relay.sh 的副本，供 edge.weibreeze.com/relay.sh 直接下载（同上）
    └── tutorial.md      # 小白分步教程：优选、手机测速、DMIT 选型、中转/反代部署与卸载、常见问题
```

## 快速开始

### 优选（在本地电脑上跑）

1. 先关掉代理（Surge 切到直连或关闭），保证测的是你家宽带到 Cloudflare 的真实延迟；
2. 运行优选脚本。地区八个全开（日本置顶）、六端口全测、每地区保留 3 个、
   运营商标签默认电信，都是脚本默认值，所以最短命令只填隧道域名；
   不是电信再加 `--isp 联通`（或移动 / 其它）。

   Mac / Linux 终端（下载 + 运行一条搞定）：

   ```sh
   curl -fsSL https://edge.weibreeze.com/cf-best.py -o cf-best.py && python3 cf-best.py --domain 'tunnel.example.com'
   ```

   Windows 打开 **PowerShell**（不要用 cmd；PowerShell 5.1 不支持 `&&` 分隔、
   `curl` 是别名、`python3` 往往不存在），用生成器页面的 Windows 版命令，或：

   ```powershell
   curl.exe -fsSL --connect-timeout 10 https://edge.weibreeze.com/cf-best.py -o cf-best.py; if ($LASTEXITCODE -ne 0) { curl.exe -fsSL --connect-timeout 10 https://cdn.jsdelivr.net/gh/XWF8188/edge-forge@main/scripts/cf-best.py -o cf-best.py }; if ($LASTEXITCODE -ne 0) { curl.exe -fsSL --connect-timeout 10 https://raw.githubusercontent.com/XWF8188/edge-forge/main/scripts/cf-best.py -o cf-best.py }; if ($LASTEXITCODE -ne 0) { curl.exe -fsSL --connect-timeout 10 https://cdn.statically.io/gh/XWF8188/edge-forge/main/scripts/cf-best.py -o cf-best.py }; if ($LASTEXITCODE -eq 0) { py cf-best.py --domain 'tunnel.example.com' } else { Write-Host '脚本下载失败：主地址和三个镜像都连不上，检查网络后重试（旧版脚本未运行）' }
   ```

   没装 Python 的先到 python.org 装，安装时勾上 Add python.exe to PATH，
   之后用 `py` 启动。命令带下载镜像兜底（见下「脚本下载镜像」），
   raw 被重置会自动换镜像；三个都失败会报错停下，不会误跑旧版脚本。
   下载后可用 `py cf-best.py --version` 确认版本（报告头也带版本号）。

   默认六个 HTTPS 端口全测；想测快点加 `--ports 443` 只测 443，
   或 `--ports 443,8443` 只测这两个。生成器页面模块一也有端口多选，
   改了勾选才把参数带进命令，默认值自动省略。

3. 从结果里挑延迟低、落点机房符合目标地区的 IP:端口，把现有节点行的服务器地址
   换成优选 IP、端口换成测出的端口（SNI / Host 保持隧道域名，其余原样不动）：

   - 改前地址：`tunnel.example.com`
   - 改后地址：`104.16.x.x`（优选 IP，报告里冒号前）
   - 改后端口：报告里冒号后的端口（如 `8443`；测的 443 就填 443）
   - SNI / Host：改前改后都是 `tunnel.example.com`
4. 晚高峰再测一轮确认，优选 IP 会失效，建议定期重测。

详细步骤见 [docs/tutorial.md](docs/tutorial.md)。

### 中转 / 自建反代（在入口机上跑）

SSH 登录入口机（root，任意 VPS / NAT 小鸡），把 `scripts/relay.sh` 传上去后运行。

自建反代（转发到 Cloudflare，目标填模块一测出的优选 IP）：

```sh
EF_MODE=reverse EF_LISTEN=443 EF_TARGET=104.16.0.1 EF_TARGET_PORT=443 sh relay.sh
```

中转（转发到现有节点）：

```sh
EF_MODE=relay EF_LISTEN=20000 EF_TARGET=203.0.113.10 EF_TARGET_PORT=443 EF_PROTOCOL=both sh relay.sh
```

- `EF_LISTEN`：入口机监听端口（反代默认 443；NAT 小鸡必须填商家映射端口）；
- `EF_TARGET` / `EF_TARGET_PORT`：反代填 CF 优选 IP 和 443，中转填节点地址和端口；
- `EF_PROTOCOL`：中转用 `tcp` / `udp` / `both`（UDP 节点必须含 udp），反代固定 tcp。

安装成功后脚本会打印入口地址、目标和 Surge 改法提示；
之后随时运行 `edge-forge` 查看两种部署，`edge-forge uninstall` 卸载全部。
别忘了在商家面板 / 系统防火墙放行监听端口（`both` 时 TCP 和 UDP 都要放行）。

## 本地运行方式

- 优选模块：在本地电脑的终端里运行（需要能直连外网测速，测之前关代理；Windows 用 PowerShell 粘贴 Windows 版命令，不要用 cmd）；
- 中转 / 反代模块：脚本文件拷到入口机上用 `sh` 运行，需要 root；
- 脚本在本地运行、参数不上传，配置只存在本机（部署配置在入口机的 `/etc/edge-forge/`）。

## 脚本下载镜像

脚本主下载地址是 https://edge.weibreeze.com/cf-best.py
（relay.sh 同理 https://edge.weibreeze.com/relay.sh），
另有 jsDelivr、GitHub raw、statically 三个镜像兜底（GitHub 仓库文件的
CDN 镜像，内容一致）。部分网络会重置连接，这是网络问题，不是脚本坏了。
Mac / Linux 版命令用 python3 内置 urllib 顺序试主地址加三镜像、失败自动换下一个；
Windows 版用 curl.exe 串联兜底；中转部署命令在入口机上下载 `relay.sh`
同样带镜像兜底。a-Shell mini 手机版例外：串联多个 curl
会弹「Only one curl command at a time」，python urllib 下载又实测容易
超时，而且它不解析 `&&`（整行会被当成一个 curl 命令）。所以手机版
每段命令都是两行：第一行只有一个 curl、只用一个地址（默认 edge.weibreeze.com）
下载，第二行运行测速；整段两行一起复制粘贴，a-Shell 会逐行执行，
不要拼成一行。页面下方另给 jsDelivr / raw / statically 三段备选命令，
主地址不通时手动换一段复制。若第一行下载失败，先不要运行第二行，换备选
重试，**避免误跑目录里残留的旧版脚本**
（旧版缺新参数时会报 unrecognized arguments，先怀疑下载没更新，
用 `py cf-best.py --version` / `python3 cf-best.py --version` 查版本）。

手动下载地址（cf-best.py，relay.sh 把文件名换掉即可）：

- https://edge.weibreeze.com/cf-best.py（主地址）
- https://cdn.jsdelivr.net/gh/XWF8188/edge-forge@main/scripts/cf-best.py
- https://raw.githubusercontent.com/XWF8188/edge-forge/main/scripts/cf-best.py
- https://cdn.statically.io/gh/XWF8188/edge-forge/main/scripts/cf-best.py

## 说明

- 优选结果只对「测速的那条宽带、那个时间段」负责，换网络（比如朋友家 WiFi）要重测；
- 某地区测不到落点是正常现象：任播落点由运营商路由决定，脚本测不到就如实报告，不会拿别的地区凑数；
- DMIT 选型（Pro / EB / T1）与双线建议见教程。
