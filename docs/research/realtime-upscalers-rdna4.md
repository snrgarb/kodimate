# Real-time upscaler candidates for RDNA4 at 2160p

Date: 2026-11-08 · Ticket: #98 (map #96) · Feeds: #101 (A/B prototype)

Question: which upscalers can realistically run in real time when taking live broadcast
(720p50/60, 1080i deinterlaced to 1080p50, 1080p50/60, SDR) to 3840×2160, on the HTPC's
RX 9070 XT (Navi 48, RDNA4, Mesa radeonsi/RADV), *inside Kodi's renderer* (kodi-cb1, Kodi 22)?
For each candidate: GPU cost per frame, latency, licence fit with Kodi's GPL-2.0-or-later,
how it behaves on compressed broadcast, and how hard it is to embed.

## Verified against

Kodi / HTPC (primary):
- `xbmc/cores/VideoPlayer/VideoRenderers/LinuxRendererGLES.cpp`, `LinuxRendererGL.cpp`,
  `VideoShaders/VideoFilterShaderGL*.cpp`, `system/shaders/GLES/2.0/`, `xbmc/cores/VideoSettings.h`,
  `xbmc/windowing/gbm/WinSystemGbmGLESContext.cpp` (xbmc/xbmc `master`, fetched 2026-11-08)
- xbmc/xbmc PR [#27243 "Libplacebo"](https://github.com/xbmc/xbmc/pull/27243) (open, last update 2026-03-28)
- `~/projects/kodi-standalone-dv-patch` build flags: `-DCORE_PLATFORM_NAME=gbm -DAPP_RENDER_SYSTEM=gles`
- HTPC, read-only queries (2026-11-08): `eglinfo -B -p gbm` → *OpenGL ES 3.2 Mesa 26.2.5*, radeonsi
  gfx1201; `vulkaninfo` → RADV GFX1201; `pacman -Q libplacebo` → 7.360.1; `ffmpeg -filters` → `libplacebo` present;
  `guisettings.xml` → default `scalingmethod` 1 (= `VS_SCALINGMETHOD_LINEAR`), `hqscalers` 20.

Candidates (primary):
- AMD FSR1: [GPUOpen-Effects/FidelityFX-FSR](https://github.com/GPUOpen-Effects/FidelityFX-FSR) (MIT), [GPUOpen FSR page](https://gpuopen.com/fidelityfx-superresolution/) (perf table), [FidelityFX SDK FSR1 manual](https://gpuopen.com/manuals/fidelityfx_sdk/fidelityfx_sdk-page_techniques_super-resolution-spatial/)
- NVIDIA NIS: [NVIDIAGameWorks/NVIDIAImageScaling README](https://github.com/NVIDIAGameWorks/NVIDIAImageScaling) (MIT)
- libplacebo: [`opengl.h`](https://code.videolan.org/videolan/libplacebo/-/blob/master/src/include/libplacebo/opengl.h), [`shaders/custom.h`](https://code.videolan.org/videolan/libplacebo/-/blob/master/src/include/libplacebo/shaders/custom.h), [`meson.build`](https://code.videolan.org/videolan/libplacebo/-/blob/master/meson.build) (LGPL-2.1+), [options doc](https://libplacebo.org/options/)
- FSRCNNX: [igv/FSRCNN-TensorFlow](https://github.com/igv/FSRCNN-TensorFlow) + release 1.1 `FSRCNNX_x2_8-0-4-1.glsl` (file header: LGPL-3.0-or-later; repo: GPL-3.0)
- RAVU: [bjin/mpv-prescalers README](https://github.com/bjin/mpv-prescalers) (LGPL-3.0)
- ArtCNN: [Artoriuz/ArtCNN README](https://github.com/Artoriuz/ArtCNN) + `GLSL/ArtCNN_C4F16.glsl` (MIT); author's [mpv upscaling metrics post](https://artoriuz.github.io/blog/mpv_upscaling.html)
- Anime4K: [bloc97/Anime4K README](https://github.com/bloc97/Anime4K) + [`md/GLSL_Instructions_Advanced.md`](https://github.com/bloc97/Anime4K/blob/master/md/GLSL_Instructions_Advanced.md) (MIT)
- Real-ESRGAN: [xinntao/Real-ESRGAN](https://github.com/xinntao/Real-ESRGAN) `docs/anime_video_model.md`, `realesrgan/archs/srvgg_arch.py` (BSD-3)
- 2x_AnimeJaNai: [the-database/mpv-AnimeJaNai README](https://github.com/the-database/mpv-AnimeJaNai)
- AMD FSR4: [FidelityFX-SDK](https://github.com/GPUOpen-LibrariesAndSDKs/FidelityFX-SDK) `readme.md`, v2.4.0 release notes, `Kits/FidelityFX/docs/techniques/super-resolution-ml.md`, `docs/license.md`, repo tree (`Kits/FidelityFX/signedbin/`)
- AMD AMF: [GPUOpen-LibrariesAndSDKs/AMF](https://github.com/GPUOpen-LibrariesAndSDKs/AMF) `README.md`, `amf/doc/AMF_HQ_Scaler_API.md`, `amf/doc/AMF_VQ_Enhancer_API.md`, wiki `Driver Linux.md` and `FFmpeg and AMF HW Acceleration.md`
- RX 9070 XT peak throughput: [AMD product page](https://www.amd.com/en/products/graphics/desktops/radeon/9000-series/amd-radeon-rx-9070xt.html) (via search snippet: 48.7 TFLOPS FP32 vector, 195 TFLOPS FP16 matrix dense)

**Not measured.** No GPU timings were taken on the HTPC: live playback was running there during
this research, and a benchmark would have competed with whoever was watching. The dev box has no
GPU. Published per-frame numbers exist only for FSR1 and FSR4; everything else below is either a
vendor/author statement or a back-of-envelope estimate (marked *est.*). A ready-to-run benchmark
recipe for the HTPC is in [§7](#7-benchmark-recipe-for-101). Run it in #101 before trusting any *est.* number.

---

## 1. Where an upscaler can sit in kodi-cb1

kodi-cb1 is built for **GBM + GLES**, so video goes through `CLinuxRendererGLES` (VA-API frames
come in as EGL images via the `RendererVAAPIGLES` subclass). With any "HQ" scaling method,
`Render()` takes the `RQ_MULTIPASS` path:

1. `RenderToFBO()`: YUV→RGB at **source resolution** into an intermediate FBO. Its format comes from
   `videoplayer.hqscalerprecision`, so 10-bit/16F intermediates are already possible.
2. `RenderFromFBO()`: one draw of `m_pVideoFilterShader` (Kodi's orthogonal 4×4/6×6 convolution:
   Lanczos2/3, Spline36, cubic variants) from that FBO to the destination rect at 2160p.

**Insertion point:** replace step 2. Deinterlacing (VA-API VPP, or Kodi's shader bob) has already
happened by then, and the input is display-referred RGB at source size. That is exactly what FSR1,
NIS and the mpv-style shaders expect. Step 1 runs per field for shader bob, so at 1080i the
upscaler runs at the field rate (50/s).

Facts that decide how hard embedding is:

- **GLES 3.2 is available.** The GBM GLES context asks for ES 3 (`EGL_CONTEXT_CLIENT_VERSION 3`),
  and radeonsi on the HTPC exposes *OpenGL ES 3.2 / GLSL ES 3.20*. Compute shaders (ES 3.1+) and
  image load/store are therefore usable, which matters because NIS, ArtCNN and the faster RAVU
  variants are compute shaders.
- **libplacebo can live inside Kodi's GL context.** `pl_opengl_create()` wraps the *current*
  context (optional `get_proc_addr`, `make_current`/`release_current` for sharing it with host
  code). `pl_opengl_wrap()` wraps an existing GL texture or FBO as a `pl_tex` "without ownership",
  and the header notes that OpenGL's internal synchronisation means "no explicit synchronization is
  needed". Kodi's intermediate FBO texture can be the source and the output FBO the target.
  libplacebo then also brings `pl_mpv_user_shader_parse()`, so **one integration runs every mpv
  `.glsl` hook shader** (FSRCNNX, RAVU, ArtCNN, Anime4K, and the community FSR1/NIS ports) plus its
  own EWA scalers, anti-ringing and debanding. The HTPC already ships libplacebo 7.360.
  Caveat: libplacebo will change GL state, so Kodi's renderer has to re-establish what it relies on
  after the call.
- **Upstream Kodi has no libplacebo renderer.** PR #27243 is Windows/D3D11-only, open, and not
  merged (last activity 2026-03-28). Nothing to rebase onto; the patch would be our own.
- **There is no Vulkan video renderer on Linux** in Kodi master, so "Vulkan/libplacebo" only means
  libplacebo's GL backend here. Anything Vulkan-only (AMF, ncnn, FSR4) would need GL↔Vulkan interop
  through dmabuf or `GL_EXT_memory_object`, which is a large extra piece of work.
- **Baseline note for #101.** The HTPC's default `scalingmethod` is `1` = **bilinear**, not
  Lanczos3. The map's "Kodi's best built-in scaler" means Lanczos3 (`VS_SCALINGMETHOD_LANCZOS3`,
  6×6), so the A/B should switch the baseline to it explicitly.

## 2. Frame budget

| Output rate | Frame period | Practical upscaler budget (*est.*) |
|---|---|---|
| 50 fps (1080i→p50, 720p50, 1080p50) | 20.0 ms | ≤ ~8 ms |
| 60 fps | 16.7 ms | ≤ ~6 ms |

The headroom is for Kodi's own passes (YUV→RGB, GUI/OSD compositing at 2160p) and clock or
thermal variance. Spatial shaders add **no frames of latency**: they finish inside the frame being
presented. Only the temporal or queued ML paths below would add whole frames.

Scale factors: 1080→2160 is exactly 2×, so luma doublers fit it directly. 720→2160 is 3×, so a
doubler gives 1440p and a conventional scaler (EWA or Lanczos) does the remaining 1.5×. Anime4K-style
"double twice, then downscale" costs much more (see §4).

## 3. Candidate table

Cost legend: **pub.** = vendor/author published number; *est.* = derived from network size and
peak throughput (48.7 TFLOPS FP32 vector), assuming 20–50 % shader efficiency; not measured.

| Candidate | Kind | GPU cost per frame → 2160p | Latency | Licence vs GPL-2.0+ | Broadcast behaviour | Embed effort (Kodi GLES) |
|---|---|---|---|---|---|---|
| **libplacebo `ewa_lanczossharp`** (+ anti-ringing, deband) | polar (EWA) Jinc filter | no published ms; libplacebo labels it "(slow)" relative to orthogonal. *est.* ~1–3 ms | 0 frames | LGPL-2.1+ → compatible | No hallucination; anti-ringing (`antiringing_strength`) suppresses halos; `deband` is built in and the `high_quality` preset enables both. Softest of the "better" options. | Medium: link libplacebo, wrap Kodi FBOs (§1). Unlocks every row marked "via libplacebo". |
| **AMD FSR1** (EASU + RCAS) | edge-adaptive spatial + sharpen | **pub.** "0.40 ms or less" at 4K on an RX 6800 XT-class GPU (GPUOpen). The 9070 XT is at least that class. | 0 frames | MIT → compatible | AMD says the input should be anti-aliased and "noise free", and noise-adding passes belong *after* it. RCAS sharpens compression noise, blocking and mosquito noise. Tune sharpness down for broadcast. | Low: two passes. Upstream is HLSL/GLSL 4.50 compute (`GL_EXT_samplerless_texture_functions`), so it needs porting to GLSL ES 3.20 (or use the mpv port via libplacebo). |
| **NVIDIA NIS** (NVScaler) | 6-tap + 4 directional filters + adaptive sharpen | no published ms; same class as FSR1 (single compute pass, coefficient textures). *est.* < 0.5 ms | 0 frames | MIT → compatible | README: "sharpening algorithms can enhance noisy or grainy regions". Has an `NIS_NV12_SUPPORT` input path (unused here; Kodi converts to RGB first). | Low–medium: ships `NIS_Main.glsl` (compute), needs ES 3.1 compute plus two coefficient textures. |
| **FSRCNNX** x2 8-0-4-1 / 16-0-4-1 | small CNN, luma doubler | *est.* 8-0-4-1 ≈ 2.8 k MAC/LR px → 11.6 GFLOP at 1080p → ~0.5–1.2 ms; 16-0-4-1 ≈ 10 k MAC/LR px → 42 GFLOP → ~2–4 ms. Plus a chroma scaler and the 720p 1.5× step. | 0 frames | Shader files LGPL-3.0+ (repo GPL-3.0). Combined work must go out under GPLv3, which Kodi's "or later" allows. Moot while the patch is not distributed. | Trained on clean general imagery (General-100). Sharp, little ringing on clean input, but it reconstructs blocking and mosquito noise as "detail". Luma only. | Low via libplacebo (mpv hook format, 14 fragment passes). Hard to hand-port without it. |
| **RAVU** (`ravu-lite-ar`, `ravu-zoom-ar`) | RAISR-style learned filter bank | no published ms. Author: `gather/` and `compute/` variants are "generally faster". `ravu-zoom` renders at target resolution, so "much slower" than `ravu-lite` for 2×. *est.* ravu-lite-ar r3 ~1 ms | 0 frames | LGPL-3.0 → as FSRCNNX | `-ar` variants use libplacebo's anti-ringing and are the author's **recommended** ones "for footages with sharp edge and details". On the author's metric image: ravu-lite-ar-r3 39.41 dB vs lanczos 36.51 dB. `ravu-zoom` does arbitrary ratios, which helps 720p→2160p (3×). | Low via libplacebo (fragment/gather/compute variants). |
| **ArtCNN** C4F16 / C4F32 (incl. `_DS` / `_DN`) | small CNN, luma doubler | *est.* C4F16 ≈ 12 k MAC/LR px → ~51 GFLOP at 1080p → ~2–5 ms; C4F32 ≈ 48 k → ~197 GFLOP → **~8–20 ms** (too slow at 1080p60; maybe OK at 720p) | 0 frames | MIT → compatible | Best metric scores in the author's test (C4F32 43.47 dB, C4F16 42.68 dB vs lanczos 36.51 dB), but **trained for anime**. `_DN` variants denoise and soften. Live-action broadcast is out of its training domain: needs eyes in #101. | Low via libplacebo: compute shaders (`//!COMPUTE`), needs ES 3.1, so fine on the HTPC. |
| **Anime4K** v4 | CNN restore + upscale chain | Author: each size step "doubles the processing time"; shaders after a 2× step cost 4×. Published perf chart is Vega64-only and anime-only. *est.* Mode A (M/L) at 1080p→2160p several ms | 0 frames | MIT → compatible | Author: "optimized for native 1080p anime", "not optimized for downscaled 720p", and its own docs warn modes "can amplify ringing / banding". Designed for line art; wrong domain for live TV. | Low via libplacebo. |
| **Real-ESRGAN compact** (`realesr-animevideov3`, `general-x4v3`, SRVGGNetCompact) | GAN-trained CNN | *est.* ~0.6 M MAC/LR px (64 feat × 16 conv) → ~2.5 TFLOP per 1080p frame: ≥ 13 ms even at 100 % of the 195 TFLOPS FP16 matrix peak, ~50 ms on vector ALUs. Not real time at 50 fps. | ≥ 1 frame (separate runtime, queued) | BSD-3 (code); runtime-dependent | Good on degraded input, prone to hallucinated texture and "painted" faces on live action. | **High**: no GL path. Needs ncnn-Vulkan or ONNX Runtime (ROCm/MIGraphX) plus GL↔Vulkan interop. |
| **2x_AnimeJaNai** (SPAN / compact) | ML doubler | Author's minimum GPUs for real-time 1080p→4K: RTX 3060 (Performance) to RTX 4090 (Quality), via **TensorRT**. On Linux: "NVIDIA GPUs only, since DirectML is Windows-only". | ≥ 1 frame | model licence unspecified on GitHub (`NOASSERTION`) | Anime-only training. | **Not possible** on this AMD/Linux box with the shipped runtimes. |
| **AMD FSR4** (FSR Upscaling 4.1.2) | temporal ML upscaler (FP8 on RDNA4) | **pub.** 1316 µs at 3840×2160 on RX 9070 XT (perf mode) | temporal (history) | Binary-only "signed binary distribution"; licence forbids reverse engineering. | Needs a **depth buffer, per-pixel motion vectors and camera jitter** from a renderer. Decoded video has none of these. | **Not usable**: Windows DLLs only (`amd_fidelityfx_upscaler_dx12.dll` / `_vk.dll`, no `.so`), and the inputs don't exist for video. |
| **AMD AMF HQ Scaler** (`VIDEOSR1_0`) | AMD's video SR | no published ms | ≥ 1 frame (AMF submit/query) | Proprietary AMF runtime under EULA (separate `amf_installer` script since driver 25.20) | AMF docs: VideoSR1.0 "is based on FSR 1.0", so no quality gain over FSR1 itself. VideoSR1.1 is DX11/DX12 only ("exposed purely for experimental use"). | **Poor**: Linux runtime targets Ubuntu/RHEL/SLES; release notes claim RADV support for VideoConverter/HQScaler/Encoder. Vulkan/OpenCL surfaces only, so GL interop is needed. Not packaged for CachyOS. |
| **AMD AMF VQ Enhancer** | ML-ish deblock/"reconstruct" (no upscale) | no published ms | ≥ 1 frame | as above | Purpose-built for broadcast pain: "removing/reducing the blocking artifacts introduced by AVC/HEVC compression with low bit rate". | **Unverified on Linux**: the API doc lists Vulkan/OpenCL engines, but no AMF release note claims Linux/RADV support for VQEnhancer (only for VideoConverter/HQScaler/Encoder). Same interop and EULA problems as HQ Scaler. |

## 4. Notes per candidate

### libplacebo EWA (`ewa_lanczossharp`) with anti-ringing and deband
The safest step up from Kodi's Lanczos3. A polar (2-D, radially symmetric) filter avoids the
"jaggy diagonal / ringing cross" signature of separable Lanczos. libplacebo's `high_quality` preset
is exactly "upscaler `ewa_lanczossharp` + `deband=yes`", intended for "machines with a discrete GPU".
Anti-ringing (`antiringing_strength`, 0–1; the ArtCNN author found ~0.8 the sweet spot) is the main
defence against broadcast halos. Debanding (default threshold 3, radius 16, grain 4) suits
low-bitrate gradients (studio backdrops, sky). It invents no detail, so it can't hallucinate.
Expect "cleaner and a bit sharper" rather than "4K-looking".

### FSR1 and NIS
Both are single-frame edge-adaptive scalers with a built-in sharpener, designed for *clean,
anti-aliased game frames*. They are the cheapest "visibly sharper" options; FSR1 has an AMD
upper-bound cost of ≤ 0.4 ms at 4K on a 6800 XT-class card. Both vendors warn that the sharpener
amplifies noise and grain, which on IPTV means macroblock edges, mosquito noise around captions and
tickers, and deinterlacing jaggies. For the A/B, run RCAS/NIS sharpness well below the game
defaults, and consider libplacebo deband *before* the scaler. FSR1 is also what AMD itself ships for
video (AMF VideoSR1.0 "is based on FSR 1.0"), so a native FSR1 shader replaces the AMF route
without the proprietary runtime.

### FSRCNNX, RAVU, ArtCNN (mpv "prescalers")
All three are luma doublers written as mpv user shaders. Through libplacebo they embed "for free";
without it each is a multi-pass port with hand-managed intermediate textures (FSRCNNX is 14 hooks;
ArtCNN C4F16 is 8 compute passes and ~213 KB of GLSL, mostly baked weights).

- **RAVU-lite-ar** is the best cost/benefit of the three for broadcast. It is a learned filter bank,
  not a deep net, so it is cheap and predictable, and its `-ar` variants clamp ringing. `ravu-zoom-ar`
  handles the 3× 720p case in one step, at higher cost because it runs at target resolution.
- **FSRCNNX 8-0-4-1** is cheap; 16-0-4-1 is sharper and ~3.5× the work. Both pull compression
  artefacts into the output as "detail".
- **ArtCNN** wins the author's objective test by ~3–4 dB over RAVU and ~6–7 dB over Lanczos, but on
  a single anime image. Its `_DN` (denoise) variants are the interesting ones for broadcast. C4F32
  at 1080p60 is probably over budget; C4F16 should fit.

None of them handle chroma by default. Chroma stays on a conventional scaler, which is fine for
viewing distance (ArtCNN has `Chroma` models if needed).

### Anime4K
Excluded for live TV: its author scopes it to native-1080p anime, and the docs list ringing and
banding amplification and texture blurring as failure modes. Listed for completeness only.

### ML video upscalers (Real-ESRGAN-style, AnimeJaNai)
No realistic path. The compact Real-ESRGAN network needs ~2.5 TFLOP per 1080p frame. Even on the
9070 XT's FP16 matrix units that is ≥ 13 ms at an impossible 100 % efficiency, before any interop.
The community real-time players that do run such models need TensorRT on RTX 3060–4090-class NVIDIA
cards, and on Linux they are NVIDIA-only. Adding an ML runtime (ncnn-Vulkan, ONNX Runtime with
ROCm/MIGraphX) to Kodi means a second GPU API, queued frames (latency), and a far larger patch to
carry across CB1 rebases.

### AMD's own offerings
- **FSR4** is a temporal *game* upscaler. It requires depth, per-pixel motion vectors and sub-pixel
  jitter, none of which a video decoder provides, and it ships as signed **Windows DLLs only**
  (`Kits/FidelityFX/signedbin/*.dll`, including the new `_vk.dll`; no Linux library). Its 1.3 ms cost
  at 4K on the 9070 XT is a useful reference point for "what ML upscaling costs on this card" (FP8
  WMMA, heavily optimised by AMD), but it is **not usable for video on Linux**.
- **AMF HQ Scaler / VideoSR** is FSR1-based. The proprietary runtime is installed separately on
  Ubuntu/RHEL/SLES on top of RADV, works on Vulkan/OpenCL surfaces only, and ffmpeg's `sr_amf`
  filter is its consumer-facing form. It adds nothing over a native FSR1 shader.
- **AMF VQ Enhancer** is the one AMD component aimed at broadcast artefacts (deblocking low-bitrate
  AVC/HEVC). Linux support is undocumented in the release notes, it is proprietary, and it would need
  Vulkan interop. Park it, and revisit only if the A/B shows blocking is the dominant problem *and*
  libplacebo deband plus a `_DN` CNN don't solve it.

## 5. Broadcast-specific risks (apply to every candidate)

- **Compression artefacts.** Everything with a sharpener or a learned "detail" prior (FSR1/RCAS,
  NIS, FSRCNNX, ArtCNN-DS, Anime4K) can make blocking, mosquito noise and banding *more* visible at
  2160p on a large TV. Mitigations available without ML: libplacebo `deband` before scaling,
  anti-ringing, lower sharpness, ArtCNN `_DN` variants. Per-Channel hints (map #96 "gating
  contract") may be worth it here: a high-bitrate 1080p channel and a starved 720p channel want
  different sharpness.
- **Interlaced sources.** Upscaling happens after deinterlacing. Residual comb or jaggy artefacts
  from bob or weave are high-frequency edges that edge-adaptive scalers *reinforce*. The A/B should
  include a 1080i sports or ticker clip with the deinterlacer Kodi actually uses on the HTPC
  (VA-API VPP vs shader bob). The upscaler then runs at the 50 Hz field rate.
- **Overlay text.** Station logos, tickers and lower-thirds are sharp synthetic edges baked into the
  video, where ringing and halos are most visible. They are a good stress target.

## 6. Ranked shortlist for #101

1. **libplacebo-in-Kodi (GL backend) with `ewa_lanczossharp` + anti-ringing (~0.8) + deband.**
   This is the platform choice as much as a scaler: one wrap of Kodi's FBOs gives a quality step
   over Lanczos3 with no hallucination risk, and it also makes candidates 2–4 nearly free to try.
   Cost *est.* ~1–3 ms. LGPL-2.1+.
2. **RAVU-lite-ar (r3) for 2×, `ravu-zoom-ar` for 720p→2160p**, via libplacebo's mpv-shader
   loader. Cheap learned filter with built-in anti-ringing, clearly ahead of Lanczos on the author's
   metric (~+2.9 dB), and least likely to amplify compression noise. LGPL-3.0 (fine while the patch
   stays local; GPLv3 if distributed).
3. **ArtCNN C4F16 (try `_DN` and plain)**, via libplacebo. Strongest objective doubler that fits
   the budget (*est.* 2–5 ms at 1080p), MIT. The open question is how anime-trained weights behave
   on live action: decide by eye.
4. **AMD FSR1 (EASU + low-strength RCAS)** as the cheap control: ≤ 0.4 ms, MIT, native GLSL port
   possible without libplacebo. It is the fallback if the libplacebo integration proves too
   invasive for CB1 rebases, and it is "what AMD ships for video" (AMF VideoSR1.0).

Rejected for this map: Anime4K (anime-only scope), FSRCNNX (dominated by RAVU/ArtCNN on quality
per cost, and it reconstructs artefacts), NIS (same niche as FSR1, no advantage on AMD), all ML
runtimes (Real-ESRGAN, AnimeJaNai: not real-time and/or no AMD Linux runtime), FSR4 (temporal,
Windows-only binaries), and AMF HQ Scaler and VQ Enhancer (proprietary, Vulkan-interop only;
HQ Scaler = FSR1; VQ Enhancer's Linux support unverified).

## 7. Benchmark recipe for #101

Run this on the HTPC **when nobody is watching** (it competes with Kodi for the GPU). The ffmpeg
there already has the `libplacebo` filter, which uses the same shader code a Kodi integration would.
This measures GPU throughput per candidate at the real resolutions. Use a short 1080p50 broadcast
recording (`in.ts`):

```bash
# baseline: Lanczos (orthogonal), then EWA, then mpv hook shaders
for up in lanczos ewa_lanczossharp; do
  ffmpeg -hide_banner -benchmark -init_hw_device vulkan -i in.ts -t 20 \
    -vf "hwupload,libplacebo=w=3840:h=2160:upscaler=$up:antiringing=0.8:deband=1,hwdownload,format=yuv420p" \
    -f null - 2>&1 | grep -E 'frame=|bench'
done
ffmpeg -hide_banner -benchmark -init_hw_device vulkan -i in.ts -t 20 \
  -vf "hwupload,libplacebo=w=3840:h=2160:custom_shader_path=ravu-lite-ar-r3.hook,hwdownload,format=yuv420p" \
  -f null - 2>&1 | grep -E 'frame=|bench'
```

Compare fps with and without the shader. `hwdownload` costs the same in every run, so the
*difference* is the upscaler cost. For true per-pass GPU time, use mpv's stats page 2 (`--vo=gpu-next`,
`Shift+I` then `2`) from a VT with Kodi stopped. Note that the ffmpeg route runs libplacebo on Vulkan
(RADV), while a Kodi patch would run it on GL (radeonsi), so treat the timings as indicative
rather than exact. ffmpeg's own help for the filter (ffmpeg n9.0.2 on the HTPC) describes
`antiringing` as "for non-EWA filters", so check whether it has any effect on `ewa_lanczossharp`
there before reading the EWA row as "with anti-ringing".

## 8. Open questions

- Real per-frame cost of ewa_lanczossharp, RAVU, ArtCNN C4F16/C4F32 on gfx1201 (only *est.* here).
- How ArtCNN `_DN` and RAVU behave on low-bitrate live action (only anime metrics exist).
- Whether libplacebo's GL state changes coexist cleanly with Kodi's GLES renderer and GUI compositing
  (incl. the cb1 HDR/DV paths, which must stay untouched). This feeds #96's "patch design".
- Which deinterlacer Kodi uses for 1080i on the HTPC (VA-API VPP vs shader bob), since it
  determines what artefacts reach the upscaler.
