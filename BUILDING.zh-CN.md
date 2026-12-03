# Bianbu Agent Memory 原生 riscv64 构建

[English（主版本）](BUILDING.md) | [简体中文](BUILDING.zh-CN.md)

本文以 GitLab 团队仓库为准，说明如何在 SpacemiT K3（riscv64，Bianbu Desktop）上构建 Rust 守护进程、Python SDK/CLI 和 Debian 包。交叉编译不在本文范围内。

## 1. 源码与版本

发布版本、源码组件版本和从 main 直接构建的本地包版本可能不同。本文不复制这些数值，以下三处以文件为准：

| 版本位置 | 取值方式 | 含义 |
| --- | --- | --- |
| 发布 tag | `git tag --list 'bianbu/*'`，形如 `bianbu/<发布版本>` | 软件源发布版本由 tag 决定 |
| [debian/changelog](debian/changelog) | 文件顶部条目（当前 main 的开发版本） | 从 main 直接打本地包时使用此版本 |
| [Cargo.toml](Cargo.toml) / [Python SDK 元数据](sdk/python/pyproject.toml) | 文件中的 `version` 字段 | 源码组件版本，不代表软件源版本 |

不要为了与发布版本对齐而修改 main 的 `debian/changelog`。发布 CI 从 tag 生成发布分支的 changelog；本地开发包的版本可能低于设备上已安装的发布包。

### 获取团队源码

```bash
git clone https://github.com/spacemit-com/bianbu-agent-memory.git
cd bianbu-agent-memory
git switch main
git rev-parse HEAD
git status --porcelain
```

上述地址需要 GitLab 访问权限及已配置的 SSH 密钥。需要固定源码版本时，可在克隆后检出指定 tag 或提交，并记录 `git rev-parse HEAD`；具体版本以所检出源码为准。

GitHub 公开源码为 <https://github.com/spacemit-com/bianbu-agent-memory>。公开仓有独立同步历史和说明，请按照公开仓自己的 README 操作，不直接套用 GitLab 提交哈希。

## 2. 环境与依赖

| 项目 | 要求 |
| --- | --- |
| 目标环境 | K3 / riscv64 / Bianbu Desktop |
| Rust | ≥ 1.87：`Cargo.lock` 锁定的 zbus 5.19.0 使用 edition 2024 并声明 `rust-version = "1.87"`，workspace 自己的 `rust-version = "1.80"` 不代表锁定依赖的要求 |
| Python | 3.10+，用于 SDK/CLI；基础 SDK 无第三方 Python 运行依赖 |
| 原生构建 | C/C++ 工具链、pkg-config、OpenSSL 开发头文件；SQLCipher 随 Rust 依赖构建并链接 OpenSSL |
| Debian 打包 | debhelper、dpkg-dev；包依赖见 [debian/control](debian/control) |
| 语义检索 | 可选的 spacemit-ai-gateway Embed 服务和 Qwen3-Embedding-0.6B Q8_0 模型；不可用时保留词法检索 |

```bash
sudo apt-get update
sudo apt-get install -y --no-install-recommends \
  build-essential pkg-config libssl-dev \
  python3 python3-venv python3-dev libffi-dev \
  debhelper dpkg-dev cargo rustc ca-certificates git
rustc --version
cargo --version
python3 --version
dpkg-checkbuilddeps
```

先看 `rustc --version`。如果发行版提供的版本低于 1.87，使用维护方提供的 riscv64 工具链，或在目标机已有可用的 `rustup` 时采用以下方式（示例固定一个版本以便复现；满足 ≥ 1.87 的任一版本均可）：

```bash
rustup toolchain install 1.93.1
export RUSTUP_TOOLCHAIN=1.93.1
export PATH="$HOME/.cargo/bin:$PATH"
rustc --version
cargo --version
```

后续在同一 shell 中构建。`rustup` 只解决实际调用的编译器版本，不能代替 `dpkg-checkbuilddeps` 所需的 Debian 构建依赖。构建需要访问 Cargo registry 或预先准备与 `Cargo.lock` 匹配的缓存；`--locked` 不等于离线构建。

## 3. 构建与测试

从仓库根目录执行：

```bash
cargo build --workspace --release --locked
AGENT_MEMORY_EMBEDDING_DISABLED=1 cargo test --workspace --locked

python3 -m venv .venv
. .venv/bin/activate
python -m pip install -e 'sdk/python'
```

守护进程产物为 `target/release/bianbu-agent-memoryd`。SDK、CLI 安装在虚拟环境内，此时尚未安装或启动系统服务。

运行 Python SDK 测试需要另装测试依赖：

```bash
python -m pip install -e 'sdk/python[test]'
python -m pytest sdk/python/tests
```

`AGENT_MEMORY_EMBEDDING_DISABLED=1` 关闭未显式配置的默认 Embedding 连接，避免普通 Rust 测试依赖设备现有网关；专门的 Embedding 测试会使用各自配置。语义性能和真实 BiBit 聊天仍需单独验收。

## 4. 隔离实例：写入并检索

使用独立临时目录，不连接生产 socket。开发模式和明文数据库只用于测试，不要写入真实个人数据。

第一个终端，在仓库根目录启动：

```bash
umask 077
export BIANBU_MEMORY_DEV_DIR="$(mktemp -d /tmp/bianbu-memory-dev.XXXXXX)"
echo "$BIANBU_MEMORY_DEV_DIR"
AGENT_MEMORY_EMBEDDING_DISABLED=1 target/release/bianbu-agent-memoryd \
  --development-identity --allow-plaintext \
  --socket "$BIANBU_MEMORY_DEV_DIR/agent-memoryd.sock" \
  --database "$BIANBU_MEMORY_DEV_DIR/memory.db" \
  --background-device-id dev-local
```

第二个终端，进入同一源码目录，激活虚拟环境，并把上一步打印的路径设置为 `BIANBU_MEMORY_DEV_DIR`：

```bash
. .venv/bin/activate
# 替换为第一个终端实际打印的目录
export BIANBU_MEMORY_DEV_DIR=/tmp/bianbu-memory-dev.XXXXXX
python - <<'PY'
import os
from pathlib import Path
from bianbu_agent_sdk.memory import MemoryClient, MemoryKind

sock = Path(os.environ["BIANBU_MEMORY_DEV_DIR"]) / "agent-memoryd.sock"
with MemoryClient.connect(sock, timeout=2.0,
                          account_id="default", agent_name="default-agent") as client:
    receipt = client.long_term.put(
        kind=MemoryKind.PREFERENCE,
        text="I prefer a dark terminal theme.",
        summary="Terminal theme preference: dark",
        idempotency_key="building:terminal-theme:v1",
    )
    headers = client.long_term.search_headers("terminal", top_k=5)
    assert receipt.memory_id in [header.memory_id for header in headers]
    records = client.long_term.get_many([receipt.memory_id])
    assert records and records[0].text == "I prefer a dark terminal theme."
    print("PASS: memory written, found, and read back")
PY
bianbu-agent-memory --socket "$BIANBU_MEMORY_DEV_DIR/agent-memoryd.sock" health
```

写入、检索和原文回读均成功才算最小闭环通过。写入后健康自检可能暂报 `unknown` / `busy`，不能据此直接判定损坏；明确的完整性错误仍需排查。完成后在第一个终端按 Ctrl+C 停止隔离实例。

## 5. Debian 包构建与安装

```bash
# 清掉调用方环境的 nocheck；它是否足以让测试阶段执行见下方说明
DEB_BUILD_OPTIONS= dpkg-buildpackage -us -uc -b
```

`DEB_BUILD_OPTIONS= dpkg-buildpackage` 只清掉调用方环境里的 `nocheck`。`debian/rules` 的注释记录了另一条路径：riscv64 上 Ubuntu 的 dpkg vendor 钩子会再次设置 `nocheck`，`dh` 因此可能跳过 `dh_auto_test`。不要把 `dpkg-buildpackage` 成功当成 Rust 测试一定跑过；要确认测试结果，按第 3 节手动执行 `AGENT_MEMORY_EMBEDDING_DISABLED=1 cargo test --workspace --locked`。

[debian/rules](debian/rules) 构建 release 守护进程、检查包元数据、运行 Rust 测试并安装 SDK、CLI、Adapter、systemd 单元及 D-Bus 策略。Python SDK 测试需按第 3 节单独运行。

当前从 main 直接构建的产物位于源码目录上一级，文件名由 changelog 顶部版本与包架构决定，不要写死版本号：

| 包 | 架构来源 | 文件名 |
| --- | --- | --- |
| `bianbu-agent-memoryd` | `debian/control` 的 `Architecture: any` | `bianbu-agent-memoryd_<changelog 版本>_<DEB_HOST_ARCH>.deb` |
| `bianbu-agent-memory` | `debian/control` 的 `Architecture: all` | `bianbu-agent-memory_<changelog 版本>_all.deb` |

SDK 包依赖 `bianbu-agent-memoryd (= ${binary:Version})`，两包必须同版本。在允许安装和启动服务的测试设备上，从仓库根目录执行：

```bash
memory_package_version=$(dpkg-parsechangelog -S Version)
memory_package_arch=$(dpkg-architecture -qDEB_HOST_ARCH)
ls -l \
  "../bianbu-agent-memoryd_${memory_package_version}_${memory_package_arch}.deb" \
  "../bianbu-agent-memory_${memory_package_version}_all.deb"
sudo apt install \
  "../bianbu-agent-memoryd_${memory_package_version}_${memory_package_arch}.deb" \
  "../bianbu-agent-memory_${memory_package_version}_all.deb"
```

已有更高发布版本的设备不宜直接覆盖成开发版本；测试降级前先确认数据兼容性和恢复方案。

## 6. 安装后的服务与文件

| 路径 / 服务 | 内容 |
| --- | --- |
| `/usr/libexec/bianbu-agent-memoryd` | Rust 守护进程 |
| `bianbu-agent-memoryd.service` | 系统级服务，User 为 bianbu-memory，Group 为 bianbu-agent |
| `bianbu-agent-memory-adapter.service` | 系统级服务，以 bianbu 用户运行，监听 `127.0.0.1:5168` |
| `bianbu-agent-memory-embedding-provision.service` | 系统级后台任务，通过 Gateway 准备 Q8_0 模型 |
| `/usr/lib/python3/dist-packages/bianbu_agent_sdk` | SDK |
| `/usr/bin/bianbu-agent-memory*` | CLI / DPlus / Adapter 启动入口 |
| `/var/lib/bianbu-agent-memory/` | 数据库 memory.db 与密钥包 memory.keypkg |
| `/etc/bianbu-agent-memory/` | account secret、Adapter confirmation secret 等配置 |
| `/run/bianbu/agent-memoryd.sock` | 生产 UDS socket |
| `com.bianbu.AgentMemory1` | D-Bus 服务名 |

安装会创建用户、组、密钥和运行目录，并启用、启动系统服务。Embedding provision 在后台经 Gateway 准备 Q8_0，不阻塞软件包安装；首次下载约 640 MiB，单次任务最长 45 分钟。临时失败可由 systemd 有限重试；向量服务不可用时 Memory 保留词法检索。详见 [Gateway 集成说明](docs/GATEWAY_EMBEDDING_INTEGRATION.md)。

若仅需编译且不允许改变现有服务或模型状态，执行第 3、4 节，不安装 Debian 包。当前安装脚本没有专门的 provision opt-out 开关。

```bash
systemctl status bianbu-agent-memoryd.service
systemctl status bianbu-agent-memory-adapter.service
test -S /run/bianbu/agent-memoryd.sock
curl -fsS http://127.0.0.1:5168/health
```

Adapter 的 `/health` 只证明 HTTP 适配器响应；真实业务还需设置页调用成功。生产 UDS 会检查调用者身份，普通 CLI 直接连接可能返回 `Unauthenticated: runtime registration was not found`，不代表服务故障。开发验证使用第 4 节隔离实例。

## 7. Gateway 与语义检索

Memory 默认通过 `http://127.0.0.1:18790/v1/embed` 调用 Gateway：推理入口为 `/embeddings`，模型管理入口为 `/models*`。模型 ID 为 `qwen3-embedding-0.6b-q8_0`，向量为 1024 维。不要为验证 Memory 停止或更改意图模块使用的 Q4_0 实例。

当前包没有声明 Gateway 最低版本号；集成文档中的旧版本号是历史测试环境记录，不能当作最低要求。详见 [配置说明](docs/CONFIGURATION.md) 和 [Gateway 集成说明](docs/GATEWAY_EMBEDDING_INTEGRATION.md)。Adapter HTTP 未对访问者做身份认证，应保持回环监听；远程调试使用 SSH 隧道。
