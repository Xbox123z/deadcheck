# DeadCheck 汉化改包版（v1.8-zh 究极性能与汉化优化版）

- **最新正式版**：[Release v1.8-zh](https://github.com/Xbox123z/deadcheck/releases/tag/v1.8-zh)（历代 `v1.7-zh` / `v1.6-zh` / `official-4.2-clean` 均完整保留）
- **APK 文件**：`DeadCheck-1.04.2-ZH-Mod-v1.8.apk`（`314,709,172` bytes / `300.13 MiB`）
- **SHA256**：`698ad2c254ff6b39893ae5723a81aa3508cba9ea50e17a1934235d373473a008`
- **包名 / 应用名**：`com.deadcheck.redux.modmenu.zh` / `DeadCheck 汉化版`（与官方原版 `com.Studio.Rampage` 共存不覆盖）
- **究极性能对比报告（五方同机消融 · 全 6 图 · N=3 复现 · 10 图齐全）**：
  - Markdown 报告：[perf-ultimate-report/DEADCHECK-ULTIMATE-PERF-REPORT.md](perf-ultimate-report/DEADCHECK-ULTIMATE-PERF-REPORT.md)
  - 独立交互式 HTML（内置全部 10 张高清图表）：[perf-ultimate-report/DEADCHECK-ULTIMATE-PERF-REPORT.html](perf-ultimate-report/DEADCHECK-ULTIMATE-PERF-REPORT.html)（亦见 `v1.8-zh` Release 附件下载）
  - 结构化原始实测数据：[perf-ultimate-report/data/](perf-ultimate-report/data/)

## v1.8 核心工程突破（经 4 轮零污染 KVM 基准自检收敛验证）
1. **彻底证伪「汉化致卡」并实现全 6 图 `8.34×` 几何均速提升（vs v1.6）**：
   - 五方同机 N=3 零污染消融证实：未汉化英文 Mod 基底（`0.343 FPS`）与旧汉化 `v1.6`（`0.356 FPS`）统计等价（比值 `0.97×`），暴卡根因是原 Mod 错绑 PC 高配渲染管线（`PC_RPAsset` + SSAO + 1.0× 渲染 + Swappy），而非汉化。
   - `v1.8` 在 `v1.7` 恢复 `Mobile` 管线的基础上进一步补齐官方 Mobile 残差（`QualitySettings.skinWeights 4→2`、`CookieResolution 2048→1024`、`FastSRGB 0→1`、`CascadeBorder 0→0.2`、关闭 Log/Warning 托管堆栈追踪）：全 6 图几何平均再超 `v1.7` **`+6.7%`**（6 图胜出 5 图，其中 48 蒙皮网格的**加油站暴涨 `+32.6%`**），相对 `v1.6` 达 **`8.34×`**（便利店 N=3 同机归一化 **`10.62×`**, `CV = 2.6%`），进图加载缩短 **60.5%**，每帧 CPU 能耗代理降 **88.7%**。
2. **微秒级注入消融验证**：引入 512 槽无锁 `thread_local` L1 翻译缓存（命中率 **`99.82%–100.00%`**），`v1.8` 汉化注入总开销仅 **`38–65 μs/frame`**（`0.038–0.065 ms/f`），比原版英文 Mod 菜单本体（`2.25–6.43 ms/f`）小 **59×–115×**。
3. **零崩溃零报错稳定 & 远景深度精度提升 `8.00×`**：全 6 图 E2E 整局通关 + 5 分钟连续高负载长跑 **0 崩溃、0 `Unity E`、0 `SetConstantBuffer`、0 `Swappy`**，Mono 托管堆稳态 `15.2–17.5 MB` 无泄漏；全 6 图相机裁剪面修正为 `0.08/700`（裁剪比缩小 `11.43×`），GLES3 深度量化步长全距离缩小 **`8.00×`**，D24 无闪烁安全距离由 `41.0 m` 延伸至 **`115.9 m`**。
4. **APK 无损减重 `-20.58 MiB` & 侧栏裁切根治**：升级 `DEFLATE level 6` 无损将包体从 `320.71 MiB` (`v1.7`) 减至 **`300.13 MiB`**；词典扩至 **`1,183` 条**（925 独立汉字、场景残留可见英文 `0` 条），彻底修复 Mod 菜单左上角 `DeadCheck 汉亻` 裁切为清晰完整的 **`DC 汉化版`**（11 屏实拍验收通过）。

详见 [使用说明.md](使用说明.md) 与 [DEADCHECK-ULTIMATE-PERF-REPORT.md](perf-ultimate-report/DEADCHECK-ULTIMATE-PERF-REPORT.md)。
