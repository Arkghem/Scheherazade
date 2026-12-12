# 100 帧序列验证：多帧调度 + 可分 / 可加 / 可恢复

- 日期：2026-12-12
- 资产：`sportscar-sky.pbrt`（工业汽车渲染，170 MB 几何 + 48 MB 实测 BRDF）
- 序列：沿原相机视线做 dolly-in/out，生成 **100 帧**（`frame000.pbrt` … `frame099.pbrt`），
  480×270（16:9），OIDN 降噪
- 任务粒度：每帧 4 个整帧 chunk × 8 spp = 32 spp；GT 每帧 6 chunks × 8 = 48 spp
- 总耗时：**2184 s（36.4 分钟）**，包含 GT、三测、3 份 session 和 OIDN

## 多帧调度模型

spec 新增：

```json
"frames": {"start": 0, "end": 99},
"scene": "/root/scenes_industrial/sportscar/frame{frame:03d}.pbrt"
```

任务枚举顺序：**chunk 轮次 → frame → tile**。因此只要完成第一轮，100 帧都会有一张
8 spp 的完整图；实例 claim 的 key（`f0000/...`）天然跨帧，不需要额外调度器。

## 1. 可分

2 个实例、跑完整 100 帧；随机 2 次 `SIGKILL`（约 200 s 一次），杀完立即合并。

| 轮次 | 已提交帧 | spp |
|---|---|---|
| kill 0 | 100 | 24 |
| kill 1 | 100 | 32 |
| 最终 | 100 | 32 |

- 每次 kill 后 **100 帧都有完整画面**（没有"只完成前 N 帧"）；
- 最终 32 spp，PSNR8 平均 **28.23 dB**（相对 48 spp GT）；
- 接触表 `1_separable/contact_0.png` / `contact_1.png` / `contact_final.png`。

> 第一版相机做了 360° 轨道，转到背景板背面出现黑帧；改成 dolly 后 100 帧都是有效车景。

## 2. 可加

同一份 100 帧状态，按 chunk 数合并：

| chunks | spp | PSNR8 平均 | MAE8 |
|---|---|---|---|
| 1 | 8 | 22.88 dB | 11.45 |
| 2 | 16 | 26.27 dB | 7.42 |
| 3 | 24 | 27.25 dB | 6.71 |
| 4 | 32 | **28.23 dB** | **5.98** |

每翻倍约 +1.8 dB，低于理想 3 dB：车漆高光噪声重，且 GT 只有 48 spp。
接触表 `2_additive/contact_k{1..4}.png`。

## 3. 可恢复

3 个独立 session（seed 100001/200001/300001），每个在 ~200 s 被杀：

| 结果 | spp | PSNR8 平均 |
|---|---|---|
| session0 部分 | 16 | 24.38 dB |
| session1 部分 | 24 | 25.44 dB |
| session2 部分 | 16 | 25.84 dB |
| **恢复 session0 到完成** | 32 | **27.81 dB** |
| **合并 session1+2 部分** | 40 | **27.92 dB** |

- 三份残片都是 100 帧完整序列，只是 spp 低；
- 任取一份恢复就能补到 32 spp；
- 两份残片相加得到 40 spp，质量高于任一单份，接近恢复后的 32 spp。

## 4. 降噪

最终/恢复/合并帧都跑了 OIDN（`oidnDenoise --hdr`），再转 PNG；三测的数值指标在
**未降噪的线性图**上计算，避免降噪器影响可加性结论。

100 帧最终结果压成视频：`sportscar_100f_32spp.mp4`（24 fps，4.2 s）。

## 5. 产物

```
results/validation_sequence/
  1_separable/contact_*.png, final/f*.png, metrics.json
  2_additive/contact_k*.png, metrics.json
  3_recoverable/contact_*.png, metrics.json
  sportscar_100f_32spp.mp4
```

复现：

```bash
export PATH=/root/pbrt-v4/build-gpu:$PATH
cd /root/scheherazade
python3 scripts/validation_sequence.py all \
  --scene-pattern "/root/scenes_industrial/sportscar/frame{frame:03d}.pbrt" \
  --root /root/validation_sequence \
  --frames 100 --width 480 --height 270 --spp 8 --chunks 4 \
  --gt-chunks 6 --workers 2 --nthreads 4 \
  --kills 2 --kill-min 190 --kill-max 220 \
  --session-seeds 100001 200001 300001
```
