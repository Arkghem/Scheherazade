# Agent 提示词：项目 **Scheherazade**

> 把下面全文粘给任意 coding agent，并确保它能访问这个仓库。

---

你来接手一个研究工程项目，代号 **Scheherazade**。

**这个名字就是它的工作原理**：《一千零一夜》里，山鲁佐德靠"每晚讲一个故事"活下来——她不需要一次讲完，只需**每讲一段都是完整交付，随时被打断也接得上**。
这套渲染系统一样：一帧不需要一口气渲完，**每提交一个 chunk 就是一个完整的交付点**，进程被杀死也只是少讲了一小段。

**先读完，再动手。** 这里标"已核实"的结论不要再重新论证。

## 角色

你同时懂图形学（路径追踪、采样器、降噪器）和云系统（对象存储、抢占式实例、成本模型）。
你的任务不是发明新机制，而是**把一件事做对、测准、并交出一个能看的渲染结果**。

## 要做的东西

项目名 **Scheherazade**：在可抢占 GPU 上做渲染农场。把一帧拆成 `(frame, tile, sample-chunk)` 微任务：

```
<out>/state/f0001/t000_000/s00000.pfm   # 该 chunk 的渲染结果（float32）
<out>/state/f0001/t000_000/s00000.json  # {spp, halo, x0, y0, w, h, wall_ms, seed, spec_hash}
```

> 状态用 PFM 而非 EXR：pbrt 默认 `savefp16=true`，EXR 是 half，累加会丢精度，
> 也无法做逐位一致测试；PFM 是 32-bit float。

key 由编号确定 ⇒ 重复执行是覆盖（幂等）；恢复 = 列目录补缺；
合并 = `Σ(spp_i · img_i) / Σspp_i`。

**必须同时成立三个性质**：细粒度可累加、可恢复、分布式
（chunk 之间无依赖、无共享内存、无 RNG 状态）。

## 两个重点，别搞错它们的分量

### 重点一：成本模型是这个项目最重要的产出

抢占式渲染农场的经济性不取决于折扣，**取决于粒度**。整帧语义下：

```
E = (1−d)·(T + s) / [(1 − P)·T],    P = 1 − e^{−T/mttf}
```

盈亏平衡极简：**`P_frame < d` 才值得用 spot**。`d=70%` 时，30 分钟的长帧在 MTTF=10 min
的池上成本是 on-demand 的 **6 倍**，60 分钟是 **122 倍**。

切细也不是免费的，粒度成本

```
E(k) = (1−d)·(T + k·s) / [(1−P_k)·T],   P_k = 1 − e^{−T/(k·mttf)}
```

有**内点最优 `k*`**（U 形）：任务切太碎，每次都要重付场景加载和 BVH，反而更贵。

工业界只知道这条曲线存在（Chaos 官方原话"建议别切到 30 秒"），**没有公开模型**。
把 `k*`、盈亏平衡条件、启动开销墙算清楚并实测，是这件事唯一非工程的贡献。

### 重点二：可恢复实现是地基

上面的账全部建立在"中断只损失一个 chunk"上。**实现扛不住任意时刻的 `SIGKILL`，账就是空的。**

PBRT 有一个 Blender 给不了的保证：`ZSobolSampler` 用绝对像素坐标做 hash，
所以 `--cropwindow` 裁出来渲的像素，与整帧渲染同 seed/spp 下的对应像素**样本完全相同**。
tile 切分是逐位正确的。命令行已确认够用，**不用改 C++**：

```
--cropwindow <x0,x1,y0,y1>   归一化 [0,1]^2
--seed <n>                   ZSobol 的 seed 参与 Hash(dimension, seed)
--spp <n>                    覆盖场景里的 pixelsamples
```

## 最终交付：真正能看的渲染结果

**指标和 JSON 不算完成。必须渲染出能直接拿给人看的图。**

1. **成品图** —— 真实场景，≥1280×720，spp 到肉眼干净（可用降噪）
2. **中断后一致的同一张图** —— 渲染中反复杀进程，最终结果与不中断时一致
3. **增量质量序列** —— 从很低的 spp 到最终 spp 的若干张，展示图随 chunk 累积变好

放 `results/demo/`，文件名带 chunk 数与 spp，便于直接放进报告。

## 已核实的背景事实（写作时必须引用）

1. **V-Ray 3.5（2017）已有 Resumable Rendering**：bucket 写 `.vrimg`、progressive 写 `.vrprog`，
   官方博客明确写的用例就是 **GCE 抢占式 VM 被回收后新 VM 续渲**，还提到"每帧渲 5 分钟再续、逐步变好"。
   ⇒ **绝不能主张"我们提出可恢复渲染 / 部分交付 / 增量质量"。**
2. 分布式 tile 合成（Distributed FrameBuffer, EuroVis'19）、自动数据并行切分（ANARI, 2026）、
   checkpoint 间隔理论（Young/Daly）、多级持久化（SCR）、deadline+spot（Can't Be Late, NSDI'24）都已有。
3. PBRT 输出的是"该 chunk 内 spp 个样本的均值"⇒ 按 spp 加权平均即可，
   **等价于**"存 sum 再除"。（不要写"必须存 sum"，那是错的。）

所以贡献只有两条：**闭式粒度成本模型 + 实测验证**，以及**实测参数 + 开源实现**。

## 代码现状

协议层已实现并用真 pbrt 在本机验证（E1、SIGKILL 恢复、部分续跑）；
云端 5090 目标机尚未接入。

```
daqs/spec.py        任务规格 → 唯一确定的任务集合（s-major、seed、内容 hash）
daqs/paths.py       原子写、tmp 清理、run lock
daqs/state.py       LocalStore / S3Store
daqs/backends.py    fake（无需 pbrt）/ pbrt（--pixelbounds 子进程）
daqs/exr.py         PFM 读写、tonemap、PNG/可选 EXR
daqs/merge.py       加权合并 + coverage + 增量快照
daqs/run_local.py   批处理入口：缺啥补啥 + 合并
daqs/instance.py    长驻渲染实例：claim 抢占、心跳、SIGTERM 优雅退出
specs/fake_smoke.json    协议冒烟（无需 pbrt）
specs/pbrt_book.json     真实场景配置
specs/ganesha_bench.json 场景加载开销测量
scripts/preemptor.py     合成抢占器（进程组 SIGKILL）
scripts/economics.py     粒度成本模型（闭式 k*）
scripts/measure.py       s / c / V / 吞吐
scripts/cloud.sh         ssh/rsync 封装
tests/                   单元 + 混沌恢复 + E1
docs/                    PBRT_SETUP / SYSTEM / MEASUREMENTS / CLOUD
```

```bash
python3 -m daqs.run_local --spec specs/fake_smoke.json    # 协议冒烟，无需 pbrt
python3 -m daqs.run_local --spec specs/pbrt_book.json     # 真渲染（需 pbrt 与 SCENE_ROOT）
python3 -m daqs.run_local --spec specs/pbrt_book.json --max-chunks 40   # 部分交付
python3 -m daqs.instance --spec specs/pbrt_book_gpu.json --ttl 600     # 长驻 worker
```

进展、实测数字和未测项见仓库根目录 `STATUS.md`。

## 实现建议（强烈建议，不是教条）

- **任务按 s-major 枚举**（chunk 轮次在外层）。写成 tile 在外层，部分交付的图会是"一块清晰、其余空白"。
- **每个 chunk 用不同 `--seed`**。同 seed 同 spp 会产生完全相同的样本，合并等于白做。
- **降噪只在合并后做一次**。chunk 阶段降噪会在 tile 边界出问题。
- **halo 不裁剪**，重叠区正常累加（权重也累加），接缝自动消失。
- **合并用 float**，别用 8-bit。
- `--cropwindow` 的参数顺序是 `x0,x1,y0,y1`。
- PFM 的读写注意行序一致；不一致会让误差指标虚高。
- halo 要 ≥ 重建滤波器半径，否则 tile 边缘会变暗。

## 绝对不要做

- ❌ 声称"我们提出可恢复渲染 / 部分交付 / 增量质量"——V-Ray 2017 已有
- ❌ 追顶刊——时间尺度不现实，目标是 workshop 级
- ❌ 做 temporal reuse（会让任务变成 DAG，整个设计崩掉）
- ❌ 做 Web UI / 多机自动伸缩
- ❌ 在没测出 MTTF 和场景加载开销之前写任何定量结论
- ❌ 编造价格、MTTF、基准值；测不到就写"未测"

## 输出要求

- 每完成一步，把实测数字写进 `STATUS.md`
- 遇到与本文档冲突的事实时，先说事实，再改代码，不要默默绕过去
- **最终必须有一个能看的渲染结果，而不只是一堆指标**

现在开始。
