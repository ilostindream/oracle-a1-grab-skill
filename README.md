# oracle-a1-grab-skill

抢 Oracle Cloud Always Free 的 Ampere A1 机器（`VM.Standard.A1.Flex`，
2 OCPU / 12 GB）。热门主区域（大阪、东京等）长期 `Out of host capacity`，
控制台手动点基本没戏，这个 skill 把重试自动化：在一台常开 Linux 上用
systemd timer 每 150 秒调一次 OCI API 建机，直到有容量为止，抢到自动
停机并可经 Server酱推微信。

这套脚本来自真实抢机：累计 2300+ 次尝试，参数是拿实测数据校准的，
不是拍脑袋定的。

## 原理

每轮（`scripts/run_once.sh` → `scripts/grab_a1.py --once`）：

1. 发现可用域、公共子网、最新 aarch64 Ubuntu 镜像（缓存 7 天，
   缓存损坏自愈；建机报 400 时强制刷新缓存重试一次）。
2. **先按实例名查已有实例**（分页查全，TERMINATED 不算），确认没有
   才发建机请求，请求带 `opc-retry-token`。防的是「建机成功但响应
   丢了，下一轮又建一台」——两台 2 核 12G 直接超免费额度，
   PAYG 账号第二台真金白银计费。
3. 结果分类处理：
   - `Out of host capacity`：等下一轮；
   - HTTP 429：进 10 分钟退避；
   - 400/401/403/404：致命错误（配置/鉴权/配额），**停 timer** 并推送，
     不无限空转；
   - 未知异常：堆栈进日志 + 留 `exception-marker`，不静默死。
4. `flock` 单实例锁 + 130 秒最小间隔守卫，手动运行和 timer 永不撞车。
5. 抢到（或发现实例已存在）：`result.json` 原子写入（含公网 IP），
   Server酱推微信（只推一次，内容不含 IP/实例 ID），自动停 timer。

### 为什么是 150 秒

实测数据：尝试间隔 <120 秒时 8/19 触发 429；150 秒间隔下实际密度
约 21–30 次/2 小时（429 退避会吃掉一部分）。名义频率再高，
换来的只是更多退避和限流，有效尝试未必更多。

## 和 free-oracle-arm-skill 的对比

[gokuscraper/free-oracle-arm-skill](https://github.com/gokuscraper/free-oracle-arm-skill)
是同类方案，本质相同：OCI API 定时重试建 A1，抢到 Server酱推微信。
微信秒推这个点子是它先有的，我们是借鉴后加上的。公平对比如下：

| 维度 | free-oracle-arm-skill | 本仓库 |
|---|---|---|
| 上手难度 | 简单：一个 bash 脚本 + OCI CLI，丢给 AI 助手照 SKILL.md 走 | 稍复杂：Python SDK + venv + systemd 两件套 |
| 重试间隔 | 60 秒 | 150 秒（实测校准，见上） |
| 429 处理 | 歇 120 秒；未知错误 30 秒就重试 | 退避 10 分钟；130 秒最小间隔守卫 |
| 防重复建机 | 无已有实例检查、无 retry-token，成功靠 grep 输出 | 每轮先查已有实例 + `opc-retry-token` |
| 致命错误 | 400/401/403 等无限重试，镜像下线/密钥失效会永远空转 | 直接停 timer + 微信推送告警 |
| 运行载体 | `screen` 会话挂后台，机器重启/会话死就停 | systemd timer 常开，重启自动恢复 |
| 通知 | Server酱微信秒推 | Server酱微信秒推（借鉴它），成功/致命停机各推一次，内容不含 IP/实例 ID |
| 发现缓存 | 规格/镜像写死在脚本里 | AD/子网/镜像自动发现，7 天 TTL，400 自动刷新 |
| 日志 | 控制台输出 | 结构化日志 + logrotate + 异常 marker |
| 附带 | 引导装 `stress-ng` 定时烧 CPU 防闲置回收 | 不烧 CPU；建议跑真实负载防回收 |
| 规格 | 2 OCPU / 12 GB，引导盘写死 100 GB | 2 OCPU / 12 GB，引导盘默认（可配） |

一句话：它赢在简单、开箱即用；这个仓库赢在把长期无人值守会踩的坑
（重复建机、限流、致命错误空转、进程死了没人知道）都堵上了。
只想快速试试、能接受盯着看的，用它；想挂上去几周不管的，用这个。

## 安装

前置：一台常开 Linux（systemd）、Oracle 账号主区域已定、该区域已有
带互联网连接的 VCN 和公共子网、Python 3.10+。

```bash
git clone https://github.com/ilostindream/oracle-a1-grab-skill.git /opt/oracle-grab
cd /opt/oracle-grab
python3 -m venv venv && venv/bin/pip install oci

# OCI API 密钥：本地生成，公钥加到控制台 Profile → My profile → API keys
mkdir -p oci && chmod 700 oci
openssl genrsa -out oci/oci_api_key.pem 2048
openssl rsa -pubout -in oci/oci_api_key.pem -out oci/oci_api_key_public.pem
# 把控制台给的 config 片段存为 oci/config，key_file 指向上面的私钥
chmod 600 oci/config oci/oci_api_key.pem

cp config.example.env config.env   # 填 INSTANCE_NAME / SUBNET_NAME / SSH_PUBKEY

# 可选：Server酱微信推送（https://sct.ftqq.com 微信扫码拿 SendKey）
umask 077; printf '%s' 'YOUR_SENDKEY' > .sendkey; chmod 600 .sendkey
venv/bin/python scripts/notify_wechat.py "测试" "抢机推送已接通"

# 先手动跑一轮确认无误（看到 Out of host capacity 是正常的）
scripts/run_once.sh && tail grab_a1.log

# 装 timer（先改 systemd/oracle-grab.service 里的 User 和路径）
sudo cp systemd/oracle-grab.{service,timer} /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now oracle-grab.timer
```

脚本停 timer 用的是 `sudo systemctl disable --now oracle-grab.timer`，
运行用户需要这条的免密 sudo，或者 service 直接以 root 跑。

给 AI 助手用：把仓库丢给它，`SKILL.md` 里有完整引导流程和排障表。

## 参数（config.env）

| 变量 | 说明 | 默认 |
|---|---|---|
| `INSTANCE_NAME` | 实例显示名，防重复检查按此名匹配 | `oracle-a1-1` |
| `SHAPE` / `OCPUS` / `MEMORY_GB` | 规格 | `VM.Standard.A1.Flex` / 2 / 12 |
| `SUBNET_NAME` / `SUBNET_ID` | 公共子网，二选一 | 必填其一 |
| `AD_NAME` | 可用域，空 = 区域内第一个 | 空 |
| `SSH_PUBKEY` / `SSH_PUBKEY_FILE` | 新机 SSH 公钥 | 必填其一 |
| `IMAGE_OS` | 镜像系统族 | `Canonical Ubuntu` |
| `BOOT_VOLUME_GB` | 引导盘 GB，空 = 镜像默认 | 空 |
| `INTERVAL_SECONDS` | 循环模式间隔（timer 模式看 .timer） | 150 |
| `OCI_CONFIG` / `STATE_DIR` / `PYTHON` | 路径覆盖 | 仓库内默认 |

区域不在 config.env 里，由 `oci/config` 决定（必须是账号主区域）。

## 风险提示

- **免费额度现行 2 OCPU / 12 GB**（每月 1,500 OCPU 小时 + 9,000 GB
  小时），不是旧口径的 4 核 24G。网上「升 PAYG 后免费额度变回 4/24」
  的说法与官方文档对不上，别据此改规格；真开 4/24 跑满月，
  超出部分约多花 $28/月。升 PAYG 能提高抢到概率但不保证有容量，
  升级后建议设一个小额预算告警。
- **单射手**：一个租户只跑一个重试循环。双开互相撞 429，
  还可能各建一台超额度计费。
- **Server酱是第三方通道**：推送标题/内容经它转发。本仓库的推送
  不含 IP 和实例 ID；SendKey 只存本机 `.sendkey`（600），
  泄露了别人能往你微信发消息，去官网重置即可。
- **闲置回收**：Always Free 实例长期低 CPU/低网络可能被回收。
  跑真实服务即可，不要用烧 CPU 的方式伪造活跃，有被判滥用的风险。
- **密钥安全**：OCI 私钥等于账号 API 权限，只放抢机机器上
  （目录 700、文件 600），不要提交 git、不要发聊天里。
  `.gitignore` 已排除 `oci/`、`config.env`、`.sendkey` 等。
- 抢机本身是正常 API 调用，但频率别再往上加：150 秒已经比多数
  指南激进，再密只会多吃限流。

## 测试

```bash
python3 -m unittest discover tests   # 离线单测：错误分类、已有实例匹配
```

## License

MIT，见 [LICENSE](LICENSE)。
