# Compiler branch archive · 28 December 2026

This snapshot preserves 79 branch tips after integration of PRs #101–109.
The [branch list](branches.tsv) records commit, original branch name and ancestry status.
The archive commit retains the original Git histories. Use `main` for current development.

The 33 merged tips are ancestors of [the integration commit](https://github.com/nn971/factorio-circuit-compiler/commit/2bb4645bfcb58bed5d0deec701b6a712b18b946d).
The other 46 tips may include changes already integrated through squashing or rebasing.
Their individual histories are retained here.

## Restoring an experiment

Fetch the archive and create a local branch at the exact commit from the table.
For example, to inspect the earlier fast-splitter probe, run

```bash
git fetch origin archive/2026-12-28
git switch -c inspect-fast-splitter ead38a76296b8c575bb6840f3b50cd2c73ac1b89
```

## Historical experiments

| Branch | Source |
| --- | --- |
| `agent/anchored-worker-validation` | [1917d80bb5](https://github.com/nn971/factorio-circuit-compiler/tree/1917d80bb5c8c3fe3cc66bafb4453f6fb4725b69) |
| `agent/annealed-joint-layout-sampling-experiment` | [65acaf0a36](https://github.com/nn971/factorio-circuit-compiler/tree/65acaf0a3684f23875ebf84bece9058e77c050c8) |
| `agent/annealing-v2-adaptive-proposals` | [040f5d2ea3](https://github.com/nn971/factorio-circuit-compiler/tree/040f5d2ea3bf8ee7c6f516a323c729d060e3461c) |
| `agent/annealing-v2-adaptive-selection` | [11a1487875](https://github.com/nn971/factorio-circuit-compiler/tree/11a148787515f20b668f031262f33841a2d92d4e) |
| `agent/annealing-v2-compound-moves` | [6bb2ea8614](https://github.com/nn971/factorio-circuit-compiler/tree/6bb2ea86149af22dbed93bfe7613612ce4907be9) |
| `agent/annealing-v2-defer-exact-wire-delta` | [cfd005f06e](https://github.com/nn971/factorio-circuit-compiler/tree/cfd005f06ebb6db4d2b696680487744f0f756a55) |
| `agent/annealing-v2-exact-best-tracking` | [888dd3eb37](https://github.com/nn971/factorio-circuit-compiler/tree/888dd3eb37497e6018b3158fbad17e10b5aeb6a6) |
| `agent/annealing-v2-reach-backoff` | [5a57681369](https://github.com/nn971/factorio-circuit-compiler/tree/5a576813697414d121098b51d739a68f4972a06a) |
| `agent/annealing-v2-reach-clipping` | [9f5b1b9349](https://github.com/nn971/factorio-circuit-compiler/tree/9f5b1b9349e9062fd575a746405cb78b90fba877) |
| `agent/autonomous-mall-planner` | [593d8669b6](https://github.com/nn971/factorio-circuit-compiler/tree/593d8669b6f5a344b5c0fa496537b67d2a99d91c) |
| `agent/autonomous-mall-planner-pre-rebase-20260823` | [0ba0f64e7f](https://github.com/nn971/factorio-circuit-compiler/tree/0ba0f64e7f55e5b2ae92691dfec1795c6510490b) |
| `agent/complete-milestone-c-roadmap` | [1bf8862687](https://github.com/nn971/factorio-circuit-compiler/tree/1bf88626876495eb2049d5885c0abeb69ace0803) |
| `agent/constrained-component-seams` | [94d8920311](https://github.com/nn971/factorio-circuit-compiler/tree/94d892031199d7668fa855d4b489bb382de50b71) |
| `agent/constrained-component-seams-impl` | [87b0d1626f](https://github.com/nn971/factorio-circuit-compiler/tree/87b0d1626f3aaf1597ede122e60798014a0c9f08) |
| `agent/deterministic-mall-circuit-prototype` | [94d8920311](https://github.com/nn971/factorio-circuit-compiler/tree/94d892031199d7668fa855d4b489bb382de50b71) |
| `agent/export-current-snake-c6` | [5d31e62fce](https://github.com/nn971/factorio-circuit-compiler/tree/5d31e62fce7d3035e8e353ff2d1b258d7a5128a2) |
| `agent/fast-splitter-closed-loop-probe` | [ead38a7629](https://github.com/nn971/factorio-circuit-compiler/tree/ead38a76296b8c575bb6840f3b50cd2c73ac1b89) |
| `agent/global-zoom-compaction` | [e9876456f0](https://github.com/nn971/factorio-circuit-compiler/tree/e9876456f0a48b08053f67bab982aae5a1affff6) |
| `agent/milestone-c-anchor-envelope-probe` | [56f51ccb25](https://github.com/nn971/factorio-circuit-compiler/tree/56f51ccb2577f102bb64bfe827a6fe8683c635a5) |
| `agent/milestone-c-c7-snake-checkpoint` | [6c06172a9b](https://github.com/nn971/factorio-circuit-compiler/tree/6c06172a9b1d8ad6471cf313bcbcd6a72a2a519e) |
| `agent/milestone-c-coarse-hypergraph-zoom` | [e99c97e930](https://github.com/nn971/factorio-circuit-compiler/tree/e99c97e93063934136052f95d9032700f0ff9d52) |
| `agent/milestone-c-coarse-hypergraph-zoom-one` | [9fa5076806](https://github.com/nn971/factorio-circuit-compiler/tree/9fa507680610c6d4fd7cce81ef6c8dc9151d721e) |
| `agent/milestone-c-coarse-hypergraph-zoom-run` | [5278add1b1](https://github.com/nn971/factorio-circuit-compiler/tree/5278add1b17e4ddd0ef009ce08e38e93fd671265) |
| `agent/milestone-c-fine-routed-refinement` | [c95e508e75](https://github.com/nn971/factorio-circuit-compiler/tree/c95e508e7591031e19b5ffbbadcbbd84a8452b98) |
| `agent/milestone-c-flat-macro-zoom-run` | [a163bad78f](https://github.com/nn971/factorio-circuit-compiler/tree/a163bad78f570927ef7a8cc9d0e5659f0c449d04) |
| `agent/milestone-c-full-acceptance` | [80bf9ed335](https://github.com/nn971/factorio-circuit-compiler/tree/80bf9ed33577863df0795d378f699e755f7c5500) |
| `agent/milestone-c-genuine-macro-zoom` | [214c6bf8c9](https://github.com/nn971/factorio-circuit-compiler/tree/214c6bf8c95ba96a4a9ff613935a66c9ce17770c) |
| `agent/milestone-c-hierarchical-uncoarsening` | [eb0aca0036](https://github.com/nn971/factorio-circuit-compiler/tree/eb0aca00363bb35fabf01297a0f50294c3a0149e) |
| `agent/milestone-c-macro-anneal-probe` | [e3837b27b8](https://github.com/nn971/factorio-circuit-compiler/tree/e3837b27b8acc301cccff49c96f6c0cc4009dab2) |
| `agent/milestone-c-macro-annealing` | [f5899c4322](https://github.com/nn971/factorio-circuit-compiler/tree/f5899c43223ba73c671f256e4617861ee3955d63) |
| `agent/milestone-c-macro-zoom-poc` | [1aac008bc0](https://github.com/nn971/factorio-circuit-compiler/tree/1aac008bc0d71865e1e89277e957d1d5ed7a8b5c) |
| `agent/milestone-c-multilevel-bootstrap` | [2686bb88e4](https://github.com/nn971/factorio-circuit-compiler/tree/2686bb88e4e0e34485d1e46e1d5ad25de1c7bba0) |
| `agent/milestone-c-transactional-reroute` | [d1a4253c96](https://github.com/nn971/factorio-circuit-compiler/tree/d1a4253c96333ad9444d8c79b79b3eb6275797cb) |
| `agent/milestone-d1-component-geometry` | [be03f2fe86](https://github.com/nn971/factorio-circuit-compiler/tree/be03f2fe869685a124692eb60475e76d8feae4fb) |
| `agent/milestone-d2-rigid-component-translation` | [aaff26a835](https://github.com/nn971/factorio-circuit-compiler/tree/aaff26a835df4a4c0682cdc57a58ecc41e9d5576) |
| `agent/milestone-d3-anchored-interface-routing` | [01a490835e](https://github.com/nn971/factorio-circuit-compiler/tree/01a490835e955aa43eae0e4ab85891aa5ff38705) |
| `agent/milestone-d4-assembler-integration` | [9b1eed9a2f](https://github.com/nn971/factorio-circuit-compiler/tree/9b1eed9a2fb692b630cd5c7095936ab5874bcb4e) |
| `agent/milestone-e1-provider-products` | [678ec4074c](https://github.com/nn971/factorio-circuit-compiler/tree/678ec4074c22fbfff65bc1574258753df5d03152) |
| `agent/milestone-f3-event-pulse-readers` | [dbdcae5a93](https://github.com/nn971/factorio-circuit-compiler/tree/dbdcae5a93e41719d7a42b020fa7583766f92bb8) |
| `agent/multilevel-hypergraph-coarsening` | [560e73ef97](https://github.com/nn971/factorio-circuit-compiler/tree/560e73ef976a9fdd542cb99e581226eadb9bd61b) |
| `agent/physical-roadmap-milestone-a` | [305dd4ef76](https://github.com/nn971/factorio-circuit-compiler/tree/305dd4ef767c1db21b4578303fc72fea9ddbbf11) |
| `agent/roadmap-after-d4` | [6015837ea3](https://github.com/nn971/factorio-circuit-compiler/tree/6015837ea3bd155b699f5329cebc8e40800fc269) |
| `agent/seamed-mall-prototype` | [e371fdf56a](https://github.com/nn971/factorio-circuit-compiler/tree/e371fdf56a95e819276bf878e7700b9dccd73d09) |
| `agent/snake-annealer-application-check` | [7d02c4c143](https://github.com/nn971/factorio-circuit-compiler/tree/7d02c4c143c060b3cf2497551bd4469d55dba05b) |
| `agent/snake-mapped-annealer-check` | [7d02c4c143](https://github.com/nn971/factorio-circuit-compiler/tree/7d02c4c143c060b3cf2497551bd4469d55dba05b) |
| `cleanup/mall-generic-infrastructure` | [f54a7aa5e9](https://github.com/nn971/factorio-circuit-compiler/tree/f54a7aa5e9485da62b8288db70f63c331ef3175d) |
