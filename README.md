# DeadCheck 汉化改包版（v1.7-zh 性能与汉化大修版）

- **最新正式版**：[Release v1.7-zh](https://github.com/Xbox123z/deadcheck/releases/tag/v1.7-zh)
- **APK 文件**：`DeadCheck-1.04.2-ZH-Mod-v1.7.apk`（`336,286,900` bytes / `320.71 MB`）
- **SHA256**：`514262bb24fcfd900854525e48b806e290fc7273a6fc4150b7585a26dce1c2a5`
- **包名 / 应用名**：`com.deadcheck.redux.modmenu.zh` / `DeadCheck 汉化版`（与原版共存）
- **核心大修亮点**：
  1. **流畅度暴涨（同机 A/B 提速 12.0×）**：原位恢复官方 `Mobile` 渲染管线（关闭桌面端 `Forward+`、全屏 SSAO 与多余 Depth/Opaque 预通道，恢复 `RenderScale 0.8`、512 阴影、`gpuSkinning=True`、关闭 Swappy），并重构 `libdcmod.so` 消除每次 `OnGUI` 6 次全堆扫描与每帧 GC 分配；同虚拟机 Mate 70 KVM 实测（Run `51765052408`）从 v1.6 的 **`0.38 FPS (2,631.6 ms)`** 跃升至 **`4.57 FPS (218.8 ms)`**（平均帧耗时下降 **91.7%**，`SetConstantBuffer` 报错 `240→0`）。
  2. **修复远景建筑闪烁**：6 张地图相机裁切面由 `0.01/1000` 调整为 `0.08/700`（GLES3 远景深度精度提升 11.4×）+ 关闭 SSAO + 恢复官方 `ShadowDepthBias=1.0`。
  3. **全量自然中文汉化**：词典扩充至 **1,161 条** 并新增多行与 `/` 分段动态翻译，补全 Mod 菜单/社区模组/预设/设置/战绩等英文并按战术射击语境重译，修复 20:9 顶栏重叠与 HUD 武器名折行。
  4. **全 6 图零崩溃复验**：Run `51765058366` 全 6 张可玩地图整局通关、0 崩溃、0 报错（单图 10–14 分钟）。详见 [使用说明.md](使用说明.md) 与 [ACCEPTANCE-PERF-v1.7.md](ACCEPTANCE-PERF-v1.7.md)。
