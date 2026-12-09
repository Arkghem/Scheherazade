# STATUS

更新于 2026-12-09（Asia/Shanghai）。每个数字都要能追到命令或日志；测不到写"未测"。

## 一句话

协议层已闭环：fake 后端从枚举、渲染、原子提交、`SIGKILL`、恢复到合并全部跑通，
42 个测试通过（含 6 轮真实 `kill -9` 进程组的恢复一致性）。
**真实 pbrt 渲染、E1 tile 一致性、成本模型实测、演示图都还没跑，因为云端盒子还没接入。**

## 已完成

| 项 | 证据 |
|---|---|
| spec → 唯一任务集合（s-major、seed 策略、内容 hash） | `daqs/spec.py`，`tests/test_spec.py` |
| 原子写 + 先图后 JSON 的提交标记 | `daqs/paths.py`，`tests/test_paths.py` |
| fake 后端（解析图 + 种子噪声，可调速） | `daqs/backends.py` |
| pbrt 后端（`--pixelbounds`、cwd、超时、重试、尺寸校验） | `daqs/backends.py`（未在真 pbrt 上跑过） |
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
| 测试 | 42 passed, 2 skipped | skip 的是需要 pbrt 的 E1 |
| fake 全流程 | 48 chunks / 0.2 s, ~300 chunk/s | 无渲染开销，仅协议 |
| 混沌恢复 | 6 次 kill，最终 sha256 相同 | `tests/test_chaos.py`，pytest 内约 1.9 s |
| 抢占开销（fake） | 5 kills, wall 1.26 s vs clean 0.77 s | mttf=0.08 s 极端值，只证明机制可用 |

### 云端（5090 + Ubuntu）

| 参数 | 值 | 状态 |
|---|---|---|
| CPU / RAM / GPU | 未测 | 等 `scripts/cloud.sh probe` |
| pbrt 编译 | 未测 | 等接入 |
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
