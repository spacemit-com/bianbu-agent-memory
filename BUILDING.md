# Bianbu Agent Memory Native riscv64 Build

[English (primary)](BUILDING.md) | [简体中文](BUILDING.zh-CN.md)

This document takes the GitLab team repository as the reference and explains how to build the Rust daemon, the Python SDK/CLI and the Debian package on a SpacemiT K3 (riscv64, Bianbu Desktop). Cross-compilation is outside the scope of this document.

## 1. Source and versions

The release version, the source component version and the version of a local package built directly from main may differ. This document does not copy these values; the three locations below are authoritative:

| Version location | How to obtain it | Meaning |
| --- | --- | --- |
| Release tag | `git tag --list 'bianbu/*'`, in the form `bianbu/<release version>` | The tag determines the version published in the package repository |
| [debian/changelog](debian/changelog) | The top entry of the file (the current development version on main) | Used when building a local package directly from main |
| [Cargo.toml](Cargo.toml) / [Python SDK metadata](sdk/python/pyproject.toml) | The `version` field in the file | The source component version, not the version published in the package repository |

Do not modify main's `debian/changelog` just to align it with the release version. The release CI generates the release branch changelog from the tag; the version of a local development package may be lower than that of the release package already installed on the device.

### Get the team source

```bash
git clone <internal-repository-url>
cd bianbu-agent-memory
git switch main
git rev-parse HEAD
git status --porcelain
```

The address above is the internal team repository; cloning it requires GitLab access permission and a configured SSH key. To pin a source version, check out the specified tag or commit after cloning and record `git rev-parse HEAD`; the concrete version follows the checked-out source.

The public GitHub source is <https://github.com/spacemit-com/bianbu-agent-memory>. The public repository has its own sync history and documentation; follow its own README and do not apply the GitLab commit hashes directly.

## 2. Environment and dependencies

| Item | Requirement |
| --- | --- |
| Target environment | K3 / riscv64 / Bianbu Desktop |
| Rust | ≥ 1.87: zbus 5.19.0 locked by `Cargo.lock` uses edition 2024 and declares `rust-version = "1.87"`; the workspace's own `rust-version = "1.80"` does not represent the requirement of the locked dependencies |
| Python | 3.10+, used by the SDK/CLI; the base SDK has no third-party Python runtime dependencies |
| Native build | C/C++ toolchain, pkg-config, OpenSSL development headers; SQLCipher is built with the Rust dependency and links OpenSSL |
| Debian packaging | debhelper, dpkg-dev; package dependencies are in [debian/control](debian/control) |
| Semantic retrieval | Optional spacemit-ai-gateway Embed service and the Qwen3-Embedding-0.6B Q8_0 model; lexical retrieval is retained when they are unavailable |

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

Check `rustc --version` first. If the distribution provides a version below 1.87, use the maintainer-provided riscv64 toolchain, or, when the target machine already has a usable `rustup`, use the following approach (the example pins one version for reproducibility; any version ≥ 1.87 works):

```bash
rustup toolchain install 1.93.1
export RUSTUP_TOOLCHAIN=1.93.1
export PATH="$HOME/.cargo/bin:$PATH"
rustc --version
cargo --version
```

Build in the same shell afterwards. `rustup` only addresses the compiler version actually invoked and cannot replace the Debian build dependencies required by `dpkg-checkbuilddeps`. The build needs access to the Cargo registry or a cache prepared in advance that matches `Cargo.lock`; `--locked` does not mean an offline build.

## 3. Build and test

Run from the repository root:

```bash
cargo build --workspace --release --locked
AGENT_MEMORY_EMBEDDING_DISABLED=1 cargo test --workspace --locked

python3 -m venv .venv
. .venv/bin/activate
python -m pip install -e 'sdk/python'
```

The daemon artifact is `target/release/bianbu-agent-memoryd`. The SDK and CLI are installed inside the virtual environment; the system service is not installed or started at this point.

Running the Python SDK tests requires installing the test dependencies separately:

```bash
python -m pip install -e 'sdk/python[test]'
python -m pytest sdk/python/tests
```

`AGENT_MEMORY_EMBEDDING_DISABLED=1` disables the default Embedding connection that is otherwise configured implicitly, so ordinary Rust tests do not depend on the device's existing gateway; dedicated Embedding tests use their own configuration. Semantic performance and real BiBit chat still require separate acceptance.

## 4. Isolated instance: write and retrieve

Use an independent temporary directory and do not connect to the production socket. Development mode and the plaintext database are for testing only; do not write real personal data.

In the first terminal, start it from the repository root:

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

In the second terminal, enter the same source directory, activate the virtual environment, and set `BIANBU_MEMORY_DEV_DIR` to the path printed in the previous step:

```bash
. .venv/bin/activate
# Replace with the directory actually printed in the first terminal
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

The minimal loop passes only when writing, retrieval and reading back the original text all succeed. After writing, the health self-check may briefly report `unknown` / `busy`, and that alone must not be taken as corruption; explicit integrity errors still need investigation. When done, press Ctrl+C in the first terminal to stop the isolated instance.

## 5. Debian package build and installation

```bash
# Clear the caller's environment nocheck; whether that is enough for the test phase to run is explained below
DEB_BUILD_OPTIONS= dpkg-buildpackage -us -uc -b
```

`DEB_BUILD_OPTIONS= dpkg-buildpackage` only clears the `nocheck` in the caller's environment. The comments in `debian/rules` record another path: on riscv64 the Ubuntu dpkg vendor hook sets `nocheck` again, so `dh` may skip `dh_auto_test`. Do not take a successful `dpkg-buildpackage` as proof that the Rust tests ran; to confirm the test result, run `AGENT_MEMORY_EMBEDDING_DISABLED=1 cargo test --workspace --locked` manually as in §3.

[debian/rules](debian/rules) builds the release daemon, checks the package metadata, runs the Rust tests and installs the SDK, CLI, Adapter, systemd units and D-Bus policy. The Python SDK tests must be run separately as in §3.

The artifacts currently built directly from main are located in the parent directory of the source tree; the file names are determined by the changelog top version and the package architecture, so do not hard-code version numbers:

| Package | Architecture source | File name |
| --- | --- | --- |
| `bianbu-agent-memoryd` | `Architecture: any` in `debian/control` | `bianbu-agent-memoryd_<changelog version>_<DEB_HOST_ARCH>.deb` |
| `bianbu-agent-memory` | `Architecture: all` in `debian/control` | `bianbu-agent-memory_<changelog version>_all.deb` |

The SDK package depends on `bianbu-agent-memoryd (= ${binary:Version})`, so both packages must have the same version. On a test device where installing and starting services is allowed, run from the repository root:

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

Do not overwrite a device that already has a higher release version with a development version; before testing a downgrade, confirm data compatibility and a recovery plan.

## 6. Services and files after installation

| Path / service | Content |
| --- | --- |
| `/usr/libexec/bianbu-agent-memoryd` | Rust daemon |
| `bianbu-agent-memoryd.service` | System-level service, User is bianbu-memory, Group is bianbu-agent |
| `bianbu-agent-memory-adapter.service` | System-level service, runs as user bianbu, listens on `127.0.0.1:5168` |
| `bianbu-agent-memory-embedding-provision.service` | System-level background job that prepares the Q8_0 model through the Gateway |
| `/usr/lib/python3/dist-packages/bianbu_agent_sdk` | SDK |
| `/usr/bin/bianbu-agent-memory*` | CLI / DPlus / Adapter entry points |
| `/var/lib/bianbu-agent-memory/` | Database memory.db and key package memory.keypkg |
| `/etc/bianbu-agent-memory/` | Configuration such as account secret and Adapter confirmation secret |
| `/run/bianbu/agent-memoryd.sock` | Production UDS socket |
| `com.bianbu.AgentMemory1` | D-Bus service name |

Installation creates users, groups, keys and runtime directories, and enables and starts the system services. Embedding provision prepares Q8_0 through the Gateway in the background and does not block package installation; the first download is about 640 MiB and a single job takes at most 45 minutes. Temporary failures are retried a limited number of times by systemd; when the vector service is unavailable, Memory retains lexical retrieval. See [Gateway integration notes](docs/GATEWAY_EMBEDDING_INTEGRATION.md) for details.

If you only need to compile and are not allowed to change the existing service or model state, run §3 and §4 without installing the Debian package. The current installation script has no dedicated provision opt-out switch.

```bash
systemctl status bianbu-agent-memoryd.service
systemctl status bianbu-agent-memory-adapter.service
test -S /run/bianbu/agent-memoryd.sock
curl -fsS http://127.0.0.1:5168/health
```

A successful `/health` check tells you only that the HTTP adapter is responding. To verify the BiBit integration, check that a request from the settings page succeeds. The production UDS checks the caller’s identity. If you connect directly from the CLI, you may see `Unauthenticated: runtime registration was not found`. That error alone does not indicate a service failure. For development testing, use the isolated instance described in section 4.

## 7. Gateway and semantic retrieval

Memory calls the Gateway via `http://127.0.0.1:18790/v1/embed` by default: the inference entry is `/embeddings`, and the model management entry is `/models*`. The model ID is `qwen3-embedding-0.6b-q8_0` and the vectors are 1024-dimensional. Do not stop or change the Q4_0 instance used by the intent module in order to verify Memory.

The current package does not declare a Gateway minimum version; the old version numbers in the integration document are historical test-environment records and must not be taken as a minimum requirement. See [configuration notes](docs/CONFIGURATION.md) and [Gateway integration notes](docs/GATEWAY_EMBEDDING_INTEGRATION.md). The Adapter HTTP does not authenticate visitors and should stay on loopback; use an SSH tunnel for remote debugging.
