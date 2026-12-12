# STATUS

更新于 2026-12-09（Asia/Shanghai）。每个数字都要能追到命令或日志；测不到写"未测"。

## 一句话

**GPU 路线已打通**：用 CUDA 13.2 + GitHub 上的 OptiX 8.0 头文件编出 pbrt GPU 版，
`--gpu` 实渲成功；GPU 上 tile 与全帧逐位一致、3 次 `SIGKILL` 后 sha256 一致，
并产出了 1920×1080 / 512 spp 的成品图。

最重要的实测结论：**GPU 上每次进程启动约 2.1 s，细粒度（64 chunks）比整帧慢 7 倍**
（59 s vs 8.4 s）。细粒度在 GPU 上不是免费的，这正好是成本模型要量化的部分。

## 已完成

| 项 | 证据 |
|---|---|
| spec → 唯一任务集合（s-major、seed、内容 hash） | `daqs/spec.py`，`tests/test_spec.py` |
| 原子写 + 先图后 JSON 的提交标记 | `daqs/paths.py`，`tests/test_paths.py` |
| fake / pbrt 后端（`--pixelbounds`、cwd、超时、重试、尺寸校验） | `daqs/backends.py`，`tests/test_pbrt_backend.py` |
| 合并 `Σ(spp·img)/Σspp`、halo 重叠、coverage、名义 spp | `daqs/merge.py`，`tests/test_merge.py` |
| **GPU 构建**（CUDA 13.2 + OptiX 8.0 headers + sm_89） | `/root/pbrt-v4/build-gpu/pbrt`，commit `20e41fd` |
| **E1：GPU tile 与参考 crop 逐位一致** | `max diff = 0`，32 spp，同一 seed 可复现 |
| **GPU 真实 `SIGKILL` 恢复** | 3 次 kill，最终 sha256 与干净运行相同 |
| **GPU 512 spp 成品图** | `results/demo/final_gpu_tiled_*.png`、`final_gpu_whole_*.png` |
| 增量质量序列（GPU） | 128→256→384→512 spp，PSNR 45.3→49.8→54.7 dB |
| CPU 基线（保留对照） | 本机 + 目标机都跑通，见下 |
| **长驻渲染实例**（claim 抢占、心跳、SIGTERM 优雅退出、S3 条件写） | `daqs/instance.py`，`tests/test_instance.py` |
| **真机杀实例演示** | 2 实例跑 64 chunks；SIGKILL 一个后另一个补完；sha 与干净运行相同 |
| **可加性验证 128+128=256** | 两独立实例各交 128 spp；合并精确等于加权和，spp=256，噪声 ↓1.41×，见 `results/additivity/` |
| 合成抢占器、成本模型、测量脚本 | `scripts/{preemptor,economics,measure}.py` + 测试 |
| 云端脚本（probe/bootstrap/scene/cloud，支持密钥） | `scripts/*.sh`，已在目标机执行 |

## 目标机（2026-12-09）

- 主机 `cpod-1yo9rvdzbuh8`，Docker，Ubuntu 22.04.5，kernel 6.12。
- **14 vCPU**（AMD EPYC 7542，容器限制）、**32 GiB** 内存、**49 GiB** 磁盘。
- GPU 是 **RTX 4090 24 GiB**（compute 8.9，driver 610.57.04），**不是 5090**。
- CUDA 13.2（`/usr/local/cuda`），OptiX 8.0 头文件来自
  [NVIDIA/optix-sdk](https://github.com/NVIDIA/optix-sdk)（无需登录；pbrt 只用到
  `include/`，运行时由驱动的 `libnvoptix.so.1` 提供）。
- 非抢占式实例 ⇒ 真实 MTTF 不可测，成本实验只能用合成 `mttf` 并标注。

## 实测数字（GPU，RTX 4090）

| 指标 | 值 | 方法 |
|---|---|---|
| 启动开销 `s` | **2.115 s** | `measure.py load`，484×274 tile，16→128 spp，R²=0.971 |
| 单样本成本 `c` | **1.6 ms/spp** | 同上（GPU 吞吐 ≈ 82 M samples/s） |
| 细粒度 512 spp | **59 s**，64 chunks（480×270 tile × 4 轮），GPU avg 35% / max 100% | `runs/pbrt_book_gpu` |
| 整帧 512 spp | **8.4 s**，1 次调用，GPU avg 79% / max 100% | `pbrt --gpu` 直接渲 |
| E1 | max diff = 0；同 seed 逐字节复现 | GPU 512×288 参考 vs 128×72 tile |
| kill 恢复 | 3 kills 后 sha256 相同 | `preemptor.py --mttf 5`，64 chunks |

**结论**：`s=2.1 s` 下，一个 64-chunk 的 512 spp 帧有约 34 s 花在进程启动上
（64×2.1/4 workers），GPU 大部分时间在等初始化。整帧一次调用快 7 倍。
成本模型给出的 `k*` 会很小；细粒度只在 `mttf` 很短、且能接受频繁重渲时才划算。

### GPU 粒度扫描（同一帧 512 spp，总体工作量不变）

| chunks k | 墙钟 | 说明 |
|---|---|---|
| 1（整帧） | **10.46 s** | run_local 端到端（直接 pbrt 8.4 s） |
| 4（960×540） | 13.33 s | 4 进程并行 |
| 16（480×270） | 31.92 s | 16 进程 / 4 workers |
| 32（480×270 ×2） | 40.85 s | |
| 64（480×270 ×4） | 59.0 s | 之前那次 |

**干净渲染下墙钟随 k 单调上升**。GPU 上 `s` 远大于单个 chunk 的渲染时间，
U 形的左半支（细粒度减少中断损失）要等到 `mttf ≲ 2 s` 才可能出现；真实 spot
的 MTTF 是分钟级，所以 GPU 农场的实用结论是"大 chunk/整帧，别切碎"。

## 实测数字（CPU 基线，对照用）

| 指标 | 目标机 | 本机 M5 |
|---|---|---|
| `s` | 0.544 s（164×94，nthreads=4，R²=0.999） | ≈0.171 s |
| `c` | 16.6 ms/spp | ≈33.6 ms/spp |
| 512 spp 全帧 | 未跑完（被 GPU 路线取代，state 可续） | 128 spp / 429 s（768 chunks） |
| 8 spp 全帧 | 28.2 s @12 workers | 33.7 s @8 workers |

> `pbrt-book` 场景声明的是 `Sampler "halton"`，不是 ZSobol；CPU/GPU 的 E1 都逐位
> 一致。换场景仍需重跑 E1，不能外推。

## 云端部署（2026-12-11）

- 目标机仍是 `cpod-1yo9rvdzbuh8`（RTX 4090 / 14 vCPU / 32 GiB），
  GPU 版 pbrt 与 pbrt-book 场景都在。
- 一键部署脚本 `scripts/deploy_cloud.sh`：rsync → 补 pytest → 查场景/GPU pbrt
  → 全量测试 → GPU E1。
- 云端验收：**58 passed / 2 skipped**；**GPU E1 2 passed**（tile 逐位一致）。
- 4 个长驻实例并发跑 512 spp / 64 chunks：分工 **16/15/16/17**，
  合并 sha256 `4449a573…` 与单进程干净运行相同，`.claims/` 残留 0。
  心跳与日志在 `results/cloud/`。

> 目前是**单机多实例**。跨机需要共享状态（S3 桶或 NFS）——
> `S3Store` 已实现条件写 claim，只差 bucket/凭据。

## 单机多进程模拟多机（2026-12-11）

- 每个 worker 独立 `out`，只共享 `bucket`（状态与 claim）；`--machine-id sim-N`
  让 claim 接管依赖 TTL，而不是同机 pid 检查。
- `scripts/simulate_farm.py` 自动完成：起 4 个进程 → 第 12 s kill sim-0 →
  等 10 s 租约 → 替补 → 合并 → 校验。
- 结果：sim-1/2/3 各渲 20/20/21 chunks，64 chunks 全覆盖；
  sha256 `4449a573…` 与干净运行完全一致；`min_weight=512`，holes=0。
- 证据：`results/cloud/simulated_farm/`。

## 三次验证实验（2026-12-11）

完整报告：`results/validation/report.md`；产物在 `results/validation/`。

| 验证 | 结果 |
|---|---|
| **可分** | 5 次随机 kill；已提交 chunk 不丢；快照覆盖率 25.1%→56.4%→93.8%→100%；最终 128 chunks / 4096 spp，PSNR8 48.28 dB |
| **整帧 chunk（随时看全貌）** | 2048² 整帧 × 16 个 256 spp chunk；4 次 kill 的快照 spp=256/256/512/768，**每次 coverage 都 100%**；最终 4096 spp |
| **可加** | 8 个 512 spp chunk 累加：512→1024→2048→4096 spp 的 PSNR8 为 43.25→45.35→47.02→48.28 dB；MAE 0.890→0.423 |
| **可恢复** | 4 个随机终止 session（1–2 chunks）；恢复 s0 到 4096 spp = 48.28 dB；其余三份 1024 spp 相加 = 3072 spp / 47.86 dB；再加恢复后的 s0 = 7168 spp / 49.00 dB |

- 新增 `merge_many`：只有 seed/输出位置不同的 session 才能相加，场景/分辨率/tile/halo/每 chunk spp 必须一致。
- 总耗时 723 s（GPU 4090）。
- 质量指标以固定曝光 tonemap 后的 PSNR8 为准；线性 PSNR 偏低是因为月亮高亮像素主导 RMSE。

## 工业场景 bistro 验证（2026-12-12）

- 场景：Amazon Lumberyard Bistro `bistro_vespa`，1.2 GB（292 MB 几何 + 853 MB 纹理），
  1920×1080，ZSobol。
- 三测：整帧 8 chunks × 32 spp = 256 spp，参考 1024 spp；总耗时 460 s。
  - 可分：快照 32/64/128/160/256 spp 全部 100% 覆盖，PSNR8 20.49→22.58→24.80→25.50→27.04 dB；
  - 可加：32→256 spp 同样曲线，每翻倍 +2.1~2.2 dB；
  - 可恢复：四份 32 spp 残片，恢复一份到 256 spp = 27.04 dB；其余三份相加到 96 spp = 23.87 dB。
- 工业主结果：bistro_vespa 4K（3840×2160）/ 24576 spp，GPU 墙钟 **1769 s（29.5 分钟）**。
- 关键教训：bistro 单 chunk 用 `nthreads=1` 时场景加载 75 s；`nthreads=8` 后三测总耗时
  从 >30 min 降到 460 s。重场景的 `s` 对线程数很敏感。
- 报告：`results/validation_bistro/report.md`。

## 最终报告与补测（2026-12-12）

- 报告：`report/main.pdf`（5 页，A4，英文），源码 `report/main.tex`，图由
  `report/make_figures.py` 从 JSON/PNG 生成；数字审计见 `report/NUMBERS.md`。
- 同一天、同一台 4090 补测：
  - 干净粒度扫描（4 workers，512 spp/帧）：
    **10.54 / 13.57 / 32.88 / 40.96 / 59.39 s**（k=1/4/16/32/64），
    启动占比 20/16/26/41/57%——复现旧值，报告用这一组。
  - bistro_vespa 启动开销：**s = 15.53 s**，c = 27.2 ms/spp，R²=0.986
    （1920×1080，spp 16/64/128/256，nthreads=8）。
- 报告主线（系统实现/评测，不是预测模型）：Monte Carlo 采样可加 →
  微任务 + 原子提交 + 加权合并 + 去中心 claim → 渐进交付、SIGKILL 恢复、
  4 实例/模拟多机、多 session 合并。粒度扫描只作为“chunk 大小 vs 启动开销”
  的实测 trade-off，报告里明确写的是 *not a predictive model*。
- 仍然未测：真实抢占/MTTF（实例非抢占，kill 为合成）、跨机吞吐与逐位一致、
  S3 提交延迟。

## 100 帧序列调度（2026-12-12）

- 资产：`sportscar-sky` 工业汽车场景，生成 **100 帧 dolly 序列**，480×270。
- spec 支持 `"frames": {"start":0,"end":99}` + 场景 pattern；任务顺序 chunk→frame→tile，
  实例的 claim 跨帧工作，不需要额外调度器。
- 每帧 4 chunks × 8 spp = 32 spp；GT 48 spp；最终帧用 OIDN 降噪。
- 可分：2 次随机 kill，**每次 100 帧都有完整画面**（24/32 spp）；最终 PSNR8 28.23 dB。
- 可加：8/16/24/32 spp → 22.88 / 26.27 / 27.25 / **28.23 dB**。
- 可恢复：三份残片 24.38/25.44/25.84 dB；恢复一份到 32 spp = **27.81 dB**；
  两份残片相加到 40 spp = **27.92 dB**。
- 总耗时 2184 s（36.4 分钟，含 GT/OIDN）；产物 `results/validation_sequence/`
  （含 100 帧视频 `sportscar_100f_32spp.mp4`）。

## 关键决定

1. **GPU 是主线**：spec 的 `render.extra_args` 带 `--gpu`，backend 无需改动；
   任务粒度、合并、恢复语义完全不变。
2. **状态格式 PFM**：pbrt 默认 EXR 是 half，累加会丢精度且无法逐位测试。
3. **用 `--pixelbounds`**：整数边界、无 ceil 误差。
4. **halo 默认 2**，合并按权重归一；GPU/CPU 的 E1 都已验证逐位一致。
5. **一致性实验固定同一台机器、同一二进制**：不承诺跨机器逐位一致。
6. **CPU 与 GPU 的 chunk 不能混**：浮点结果不同，会破坏逐位复现；换后端要新 run。

## 阻塞 / 需要输入

- **S3/OSS 桶**（可选）：验证"整机被回收"需要对象存储；现在只验证了进程级 kill。
- **是否要真·多机 GPU 农场**：目前是单卡 4090，多 worker 会互相抢一张卡；
  真正的 farm 需要多实例，成本模型才有多机意义。
- **降噪**：目标机没有 `oidnDenoise`；512 spp 已基本干净，若要多快好省可装 OIDN。

## 下一步

1. **`R(k)` GPU 扫描**：整帧（k=1）、2/4/8/16/64 chunks，在合成
   `mttf ∈ {10,30,60}s` 下跑 preemptor，对比 `economics.py` 的 `k*`。
2. 用整帧 GPU 出最终成品图（8.4 s/帧），细粒度版本作为"部分交付"演示。
3. 若要多机：再开 1–2 个 GPU 实例，验证同一 S3 桶下的并发 worker（代码已支持）。
4. 把 `bootstrap_box.sh` 的 GPU 路径固化（自动拉 optix-sdk），补 `docs/PBRT_SETUP.md`。
5. 更新报告素材：GPU vs CPU 的 `s`、U 形曲线、整帧 vs 细粒度 7× 差距。
