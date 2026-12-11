# 云端盒子

一台 GPU（实际为 RTX 4090 24 GiB）+ Ubuntu 的机器，用来编译 pbrt GPU 版、跑真实渲染、做抢占实验。
所有命令都走环境变量，不在仓库里存主机名或密钥。

## 1. 环境变量

```bash
export SPOT_HOST=1.2.3.4          # 必填
export SPOT_USER=ubuntu           # 默认 ubuntu
export SPOT_PORT=22               # 默认 22
export SPOT_DIR=/home/ubuntu/scheherazade
```

## 2. 首次接入

```bash
# 本机：把代码推上去（不含 runs/ scenes/ .venv/）
scripts/cloud.sh push

# 记录机器事实：核数、内存、GPU、驱动、pbrt 是否已装
scripts/cloud.sh probe
scripts/cloud.sh run -- cat runs/probe.json

# 装依赖 + 编译 pbrt（CPU）
scripts/cloud.sh bootstrap

# 拉场景（稀疏检出）
scripts/cloud.sh scene pbrt-book
scripts/cloud.sh scene ganesha
```

`bootstrap` 需要 sudo。如果账号不能免密 sudo，就手动登录执行
`scripts/bootstrap_box.sh`，或者把 `PBRT_DIR` 指到已有编译结果。

## 3. 一键部署与验收

```bash
export SPOT_HOST=...
scripts/deploy_cloud.sh
```

它会 rsync 代码、补装 pytest、确认场景与 GPU 版 pbrt，然后跑：

- 全量单元测试 + 混沌恢复（fake 后端）；
- E1 on GPU（tile 与参考 crop 必须逐位相同）。

2026-12-11 在目标机执行结果：**58 passed / 2 skipped；GPU E1 2 passed**。

## 4. 跑一帧（多实例）

```bash
# 远端执行（SCENE_ROOT 指向场景根目录）
scripts/cloud.sh run -- \
  env SCENE_ROOT=/root/scenes PATH=/root/pbrt-v4/build-gpu:$PATH \
  python3 -m daqs.run_local --spec specs/pbrt_book_gpu.json --workers 1

# 或者起多个长驻实例，让它们自己抢 chunk
scripts/cloud.sh run -- \
  'export PATH=/root/pbrt-v4/build-gpu:$PATH SCENE_ROOT=/root/scenes; \
   cd /root/scheherazade; \
   for i in 1 2 3 4; do nohup python3 -m daqs.instance \
     --spec specs/pbrt_book_gpu.json --ttl 600 > /root/farm$i.log 2>&1 & done; \
   wait; python3 -m daqs.run_local --spec specs/pbrt_book_gpu.json --merge-only'

# 取回结果
scripts/cloud.sh pull
```

2026-12-11 实测：4 个实例分工 16/15/16/17 个 chunk，合并 sha256
`4449a573…`，与单进程干净运行完全一致，claim 残留 0。

`runs/` 里有 chunk 状态、合并图、coverage、manifest；`pull` 会一并同步。
用 S3 时把 `specs` 里的 `state` 改成：

```json
"state": {"kind": "s3", "bucket": "my-bucket", "prefix": "scheherazade/book/"}
```

需要盒子上有 `boto3` 和凭据（实例角色或 `AWS_*` 环境变量）。

## 4. 抢占实验

```bash
scripts/cloud.sh run -- \
  env SCENE_ROOT=/home/ubuntu/scenes \
  python3 scripts/preemptor.py --spec specs/pbrt_book.json \
    --mttf 120 --max-kills 50 --workers 8
```

preemptor 在远端 kill 自己的子进程组，不影响 SSH 会话；结果写在
`runs/preemptions/`，随 `pull` 回来。

## 4.1 单机多进程模拟多机

我们只有一台机器，所以用**多个独立进程 + 一个共享 bucket** 模拟多机：

- 每个 worker 进程有自己的 `out`（心跳、日志、临时文件），互不可见；
- 唯一共享的是 bucket 目录（扮演对象存储），chunk 与 lease 都在里面；
- 每个 worker 带不同的 `--machine-id`，claim 逻辑因此**不能**用"同机 pid 已死"
  抄近路，只能等租约过期——这正是跨机行为；
- 杀掉一个 worker 后，其余 worker / 替补实例在 TTL 后接管它未完成的 chunk。

一条命令跑完整个实验（起 N 个进程、杀一个、等租约、替补、合并、校验 sha）：

```bash
python3 scripts/simulate_farm.py \
  --spec specs/pbrt_book_gpu.json \
  --root /root/farm_cloud \
  --workers 4 --ttl 10 --kill-after 12 \
  --expected-sha <干净运行的 sha256>
```

2026-12-11 云端实测：4 个模拟机分工 20/20/21 个 chunk，第 12 s 杀掉 sim-0，
其余进程在 10 s 租约到期后接管；最终 64 chunks 全覆盖，sha256 `4449a573…`
与干净运行一致，`min_weight=512`、holes=0。

共享 bucket 用 POSIX `O_EXCL` 提供条件创建；生产环境把 `state.kind` 换成
`s3` 即可得到同样的语义（`If-None-Match: *`），worker 代码不用改。

## 5. GPU 构建## 5. GPU 构建

```bash
scripts/cloud.sh run -- \
  env PBRT_GPU=1 PBRT_OPTIX_PATH=/root/optix-sdk PBRT_GPU_SHADER_MODEL=sm_89 \
  ./scripts/bootstrap_box.sh
```

OptiX 头文件可从 GitHub 直接取（无需登录）：

```bash
git clone --depth 1 --branch v8.0.0 https://github.com/NVIDIA/optix-sdk.git /root/optix-sdk
```

然后在 spec 的 `render.extra_args` 里加 `"--gpu"`。先确认：

```bash
scripts/cloud.sh run -- \
  env SCENE_ROOT=/home/ubuntu/scenes \
  pbrt --gpu --spp 4 --pixelbounds 0,64,0,64 \
    --outfile /tmp/gpu.pfm \
    /home/ubuntu/scenes/pbrt-book/pbrt-book.pbrt
```

## 6. 注意

- 本项目的 spec 必须带 `render.extra_args: ["--gpu"]`，否则 pbrt 会退回 CPU，
  GPU 利用率是 0；先看 `probe.json` 的 GPU 与显存，再决定 workers
  （每个 GPU 进程约 1.8 GiB 显存）。
- 每个 chunk 是一个 pbrt 进程，各自加载场景。`workers` 别超过
  `内存 / 场景 RSS`，否则会 OOM 或被 OOM killer 打断。
- 机器如果是按量实例而非抢占式，MTTF 只能合成，报告里必须写"未测真实中断"。
- `cloud.sh push` 不会删除远端 `runs/`，但会覆盖同名代码文件；
  在远端改过的东西会丢。
