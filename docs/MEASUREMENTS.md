# 实测参数

> 规则：每个数字都要有采集命令、样本数和机器环境；测不到的写"未测"，
> 不估算、不引用厂商宣传值当实测值。

## 当前状态（GPU 主线）

目标机 RTX 4090，pbrt `--gpu`，见下方环境。

| 参数 | 符号 | 值 | 方法 | 状态 |
|---|---|---|---|---|
| GPU 每次调用启动 | `s_gpu` | **2.115 s** | `measure.py load`，484×274 tile，16→128 spp，R²=0.971 | 已测 |
| GPU 单样本成本 | `c_gpu` | **1.6 ms/spp** | 同上（≈82 M samples/s） | 已测 |
| GPU 细粒度 512 spp | — | **59 s**，64 chunks，GPU avg 35% / max 100% | `runs/pbrt_book_gpu` | 已测 |
| GPU 整帧 512 spp | — | **8.4 s**，1 次调用，GPU avg 79% / max 100% | `pbrt --gpu` 直接渲 | 已测 |
| GPU E1 | — | max diff = 0；同 seed 逐字节复现 | 512×288 参考 vs 128×72 tile | 已测 |
| GPU kill 恢复 | — | 3 kills 后 sha256 相同 | `preemptor.py --mttf 5` | 已测 |
| GPU 粒度扫描 | `k` | 1:10.46s / 4:13.33s / 16:31.92s / 32:40.85s / 64:59.0s | 同一帧 512 spp，换 tile/轮次 | 已测 |
| 场景常驻内存 | RSS | 未测 | `ps`/`/proc` 峰值 | 待测 |
| 池的真实 MTTF | `mttf` | 未测（实例非抢占） | 只能合成；报告标 `synthetic` | 见下 |
| 中断恢复开销 | `R(k)` | 未测 | `scripts/preemptor.py` 对照组 | 待测 |

**环境（目标机，2026-12-09 接入）**

```
host:            cpod-1yo9rvdzbuh8.podtcp.compshare.cn (Docker, Ubuntu 22.04.5)
CPU:             AMD EPYC 7542, 14 vCPU (容器限制), 3.4 GHz
RAM:             32 GiB
GPU / driver:    RTX 4090 24 GiB, driver 610.57.04, compute 8.9
                 （注意：实际不是 5090）
CUDA:            13.2 (/usr/local/cuda)
OptiX:           8.0 headers from github.com/NVIDIA/optix-sdk
pbrt commit:     20e41fd
pbrt build:      CPU (/root/pbrt-v4/build) + GPU (/root/pbrt-v4/build-gpu, sm_89)
scene:           pbrt-book
date:            2026-12-09
```

实例类型：**非抢占式**（按量），因此真实 MTTF 不可测；成本实验里的 mttf
必须标 `synthetic`，报告不能声称测到了真实中断率。

## CPU 基线（对照，不用于 GPU 农场结论）

| 参数 | 值 | 方法 |
|---|---|---|
| `s_cpu` | 0.544 s | `measure.py load`，164×94 tile，nthreads=4，R²=0.999 |
| `c_cpu` | 16.6 ms/spp | 同上 |
| `V` | 1.34 ms（181 KiB，overlay 盘，p95 1.82 ms） | `measure.py commit` |
| 吞吐 | 4w 59.4 s / 8w 33.7 s / 12w 28.2 s（96 chunks，8 spp） | `measure.py throughput` |

GPU 的 `s` 是 CPU 的约 4 倍，`c` 是 CPU 的约 1/10：**GPU 越快，越要把
启动开销摊薄**。这就是整帧比 64-chunk 快 7 倍的原因。

## 1. 启动开销 `s` 与单样本成本 `c`

一次 chunk 的墙钟 ≈ `s + c · spp`。用同一 tile、同一 seed，改变 spp 至少 4 个点，
每个点重复 3 次，线性拟合。

```bash
python3 scripts/measure.py load --spec specs/pbrt_book.json \
  --spp 1 2 4 8 --repeat 3
```

输出 `results/measurements/load-<name>.json`：`startup_s`、`per_spp_s`、`r2`。
`s` 包含进程启动、场景解析、纹理加载、BVH 构建，正是成本模型每 chunk 收一次的项。

注意：`fake` 后端的数字没有意义（它不加载场景、spp 也不影响耗时），
只能用 `pbrt` 后端测。

## 2. 提交开销 `V`

```bash
python3 scripts/measure.py commit --spec specs/pbrt_book.json --n 50
```

本地盘测的是 `write + fsync + rename`；如果用 S3，`V` 是网络 RT，必须单独测
（`state.kind = "s3"`，同样的 chunk 大小，50 次 PUT 取中位数）。
报告里注明是本地盘还是对象存储。

## 3. 吞吐

```bash
python3 scripts/measure.py throughput --spec specs/pbrt_book.json \
  --workers 1 2 4 8 16
```

会每档 `--force` 重渲一整帧，耗时较长。记录 wall、chunk/s、峰值 RSS，
并标注是否达到内存上限。

## 4. 中断恢复开销 `R(k)`（模型验证的核心）

`R(k) = 有抢占的墙钟 / 无抢占的墙钟`，同一台机器、同一 spec、同一 workers。

```bash
# 干净基线
python3 scripts/preemptor.py --spec specs/pbrt_book.json --no-kill --workers 8 \
  --log runs/preemptions/book-clean.jsonl

# 合成抢占（mttf 单位秒）
python3 scripts/preemptor.py --spec specs/pbrt_book.json --mttf 120 --max-kills 50 \
  --workers 8 --log runs/preemptions/book-mttf120.jsonl
```

对 `k ∈ {1, 4, 16, 64}` 各重复 3 次（改变 `sampling.spp_chunk` 与
`chunks_per_tile`，保持总 spp 不变），得到 `R(k)` 曲线；与
`scripts/economics.py` 的模型预测对比，记录相对误差。

**诚实性要求**：

- 合成抢占的 `mttf` 是设定值，必须标 `source: synthetic`；
- 如果真实实例从未被回收，MTTF 只能写"未观测到中断，累计 N 小时"，
  不能从厂商文案里抄一个数当实测；
- 真实中断的观测方式：`scripts/preemptor.py` 只用于本机；整机回收需要在
  盒子上跑心跳脚本，记录 `boot_id` 变化或时间缺口。

## 5. 结果存放

- 原始日志：`runs/preemptions/*.jsonl`
- 汇总：`results/measurements/*.json`
- 图表：`results/model/`
- 报告表格直接从这些 JSON 生成，不手抄。
