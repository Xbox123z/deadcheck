# DeadCheck 汉化版全链路实测验收报告（E2E `run18`）

- **验收结论**：**通过（4/4 核心实测项全绿 + 真实整局自然结算闭环，0 崩溃 / 0 ANR，`fallback_used=false`）**
- **最终交付包**：`DeadCheck-1.04.2-ZH-Mod-v1.0.apk`
  - **包名**：`com.deadcheck.redux.modmenu.zh`（可与原版共存）
  - **应用名**：`DeadCheck 汉化版`
  - **大小**：`336,258,228` bytes（`320.68 MB`）
  - **SHA256**：`3910cde42a73328d557e3f307ddcd56940ff0705bb269098bf50ec870a71f1ec`
  - **签名**：v2 + v3 RSA-2048（`CN=DeadCheck ZH Mod`，Cert SHA256 `8b46f13bd78ed7dd40557cc98caf43b6b439543225586bb0b4b7ee0793780afc`，`apksigner verify` 通过）
- **实测轮次**：GitHub Actions `deadcheck-e2e` **run18**（Run ID `50874206388`，持续 `24m11s`，游戏单进程 PID `3781` 连续存活 `21m47s`，0 崩溃）
- **测试环境**：KVM Android 15（API 35 x86_64 `ndk_translation`），强制屏幕参数 `2688×1216 @ 440 dpi`（Huawei Mate 70 CLS-AL00 显示画像；注：模拟器 `ro.product.model` 为只读系统属性，Unity 侧读取仍为 `sdk_gphone64_x86_64` / 8 GB RAM，显示分辨率与密度为真实 `2688×1216@440`）

## 四项强制实测与整局闭环结果

| 阶段 | 状态 | 日志与视觉实证 |
|---|---|---|
| 1. 模拟器开机与安装 | **PASS** | `sys.boot_completed=1`，`wm size 2688x1216` / `wm density 440` 生效，`adb install -r -g` 成功（`336,258,228` B） |
| 2. 启动与中文界面 | **PASS** | 0 崩溃进入中文主菜单（`DeadCheck 汉化 / 开始游戏 / 关于 / 设置 / 退出游戏 / 战绩 / 模组 / 导入模组 (ZIP) / 汉化测试版`），`Scene sweep translated 36 TMP_Text components` |
| 3. SAF 真实导入 `dc-rpg7` | **PASS** | 真实点击「导入模组 (ZIP)」→ DocumentsUI 点选 `DeadCheck-Android-dc-rpg7-1.12.0-android.zip`（`24-ci-run18-saf-dc-rpg7.png`）→ 4/4 日志齐全（`SAF picked URI` / `Normalized mod ZIP` / `Discovered custom mod [0]` / `Mod.RefreshContent finished: 1 (RPG-7)`）→ 「自定义武器」实显并装备 **`RPG-7 火箭筒`**（`25-ci-run18-custom-weapons-rpg7.png`） |
| 4a. 道具数量自定义进局生效 | **PASS** | 步进面板调至 `雷管=6, 炸药包=3`（`OnConfirmUtilities` & `WeaponManager.Start` 日志确认）→ 进 Convenience Store 后 HUD 清晰显示 **`RPG-7 火箭筒`、`雷管 x6`、`炸药包 x3`**（`27-ci-run18-hud-rpg7-x6-x3.png`） |
| 4b. 局内拆包 / 开火 / 投掷递减 | **PASS** | 闭环长按拆包成功（`WeaponManager.UnpackBag completed -> isBagUnpacked=1`，`28-ci-run18-bag-unpacked.png` 背包图标消失）→ RPG-7 开火爆烟（`GameEventManager.TriggerFirstShot`，`29-ci-run18-rpg7-fired-smoke.png`）→ 投掷雷管递减至 **`雷管 x5`**（`30-ci-run18-pipe-bomb-x5.png`）→ 投掷炸药包递减至 **`炸药包 x2`**（`31-ci-run18-bomb-bag-x2.png`） |
| 4c. 真实整局自然死亡到 AfterMath 并回主菜单 | **PASS** | 绕过出生点前方车辆进入开阔街道，SWAT 120 游戏秒后进场交火，连续命中 6 枪（`19+19+20+20+21+19=118` 伤害，`32-ci-run18-swat-combat-damage.png`）→ `Player Morreu!` → `AfterMath screen shown (cause=player_death)`（`33-ci-run18-aftermath-zh.png` 显示中文「阵亡: 0 / 受伤: 1 / 开火次数: 1 / 返回主菜单」，`fallback_used=false`）→ 点击「返回主菜单」（`UIManager.BackToMenu called` → `buildIndex=0`）→ 稳定回到中文主菜单（`34-ci-run18-back-to-main-menu.png`） |
| 5. 崩溃与 ANR 核查 | **PASS** | 独立扫描 `logcat-full.txt` 全量 `97,598` 行：`FATAL EXCEPTION=0`、`SIGSEGV=0`、`SIGABRT=0`、`ANR=0`、`crash_count=0`、`helper_crash_count_raw=0`（已彻底修复此前 `modmenu` 轮次因缺少 IL2CPP 增量 GC 写屏障导致的 `SIGSEGV`） |

## 独立子代理复核补充说明（如实披露）
1. **20:9 超宽屏 2 处轻微视觉重叠（不影响功能）**：在 `2688×1216` 下，主菜单右上角「导入模组 (ZIP)」右缘与「战绩」按钮框存在轻微重叠；道具页底部白字提示与「雷管 x6」存在局部文字重叠。
2. **模拟器 3D 画面偏黄/高对比度**：已通过原版同环境 A/B 对比确认为模拟器软件渲染（SwiftShader GLES3.0 `GL_MAX_VERTEX_UNIFORM_VECTORS=256`）环境问题，与汉化改包无关，2D HUD 与结算画面色彩均正常。
3. **环境变量如实记录**：`2688×1216 @ 440 dpi` 为真实模拟器生效显示参数；`ro.product.model` 为系统只读属性未覆写成功，Unity 运行日志识别为 `sdk_gphone64_x86_64` / 8 GB RAM。
