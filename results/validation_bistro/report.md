# 工业场景验证：Bistro（可分 / 可加 / 可恢复）

- 日期：2026-12-12
- 场景：`bistro_vespa.pbrt`（Amazon Lumberyard Bistro，pbrt-v4-scenes）
  - 1920×1080，ZSobol，默认 256 spp
  - 292 MB 几何、853 MB 纹理，约 1.2 GB 场景数据
- 引擎：pbrt GPU 版，RTX 4090（CUDA 13.2 / OptiX 8.0）
- 三测用小图：1920×1080，8 个整帧 chunk × 32 spp = 256 spp
- 参考：`bistro_vespa_1920_spp1024.pfm`（1024 spp，seed 1）
- 三测总耗时：**460 s（约 7.7 分钟）**

> 指标：固定曝光 tonemap 到 sRGB 8-bit 后与 1024 spp 参考的 **PSNR8 / MAE8**。
> 线性 PSNR 在 bistro 上接近 PSNR8（场景 `maxcomponentvalue=10`，没有极亮像素），
> 原始值在 `metrics.json`。

---

## 1. 可分

设置：**1920×1080 整帧**，8 个 chunk × 32 spp；1 个 worker，
每 28–33 s 随机 `SIGKILL` 一次，杀完立即合并。每个 chunk 覆盖全部像素，
所以**任意快照都是完整画面**。

| 快照 | chunks | spp | coverage | PSNR8 | MAE8 |
|---|---|---|---|---|---|
| round0 | 1 | 32 | 100% | 20.49 dB | 15.99 |
| round1 | 2 | 64 | 100% | 22.58 dB | 12.68 |
| round2 | 4 | 128 | 100% | 24.80 dB | 9.99 |
| round3 | 5 | 160 | 100% | 25.50 dB | 9.20 |
| 最终 | 8 | 256 | 100% | **27.04 dB** | **7.75** |

每次 kill 前后已提交 chunk 数不变（只丢当前正在渲的那一个 chunk）；
montage 里 5 张都是完整街景，没有黑块。

## 2. 可加

同一组 8 个整帧 chunk，分别合并前 1/2/4/8 个：

| chunks | spp | PSNR8 | MAE8 |
|---|---|---|---|
| 1 | 32 | 20.49 dB | 15.99 |
| 2 | 64 | 22.58 dB | 12.68 |
| 4 | 128 | 24.80 dB | 9.99 |
| 8 | 256 | **27.04 dB** | **7.75** |

每翻倍 spp 提升约 2.1–2.2 dB；与理论 `3 dB` 的差距来自 8-bit/tonemap 和参考图
仍有噪声。加法仍然是精确的 `Σ(spp·img)/Σspp`。

## 3. 可恢复

4 个独立 session（seed_base 101 / 100101 / 200101 / 300101），每个 8 chunks × 32 spp；
单 worker，28–35 s 后杀掉；然后恢复 session 0，并合并其余 session 的部分结果。

| 结果 | spp | PSNR8 | MAE8 |
|---|---|---|---|
| session0 部分 | 32 | 20.49 dB | 15.99 |
| session1 部分 | 32 | 20.51 dB | 15.92 |
| session2 部分 | 32 | 20.49 dB | 15.96 |
| session3 部分 | 32 | 20.50 dB | 15.95 |
| **恢复 session0** | **256** | **27.04 dB** | **7.75** |
| **合并其余三份部分** | **96** | **23.87 dB** | **11.01** |

- 恢复一份 32 spp 的残片，直接补到 256 spp，质量与从头渲的 256 同级；
- 三份 32 spp 残片相加到 96 spp，PSNR8 从 ~20.5 提到 **23.87 dB**（+3.4 dB，
  与 `√3` 的 +2.38 dB 同量级甚至更好，因为参考仍是 1024 spp）。

---

## 4. 工业级主结果

| 项 | 值 |
|---|---|
| 场景 | bistro_vespa（4K 场景副本，3840×2160） |
| spp | **24576** |
| 渲染 | pbrt GPU / RTX 4090 |
| 墙钟 | **1769 s（29 分 29 秒）** |
| 输出 | `bistro_vespa_4k_spp24576.png`（11 MB） |

这是按"约 30 分钟"预算做的 4K 高 spp 交付图。说明：bistro 1080p/256 spp 在
4090 上只需 19 s；要得到 ~30 分钟的渲染，用的是 **4K + 96 倍样本**，
而不是场景本身慢。这也再次说明 GPU 农场的粒度/预算主要花在启动和样本数上。

> 插曲：三测第一次用 `nthreads=1`，bistro 每个 chunk 的场景加载/BVH 要 75 s；
> 改成 8 线程后整个三测降到 460 s。重场景下 `s` 对 nthreads 很敏感。

## 5. 产物

```
results/validation_bistro/
  1_separable/      snapshots, final_spp0256.png, montage.png
  2_additive/       merged_spp{0032,0064,0128,0256}_c*.png, montage.png
  3_recoverable/    session*_partial*.png, resumed_session0_spp0256.png,
                    merged_partials_sessions1to3.png, montage.png
  metrics.json
  tonemapped_gt1024.json
results/groundtruth_bistro/
  bistro_vespa_1920_spp1024.png
  bistro_vespa_4k_spp24576.png
```

复现：

```bash
export PATH=/root/pbrt-v4/build-gpu:$PATH
cd /root/scheherazade
python3 scripts/validation_experiments.py all \
  --gt /root/groundtruth_bistro/bistro_vespa_1920_spp1024.pfm \
  --scene /root/scenes_industrial/bistro/bistro_vespa.pbrt \
  --root /root/validation_bistro \
  --width 1920 --height 1080 --fullframe \
  --spp 32 --chunks 8 --kills 4 \
  --kill-min 28 --kill-max 33 \
  --recover-kill-min 28 --recover-kill-max 33 \
  --separable-workers 1 --additive-workers 2 --nthreads 8 --seed 7
```
