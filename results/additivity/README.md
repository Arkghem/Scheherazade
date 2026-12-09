# 可加性验证：128 spp + 128 spp = 256 spp

目标：验证两个**独立渲染实例**各交一个 128 spp chunk 后，加权合并得到
256 spp 的结果——这是分布式渲染的基础。

场景 `pbrt-book`，GPU（RTX 4090，pbrt `--gpu`），两个实例各抢一个 chunk：

```
实例 A: seed=1,    128 spp  ->  f0001/t000_000/s00000.pfm
实例 B: seed=1001, 128 spp  ->  f0001/t000_000/s00001.pfm
merge:  (A*128 + B*128) / 256
```

## 1. 算术可加性（精确）

对 480×270 与 1920×1080 两种 tile 都检查：

```
max | (A*128 + B*128)/256 - merged | = 0.000e+00
```

合并输出与按 spp 加权的浮点运算**逐元素完全相同**；合并后的
`coverage.json` 报告 `spp=256`、`min_weight=max_weight=256`、`holes=0`。

## 2. 统计等价性（480×270，GT=4096 spp）

| 图像 | RMSE vs GT | 高频噪声 |
|---|---|---|
| A（128 spp, seed 1） | 0.01782 | 0.01936 |
| B（128 spp, seed 1001） | 0.01801 | 0.01956 |
| **merged（256 spp）** | **0.01282** | **0.01370** |
| 单体 256 spp（seed 1） | 0.01280 | 0.01387 |
| GT（4096 spp） | 0 | 0.00312 |

- 噪声下降 **1.413×**（理论 √2 = 1.414）；
- RMSE 下降 **1.390×**（考虑 GT 自身噪声，理论
  `sqrt((1/128+1/4096)/(1/256+1/4096)) = 1.393`，吻合）；
- merged 与单体 256 spp 的互差 RMSE 0.0131，两者对 GT 的误差几乎相同
  （0.01282 vs 0.01280）⇒ 它们是两个独立的 256 spp 估计，**统计等价，但不逐位相等**。

## 3. 全帧复核（1920×1080，GT=512 spp）

| 图像 | RMSE vs GT | 高频噪声 |
|---|---|---|
| A（128） | 0.03129 | 0.04530 |
| B（128） | 0.03956 | 0.04491 |
| merged（256） | 0.02481 | 0.03540 |
| GT（512） | 0 | 0.02854 |

RMSE 比 1.261，与考虑 GT 噪声的理论值
`sqrt((1/128+1/512)/(1/256+1/512)) = 1.291` 一致。
对比图：`compare_full.png`（左上 A，右上 B，左下 merged，右下 GT，中心裁剪）。

## 4. 结论

- **加权是精确的**：合并就是一个 float64 的 `Σ(spp·img)/Σspp`。
- **质量是等价的**：128+128 的误差与单体 256 spp 同级，噪声按 √2 下降。
- **不是逐位复制**：两个 chunk 用不同 seed，样本集合不同；要逐位相等，
  需要渲染器支持"sample offset"（pbrt CLI 不提供），这不是合并层能补的。
- **分布式成立**：两个实例可以分别提交、任意顺序合并，不需要协调者。

## 复现

```bash
export PATH=/root/pbrt-v4/build-gpu:$PATH SCENE_ROOT=/root/scenes
cd /root/scheherazade

# 两个实例，各渲染一个 128 spp chunk
python3 -m daqs.instance --spec specs/additivity_128x2.json --ttl 600 --max-chunks 1 &
python3 -m daqs.instance --spec specs/additivity_128x2.json --ttl 600 --max-chunks 1 &
wait

# 合并
python3 -m daqs.run_local --spec specs/additivity_128x2.json --merge-only

# 高 spp 参考
python3 -m daqs.instance --spec specs/additivity_gt4096.json --ttl 600
```

产物：`runs/additivity_128x2/`、`runs/additivity_gt4096/`、
`runs/additivity_full_128x2/`；指标在 `report.json` / `report_full.json`。
