# 三次验证实验报告（可分 / 可加 / 可恢复）

- 日期：2026-12-11
- 场景：`assets/killeroos/killeroo-gt-2048.pbrt`（2048×2048）
- 引擎：pbrt GPU 版，RTX 4090（CUDA 13.2 / OptiX 8.0）
- Ground truth：`results/groundtruth/killeroo_2048_spp4096.pfm`（4096 spp，seed 1）
- 实验 seed 从 **101** 起（避开 GT 的 seed 1，避免样本重叠）
- 总耗时：**723 s（约 12 分钟）**

指标说明：

- `PSNR8`：固定曝光 tonemap 到 sRGB 8-bit 后与 GT 的 PSNR（更接近眼睛看到的质量）；
- `PSNR_lin`：线性辐射值、`peak=1` 的 PSNR。画面里有一个极亮的月亮（max≈2002），
  少数高亮像素会主导 RMSE，所以线性 PSNR 数值偏低，**用它看趋势、用 PSNR8 看质量**；
- `MAE8`：tonemap 后 8-bit 平均绝对误差。

---

## 1. 可分：随机终止后的中间结果

设置：2048²，tile 512×512（halo 2），每 chunk 512 spp，8 轮 → 128 chunks / 4096 spp；
4 个实例并发，5 轮随机杀一个实例，杀完立即合并当前状态。

| 轮次 | 等待 | 杀前→杀后已提交 | chunks | coverage | PSNR_lin |
|---|---|---|---|---|---|
| 0 | 11.9 s | 4 → 4 | 4 | 25.1% | 6.77 dB |
| 1 | 12.7 s | 9 → 9 | 9 | 56.4% | 10.28 dB |
| 2 | 8.9 s | 15 → 15 | 15 | 93.8% | 12.49 dB |
| 3 | 12.4 s | 22 → 22 | 22 | 100% | 18.78 dB |
| 4 | 18.9 s | 31 → 31 | 31 | 100% | 18.79 dB |
| 最终 | — | 128 | 128 | 100% | 20.31 dB（PSNR8 **48.28**） |

- 快照 `1_separable/snapshots/` 清楚显示：先是 1/4 画面，再补到整帧，然后 spp 逐步变高；
- 每次 kill **没有丢失已提交的 chunk**（杀前=杀后），只丢被杀实例正在渲的那一个；
- 最终 4096 spp 与 GT 的 tonemap PSNR 为 48.28 dB，MAE 0.423/255。

结论：**渲染可分成立**。任意时刻杀掉一个 worker，已提交部分是完整、可合并、可继续的；
没有"半张图被当成有效状态"。

### 1.1 整帧 chunk：任意终止都看到全貌

上面是"空间 tile + 每轮 512 spp"，早期必然有 tile 空洞。若把 chunk 改成**整帧**：

```json
"tile": {"w": 2048, "h": 2048, "halo": 0},
"sampling": {"spp_chunk": 256, "chunks_per_tile": 16}
```

每个 chunk 覆盖全部像素，合并后任意时刻都是完整图像。实测（1 worker，4 次随机 kill）：

| 快照 | chunks | spp | coverage |
|---|---|---|---|
| round0 | 1 | 256 | **100%** |
| round1 | 1 | 256 | **100%** |
| round2 | 2 | 512 | **100%** |
| round3 | 3 | 768 | **100%** |
| 最终 | 16 | 4096 | 100% |

montage：`results/validation/fullframe/montage.png`；5 张图都是完整画面，
只是噪声随 spp 下降。`8×512` 是同一配置改 `spp_chunk=512, chunks_per_tile=8`。

代价：一个整帧 chunk 的 GPU 工作约 8–10 s（2048²×256），kill 最多损失这一块；
而 512² tile chunk 只有约 1 s，但早期图有洞。**要"随时看全貌"就用整帧 chunk，
要"最小丢失"就切 tile；两者不能同时最优。**

---

## 2. 可加：低 spp 图累加

设置：整帧 2048²（单 tile，halo 0），8 个 chunk × 512 spp，seed 101…7101；
分别合并前 1/2/4/8 个 chunk。

| chunks | spp | PSNR8 | MAE8 | PSNR_lin |
|---|---|---|---|---|
| 1 | 512 | 43.25 dB | 0.890 | 12.77 dB |
| 2 | 1024 | 45.35 dB | 0.667 | 18.79 dB |
| 4 | 2048 | 47.02 dB | 0.521 | 19.06 dB |
| 8 | 4096 | **48.28 dB** | **0.423** | 20.31 dB |

- 每翻倍 spp，PSNR8 提升约 1.3–2.1 dB；低于理想 3 dB 是因为 8-bit/tonemap 压缩、
  以及 GT 自身也有 4096 spp 的噪声；
- 线性 PSNR 的跳变（12.77→18.79）也是月亮高亮像素的噪声被平均掉造成的；
- 加法就是 `Σ(spp·img)/Σspp`，没有其他后处理。

结论：**渲染可加成立**，且质量随样本数单调收敛到 GT。

---

## 3. 可恢复：多个随机终止结果

设置：4 个独立 session（seed_base 101 / 100101 / 200101 / 300101），
每 session 整帧 8 chunks × 512 spp；单 worker，随机 35–55 s 后杀掉；
然后恢复 session 0，并合并其余 session 的部分结果。

| 结果 | spp | chunks | PSNR8 | PSNR_lin |
|---|---|---|---|---|
| session0 部分 | 512 | 1 | 43.25 dB | 12.77 dB |
| session1 部分 | 1024 | 2 | 45.33 dB | 17.33 dB |
| session2 部分 | 1024 | 2 | 45.36 dB | 19.44 dB |
| session3 部分 | 1024 | 2 | 45.36 dB | 18.57 dB |
| **恢复 session0** | **4096** | 8 | **48.28 dB** | 20.31 dB |
| **合并 session1–3** | **3072** | 6 | **47.86 dB** | 20.59 dB |
| 合并全部（含恢复后的 s0） | 7168 | 14 | **49.00 dB** | — |

- 恢复 session0 后与实验二的 4096 spp 结果完全同级（48.28 dB）；
- 三份 1024 spp 部分结果相加得到 3072 spp，PSNR8 从 45.36 提到 **47.86 dB**，
  约 +2.5 dB，和 `√3`（+2.38 dB）吻合；
- 再把恢复后的 session0 也加进去（7168 spp）到 **49.00 dB**，是全部结果里最高的。

结论：**渲染可恢复成立**。随机终止留下的部分结果不是废片：
单独一份能继续补到 GT 质量，多份也能直接相加继续提升。

---

## 4. 总结

| 验证 | 结论 | 关键证据 |
|---|---|---|
| 可分 | 杀进程只丢当前 chunk，已提交部分可合并、可继续 | 5 次 kill，committed 数不倒退；快照覆盖率 25%→100% |
| 可加 | `Σ(spp·img)/Σspp` 精确；质量随 spp 收敛 | 512→4096 spp：43.25→48.28 dB |
| 可恢复 | 部分结果可续渲到 GT 质量；多份部分结果相加继续提升 | 恢复 s0：48.28 dB；合并三份部分：47.86 dB；合并全部：49.00 dB |

> 说明：实验之间的"相加"要求场景、分辨率、tile、halo、每 chunk spp 一致，
> 只允许 seed/输出位置不同；`merge_many` 会强制检查这一点。
> 相加结果与单次同 spp 渲染是**统计等价**，不是逐位相同（样本集合不同）。

## 5. 产物与复现

```
results/validation/
  1_separable/   snapshots/, final_spp4096.png, montage.png
  2_additive/    merged_spp{0512,1024,2048,4096}_c*.png, montage.png
  3_recoverable/ session*_partial*.png, resumed_session0_spp4096.png,
                 merged_partials_sessions1to3.png, tonemapped*.json
  metrics.json   全量原始指标
```

复现：

```bash
export PATH=/root/pbrt-v4/build-gpu:$PATH
cd /root/scheherazade
python3 scripts/validation_experiments.py all \
  --gt /root/groundtruth/killeroo_2048_spp4096.pfm \
  --root /root/validation --seed 7
```

大 PFM 与 state 留在云端，本地只保留 PNG/JSON。
