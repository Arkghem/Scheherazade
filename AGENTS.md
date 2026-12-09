# AGENTS.md

## 项目

**Scheherazade** —— 可抢占 GPU 上的渲染农场实验项目。名字来自《一千零一夜》：
不追求一次渲完，而是**每提交一个 chunk 就是一个完整交付点**，进程随时被杀也只损失一小段。

把一帧拆成 `(frame, tile, sample-chunk)` 微任务，使三个性质同时成立：

1. **细粒度可累加** —— 一个 tile 的状态是若干 chunk 的加权和，合并只需加法
2. **可恢复** —— chunk 边界即安全点，恢复靠列目录补缺，不需要数据库/协调者
3. **分布式** —— chunk 之间无依赖、无共享内存、无 RNG 状态，任意 worker、任意顺序都能做

**当前状态：协议层 + pbrt 后端已实现；本机（macOS / Apple M5）用真 pbrt 验证了
E1 逐位一致、真实 SIGKILL 后 sha256 一致、部分交付续跑一致，并产出了 1920×1080
的 128 spp 演示图。**
云端 5090 目标机尚未接入：Linux 编译、目标机 `s/c/V/吞吐`、512+ spp 成品图、
`R(k)` 实测仍待做。进展与未测项见 `STATUS.md`。

## 文档优先级

| 文件 | 作用 |
|---|---|
| `document/PLAN.md` | 设计意图、动机、成本模型推导、相关工作的边界 |
| `document/AGENT_PROMPT.md` | 操作性要求：实现建议、交付验收、明确禁区（接手任务先读这份） |
| `STATUS.md` | 当前进展、实测数字、未测项与阻塞 |
| `AGENTS.md`（本文件） | 结构速查与工作约定 |

文档之间冲突时：**先说事实，再改代码或文档**，不要默默绕过去。

## 核心数据模型（不得改动语义）

```
<out>/state/f0001/t000_000/s00000.pfm   # chunk 渲染结果（float32）
<out>/state/f0001/t000_000/s00000.json  # {spp, halo, x0, y0, w, h, wall_ms, seed, spec_hash}
```

状态用 PFM 而非 EXR：pbrt 默认 `savefp16=true`，EXR 是 half，累加会有精度损失且
无法做逐位一致测试；PFM 是 32-bit float。最终交付图再转 EXR/PNG。

- key 完全由编号决定 ⇒ 重复执行是覆盖，天然幂等，无需去重协议
- 恢复 = 扫描目录、与期望任务集合做差集
- 合并 = `Σ(spp_i · img_i) / Σspp_i`；PBRT 输出的是 chunk 内均值，按 spp 加权即等价于存 sum
- 累加一律用 float，禁止 8-bit 中间结果

## 实现要点（硬性）

- **任务按 s-major 枚举**（chunk 轮次在外层）。tile 在外层会让部分交付的图"一块清晰、其余空白"
- **每个 chunk 用不同 `--seed`**；同 seed 同 spp 会产生相同样本，合并等于白做
- **降噪只在合并后对全帧做一次**；chunk 阶段降噪会撕裂 tile 边界
- **halo 不裁剪**，重叠区正常累加（权重也累加），接缝自动消失；halo ≥ 重建滤波器半径，否则边缘变暗
- PBRT 命令行已够用，**不改 C++**：`--pixelbounds <x0,x1,y0,y1>`（整数像素边界，
  参数顺序是 `x0,x1,y0,y1`；比 `--cropwindow` 少一层 ceil）、`--seed <n>`、`--spp <n>`
- `--seed` 已核实会覆盖 sampler seed（`parameters.GetOneInt("seed", Options->seed)`）
- **E1 门禁**：tile 必须与全帧对应像素逐位相同。本机 pbrt-book（halton）已验证
  `max diff = 0`；**每换一个场景/sampler 都要重跑** `pytest -m pbrt
  tests/test_e1_tile_consistency.py`，不成立时先记录差值再讨论降级方案
- PFM 行序是自底向上，读写必须翻转一次，否则误差指标虚高

## 仓库结构

```
daqs/spec.py          任务规格 → 唯一确定的任务集合；s-major 枚举；内容 hash
daqs/paths.py         原子写（tmp→fsync→rename）、tmp 清理、run lock
daqs/state.py         StateStore：LocalStore / S3Store
daqs/backends.py      fake（确定性解析图）/ pbrt（--pixelbounds 子进程）
daqs/exr.py           PFM 读写、tonemap、PNG/可选 EXR
daqs/merge.py         加权合并、coverage、增量质量快照
daqs/run_local.py     入口：缺啥补啥 + 渲染 + 合并 + 快照
scripts/preemptor.py  合成抢占：进程组 SIGKILL，指数间隔，可复现
scripts/economics.py  闭式 k*、E(k)、盈亏平衡
scripts/measure.py    s / c / V / 吞吐
scripts/cloud.sh      ssh/rsync 封装（环境变量）
specs/                fake_smoke、pbrt_smoke、pbrt_book、pbrt_book_128spp、ganesha_bench
tests/                单元 + 属性 + 混沌恢复 + E1（需 pbrt）
docs/                 PBRT_SETUP / SYSTEM / MEASUREMENTS / CLOUD
results/demo/         最终演示图
```

```bash
python3 -m daqs.run_local --spec specs/fake_smoke.json        # 协议冒烟，无需 pbrt
python3 -m daqs.run_local --spec specs/pbrt_book.json         # 真渲染（需 pbrt + SCENE_ROOT）
python3 -m daqs.run_local --spec specs/pbrt_book.json --max-chunks 40   # 部分交付，退出码 2
python3 -m daqs.run_local --spec specs/pbrt_book.json --merge-only --snapshots 4
python3 scripts/preemptor.py --spec specs/fake_smoke.json --mttf 60 --max-kills 20
```

退出码：0 完整；2 部分；3 失败/状态损坏；4 spec 冲突或目录被锁。

## 交付验收

**指标和 JSON 不算完成，必须有能直接拿给人看的图。**

1. **成品图** —— 真实场景，≥1280×720，spp 到肉眼干净（可降噪）
2. **中断后一致的同一张图** —— 渲染中反复 `SIGKILL`，结果与不中断时一致（这是"可恢复"唯一有说服力的证据）
3. **增量质量序列** —— 从极低 spp 到最终 spp 的若干张，展示图随 chunk 累积变好

放 `results/demo/`，文件名带 chunk 数与 spp，便于直接放进报告。

## 研究边界（写论文时的红线）

- **不能主张"我们提出可恢复渲染 / 部分交付 / 增量质量"**：V-Ray 3.5（2017）已有 Resumable
  Rendering，官方用例就是 GCE 抢占式 VM 回收后续渲。已有工作还包括 Distributed FrameBuffer
  （EuroVis'19）、ANARI 自动切分（2026）、Young/Daly checkpoint 理论、SCR、Can't Be Late（NSDI'24）
- **贡献只有两条**：① 恢复粒度 vs 启动开销 vs 中断率的**闭式成本模型 + 实测验证**；② **实测参数 + 开源实现**
- 目标 workshop 级，不追顶刊
- 违规：做 temporal reuse（会让任务变 DAG，整个设计崩掉）、做 Web UI / 多机自动伸缩、
  在没测出 MTTF 与场景加载开销前写任何定量结论、编造价格 / MTTF / 基准值

成本模型形式（勿改符号）：

```
E(k) = (1−d)·(T + k·s) / [(1 − P_k)·T],    P_k = 1 − e^{−T/(k·mttf)}
```

存在内点最优 `k*`（U 形）。盈亏平衡的极简判据：`P_frame < d` 才值得用 spot。

## 约定

- 改动前先阅读 `document/PLAN.md` 与 `document/AGENT_PROMPT.md` 的相关章节
- 每完成一步，把**实测数字**写进 `STATUS.md`；测不到的量写"未测"
- 文档、注释用中文，与现有文档保持一致
- 代码风格随首个模块确定，之后保持一致
