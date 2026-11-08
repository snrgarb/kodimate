# kodi-cb1 video render path: where an upscaling pass can go

Date: 2026-11-08 · Ticket: #97 (map #96)

Question: how does kodi-cb1 (Kodi 22 "Piers" + CroqueMr's CB1 Dolby Vision patches) get a
VA-API-decoded SDR 720p / 1080i / 1080p frame onto the 3840×2160 output of the HTPC (RX 9070 XT,
CachyOS, GBM)? Which renderer, which deinterlace and scale stages, where do Kodi's built-in
scalers live, where can an extra SDR-only upscaling pass go, and where does the DV/HDR path
branch off? Is there prior art?

## Verified against

All line numbers are in the **patched** tree, rebuilt read-only in a scratch directory the way
`kodi-cb1`'s `PKGBUILD` `prepare()` does it: Kodi `28ea2eac1eb7af8fdcbd2672d933ce87f594be79`
(the tarball in `~/projects/kodi-standalone-dv-patch/build/pkgs/kodi-cb1/`) + the 28 patches in
`PKGBUILD` order (all applied cleanly), and CB1 from `cb1-ecc91353ea.tar.gz`.
`pins.env` pins `FORK_COMMIT=ecc91353ea90fc5ce95b5dfe941890befb11dd28`. The checkout at
`~/projects/kodi-standalone-dv-patch/build/libreelec-x86-dv` is at that commit.
(`~/projects/libreelec-x86-dv` is an older checkout, `7004965`, that does not have that commit.
It was not used for line numbers.)

- `xbmc/cores/VideoPlayer/VideoRenderers/LinuxRendererGLES.cpp` (Configure 177-301,
  SelectScalingMethod 814-843, UpdateVideoFilter 845-1040, LoadShaders 1042-1166, Render
  1298-1378, RenderSinglePass 1380-1488, RenderToFBO 1490-1667, RenderFromFBO 1669-1752,
  ScalingAboveThreshold / Supports 2316-2370)
- `xbmc/cores/VideoPlayer/VideoRenderers/HwDecRender/RendererVAAPIGLES.cpp` (Register 43-76,
  Configure 90-138, GetShaderFormat 173-208, LoadShadersHook / RenderHook 210-219, UploadTexture
  495-593)
- `xbmc/cores/VideoPlayer/DVDCodecs/Video/VAAPI.cpp` (deint method list 2070-2083, PreferPP /
  InitCycle 2181-2280, CVppPostproc 2531-3020, CFFmpegPostproc 3057-3310)
- `xbmc/cores/VideoPlayer/VideoRenderers/VideoShaders/VideoFilterShaderGLES.cpp` (72-125),
  `YUV2RGBShaderGLES.cpp` (301-365), `ConvolutionKernels.cpp`
- `system/shaders/GLES/2.0/gles_convolution-4x4.frag`, `gles_convolution-6x6.frag`,
  `gles_yuv2rgb_basic.frag`, `gles_yuv2rgb_bob.frag`, `system/shaders/GLES/3.1/gles310_yuv2rgb_filter.frag`
- `xbmc/cores/VideoSettings.h` (enums 24-106)
- `xbmc/windowing/gbm/WinSystemGbmGLESContext.cpp` (WantsNativeOutput / DVBridgeRequested
  1145-1175, capability probe 1196-1240), `xbmc/cores/VideoPlayer/DVDCodecs/Video/DVOutputSelection.h`
  (SelectOutput 18-80)
- `xbmc/cores/VideoPlayer/VideoRenderers/DVBridgeGLES.cpp` (libplacebo context 293-340),
  `DVBridgeVAScaler.cpp` (stub)
- `xbmc/cores/VideoPlayer/VideoRenderers/RenderManager.cpp` (field dispatch 1105-1147)
- CB1 `src/dvbridge_render.c` (libplacebo `pl_render_image` calls), CB1 `src/CMakeLists.txt`
- `kodi-cb1` `PKGBUILD` `build()`: `-DCORE_PLATFORM_NAME=gbm -DAPP_RENDER_SYSTEM=gles -DENABLE_VAAPI=ON -DENABLE_DVBRIDGE=ON`
- libplacebo `e2972fd` headers (`cb1-libplacebo` source tarball): `shaders/custom.h`, `opengl.h`
- HTPC, read-only, 2026-11-08: `~/.kodi/temp/kodi.log`, `kodi.old.log`, `~/.kodi/userdata/guisettings.xml`
- GitHub `xbmc/xbmc` PRs via `gh`: #27243, #28784, #23336, #24611, #28070, #28162, and the
  RetroPlayer video-filter PRs (#30084, #30178)

---

## 1. The path today, stage by stage (SDR, VA-API, HTPC settings)

```
demux → FFmpeg h264/hevc + VA-API hwaccel (Kodi's VAAPI::CDecoder, NOT the DRM-PRIME decoder)
      → VAAPI::COutput: postproc
           progressive: CSkipPostproc (VA surface passed through)
           interlaced : CVppPostproc  (VA-API VPP deinterlace, output = source size)
      → CRenderManager → CRendererVAAPIGLES (derived from CLinuxRendererGLES)
           UploadTexture: vaExportSurfaceHandle → EGLImage → GL_R/GL_RG textures (zero-copy)
           Render():   [CB1 DV/HDR branch → CB1/libplacebo, returns early]
                       ordinary path:
                         RQ_SINGLEPASS: YUV→RGB + scale to dest rect in one draw   ← HTPC today
                         RQ_MULTIPASS : RenderToFBO (YUV→RGB at source size)
                                        → RenderFromFBO (convolution scaler to dest rect)
      → GUI back buffer, 3840×2160 GBM/EGL surface → DRM/KMS
```

### Renderer: GLES on GBM, no DRM-PRIME, no libplacebo for SDR

- Build: `kodi-cb1` is configured `-DCORE_PLATFORM_NAME=gbm -DAPP_RENDER_SYSTEM=gles`
  (`PKGBUILD` `build()`). The HTPC log has `GL_VERSION = OpenGL ES 3.2 Mesa 26.2.5`,
  `GL_RENDERER = AMD Radeon RX 9070 XT (radeonsi, gfx1201, ACO, …)`.
- Decoder: `videoplayer.useprimedecoder=false`, `usevaapi=true`, `prefervaapirender=true`
  (`guisettings.xml`). So decoding goes through Kodi's own `VAAPI::CDecoder`, and the renderer
  registered under `"vaapi"` is `CRendererVAAPIGLES` (`RendererVAAPIGLES.cpp:43-76`). That is
  a subclass of `CLinuxRendererGLES`. `RendererDRMPRIME` / `VideoLayerBridgeDRMPRIME` (the
  video-on-a-KMS-plane path) are not used.
- The VA surface is imported zero-copy as EGLImages: Y as one texture and interleaved CbCr as the
  other. `GetShaderFormat()` returns `SHADER_NV12_RRG` for NV12/P010
  (`RendererVAAPIGLES.cpp:173-208`, `UploadTexture` 495-593). `LoadShadersHook()` and
  `RenderHook()` both return `false` (210-219), so all shading is in `CLinuxRendererGLES`.
- **libplacebo is linked into kodi-cb1, but only CB1 uses it.** `CDVBridgeGLES::Context`
  creates a `pl_opengl` on Kodi's own EGL display and context
  (`DVBridgeGLES.cpp:293-314`, `pl_opengl_create(... egl_display = eglGetCurrentDisplay(),
  egl_context = eglGetCurrentContext())`). CB1's `dvbridge_render.c` then calls
  `pl_render_image` for DV reconstruction, HDR10→DV and HDR10 conversion. SDR never reaches it
  (section 3). The libplacebo build is CroqueMr's fork (`cb1-libplacebo`, `e2972fd` + 20 patches,
  API 372). It adds `cb1_*` fields to `pl_render_params`, and CB1's CMake fails without them
  (`CB1 src/CMakeLists.txt:6-30`).
- Output: `videoscreen.limitguisize=0` ("Unlimited", `system/settings/linux.xml:217-228`) and
  `videoscreen.screenmode` 3840×2160. The GUI surface is therefore 2160p, and **the whole
  1080→2160 (or 720→2160) scale happens in Kodi's GLES shader**. The display controller does not
  scale. On a channel the HTPC switches the mode to 3840×2160 @ 50 Hz
  (`Display resolution ADJUST : 3840x2160 @ 50.000000 Hz` in the log;
  `adjustrefreshrate=2`).

### Deinterlace stage (1080i): VA-API VPP in the decoder output thread, before the renderer

- `COutput::InitCycle` (`VAAPI.cpp:2201-2280`): when interlaced frames have been seen and
  the method is not NONE, it creates a `CVppPostproc` (VA-API `VAEntrypointVideoProc`) for the
  `VAAPI_*` methods. For `DEINTERLACE` (bwdif in software via an FFmpeg filter graph, 3171-3194)
  or `RENDER_BOB` it creates a `CFFmpegPostproc`.
- Default method resolution: the HTPC's `defaultvideosettings/interlacemethod` is `1` =
  `VS_INTERLACEMETHOD_AUTO` (`VideoSettings.h:25`). `AUTO` is never in the supported list, so
  `InitCycle` falls back to `VS_INTERLACEMETHOD_VAAPI_BOB` (2218-2221). The process-info
  default is also `VAAPI_BOB` (2080). The methods on offer are whatever the driver reports from
  `vaQueryVideoProcFilterCaps` (Bob / MotionAdaptive / MotionCompensated → `VAAPI_BOB` /
  `VAAPI_MADI` / `VAAPI_MACI`, 2587-2630). **So 1080i on the HTPC today is VA-API Bob at field
  rate, unless a user picks something else.** The teardown line
  `CB1 VAAPI output teardown: … postproc=true` in `kodi.old.log` shows that a postproc was
  active.
- VPP output is the same size as the input: `surface_region = output_region = surfaceWidth ×
  surfaceHeight`, `filter_flags = 0` (2832-2840). No VPP scaling happens. The renderer therefore
  receives **progressive 1920×1080 frames at 50 fps** (for 50i). This is the key fact for the
  insertion point: everything after `UploadTexture` is already progressive.
- With `RENDER_BOB` (only via `CFFmpegPostproc`), the renderer does the field split itself:
  `CRenderManager::Render` calls `RenderUpdate` with `RENDER_FLAG_TOP/BOT`
  (`RenderManager.cpp:1105-1147`), and `RenderSinglePass` uses `m_pYUVBobShader`
  (`gles_yuv2rgb_bob.frag`). An upscaler patch should require a VPP or bwdif method for
  Kodimate playback and not support render-bob.

### Scale stage and where Kodi's built-in scalers live

All of this is in `CLinuxRendererGLES`. The CB1 diff against stock `28ea2ea` here is small: CB1
only moved the `AUTO` / `Supports()` logic into `SelectScalingMethod()`, and upstream code does
the scaling.

- Method selection: `SelectScalingMethod()` (814-843) and `UpdateVideoFilter()` (845-1040).
  - `NEAREST` / `LINEAR`: `RQ_SINGLEPASS`. The scale is the GL texture filter in the YUV→RGB
    draw.
  - `LANCZOS3_FAST` / `SPLINE36_FAST` ("Lanczos3 - Fast" in the UI, formerly "Lanczos3
    optimised"): on GLES ≥ 3.1 with NV12/NV12_RRG/YV12 this is also `RQ_SINGLEPASS`, through
    `YUV2RGBFilterShader` (`gles310_yuv2rgb_filter.frag`, a combined YUV→RGB + 4-tap
    `textureGather` convolution, `YUV2RGBShaderGLES.cpp:351-365`). Upstream PR #24611 "GLES:
    Implement fast HQ video scalers" added it.
  - `LANCZOS2`, `LANCZOS3`, `SPLINE36`, the `CUBIC_*` variants: `RQ_MULTIPASS`. The first pass
    is `RenderToFBO` (YUV→RGB into an FBO **at source size**; format from `hqscalerprecision`,
    `GL_RGB10_A2` or `GL_RGBA16F`, added by upstream PR #28070). The second pass is
    `RenderFromFBO`, which uses `ConvolutionFilterShader` (`VideoFilterShaderGLES.cpp:72-125`,
    `gles_convolution-4x4.frag` for 4-tap kernels and `gles_convolution-6x6.frag` for
    Lanczos3/Spline36). The weights are a lookup texture from `ConvolutionKernels.cpp`. Dither
    uniforms come from upstream PR #28162.
  - `*_SOFTWARE`, `SINC8`: not implemented on GLES (it logs "TODO") and falls back to bilinear.
- HQ scalers only engage when the scale differs by more than `videoplayer.hqscalers` percent
  (default 20, `ScalingAboveThreshold` 2316-2332). That is always true for 720/1080 → 2160.
- `AUTO` picks `LANCZOS3_FAST` **only for SD** (`< 1280×720`) sources that are upscaled.
  Everything else gets `LINEAR` (826-840).
- **What the HTPC does today:** `defaultvideosettings/scalingmethod` is `1` =
  `VS_SCALINGMETHOD_LINEAR` (`VideoSettings.h:88`). The log only ever shows
  `GLES: Selecting YUV 2 RGB shader` and never "with filter" or "multi pass". So HD channels are
  currently upscaled with **bilinear** in a single pass. The A/B baseline in #96 ("Kodi's best
  built-in scaler") is a different, explicitly chosen method: Lanczos3 (6×6, multipass) or
  Lanczos3 - Fast. Set it per test, because it is not today's default.

## 2. Where an extra SDR-only upscaling pass can go

The natural seam is **the multipass split that already exists**. `RenderToFBO` leaves a
deinterlaced, colour-converted, **RGB, source-resolution** frame in `m_fbo` (limited→full range
and brightness/contrast already applied, before any scaling). `RenderFromFBO` then draws it to
the destination rectangle (`m_rotatedDestCoords`) in the 2160p back buffer. An upscaler belongs
exactly between the two. That is after deinterlacing and colour conversion and before output
scaling, which is the ordering #96 asks for.

Three ways to use that seam, from smallest patch to largest:

1. **A new scaling method in the existing switch.** Add an `ESCALINGMETHOD` value (for example
   a Kodimate upscaler). In `UpdateVideoFilter` it sets `RQ_MULTIPASS` and installs a
   `BaseVideoFilterShader` subclass as `m_pVideoFilterShader`. This only works for a
   **single-pass** shader upscaler, such as an FSR1-EASU-style pass with an optional RCAS
   sharpen folded in, or an adaptive-sharpen Lanczos. It reuses `RenderToFBO`/`RenderFromFBO`
   unchanged and touches three functions plus `Supports()` and the enum/strings. The method
   reaches the renderer through `CVideoSettings::m_ScalingMethod`, which is the per-playback
   video setting, so the gating can ride on it (the gating contract is a separate ticket).
2. **A pass chain in place of `RenderFromFBO`.** Multi-pass shader or ML upscalers
   (FSRCNNX/RAVU-style mpv shaders, EASU then RCAS as separate passes, a small CNN) need more
   intermediate FBOs: source-size RGB → N passes at source or 2× size → final resample to the
   dest rect. This is a new `RenderUpscaleChain()` called from `Render()` in the
   `RQ_MULTIPASS` case when the Kodimate method is active. Kodi's `CFrameBufferObject`
   (`FrameBufferObject.cpp`) and the existing GLES shader classes are enough. Nothing new
   needs to be linked.
3. **libplacebo on the FBO texture.** kodi-cb1 already links libplacebo and already creates
   a `pl_opengl` on Kodi's GLES context (section 1). A patch could wrap `m_fbo.fbo.Texture()`
   (`pl_opengl_wrap`) and the bound back buffer, then call `pl_render_image` with a chosen
   `upscaler` (`ewa_lanczossharp`, …) and/or mpv-format user shaders
   (`pl_mpv_user_shader_parse`, hooks such as `PL_HOOK_LUMA_INPUT` / `PL_HOOK_SCALED`,
   `libplacebo/shaders/custom.h:110-149, 335`). This gives you the mpv/libplacebo upscaler
   catalogue almost for free. The costs: it couples to CroqueMr's forked libplacebo ABI, so the
   `cb1_*` fields move whenever CB1 rebases. Kodi's GL state has to be saved and restored around
   libplacebo. And CB1's `pl_opengl` instance is private to `CDVBridgeGLES::Context`. A second
   `pl_opengl` on the same context is possible (CB1's capability probe already creates a
   throw-away `Context` on it, `WinSystemGbmGLESContext.cpp:1222-1226`), but it needs to be
   tested.

ML upscalers that are not GLSL (ONNX/ncnn/Vulkan compute) would also have to sit at this seam.
They need a GL↔Vulkan or GL↔compute interop of the FBO texture each frame, which is a much
larger patch than 1-3. The ML-runtime ticket should treat that as the main cost.

Gate conditions the patch must check itself, besides the Kodimate switch: the ordinary path
already excludes DV (section 3), and in addition it needs `!m_passthroughHDR && !m_toneMap`.
`m_passthroughHDR` is set from `SetHDR()` in `ConfigureVideoOutput`, 289-291. HDR10 with
`dvbridge.hdr10source = Native` and HLG reach the ordinary path with that flag set. The patch
also needs a progressive field (`m_currentField == FIELD_FULL`) and an upscale ratio > 1. The
Kodimate method should fall back to Kodi's `LANCZOS3` multipass when any check fails. That also
gives the "GPU falls behind" fallback a ready target.

Not suitable as the insertion point:

- **VA-API VPP scaling** (`CVppPostproc::Filter`, `output_region`). Open upstream PR #28784
  "VAAPI: add hardware scaling" does exactly this (`VA_FILTER_SCALING_HQ` to the display size
  and bypassing the shader scaler, tested on Intel). On AMD it hands the scale to the Mesa VPP
  scaler, which is not a quality upscaler. Any later shader pass would then see a 2160p input.
  It is prior art, not a route.
- **CB1's `CDVBridgeVAScaler`**: a stub that always returns `Unsupported`
  (`DVBridgeVAScaler.cpp`). It is about FEL layers, not SDR.

## 3. Where the DV/HDR path branches off

There is one branch in `CLinuxRendererGLES::Render()` (1298-1378), **before** the ordinary
`RQ_SINGLEPASS`/`RQ_MULTIPASS` switch:

```cpp
if (m_buffers[index].doviSourcePicture) { … window->PrepareDVOutputFrame(…); m_dvRequested = … }
if (m_dvRequested) { rendered = m_currentField == FIELD_FULL && RenderDVBridge(index); … return rendered; }
if (RenderHook(index)) ; else if (m_renderMethod & RENDER_GLSL) { UpdateVideoFilter(); switch (m_renderQuality) … }
```

- `m_dvRequested` comes from `DVBRIDGE::WantsNativeOutput()` → `SelectedDVOutput()` →
  `DVBRIDGE::SelectOutput()` (`WinSystemGbmGLESContext.cpp:1145-1175`,
  `DVOutputSelection.h:18-80`). `SelectOutput` returns `OutputRoute::Vanilla` unless the source
  is DV (`caps.isDV`) or HDR10/HDR10+ routed to DV or HDR10 conversion. **An SDR source is
  always `Vanilla`**, so it always takes the ordinary path. DV is also ineligible when interlaced
  (`NativeDVEligible(..., interlaced, ...)`). CB1's HDR10-AI lookahead also excludes interlaced
  and non-HDR10 sources (`RendererVAAPIGLES.cpp:97-101`).
- `Configure()` / `ConfigureVideoOutput()` (177-301) have the matching early-outs. In
  `m_aiOutputPending` and `m_dvRequested` the GUI-output setup is skipped and CB1 owns the
  output surface.
- A patch that only changes the ordinary branch (`UpdateVideoFilter`, `RenderToFBO`/
  `RenderFromFBO` or a new chain called from the `RQ_MULTIPASS` case) **never runs for
  DV/HDR10-routed frames**, because `Render()` has already returned. Adding the
  `!m_passthroughHDR` check also excludes native-passthrough HDR10/HLG.
- Rebase surface: CB1 touches `LinuxRendererGLES.cpp` in about 286 diff lines. These are
  concentrated in `Configure`, `RenderUpdate*`, `Render()`'s DV block, `Flush` and `UnInit`. The
  scaler functions (`UpdateVideoFilter` body, `RenderToFBO`, `RenderFromFBO`, `LoadShaders`
  shader choice) are almost entirely upstream. A local patch that stays inside those functions
  and adds one `case` and one call in `Render()`'s ordinary branch should rebase cleanly across
  CB1 updates. Upstream Kodi GLES scaler work (#24611, #28070, #28162, #28522) is the larger
  conflict source.

## 4. Prior art

- **Upstream Kodi built-ins**: GLES fast HQ scalers (#24611, merged for v22), HQ scalers
  8/10/16-bit on GLES (#28070), GLES dithering (#28162), multipass-after-flush fix (#28522).
  These are what an upscaler competes with and sits next to.
- **xbmc/xbmc #27243 "Libplacebo"** (open, rebase needed, by tiben20): a libplacebo renderer
  for **Windows / D3D11** (`VideoRenderers/windows/RendererPL.cpp`, `LibPlacebo/PlHelper.cpp`),
  with a TODO list item "Advanced settings for additional shaders and libplacebo options". It is
  the closest upstream attempt to user shaders and libplacebo scalers in VideoPlayer, but it
  does not cover GLES/GBM.
- **xbmc/xbmc #28784 "VAAPI: add hardware scaling"** (open): VPP `VA_FILTER_SCALING_HQ` to the
  display size, bypassing the GLES scaler. It shows how a GLES-renderer bypass is wired
  (`RendererVAAPIGLES.cpp`, `ProcessInfo`, a new `linux.xml` setting).
- **Windows "Video Super Resolution"** (#23336 merged for v21, follow-ups #26398 / #26641 /
  #26646): NVIDIA RTX VSR / Intel VSR through the DXVA video processor
  (`videoplayer.usesuperresolution`, `CWinSystemBase::IsVideoSuperResolutionSettingEnabled`).
  It is Windows-only, but it is the precedent for an opt-in "super resolution" toggle in
  VideoPlayer.
- **RetroPlayer video filters**: Kodi already has a multi-pass shader-preset engine with a
  GLES backend (`xbmc/cores/RetroPlayer/shaders/gles/ShaderPresetGLES.cpp` etc.; #30084
  "Browse video filters by category", open #30178 "Show games with a video filter in HDR").
  It covers games only, not VideoPlayer. Its FBO-chain and preset-loading code is a
  reference for option 2.
- **CB1 itself** is prior art for running libplacebo inside kodi-cb1's GLES context, with
  custom hooks (`pl_hook`, `pl_custom_shader` throughout `dvbridge_render.c`) and an on-disk
  program cache (`special://temp/cb1-programs/`, present on the HTPC). That is the in-process
  proof that option 3 is feasible on this exact GPU/driver.

## Open points for later tickets

- How Kodimate sets a per-playback scaling method (or another flag) that reaches
  `CVideoSettings` in the renderer. This is the gating-contract ticket. `m_videoSettings` is
  the carrier the renderer already reads.
- Whether Mesa/radeonsi on gfx1201 offers `VAAPI_MADI` for 1080i. The list is runtime
  (`vaQueryVideoProcFilterCaps`) and shows in Kodi's deinterlace menu. Bob is what is used today.
- GPU time of options 1-3 at 1080p50 → 2160p. That belongs to the verification ticket. Use
  `GL_EXT_disjoint_timer_query`, which the HTPC exposes.
