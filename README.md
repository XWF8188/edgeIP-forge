# edgeIP-forge

CF 多地区优选 + 中转 / 自建反代。生成器：https://edge.weibreeze.com
填参数复制命令，本地电脑或自己服务器上运行。

## 模块一：CF 多地区优选

扫 Cloudflare 官方 IP 段，按地区（日本 / 韩国 / 香港 / 台湾 / 新加坡 / 荷兰 / 德国 / 美国）
分组测延迟和下载速度，一行一个 IP:端口、按延迟排名。六个 HTTPS 端口
（443 / 2053 / 2083 / 2087 / 2096 / 8443）默认全测。

用法：节点地址换成优选 IP、端口换成测出的端口，SNI / Host 保持隧道域名。

注意：优选 IP 必须是 CF 官方 IP，DMIT 的 IP 不能当优选 IP。

手机也能测：生成器有网页一键（近似、分不了地区）和 a-Shell mini 脚本版（完整）。

## 模块二：中转 / 自建反代

任意 VPS 都能当入口机，两种模式可共存：

- **中转**：入口机 → 现有节点，TCP / UDP / 双开。
- **自建反代**：入口机 → Cloudflare（目标填优选 IP）→ 隧道。

支持 Debian / Ubuntu / Alpine、amd64 / arm64。`edgeIP-forge` 查看部署，
`edgeIP-forge uninstall` 卸载（只删本项目）。NAT 机监听端口用商家映射端口。

想买 DMIT 先测机房：`cf-best.py --dmit`。

## 快速开始

关代理，本地电脑运行（默认全地区、六端口、电信，只填域名）：

```sh
curl -fsSL https://edge.weibreeze.com/cf-best.py -o cf-best.py && python3 cf-best.py --domain 'tunnel.example.com'
```

Windows 用 PowerShell（不要用 cmd）：

```powershell
curl.exe -fsSL https://edge.weibreeze.com/cf-best.py -o cf-best.py; py cf-best.py --domain 'tunnel.example.com'
```

没装 Python 先到 python.org 装，勾上 Add python.exe to PATH。
不是电信加 `--isp 联通`（或移动 / 其它）；只测 443 加 `--ports 443`。
下载失败换生成器页面的备选命令重试。
报告存到当前目录自动创建的 `cf-best-reports/` 文件夹。

中转 / 反代在入口机上跑（或用生成器生成的命令）：

```sh
EF_MODE=reverse EF_LISTEN=443 EF_TARGET=104.16.0.1 EF_TARGET_PORT=443 sh relay.sh
EF_MODE=relay EF_LISTEN=20000 EF_TARGET=203.0.113.10 EF_TARGET_PORT=443 EF_PROTOCOL=both sh relay.sh
```

`EF_LISTEN` 监听端口，`EF_TARGET` / `EF_TARGET_PORT` 目标地址和端口，
`EF_PROTOCOL` 中转用 tcp / udp / both。防火墙放行监听端口。

详细步骤见 [docs/tutorial.md](docs/tutorial.md)。

## 下载镜像

主地址 https://edge.weibreeze.com/cf-best.py（relay.sh 同理），备选：

- https://cdn.jsdelivr.net/gh/XWF8188/edgeIP-forge@main/scripts/cf-best.py
- https://raw.githubusercontent.com/XWF8188/edgeIP-forge/main/scripts/cf-best.py
- https://cdn.statically.io/gh/XWF8188/edgeIP-forge/main/scripts/cf-best.py

## 说明

- 关代理、晚高峰测最准；换网络要重测。
- 某地区无落点属正常。
- 优选 IP 会失效，变卡就重测。
