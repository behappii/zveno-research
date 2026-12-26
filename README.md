# zveno-research

English · [Русский](README.ru.md)

This benchmark tests how [Zveno](https://github.com/behappii/zveno) isolates sites, handles concurrent publishing and manages database connections. It includes a Linux desktop run and a separate Apple Silicon laptop run.

## Results at 50 sites

Closing idle connections freed all 50 application connections on both hosts. The first reads after idle took longer at the 95th percentile. Both modes peaked at 51 connections including the observer.

| Host | Connection policy | Idle app connections | Regular HTTP p95 (ms) | Post-idle HTTP p95 (ms) |
|---|---|---:|---:|---:|
| [Ryzen 7 9700X](results/primary/summary.json) | Persistent | 50 | 2.462 | 1.636 |
| Ryzen 7 9700X | On demand | 0 | 2.265 | 6.876 |
| [Apple M3 Pro](results/replay/summary.json) | Persistent | 50 | 12.942 | 4.585 |
| Apple M3 Pro | On demand | 0 | 13.602 | 11.259 |

Each row shows medians across three trials at a fixed aggregate request rate within each phase. Each complete run covers 1, 10 and 50 sites, with 178,932 operations in the matrix and 27,160 in a separate extended test. Compare policies within each host. The [laptop run](results/replay/README.md) used Docker Desktop on macOS ARM64 and switched from battery to AC. The [interrupted desktop run](results/paused-desktop/) is excluded.

## Verify the archived results

Run from the repository root with Bash and Python 3.10+ without optimization. These checks recalculate both JSON and CSV summaries offline. No submodule or Docker installation is required.

```sh
shasum -a 256 -c results/SHA256SUMS  # Linux: sha256sum -c results/SHA256SUMS
bash scripts/run.sh verify-archive results/primary
bash scripts/run.sh verify-archive results/replay
```

## Run the benchmark

Use a clean Linux x86-64 checkout with Git, Python 3.10+, Docker Engine and Compose v2. The first build needs registry access. Run on an idle host and use a new output directory each time.

```sh
git submodule update --init
bash scripts/run.sh smoke out/check-install
bash scripts/run.sh verify-archive out/check-install
bash scripts/run.sh full out/series
bash scripts/run.sh verify-archive out/series
```

New runs use Zveno `d4d80ec`. Both archives used `9175cff` with research revisions `5d876bb` (desktop) and `b480fe7` (laptop). See the [reproduction guide](docs/reproduction.md) and [protocol](docs/protocol.md) in Russian for historical checkouts, macOS adjustments and retry rules.

## Three database configurations

The [additional laptop study](results/tenant-mac/README.md) compares PostgreSQL schemas, PostgreSQL table prefixes and MySQL table prefixes with 2, 10 and 50 sites. It runs independently of the CMS. See the [protocol](docs/tenant-protocol.md) and [desktop instructions](docs/tenant-reproduction.md) in Russian.

```sh
python3 -m experiments.tenant_verify results/tenant-mac
```

## Licensing and citation

Copyright © 2026 Stepan Boyarkin.

- Original benchmark software, including [macos.patch](results/replay/macos.patch), uses the [MIT License](LICENSE).
- Original documentation and research data are licensed under [CC BY 4.0](LICENSE-CC-BY-4.0.txt) where rights apply. Credit Stepan Boyarkin, link to the source and [license](https://creativecommons.org/licenses/by/4.0/) and indicate changes. See [CITATION.cff](CITATION.cff).
- [Zveno](vendor/zveno) and excerpts of its code in the archives retain MPL-2.0. Third-party components retain their own licenses. See `vendor/zveno/LICENSE` and `vendor/zveno/THIRD_PARTY_NOTICES`.
