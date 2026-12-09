# 实测参数

> 规则：每个数字都要有采集命令、样本数和机器环境；测不到的写"未测"，
> 不估算、不引用厂商宣传值当实测值。

## 当前状态

| 参数 | 符号 | 值 | 方法 | 状态 |
|---|---|---|---|---|
| 场景加载 + BVH 构建 | `s` | 未测 | `scripts/measure.py load` 线性拟合截距 | 待云端 |
| 单样本渲染成本 | `c` | 未测 | 同上，斜率 | 待云端 |
| 单 chunk 提交开销 | `V` | 未测 | `scripts/measure.py commit`（本地盘） | 待云端 |
| 吞吐 vs workers | — | 未测 | `scripts/measure.py throughput` | 待云端 |
| 场景常驻内存 | RSS | 未测 | `ps`/`/proc` 峰值 | 待云端 |
| 池的真实 MTTF | `mttf` | 未测 | 合成抢占用设定值；真实中断需观测日志 | 见下 |
| 中断恢复开销 | `R(k)` | 未测 | `scripts/preemptor.py` 对照组 | 待云端 |

**环境（填写模板）**

```
host:            <hostname>
CPU:             <model, nproc>
RAM:             <GiB>
GPU / driver:    <nvidia-smi>
pbrt commit:     <git rev-parse --short HEAD>
pbrt build:      CPU | GPU (CUDA x.y, OptiX z)
scene:           <pbrt-book / ganesha / ...>
date:            <YYYY-MM-DD>
```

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
