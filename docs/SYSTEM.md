# 系统设计

## 1. 一句话

把一帧切成 `(frame, tile, sample-chunk)` 微任务，每个 chunk 独立落盘；
恢复 = 列目录补缺；合并 = 加权平均；任意时刻 `kill -9` 只丢当前 chunk。

## 2. 不变量

代码和测试必须同时守住这几条：

1. **key 由编号决定**：`f0001/t000_000/s00000.{pfm,json}`。重复执行覆盖，
   不需要去重协议、不需要协调者。
2. **无跨 chunk 状态**：不共享内存、不共享 RNG、不读别的 chunk 的结果。
3. **归一化只在合并时**：chunk 里存的是该 chunk 的样本均值。
4. **先图后 JSON**：`*.pfm` 写成功后才写同名 `*.json`；JSON 是提交标记。
   reader 只认"图 + JSON"成对存在，孤儿文件会被重渲覆盖。
5. **合并用 float64**：`out = Σ(spp·img) / Σspp`，导出才 tonemap。
6. **同 spec、同 seed、同二进制 ⇒ 逐位可复现**。

## 3. 任务枚举

**s-major**：chunk 轮次在外层；多帧时 frame 在中间，tile 在内层。

```
for s in 0..S-1:              # chunk round
    for frame in frames:      # 多帧：先让每帧都拿到这一轮
        for tile in tiles:    # 所有 tile
            task(frame, tile, s)
```

这样第一轮结束时就有一张"全覆盖但很噪"的图，而不是"几块清晰、其余全黑"。
`seed = seed_base + s * seed_stride`，同一轮所有 tile 共享 seed、不同轮不同
seed —— 同 tile 的不同 chunk 才会是独立样本。

## 4. 文件布局

```
runs/<name>/
  manifest.json                 # spec hash、栅格、pbrt commit、host
  .lock                         # pid + host，防两个 run 抢同一目录
  state/f0001/t000_000/s00000.pfm
  state/f0001/t000_000/s00000.json
  final/merged_spp0512_c01280.pfm|.png|.exr
  final/coverage.json
  incremental/spp0016_c00040.png ...
```

JSON 字段（必需）：

```json
{
  "frame": 1, "tile": [0, 0], "chunk": 0,
  "spp": 16, "halo": 2,
  "x0": 0, "y0": 0, "w": 164, "h": 148,
  "seed": 1, "wall_ms": 8421,
  "spec_hash": "…", "image": "s00000.pfm"
}
```

`x0/y0/w/h` 是**实际渲染边界**（已含 halo 并 clamp 到图像内），逻辑 tile
由 `tile` 和 spec 推出。

## 5. 为什么 chunk 状态用 PFM

pbrt 的 `RGBFilm` 默认 `savefp16=true`，写 EXR 是 half；累加几千个 chunk 会
引入不可控误差，且无法做逐位一致测试。PFM 是 32-bit float、pbrt 原生支持、
零第三方依赖。最终交付图再转 EXR/PNG。

这是对 `AGENT_PROMPT.md` 里 `.exr` 示例的有意偏离，原因写在
`docs/PBRT_SETUP.md` 和 `STATUS.md`。

## 6. 合并与 halo

```python
sum[y0:y0+h, x0:x0+w] += img * spp
weight[y0:y0+h, x0:x0+w] += spp
out = sum / weight
```

halo 区域不裁剪：一个像素被两个 tile 各贡献 `spp` 个样本时，权重自然变成
`2·spp`，结果仍是所有样本的均值，接缝消失。代价是 halo 边缘多渲一点。

**可加性已实测**（`results/additivity/`）：两个实例各交 128 spp，
合并输出与 `(A*128+B*128)/256` 逐元素完全相同；480×270 上噪声下降 1.413×
（理论 √2），RMSE 相对 4096 spp 参考下降 1.390×（理论 1.393）。
注意这是**估计量等价**，不是与单体 256 spp 逐位相同——两个 chunk 的 seed
不同、样本集合不同。

**多 session 可加性**：`merge_many([(spec, store), ...])` 允许把同一帧、不同 seed 的
独立 session 相加；兼容性只忽略 `name/seed/out/state`，其余（scene、分辨率、
tile、halo、每 chunk spp）必须一致。三测结果见 `results/validation/report.md`。

"名义 spp"取**已覆盖像素的最小权重**：完整一轮后每像素至少 `spp_chunk`，
所以完整帧报告 `spp_total`，部分帧报告已完成的整轮数，不会虚报质量。

## 7. 调度与并发

- 一个 chunk = 一次 pbrt 进程（`--nthreads` 由 spec 决定，默认 1）。
- `workers` 个线程各自跑子进程；总线程数不超过物理核。
- 每个 chunk 就是一次场景加载 + BVH 构建，这个开销 `s` 是成本模型的核心项，
  **不试图绕过**（绕过就违背模型）。
- 失败重试 3 次（同 seed，幂等），失败率超过 10% 或 3 个即中止。
- `SIGTERM`/`SIGINT` 会取消未开始的任务；`SIGKILL` 无需处理——原子写保证
  不会留下半张有效图。

## 8. 恢复语义

启动时：

1. 抢锁（stale pid 自动清理）；
2. 读 `manifest.json`，spec hash 不一致直接拒绝（`--force` 才会清空重来）；
3. 清理 `*.tmp.*`（被 kill 的写入残留）；
4. 枚举全部任务，列出缺少 `json` 或 `pfm` 的；
5. 只渲缺的；已完成的 chunk 不会重渲。

`--max-chunks N` 用于演示"部分交付"：提交 N 个后停止，仍然合并并输出当前
质量的图，退出码 2。

## 9. CLI

```bash
python3 -m daqs.run_local --spec specs/pbrt_book.json
python3 -m daqs.run_local --spec specs/pbrt_book.json --workers 8
python3 -m daqs.run_local --spec specs/pbrt_book.json --max-chunks 40
python3 -m daqs.run_local --spec specs/pbrt_book.json --merge-only --snapshots 4
python3 -m daqs.run_local --spec specs/pbrt_book.json --dry-run
```

| 退出码 | 含义 |
|---|---|
| 0 | 帧完整，coverage 100% |
| 2 | 提前停止 / 状态不完整，已合并现有部分 |
| 3 | 渲染失败超过阈值，或状态损坏 |
| 4 | spec/state 冲突、目录被锁 |

## 10. 状态存储

`state.kind` 支持 `local`（默认）和 `s3`（boto3）。key 布局一致。

**局限**：`local` 只验证"进程被杀"，不验证"整台机器被回收"——后者需要
S3 或网络盘。报告里必须写清楚用的是哪种。

## 11. 渲染实例与任务抢占

`run_local` 是批处理；真正的 farm worker 是 `daqs/instance.py`：

```bash
python3 -m daqs.instance --spec specs/pbrt_book_gpu.json --ttl 600
python3 -m daqs.instance --spec specs/pbrt_book_gpu.json --once
python3 -m daqs.instance --spec specs/pbrt_book_gpu.json --serve
```

每个实例：

1. 扫描状态，找出**未提交**的 chunk；
2. 用状态存储的条件写抢占任务：`.claims/<task>.json`，本地是 `O_EXCL`，
   S3 是 `If-None-Match: *`；同一 chunk 只会有一个赢家；
3. 渲染、原子提交，然后释放 claim；
4. 每 5 s 写一次心跳到 `<out>/instances/<id>.json`。

**kill 语义**：

- `SIGTERM`/`SIGINT`：不再抢新任务，当前 chunk 渲完并提交后退出（优雅）；
- `SIGKILL`：已提交 chunk 全部保留；当前 chunk 丢失；claim 留在磁盘上，
  别的实例发现 owner pid 已死（同机）或 TTL 到期（跨机）后接管重渲；
- 永远不存在"半张图被当成有效状态"：图先写临时文件，fsync、rename，
  再写 JSON commit marker；reader 只认成对文件。

**模拟多机**：一台机器上起多个实例时，用 `--machine-id sim-N` 让它们互相视为
不同主机，claim 的接管只能依赖 TTL（而不是本机 pid 检查）。每个实例的
`out` 目录独立，唯一共享的是 state bucket。`scripts/simulate_farm.py`
自动完成"起进程 → 杀一个 → 等租约 → 替补 → 合并 → 校验 sha"。

**2026-12-09 GPU 真机演示**：2 个实例同时跑 64 chunks 的 512 spp 帧，
第 12 s `SIGKILL` 其中一个（已提交 4 chunks），另一个实例接管其余 60 个 chunk
并在 141.6 s 完成；第三个实例找不到工作，渲染 0；最终合并 sha256
`4449a573…` 与干净运行完全一致，`.claims/` 残留 0。

> 细粒度是"损失上界"的旋钮：chunk 越小，`SIGKILL` 损失越小，但每次启动
> 开销越高。GPU 上这个取舍尤其尖锐（见下一节）。

## 12. GPU 路径

`spec.render.extra_args` 里加 `"--gpu"` 就切换后端，任务模型、状态布局、恢复、
合并全部不变：

```json
"render": {"binary": "pbrt", "nthreads": 1, "timeout_s": 900, "extra_args": ["--gpu"]}
```

实测（RTX 4090，pbrt GPU 版）：

- 一次 `--gpu` 调用约 **2.1 s** 启动（OptiX 模块加载 + 场景上传），
  这部分和 `spp` 无关；
- 一个进程约占 **1.8 GiB** 显存；24 GiB 卡上 4 个 worker 安全；
- 64-chunk 的 512 spp 帧：59 s，GPU 平均 35%；整帧一次调用：8.4 s，平均 79%。

**不要在同一帧里混 CPU chunk 和 GPU chunk**：浮点结果不同，会破坏逐位复现。
换后端就开新 out 目录、整帧重渲。

GPU 上粒度成本比 CPU 更陡：`s` 更大、`c` 更小，最优 `k` 会明显偏小。演示时
用整帧或大 tile 出图，细粒度版本作为"部分交付/中断恢复"的演示。

## 13. 与成本模型的接口

- `s`：每次 pbrt 启动到出第一块图的时间（`measure.py load` 的截距）。
- `T`：整帧干净渲染时间。
- `R(k) = wall_with_kills / wall_clean`：`preemptor.py` 在同一台机器上测。
- `E(k) = (1-d)·R(k)`；spot 划算 iff `R(k) < 1/(1-d)`。
  闭式 `k*` 见 `scripts/economics.py` 顶部推导。
