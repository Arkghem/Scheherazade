# PBRT 环境搭建与首检

目标机器：Ubuntu 22.04/24.04 + NVIDIA GPU（实测 RTX 4090，24 GiB）。
本项目走 **GPU 构建**（第 3 节），运行时加 `--gpu`；不加 `--gpu` 时 pbrt 用 CPU，
GPU 全程空闲。

## 1. 依赖

```bash
sudo apt-get update
sudo apt-get install -y build-essential cmake ninja-build libpng-dev zlib1g-dev git curl
```

Python 侧（本项目）：

```bash
python3 -m venv .venv
. .venv/bin/activate
pip install -r requirements.txt
```

## 2. 编译 pbrt-v4（CPU，默认）

```bash
git clone --recursive https://github.com/mmp/pbrt-v4.git ~/pbrt-v4
cmake -S ~/pbrt-v4 -B ~/pbrt-v4/build -G Ninja -DCMAKE_BUILD_TYPE=Release
ninja -C ~/pbrt-v4/build -j"$(nproc)" pbrt imgtool
export PATH="$HOME/pbrt-v4/build:$PATH"
pbrt --help | head
```

或直接用仓库脚本：

```bash
PBRT_DIR=~/pbrt-v4 ./scripts/bootstrap_box.sh
```

## 3. GPU 构建（推荐主线）

Ubuntu 22.04 + CUDA 13.2 + OptiX 8.0，已在本项目目标机（RTX 4090）验证。

关键点：**OptiX SDK 的头文件可以直接从 GitHub 拿，不需要 NVIDIA 账号**。
pbrt 的 CMake 只使用 `${PBRT_OPTIX_PATH}/include`，运行时由驱动的
`libnvoptix.so.1` 提供，不需要 `liboptix.so`。

```bash
git clone --depth 1 --branch v8.0.0 https://github.com/NVIDIA/optix-sdk.git ~/optix-sdk

cmake -S ~/pbrt-v4 -B ~/pbrt-v4/build-gpu -G Ninja \
  -DCMAKE_BUILD_TYPE=Release \
  -DPBRT_BUILD_GPU_RENDERER=ON \
  -DPBRT_OPTIX_PATH="$HOME/optix-sdk" \
  -DPBRT_GPU_SHADER_MODEL=sm_89 \
  -DImath_DIR="$HOME/imath/lib/cmake/Imath" \
  -DCMAKE_PREFIX_PATH="$HOME/imath"
ninja -C ~/pbrt-v4/build-gpu -j"$(nproc)" pbrt imgtool
```

或：

```bash
PBRT_GPU=1 PBRT_OPTIX_PATH="$HOME/optix-sdk" PBRT_GPU_SHADER_MODEL=sm_89 \
  ./scripts/bootstrap_box.sh
```

首检：

```bash
~/pbrt-v4/build-gpu/pbrt scene.pbrt --gpu --spp 4 \
  --pixelbounds 0,64,0,64 --outfile /tmp/gpu.pfm
```

注意：

- 4090 用 `sm_89`；5090 是 `sm_120`（需要 CUDA 12.8+ 和对应 OptiX）。
- 每次 `--gpu` 进程启动约 **2.1 s**（模块加载 + 场景上传），小 chunk 会严重
  浪费 GPU；大 chunk/整帧才划算。
- 同一帧不要混 CPU chunk 和 GPU chunk，浮点结果不同。

## 4. 场景

只拉需要的目录：

```bash
./scripts/fetch_scene.sh pbrt-book
./scripts/fetch_scene.sh ganesha
export SCENE_ROOT="$HOME/scenes"
```

`specs/*.json` 里的 `scene.path` 相对 `SCENE_ROOT`；也可以在 spec 里写
`"scene": {"root": "/data/scenes", "path": "..."}`。

## 5. 首检：tile 是否与全帧一致（E1）

这是整个设计的基石。先渲一个参考 crop，再渲它的子 crop：

```bash
cd "$SCENE_ROOT/pbrt-book"
pbrt book.pbrt --spp 16 --seed 1 --pixelbounds 0,512,0,288   --outfile /tmp/ref.pfm
pbrt book.pbrt --spp 16 --seed 1 --pixelbounds 128,256,72,144 --outfile /tmp/tile.pfm
python3 - <<'PY'
import numpy as np, sys
sys.path.insert(0, "/path/to/Scheherazade")
from daqs import exr
ref, tile = exr.read_pfm("/tmp/ref.pfm"), exr.read_pfm("/tmp/tile.pfm")
exp = ref[72:144, 128:256]
d = np.abs(tile.astype(np.float64) - exp.astype(np.float64))
print("max diff", d.max(), "nonzero", np.count_nonzero(d), "/", d.size)
PY
```

期望 `max diff == 0`。若不等：先记录分布，再检查是否换了 sampler、是否
场景自带 `Film "pixelbounds"`、是否不同 pbrt 构建。

**已在本机验证（2026-12-09）**：pbrt-v4 `20e41fd`，macOS arm64，`pbrt-book`
场景（它声明的是 `Sampler "halton"`，不是 ZSobol），参考 512×288 与子 tile
128×72 在 16 spp / seed 1 下 `max diff = 0`。换场景仍需重跑，不能外推。

自动化版本：

```bash
PBRT_BIN=~/pbrt-v4/build/pbrt \
SCENE_PATH="$SCENE_ROOT/pbrt-book/book.pbrt" \
  pytest -q -m pbrt tests/test_e1_tile_consistency.py
```

## 6. 已核实的 PBRT 行为（写代码前读一遍）

| 行为 | 结论 |
|---|---|
| `--pixelbounds x0,x1,y0,y1` | 整数像素边界，max 独占；超出图像会被 clamp 并告警。参数顺序与 `--cropwindow` 相同，是 `x0,x1,y0,y1` |
| `--cropwindow <x0,x1,y0,y1>` | 归一化 `[0,1]^2`，内部 `ceil`，不适合精确 tile |
| `--seed n` | 覆盖场景 sampler 的 seed（`parameters.GetOneInt("seed", Options->seed)`） |
| `RGBFilm` 默认 `savefp16=true` | 直接写 `.exr` 是 **half**；`.pfm` 是 32-bit float |
| 输出格式由扩展名决定 | `.exr` / `.pfm` / `.png` / `.qoi` |
| 场景相对路径 | 纹理等相对 **进程 cwd**，所以 backend 在场景目录下执行 pbrt |

## 7. 常见问题

- **纹理找不到 / 场景加载失败**：pbrt 的 cwd 必须是场景文件所在目录。
- **内存爆**：每个 chunk 是一个独立 pbrt 进程，各自加载场景和 BVH。
  `workers × 场景 RSS` 必须小于内存；先 `scripts/measure.py load` 看内存与耗时。
- **pbrt 输出尺寸不对**：检查 `--pixelbounds` 是否被场景里的 `Film
  "pixelbounds"` 覆盖；命令行优先，但会有告警，读 stderr。
- **降噪**：只在合并后做。可用 `oidnDenoise --hdr merged.exr --outfile denoised.exr`，
  或 pbrt GPU 构建的 `imgtool denoise-optix`。
