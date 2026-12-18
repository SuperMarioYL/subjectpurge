[English](./README.en.md) · [Website](https://subjectpurge.lei6393.com) · [GitHub](https://github.com/SuperMarioYL/subjectpurge)

<picture>
  <source media="(max-width: 600px) and (prefers-color-scheme: dark)" srcset="./assets/presentation/hero-mobile-dark.svg">
  <source media="(max-width: 600px)" srcset="./assets/presentation/hero-mobile-light.svg">
  <source media="(prefers-color-scheme: dark)" srcset="./assets/presentation/hero-dark.svg">
  <img src="./assets/presentation/hero-light.svg" width="960" alt="Hero diagram">
</picture>

# subjectpurge

**在配置的存储中定位、删除主体标识并签发审计证明。**

SubjectPurge 在登记存储中扫描明确主体标识，生成残留地图；确认后逐命中删除并写入链式溯源账本，再签发可离线校验的 ed25519 等保2.0 审计证明。

## 为什么需要它

联系标识可能同时出现在笔记行和轨迹行。一份存储登记表让操作者先集中定位这些引用，再确认删除流程，并留下可离线校验的删除凭证。

- **统一存储登记** — 配置适配器共用 locate 与 purge 接口。
- **可追踪位置** — 每个命中携带存储位置与证据哈希。
- **链式溯源** — 每次删除追加一条带 prior_hash/self_hash 的 lineage 记录，并记录各存储删除前后的计数。
- **离线审计证明** — ed25519 分离签名、等保2.0 报告与离线 verify。

## 架构

<picture>
  <source media="(max-width: 600px) and (prefers-color-scheme: dark)" srcset="./assets/presentation/architecture-mobile-dark.svg">
  <source media="(max-width: 600px)" srcset="./assets/presentation/architecture-mobile-light.svg">
  <source media="(prefers-color-scheme: dark)" srcset="./assets/presentation/architecture-dark.svg">
  <img src="./assets/presentation/architecture-light.svg" width="960" alt="Architecture diagram">
</picture>

StoreConfig 为每个条目创建支持的适配器。Scanner 调用 locate、收集 ResidueHit 并关闭适配器；Purger 逐命中调用 purge 并写入 lineage.jsonl；AuditSigner 对最新清痕记录签名并渲染等保2.0 报告。

| 组件 | 职责 |
| --- | --- |
| `Store registry` | subjectpurge/config.py |
| `Adapters` | SQLite / trace / optional Chroma（locate + purge） |
| `Subject scanner` | subjectpurge/scanner.py |
| `Purger` | subjectpurge/purger.py — 逐命中删除 + 链式 lineage |
| `Audit signer` | subjectpurge/audit.py — ed25519 签名 + 等保2.0 报告 + verify |

## 安装与快速上手

使用仓库清单指定的运行时版本构建，并在仓库根目录运行示例。

```bash
git clone https://github.com/SuperMarioYL/subjectpurge.git
cd subjectpurge
uv venv .venv
uv pip install --python .venv/bin/python -e ".[audit]"
source .venv/bin/activate
```

创建含 demo@example.com 的临时 SQLite 与轨迹输入，扫描定位两处命中，确认删除并重扫为 0，随后离线签发并校验审计证明。

```bash
.venv/bin/python examples/presentation-demo.py
```

## 实际运行示例

<picture>
  <source media="(max-width: 600px) and (prefers-color-scheme: dark)" srcset="./assets/presentation/process-mobile-dark.svg">
  <source media="(max-width: 600px)" srcset="./assets/presentation/process-mobile-light.svg">
  <source media="(prefers-color-scheme: dark)" srcset="./assets/presentation/process-dark.svg">
  <img src="./assets/presentation/process-light.svg" width="960" alt="Process diagram">
</picture>

扫描定位两处命中后，确认删除并重扫为 0，数据库仅保留未命中的原始行；审计证明离线校验通过。

```text
{
  "subject": "demo@example.com",
  "hits": [
    {
      "store": "notes",
      "adapter": "sqlite",
      "kind": "embedded"
    },
    {
      "store": "traces",
      "adapter": "trace_text",
      "kind": "trace_ref"
    }
  ]
}
database rows after scan: 2
residue hits after purge: 0
database rows after purge: 1
audit verified: True
```

完整命令与输出保存在 [docs/demo-results.json](./docs/demo-results.json). 输入和复现代码均随仓提供。

![已有终端录制](./assets/demo.gif)

保留已有录制供参考；上方文字示例给出当前可复现的操作。

## 用法

CLI 提供以下操作。示例之外的命令需要替换成你的文件路径或标识。

```bash
subjectpurge scan --subject demo@example.com --config stores.yaml --out residue_map.json
subjectpurge purge --subject demo@example.com --config stores.yaml --confirm --residue residue_map.json --out lineage.jsonl
subjectpurge audit --subject demo@example.com --residue residue_map.json --lineage lineage.jsonl --out audit_proof.json
subjectpurge verify audit_proof.json
```

## 配置

stores.yaml 列出 id、kind、path 或 glob 与适配设置。SQLite 使用 table 和 text_columns；Chroma 使用 collection 并需要可选 chroma 依赖。schema 声明 graph，但未注册内置适配器。operator 与 law_ref 是元数据，不执行合规验证。缺失的 path、glob 字面前缀或无法读取的匹配文件会让扫描报错退出，而不是生成 0 命中结果。

## 集成与职责分工

<picture>
  <source media="(max-width: 600px) and (prefers-color-scheme: dark)" srcset="./assets/presentation/integrations-mobile-dark.svg">
  <source media="(max-width: 600px)" srcset="./assets/presentation/integrations-mobile-light.svg">
  <source media="(prefers-color-scheme: dark)" srcset="./assets/presentation/integrations-dark.svg">
  <img src="./assets/presentation/integrations-light.svg" width="960" alt="Integrations diagram">
</picture>

以下路径已有源码实现。按任务选择输入，并把生成的结果与项目一起保存。

| 路径 | 已实现职责 |
| --- | --- |
| SQLite | Configured columns: locate + row purge |
| Trace text | Configured glob: locate + subject-byte purge |
| Chroma optional extra | Stored document locate + id purge |
| Residue JSON / lineage / audit | Reviewable map, hash-chained ledger, signed proof |

## 限制与后续方向

- `purge` 会删除命中的 SQLite 行、Chroma 向量记录并从轨迹文件中移除主体字节；删除不可回滚（自动回滚不在范围内）。未带 `--confirm` 时会拒绝执行。
- `verify` 使用随 `.sig` 提供的 ed25519 公钥离线校验签名；用于独立信任锚点时，请通过线下渠道核对公钥指纹。
- 精确标识匹配可能漏掉改写或变换后的标识；扫描不能证明已找到全部个人数据残留。
- Chroma collection 名拼写错误时仍会返回 0 命中（不存在的集合与空集合无法区分），请核对 stores.yaml 中的 collection 名。
- 示例只使用临时 SQLite、文本文件及保留示例邮箱，不访问在线存储。

`audit` 需要可选 `audit` 依赖（`cryptography` + `jinja2`）；`purge` 重写轨迹文件与删除数据库行，底层文件被外部篡改不属于本工具防护范围。

## 许可与贡献

许可见 [LICENSE](./LICENSE). 反馈问题时请提供最小输入、执行命令和实际输出。
