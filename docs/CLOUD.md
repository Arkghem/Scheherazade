# 云端盒子

一台 5090 + Ubuntu 的机器，用来编译 pbrt、跑真实渲染、做抢占实验。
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

## 3. 跑一帧

```bash
# 远端执行（SCENE_ROOT 指向场景根目录）
scripts/cloud.sh run -- \
  env SCENE_ROOT=/home/ubuntu/scenes \
  python3 -m daqs.run_local --spec specs/pbrt_book.json --workers 8

# 取回结果
scripts/cloud.sh pull
```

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

## 5. GPU 构建（可选）

```bash
scripts/cloud.sh run -- \
  env PBRT_GPU=1 PBRT_OPTIX_PATH=/opt/optix \
  ./scripts/bootstrap_box.sh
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

- PBRT 默认 **CPU** 渲染。5090 只在 GPU 构建或最终降噪时有意义；
  先看 `probe.json` 的核数/内存，再决定 workers。
- 每个 chunk 是一个 pbrt 进程，各自加载场景。`workers` 别超过
  `内存 / 场景 RSS`，否则会 OOM 或被 OOM killer 打断。
- 机器如果是按量实例而非抢占式，MTTF 只能合成，报告里必须写"未测真实中断"。
- `cloud.sh push` 不会删除远端 `runs/`，但会覆盖同名代码文件；
  在远端改过的东西会丢。
