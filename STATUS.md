# STATUS

更新于 2026-12-09（Asia/Shanghai）。每个数字都要能追到命令或日志；测不到写"未测"。

## 一句话

协议层已闭环，并且**已在本机用真 pbrt 验证了地基**：E1 tile 与参考 crop 逐位相同、
真实 `kill -9` 后 sha256 与干净运行相同、部分交付后续跑也逐位一致。
47 个测试通过（其中 2 个 E1 需要真 pbrt，本机已跑过）。
**还差：目标机（5090 + Ubuntu）上的性能参数、512+ spp 成品图、R(k) 模型实测。**

## 已完成

| 项 | 证据 |
|---|---|
| spec → 唯一任务集合（s-major、seed 策略、内容 hash） | `daqs/spec.py`，`tests/test_spec.py` |
| 原子写 + 先图后 JSON 的提交标记 | `daqs/paths.py`，`tests/test_paths.py` |
| fake 后端（解析图 + 种子噪声，可调速） | `daqs/backends.py` |
| pbrt 后端（`--pixelbounds`、cwd、超时、重试、尺寸校验） | `daqs/backends.py`；桩测试 + 本机真 pbrt 端到端 |
| **E1：tile 与全帧逐位一致** | 真 pbrt `max diff = 0`，见下 |
| 真 pbrt 全流程（8 chunks、coverage 100%） | `runs/pbrt_smoke`（已 gitignore） |
| 真 pbrt 被 kill 后 sha256 一致 | `runs/preemptions/*.jsonl`，4 kills |
| 部分交付（exit 2）→ 续跑（exit 0）后逐位一致 | 8 chunks 小图 |
| 1920×1080 全帧预览（8 spp，96 tiles，无可见接缝） | `results/demo/preview_1920x1080_spp0008_c00096.png` |
| 合并 `Σ(spp·img)/Σspp`、halo 重叠、coverage、名义 spp | `daqs/merge.py`，`tests/test_merge.py` |
| 增量质量快照（按完整轮次切） | `daqs/merge.py`，smoke 输出 4 档 PSNR 递增 |
| 恢复与幂等：kill 后 sha256 与干净运行一致 | `tests/test_chaos.py` |
| 部分交付（`--max-chunks`）后继续跑到与干净运行逐位一致 | `tests/test_run.py` |
| 合成抢占器（进程组 SIGKILL、指数间隔、可复现种子） | `scripts/preemptor.py`，fake 上 5 次 kill 后完成 |
| 闭式成本模型 `k* = T/(x*·mttf)`、U 形、盈亏平衡 | `scripts/economics.py`，`tests/test_economics.py` |
| 测量脚本（s/c 拟合、提交开销、吞吐） | `scripts/measure.py` |
| 云端脚本（probe/bootstrap/scene/cloud） | `scripts/*.sh`（未在真机上执行） |
| 文档 | `docs/{PBRT_SETUP,SYSTEM,MEASUREMENTS,CLOUD}.md` |

## 实测数字

### 本地（macOS arm64，fake 后端，仅验证协议；不能当性能数据）

| 项 | 值 | 说明 |
|---|---|---|
| 测试 | 默认 47 passed / 2 skipped；带 `PBRT_BIN` 时 49 passed | skip 的两个 E1 需要真 pbrt |
| fake 全流程 | 48 chunks / 0.2 s, ~300 chunk/s | 无渲染开销，仅协议 |
| 混沌恢复 | 6 次 kill，最终 sha256 相同 | `tests/test_chaos.py`，pytest 内约 1.9 s |
| 抢占开销（fake） | 5 kills, wall 1.26 s vs clean 0.77 s | mttf=0.08 s 极端值，只证明机制可用 |

### 本机真 pbrt 基线（macOS / Apple M5 10 核 / 24 GiB；**不是目标机**）

| 项 | 值 | 说明 |
|---|---|---|
| E1 一致性 | max abs diff = 0 | 参考 512×288@16spp vs 子 tile 128×72；耗时 3.46 s |
| 同 seed 复现 | 逐字节相同 | |
| 8 chunk 全流程 | 2.3 s，coverage 100% | 320×180 区域，`workers=2`、`nthreads=4` |
| 真实 kill 恢复 | 4 kills 后 sha256 相同 | `preemptor.py --mttf 0.8`，8 chunks |
| 部分交付续跑 | exit 2 → exit 0，sha256 相同 | 与干净运行 `abe469fd…` 一致 |
| 全帧 8 spp | 96 chunks / 33.7 s，2.85 chunk/s | 1920×1080，`workers=8`、`nthreads=1` |
| 全帧 128 spp | 768 chunks / 428.9 s，1.79 chunk/s | 同上，coverage 100%，无可见接缝 |
| 增量序列 PSNR | 32→64→96→128 spp：40.0→44.1→49.4 dB | 相对最终图 |
| 启动开销 `s` | ≈ 171 ms | `measure.py load`，164×94 tile，nthreads=4，R²=0.85 |
| 单样本 `c` | ≈ 33.6 ms/spp | 同上；受本机负载影响，R² 不高 |
| 提交 `V` | 0.34 ms（181 KiB，本地盘） | `measure.py commit`，p95=0.58 ms |

> 注意：`pbrt-book` 场景自己声明的是 `Sampler "halton"`，不是 ZSobol；
> E1 依然逐位一致。这说明"绝对像素坐标"这一性质在 Halton 上也成立，
> 但**不能**据此声称所有 sampler 都成立——换场景仍需重跑 E1。

### 云端（5090 + Ubuntu）

| 参数 | 值 | 状态 |
|---|---|---|
| CPU / RAM / GPU | 未测 | 等 `scripts/cloud.sh probe` |
| pbrt 编译 | 本机 macOS 已通过；Linux 未测 | 等接入（Linux 是目标） |
| `s`（场景加载 + BVH） | 未测 | 等 `measure.py load` |
| `c`（每 spp 成本） | 未测 | 同上 |
| `V`（提交开销） | 未测 | 等 `measure.py commit` |
| 吞吐 vs workers | 未测 | 等 `measure.py throughput` |
| 真实 MTTF | 未测 | 合成值只能标 synthetic |

## 关键决定

1. **状态格式 PFM，不是 EXR**。pbrt `RGBFilm` 默认 `savefp16=true`，EXR 是 half；
   逐位一致测试和长期累加都不能用 half。已同步改 `AGENTS.md`、
   `document/AGENT_PROMPT.md` 的示例。
2. **用 `--pixelbounds` 不用 `--cropwindow`**：整数边界、无 ceil 误差。
3. **halo 默认 2**（Gaussian 半径），合并时按权重归一；E1 会告诉我们到底需不需要。
4. **名义 spp = 已覆盖像素的最小权重**：完整帧正好 `spp_total`，部分帧只报完整轮数。
5. **一致性实验固定在同一台机器、同一二进制**：pbrt 跨编译器可能有 FMA 差异，
   不承诺跨机器逐位一致。

## 阻塞 / 需要输入

- **SSH 接入**：`SPOT_HOST` / 用户 / 端口 / 密钥。没有它，P0 云端、E1、真渲染全部挂起。
- **机器规格**：核数、内存、磁盘（probe 能测，但先知道能少踩坑）。
- **是否 spot**：不是 spot 的话 MTTF 只能合成，报告必须写"未测真实中断"。
- **S3/OSS 桶**（可选）：只有对象存储能验证"整机被回收"；否则本地方案只覆盖进程级丢失。
- **OptiX**（可选）：GPU 构建需要 NVIDIA 账号下载 SDK；不投入就纯 CPU。

## 下一步

1. 拿到 SSH 后：`cloud.sh push` → `probe` → `bootstrap` → `scene pbrt-book`。
2. 跑 E1（先手工两条命令，再 `pytest -m pbrt`）。**不通过就先停下讨论**。
3. 小图真渲染：`specs/pbrt_book.json` 改 256×144 / 32 spp，确认合并与 coverage。
4. 真实抢占一致性：`preemptor.py --mttf 120 --max-kills 20`，对比 sha256。
5. 测 `s/c/V/吞吐` → 填 `docs/MEASUREMENTS.md`。
6. 标定 demo 预算（分辨率、spp、workers），跑成品图 + 增量序列 + `results/demo/`。
7. E6：`R(k)` 扫描（k∈{1,4,16,64}，mttf∈{120,300,600}），与 `economics.py` 对比。
8. 更新本文件与报告素材。
