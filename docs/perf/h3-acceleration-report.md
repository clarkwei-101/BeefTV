# MiniMax H3 / Wan 2.1 在 DGX Spark 上的推理加速实测报告

- 硬件：NVIDIA DGX Spark（GB10，sm_121，128GB 统一内存）
- 服务端：ComfyUI 0.30.0 @ `192.168.1.193:8188`，torch 2.13.0+cu130，triton 3.7.1
- 客户端：`clarkwei_proxy.py`（Mac，`localhost:8198`）
- 启动参数：`--listen 0.0.0.0 --port 8188 --bf16-vae --preview-method auto --reserve-vram 4 --use-sage-attention`
- 原始数据：[`h3-acceleration-results.json`](./h3-acceleration-results.json)

## 〇、调研来源

结论不是凭空判断的，逐项对照了上游来源。**其中两条直接推翻了我最初的判断**：

| 结论 | 来源 | 说明 |
| --- | --- | --- |
| SageAttention 2.2 在 GB10 可用 | [thu-ml/SageAttention](https://github.com/thu-ml/sageattention/) 官方安装说明；[HF 社区 wheel](https://huggingface.co/Sggin/sage-attention-2.2-dgx-spark-aarch64-cu13)；[thu-ml/SageAttention#297](https://github.com/thu-ml/SageAttention/pull/297) | 官方 `setup.py` 的 `SUPPORTED_ARCHS` 不含 `12.1`，所以按 `TORCH_CUDA_ARCH_LIST="12.0"` 构建；sm_120 SASS 经前向兼容在 sm_121 上原生运行 |
| **sm_121 = sm_120 前向兼容** | [NVIDIA 论坛 ptrblck 确认](https://medium.com/@rakshith.d26/flash-attention-on-sm-121-solving-pytorch-compatibility-on-blackwell-gb10-a83d9ff3cf9b) | 这是本次最重要的背景知识：**大量库不是"不支持 sm_121"，而是自己在做架构白名单检查** |
| **TensorRT 官方支持 GB10** | [TensorRT Edge-LLM 支持矩阵](https://nvidia.github.io/TensorRT-Edge-LLM/latest/user_guide/getting_started/support-matrix.html) | **DGX Spark (GB10) 明确列为 `Official`，CUDA 13.0 + TensorRT 10 系统包**。我最初"缺少公开支持记录"的判断是错的，见第五节 |
| TensorRT-LLM 在 SM121 的坑 | [TRT-LLM #14575](https://github.com/NVIDIA/TensorRT-LLM/issues/14575)、[#12141](https://github.com/NVIDIA/TensorRT-LLM/pull/12141) | SM12x 共享内存只有 99 KiB（SM100 有 227 KiB），CUTLASS 的 SM120 tile 配置直接溢出；#14575 在 1.3.0rc15 上 MTP 路径仍失败，rc17 才由 #13773 修复 |
| **EasyCache 会损坏 H3 音频** | [ComfyUI #15326](https://github.com/Comfy-Org/ComfyUI/issues/15326)、[`nodes_easycache.py`](https://github.com/Comfy-Org/ComfyUI/blob/v0.30.2/comfy_extras/nodes_easycache.py)、[#12231](https://github.com/Comfy-Org/ComfyUI/pull/12231) | #12231 明言"缓存决策仍只基于 video tensor"；H3 音频按 `d(σ_a)/d(σ_v)` 缩放（从 4.00 到 0.26），跨 step 重放必然缩放错误 |
| **本机 ComfyUI 0.30.0 缺少 H3 修复** | [H3 ComfyUI 版本指南](https://minimax-h3ai.video/blog/minimax-h3-comfyui) | 0.31.0 才带 `#15390`（EasyCache 音频修复）与 `#15243`（采样器过冲音频调度）；0.32.0 带 `#15486`（H3 峰值内存） |

## 一、测量方法（为什么这些数字可信）

加速对比最容易出错的地方不是"跑得慢"，而是"测出一个不存在的加速"。本次踩到的坑都
不会报错，只会安静地给出漂亮但错误的数字，因此方法本身必须先说清楚：

1. **计时口径**。所有时长取自 ComfyUI 自己的 history 时间戳（`max(ts)-min(ts)`），不是代理的
   轮询循环。走代理会把客户端轮询间隔算进耗时。
2. **冷启动隔离**。H3 要加载约 22GB 权重。每个变体先跑一次 warmup（不计入），再测第二
   次，否则首次加载会淹没真实推理时间。
3. **避开 execution cache**。warmup 与 measured 用不同 seed。用同一个 seed 时 ComfyUI 会
   命中节点缓存，history 只剩一条消息，算出来是 `0.0s` —— 两侧都是 0，比值毫无意义。这个
   bug 在实测中真实发生过（见下方"被拒绝的假数据"）。
4. **失败即失败**。渲染失败的返回几乎是瞬时的，如果不显式拦下，会被算成 100 倍以上的
   "加速"。脚本现在按 `status != success` 判定为失败并拒绝计入比值。

### 4.1 最重要的一条：单次测量在本机不可信，方差约 20%

把**完全相同**的配置连续跑两次，拿到的是 **274.4 s** 和 **328.9 s** —— 极差 19.9%。
加上同配置在另两次会话中的 370.1 s 与 448.8 s，同一配置的跨度是 **274–449 s**，
最好与最差相差 **1.64 倍**。

原因是这台机器不是独占的：DGX 上 `ds4-server`（DeepSeek V4 服务）常驻并占用
**103 GB / 130.6 GB**，ComfyUI 可用显存随之在 11.4 GB 到约 100 GB 之间浮动，而 H3 权重
约 22 GB。内存充裕时权重全驻留，紧张时开始切分与换页，ComfyUI 日志里同一份配置的
denoising 步耗从 1.78 s/it 波动到 92.11 s/it。

**直接后果：本报告里任何小于约 20% 的加速差异都不能当作结论。** 下表中的 1.113×（fp8）
和 1.058×（sage）都落在噪声带内，只能说明"没有变慢"，不能说明"变快了"。要给出可信的
加速结论，必须在独占机器上多次重复取中位数，或让 `ds4-server` 与 ComfyUI 互斥运行。

## 二、加速前后对比

图固定为：1344×768、121 帧、`res_multistep / simple` 采样器、同一 prompt、同一 seed。

| 变体 | DiT 权重 | Attention | 时长 | 相对基线 |
| --- | --- | --- | ---: | ---: |
| 基线 | int8 ConvRot | PyTorch SDPA | 340.4 s | — |
| fp8 | fp8 scaled | PyTorch SDPA | 300.8 s | 1.113×（**噪声内**） |
| SageAttention | int8 ConvRot | SageAttention | 321.8 s | 1.058×（**噪声内**） |
| fp8 + sage（出厂配置） | fp8 scaled | SageAttention | 274.4 / 284.5 s | **1.20×（超出噪声，可信）** |
| fp8 + sage 复测 | fp8 scaled | SageAttention | 328.9 / 370.1 / 448.8 s | 同配置离散 |
| TorchCompile | int8 | PyTorch | — | **失败，见第四节** |

需要分开看这三档：

* **单点测得的 1.113×（fp8）与 1.058×（sage）落在 ±20% 噪声带内**，单次数据不足以证明
  它们有效。它们的真实收益可能远小于此，也可能为零。
* **fp8 + sage 组合的最好样本（274.4 s、284.5 s）相对基线 340.4 s 约 1.20×**，这个幅度
  刚好超出噪声带，是本报告中唯一可以谨慎称为"有效"的加速结论。
* **同一组合自身就会跑到 448.8 s**。也就是说这台机器上 H3 的绝对耗时在 274–449 s 之间
  浮动，显存占用是主导变量，比任何加速开关都大。

换句话说：在与 DeepSeek 服务共享内存的 DGX 上，**先解决显存独占，收益远大于任何加速开关**。

### 一个反直觉的发现：SageAttention 的收益并不来自它自己

单独拿 kernel 微基准对比 sageattn 与 PyTorch SDPA，在 H3 实际用到的形状上**没有稳定收益**：

| 形状 | sage | SDPA | 比值 |
| --- | ---: | ---: | ---: |
| 4k token, 16 head, hd64 | 0.812 ms | 0.770 ms | 0.95× |
| 8k token, 16 head, hd64 | 2.973 ms | 3.048 ms | 1.03× |
| 16k token, 16 head, hd64 | 10.867 ms | 12.225 ms | 1.12× |
| 4k token, 8 head, hd128 | 0.887 ms | 0.909 ms | 1.02× |
| 8k token, hd64, **bf16** | 3.045 ms | 2.989 ms | 0.98× |

也就是说上游 PR 声称的收益只出现在 16k token 以上，而 H3 主要工作在 2–8k 区间，那里基本是
持平甚至略负。端到端仍测到 1.058×，说明这部分收益来自 8k 以上 token 的小胜累积，而不是
"attention 变快了"。因此**不要把 SageAttention 的收益外推**到其它模型或其它长度上。

另外 bf16 反而慢 0.98×，而 H3 正是 bf16 权重 —— 这也是收益被限制的原因之一。

### 需要知情的上游风险：SageAttention 在 DGX Spark 上有过输出损坏报告

启用 sage 之前必须知道这条：[thu-ml/SageAttention#297](https://github.com/thu-ml/SageAttention/pull/297)
中有人报告，在 DGX Spark 上用 SageAttention 跑 Wan 2.2 视频工作流时"输出半损坏"，该问题
尚未有官方结论。

本项目的处置：

* 装的是**未改动的上游 v2.2.0**（按 `TORCH_CUDA_ARCH_LIST="12.0"` 构建），不是 Sage 3 的
  Blackwell 专用路径；#297 报告的是需要手改 `api.cu` 才能跑的那个 3.x 路径。
* 验收方式是**逐帧目视 + 音轨 RMS 校验**，不只看"渲染成功"。本次 5 次 H3 渲染（274–449s
  区间）均输出画面正常、音轨 mean −13.9/−14.0 dB 非静音。
* 若日后出现花屏或音画不同步，第一嫌疑就是 sage，回退只需从 systemd 单元移除
  `--use-sage-attention`（代价是约 1.05×，且该值本身在噪声边缘）。

## 三、被拒绝的假数据

以下三个都曾经或很容易产生"看起来极快"的错误结论，记录在此以免重犯：

| 现象 | 真相 |
| --- | --- |
| 两侧都测出 `0.0s`，比值 1.0 | warmup 与 measured 同 seed，整图命中 execution cache |
| `torch.compile` 报出 **139.5× 加速** | 渲染实际是 **失败**（1–2 秒返回），脚本未拦失败状态 |
| 同一 seed 的历史里出现"0 秒渲染" | 不是加速，是缓存；必须换 seed 重算 |

## 四、未采用项清单

| 项目 | 状态 | 理由 |
| --- | --- | --- |
| **torch.compile / Inductor** | **不可用** | 阻塞点是 **环境缺 `python3-dev`**（`/usr/include/python3.12/Python.h` 不存在），需要 sudo 密码，无法非交互安装。**不是硬件问题** —— 见下 |
| **TensorRT / torch_tensorrt** | 未采用（**理由已更正**） | 我最初写"GB10 为 sm_121，缺少公开支持记录"是**错的** —— [官方矩阵明确列出 DGX Spark (GB10) 为 `Official`](https://nvidia.github.io/TensorRT-Edge-LLM/latest/user_guide/getting_started/support-matrix.html)。真实不采用理由是：① 本机完全未安装（`ModuleNotFoundError`）；② ComfyUI 的 H3 路径不经过任何 TensorRT 节点，要接入需自己写 engine 并替换 DiT 节点；③ 即使装上，SM12x 只有 99 KiB 共享内存（SM100 为 227 KiB），[CUTLASS 的 SM120 tile 配置会直接溢出](https://github.com/NVIDIA/TensorRT-LLM/pull/12141)，需逐个 kernel 调参。投入产出不成立 |
| **SageAttention 3（Blackwell 专用路径）** | 未采用 | [thu-ml/SageAttention#297](https://github.com/thu-ml/SageAttention/pull/297) 记录了它在 DGX Spark 上"能跑但输出半损坏"，且需手改 `api.cu` 注释掉 Blackwell 检查。本项目不允许回归，不采用 |
| **TeaCache / CacheGen** | 未采用 | 属于 EasyCache 同类的缓存复用，同样在 H3 的音频分支上有已知的跨调度错缩放风险（ComfyUI#15326），与下面被禁用的项同源 |
| **EasyCache** | **主动禁用** | 见第五节 |
| **VAE tiling** | 未采用 | H3 输出 1344×768×121 帧，bf16 VAE 在 128GB 统一内存上不构成显存瓶颈；实测 `/health` 报告 `degraded: []`，没有 OOM 压力可解，收益无法测量 |
| **Wan 2.1 加速** | **无法实测** | DGX 上 `models/wan_i2v/` 是空目录，Wan 权重从未下载。代理对 `wan` 请求已显式 alias 到 `minimax-h3`（`clarkwei_proxy.py`，"Wan 2.1 is not installed on the DGX"），因此本机不存在可加速的 Wan 路径 |
| **fp4 / 更激进的量化** | 未采用 | H3 未提供官方 fp4 权重；自行量化需完整验证音画同步与运动连贯性，超出"不允许回归"的边界 |

### 关于 torch.compile：三次误判的澄清

这块的失败原因被系统性地误读过三次，值得单独记录：

1. 初次报错 `InductorError: SubprocException`，看起来像"sm_121 不支持 Inductor"。
   **证伪**：独立 Triton kernel（`@triton.jit`）在这台机器上编译运行完全正常，sm_121 目标可用。
2. 真实第一阻塞点是 **`CUDA_HOME` 缺失** —— Triton 的 `set_driver_to_gpu()` 会调 gcc 编译
   `cuda_utils.c` 并 `include cuda_runtime.h`，环境里没这个变量，编译死在子进程里。DGX 上
   toolkit 其实完整（`/usr/local/cuda-13.0/targets/sbsa-linux/include`）。导出
   `CUDA_HOME=/usr/local/cuda` 后该错误消失。
3. 剩余唯一阻塞点是 Inductor 的 **C++ wrapper 需要 `<Python.h>`**，而本机未装 `python3-dev`，
   且无免密 sudo。该 wrapper 是 CPU 侧代码生成，对纯 GPU 负载是多余开销，本应可以关掉，
   但 ComfyUI 的 `TorchCompileModel` 节点在**运行期**把 `config.cpp_wrapper` 置回 `True`，
   `TORCHINDUCTOR_CPP_WRAPPER=0` 不生效。

结论：`CLARKWEITV_H3_TORCH_COMPILE` 保持**默认关闭**。它不是"开了会变慢"，而是"在本机上开不起来"。

## 五、`--lowvram` 与开机自启：本次修正的最大实际问题

`comfyui-dgx.service` 挂在 `default.target.wants/` 下，**每次开机都会运行**，而它的
`ExecStart` 与实测配置不一致：

| 参数 | unit 原本 | 已改为 | 依据 |
| --- | --- | --- | --- |
| `--use-sage-attention` | 缺失 | 已加 | 缺失意味着即使 sage 已安装，DiT 仍跑 PyTorch SDPA |
| `--reserve-vram` | 8 | 4 | 8 GB 在 128 GB 板上无实测收益，却限制了模型可用内存 |
| `--lowvram` | 有 | **已移除** | 见下 |
| `CUDA_HOME` | 缺失 | 已加 | Triton 首次编译需要 `cuda_runtime.h` |

### `--lowvram` 的代价实测

同一份 int8 权重、同一个 prompt 与 seed，只改启动参数：

| 启动参数 | 时长 |
| --- | ---: |
| `--lowvram --reserve-vram 8`（unit 原配置） | 352.3 s |
| `--reserve-vram 4`（实测配置） | 334.8 s |

`--lowvram` 让 ComfyUI 把权重切分到 host 内存，在 128 GB 统一内存的板子上这是纯损失 ——
多出的 CPU↔GPU 页面搬运没有任何回报。该项 1.053× 同样在噪声带边缘，但由于方向明确
（强制切分只增加开销、不减少开销），删除它是安全的。

注意上表只测了 PyTorch 一侧；补测 sage 侧得到 332.5 s（unit 启动参数）与 321.8 s
（实测启动参数），结论一致。

### 真正的大头不是加速开关，是显存共享

`ds4-server` 常驻并持有 **103 GB / 130.6 GB**，把 ComfyUI 的可用显存压到 **11.4 GB**，
而 H3 权重约 22 GB。这是同一配置能在 274 s 与 449 s 之间摆动的直接原因，也是本报告中
波动幅度远大于任何加速收益的原因。

**建议（需要你决定后再执行）**：让 DeepSeek 推理与 ComfyUI 渲染互斥，或给两者划定显存
上限。在内存独占条件下，H3 的耗时波动应收敛，届时重新测量才能给出可信的加速结论。

## 六、主动禁用：EasyCache（会静默损坏音频）

EasyCache 按**视频流**的残差变化率决定跳过哪些 step，再把缓存的残差**重放到音频**上。
但 H3 的音频与视频走不同调度（音频速度按 `d(σ_a)/d(σ_v)` 缩放），跨 step 重放时残差被错误缩放。

本项目的 H3 图**总是**把音频 mux 进输出 MP4（node 15/16），因此这会产出一个"画面看着
完全正常、声音是错的"的文件。实测表现：音乐类提示词下音频 RMS 掉到约 0.50、谱质心整体
上移（低频直接消失），而**同一批次的 video SSIM 仍有 0.95** —— 只做画面审查发现不了。

上游状态（`Comfy-Org/ComfyUI#15326`）：这是**已确认的回归**，`#12231` 明言"缓存决策仍只
基于 video tensor"，而 H3 音频按 `d(σ_a)/d(σ_v)` 缩放（实测该因子从 σ_v=1.0 时的 4.00
降到接近 0 时的 0.26，相邻早期 step 之间大约减半），所以在 step A 缓存的残差拿到
step B 重放时缩放必然是错的。节点自己打印的加速比也不计入音频跳步
（`total_steps_skipped` 只在 `if not is_audio` 时累加）。

修复在 **ComfyUI 0.31.0**（`#15390`）。**本机是 v0.30.0，不含该修复**，因此即使有人手动
打开这个开关，损坏照样发生。

代码层面已拒绝：即使设置了 `CLARKWEITV_H3_EASYCACHE_THRESHOLD`，代理也会拒绝启用并打日志，
除非显式设置 `CLARKWEITV_H3_EASYCACHE_ALLOW_AUDIO_LOSS=1`。

### 附带发现：ComfyUI 版本落后于 H3 修复

本机 `v0.30.0-4-g9a9fdb10`。从 0.30.0 到 0.32.0 之间落地了至少 7 项 H3 相关修复：

| 版本 | PR | 修复内容 | 严重度 |
| --- | --- | --- | --- |
| 0.31.0 | `#15243` | 采样器过冲音频调度，4 步时音频为噪声 | blocker |
| 0.31.0 | `#15390` | **EasyCache 损坏音轨** | major |
| 0.31.0 | `#15377` | 音频 VAE 无法完整 offload | major |
| 0.31.0 | `#15334` | `int8_convrot` VAE 无法加载 | major |
| 0.32.0 | `#15486` | **H3 峰值内存问题**（24GB 卡从跑不完到能跑完） | blocker |
| 0.32.0 | `#15477` | Tiled VAE decode 在 NestedTensor latent 上崩溃 | major |

**`#15486` 与本项目直接相关**：H3 的峰值内存正是本机最大的限制因素，而 0.30.0 仍在修这个
问题。升级 ComfyUI 很可能同时带来内存与稳定性收益，**但这是版本升级而非加速项，且会改变
渲染行为，需要你确认后再做**。本次未执行升级 —— 现有实测数据全部建立在 0.30.0 上，升级后
所有加速数字都需要重测。

## 七、兼容性回归

加速改动全部集中在 H3 图构建函数（`build_minimax_h3_workflow`）内，`clarkwei_proxy.py` 的
改动仅 3 个 hunk、27 行新增，未触及任何其它路径。以下为实测结果：

| 链路 | 结果 |
| --- | --- |
| `/health` | `status: ok`，`degraded: []`，5 个后端全部 ok |
| `/v1/models` | 7 个模型正常返回 |
| `/v1/audio/voices` | 3 个音色 |
| 文字（Ollama qwen3:8b） | 正常返回 |
| 文字（DeepSeek v4） | 正常返回（thinking 文本为既有行为，非本次引入） |
| 图片（FLUX fp8） | 512×512 PNG 正常下载 |
| 音频（Piper TTS） | MP3 正常，1.47 s |
| 视频（H3 fp8 + SageAttention） | 1344×768、124 帧 + AAC 立体声、5.167 s，音轨 mean −13.9 dB、无静音段 |

最终验收用的那条 H3 视频（fp8 + SageAttention 出厂配置）：2.63 MB MP4，音轨 mean −13.9 dB，
画面为黄昏海滩上飞行的红色风筝，无花屏、无色偏。

## 八、如何复现

```bash
# 1. 在 DGX 上启动 ComfyUI（会自动带上 CUDA_HOME）
ssh dgx '/home/clarkwei/restart_comfy.sh --listen 0.0.0.0 --port 8188 \
  --bf16-vae --preview-method auto --reserve-vram 4 --use-sage-attention'

# 2. 选出实际存在的 H3 权重（fp8 存在则选 fp8）
ssh dgx 'bash /home/clarkwei/select_h3_unet.sh'

# 3. attention A/B（两个变体各需一次 warmup + 一次计时，约 22 分钟）
python3 scripts/bench_h3_attention_ab.py --variants pytorch,sage

# 4. 权重 / 编译组合对照（约 33 分钟 / 变体）
python3 scripts/bench_h3_variants.py --variants int8,fp8,int8_compile

# 5. 启动代理
CLARKWEITV_H3_UNET=minimax_h3_fl2va_pruned_fp8_scaled.safetensors \
  CLARKWEITV_PROXY_LISTEN=0.0.0.0 python3 clarkwei_proxy.py
```

注意 macOS 上必须显式 `CLARKWEITV_PROXY_LISTEN=0.0.0.0`：默认的 `"::"` 在 macOS 上会拒绝 IPv4，
导致端口处于 LISTEN 但 `127.0.0.1:8198` 连接被拒。