# results/demo

最终演示资产放这里，文件名带 chunk 数与 spp，便于直接放进报告：

```
final_1920x1080_spp0512_c01280.png / .exr     # 成品图
interrupted_vs_clean.png                     # 中断一致性对比（可选拼图）
incremental/
  spp0016_c00040.png
  spp0064_c00160.png
  spp0256_c00640.png
  spp0512_c01280.png
```

生成方式：

```bash
python3 -m daqs.run_local --spec specs/pbrt_book.json --workers 8 --snapshots 4
cp runs/pbrt_book_1080p/final/merged_*.png results/demo/
cp -r runs/pbrt_book_1080p/incremental results/demo/
```

验收（来自 `document/PLAN.md`）：

1. 真实场景，≥1280×720，spp 到肉眼干净（可降噪）；
2. 渲染中反复 `SIGKILL`，最终图与不中断一致（sha256 相等，另存对比图）；
3. 从低 spp 到最终 spp 的增量序列，质量单调变好。

不要提交原始 chunk PFM（`runs/` 已被 `.gitignore` 忽略）。
