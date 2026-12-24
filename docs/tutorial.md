# edgeIP-forge 教程

## 一、CF 多地区优选

1. 关掉 Surge 等代理。
2. 本地电脑运行（默认全地区、六端口、电信，只填域名）：

   Mac / Linux：

   ```sh
   curl -fsSL https://edge.weibreeze.com/cf-best.py -o cf-best.py && python3 cf-best.py --domain 'tunnel.example.com'
   ```

   Windows PowerShell（不要用 cmd）：

   ```powershell
   curl.exe -fsSL https://edge.weibreeze.com/cf-best.py -o cf-best.py; py cf-best.py --domain 'tunnel.example.com'
   ```

   没装 Python 先到 python.org 装，勾上 Add python.exe to PATH。
   不是电信加 `--isp 联通`（或移动 / 其它）；只测 443 加 `--ports 443`。
   下载失败换生成器页面的备选命令重试。
   报告存到当前目录自动创建的 `cf-best-reports/` 文件夹。
3. 挑延迟低的 IP:端口：节点地址填 IP、端口填冒号后的，分开填；
   SNI / Host 保持隧道域名。原节点行留着备用。
4. 晚高峰（20–23 点）复测，以晚高峰结果为准。变卡就重测换 IP。

注意：优选 IP 必须是 CF 官方 IP，DMIT 的 IP 不能当优选 IP。
某地区无落点属正常。电信 / 联通 / 移动分开测、分开用。

下载镜像（主地址不通时换）：

- https://edge.weibreeze.com/cf-best.py
- https://cdn.jsdelivr.net/gh/XWF8188/edgeIP-forge@main/scripts/cf-best.py
- https://raw.githubusercontent.com/XWF8188/edgeIP-forge/main/scripts/cf-best.py
- https://cdn.statically.io/gh/XWF8188/edgeIP-forge/main/scripts/cf-best.py

## 二、手机测速

**网页一键（近似）**：关代理，打开生成器点开始测速。分不了地区，
要准结果用脚本版。

**a-Shell mini 脚本版（完整）**：

1. 装 a-Shell mini，关掉代理。
2. 在生成器填隧道域名，复制两行命令，整段粘贴运行，不要拼成一行。
   下载失败换页面备选命令重试。
3. 报告在 Documents 的 `cf-best-reports/` 文件夹。挑 IP 方法同上第 3 步。

插电、连 WiFi、晚高峰测更准。

## 三、DMIT 选型

| 系列 | 线路 | 适合 |
| --- | --- | --- |
| Pro | CN2 GIA | 电信优先 |
| EB | 联通 9929 / 移动 CMIN2 | 联通、移动 |
| T1 | 无优化 | 普通海外机器 |

下单前先测机房延迟：生成器模块二有测速命令，或本地跑 `cf-best.py --dmit`。
中转机选最低配够用，预算花在线路上。

## 四、中转 / 自建反代

任意 VPS 都能当入口机。中转转给现有节点，反代转给 Cloudflare。

参数：`EF_MODE` 模式（relay / reverse）；`EF_LISTEN` 监听端口
（NAT 机填映射端口）；`EF_TARGET` / `EF_TARGET_PORT` 目标地址和端口；
`EF_PROTOCOL` 中转用 tcp / udp / both（拿不准填 both）。

1. 用生成器填参数，复制命令本地运行，按提示输 SSH 密码。
   或 SSH 登录入口机手动跑：

   ```sh
   EF_MODE=reverse EF_LISTEN=443 EF_TARGET=104.16.0.1 EF_TARGET_PORT=443 sh relay.sh
   EF_MODE=relay EF_LISTEN=20000 EF_TARGET=203.0.113.10 EF_TARGET_PORT=443 EF_PROTOCOL=both sh relay.sh
   ```

2. 防火墙放行监听端口（both 时 TCP + UDP）。
3. Surge 节点只改地址（入口机 IP）和端口（监听端口），其余不变；
   反代模式 SNI / Host 保持隧道域名。

查看部署：入口机运行 `edgeIP-forge`。换目标或端口改参数重跑安装即可。

卸载：

```sh
edgeIP-forge uninstall
```

只删本项目的服务和文件。

## 五、常见问题

- **某地区无落点**：正常，换时间或换网络再测，或选次优地区。
- **结果和实际不一致**：确认关了代理，以晚高峰为准，靠前的几个轮流试。
- **装好了连不上**：查防火墙放行、监听端口映射、`edgeIP-forge` 服务状态、
  Surge 地址端口和 SNI 有没有改错。
