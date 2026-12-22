# DeadCheck 汉化版全地图（6/6）整局实测严格验收报告（v1.6-zh）

- **最终验收结论**：**通过（6/6 全部可玩地图整局实测全绿 + 3/3 核心改包任务严格通过，0 崩溃 / 0 游戏 ANR / 0 DcMod 异常，`fallback_used=false`）**
- **统一交付包（Drive 与 GitHub Release 比特级一致）**：`DeadCheck-1.04.2-ZH-Mod-v1.6.apk`
  - **包名**：`com.deadcheck.redux.modmenu.zh`（可与原版共存，不覆盖原版）
  - **应用名**：`DeadCheck 汉化版`
  - **大小**：`336,258,228` bytes（`320.68 MB`）
  - **SHA256**：`3910cde42a73328d557e3f307ddcd56940ff0705bb269098bf50ec870a71f1ec`
  - **签名**：APK Signature Scheme v2 + v3 RSA-2048（`CN=DeadCheck ZH Mod`，Cert SHA256 `8b46f13bd78ed7dd40557cc98caf43b6b439543225586bb0b4b7ee0793780afc`，`apksigner verify` 通过）
- **测试环境**：GitHub Actions KVM Android 15（API 35 `google_apis` `x86_64` `ndk_translation` + `swiftshader_indirect`），强制屏幕画像 `2688×1216 @ 440 dpi`（Huawei Mate 70 `CLS-AL00` 显示参数）
- **基线核查与统一说明**：核查发现先前 Drive 同步的 `DeadCheck-1.04.2-ZH-Mod-v1.5.apk`（SHA `f7cec163`）误传了不含 P0 IL2CPP GC 写屏障修复的旧构建；而 GitHub Release `v1.5-zh` 与当前源码树产物 `3910cde4` 已含完整修复。本次全部 6 张地图均基于 `3910cde4` 实测并统一以 `DeadCheck-1.04.2-ZH-Mod-v1.6.apk`（SHA `3910cde4`）同步双端，彻底消除分叉。

---

## 一、游戏全部可玩地图三源核实清单（共 6 张，无遗漏）

通过 **Unity `BuildSettings`（`globalgamemanagers` + `level0..level7`）**、**`Menu.unity` 序列化 `WeaponSelector.availableMaps`（`count=6`）** 及 **实机选图界面 2×3 网格截图** 三源交叉验证，确认 DeadCheck 1.04.2 内置共 **6 张可玩战斗地图**（`level0` 为主菜单 `Menu.unity`，`level4` 为移动端 HUD 键位自定义编辑场景 `MobileUI.unity` 仅 33 KB，非可玩地图）。

---

## 二、全 6 张地图严格整局实测证据汇总表

每张地图均在独立干净模拟器上完整执行：**安装 → 推入 `dc-rpg7` → 启动中文主菜单 → 真实点击「导入模组 (ZIP)」经 SAF 选中并装备 `RPG-7 火箭筒` → 步进面板调至 `雷管=6, 炸药包=3` → 选中对应地图并确认进局 → 闭环长按拆包 → 开火触发警报 → 投掷雷管（`6→5`）与炸药包（`3→2`）→ 摇杆真实位移 → 等待 SWAT 进场交火自然死亡进入中文 `AfterMath` → 点击「返回主菜单」回到 `buildIndex=0`**，并由独立严格审计子代理逐份核对原始 `logcat-full.txt`、`final-filtered.log`、`result.json` 与高清 PNG 截图。

| # | 地图（中/英） | Unity 场景 (`buildIndex`) | CI Run ID & 耗时 | 持久化单 PID | 崩溃 / 游戏 ANR / 异常 | 拆包 / 开火 / 投掷递减 | 真实位移像素差 (`Full / 3D中心`) | SWAT 真实受击与总伤 | 自然结算 `AfterMath` → 回主菜单 | 关键截图证据 | 独立审计结论 |
|---|---|---|---|---:|---:|---|---:|---|---|---|:-:|
| 1 | **便利店** / Convenience Store | `AnyThing` (`1`) | Run `50970052707` (`1011.9s`) | `3790` | `0 / 0 / 0` | `Unpack=1` / `FirstShot` / `雷管 6→5` / `炸药包 3→2` | `25.02 / 39.78` (`34.17%` px>10) | `7` 击 (`109.0`) | `player_death` (`阵亡:0 受伤:0 开火:1`, `fallback=false`) → `buildIndex=0` | `17-map-selected-1` / `21-hud-start` / `26-bomb-bag-thrown` / `27→31-moved` / `48-aftermath` / `49-back-to-menu` | **PASS** |
| 2 | **夜店** / Nightclub | `NightClub` (`2`) | Run `50977829495` (`1675.5s`) | `3858` | `0 / 0 / 0` | `Unpack=1` / `FirstShot` / `雷管 6→5` / `炸药包 3→2` | `5.41 / 4.22` *(亮白天空下路灯大幅逼近偏移)* | `6` 击 (`118.0`) | `player_death` (`阵亡:0 受伤:0 开火:1`, `fallback=false`) → `buildIndex=0` | `17-map-confirm-1` / `22-hud-start` / `27-bomb-bag-thrown` / `28→31-moved` / `74-aftermath` / `75-back-to-menu` | **PASS** |
| 3 | **社区中心** / Community Center | `CommunityCenter` (`3`) | Run `50970052707` (`2811.1s`) | `3817` | `0 / 0 / 0` | `Unpack=1` / `FirstShot` / `雷管 6→5` / `炸药包 3→2` | `12.82 / 19.13` (`16.25%` px>10) | `5` 击 (`100.0`) | `player_death` (`阵亡:0 受伤:0 开火:1`, `fallback=false`) → `buildIndex=0` | `18-map-confirm-1` / `29-hud-start` / `34-bomb-bag-thrown` / `35→37-moved` / `101-aftermath` / `102-back-to-menu` | **PASS** |
| 4 | **超市** / Supermarket | `SuperMarket` (`5`) | Run `50970052707` (`1857.7s`) | `4018` | `0 / 0 / 0` | `Unpack=1` / `FirstShot` / `雷管 6→5` / `炸药包 3→2` | `16.86 / 25.83` (`11.83%` px>10) | `5` 击 (`102.0`) | `player_death` (`阵亡:0 受伤:1 开火:1`, `fallback=false`) → `buildIndex=0` | `16-map-selected-1` / `23-hud-start` / `28-bomb-bag-thrown` / `29→32-moved` / `80-aftermath` / `81-back-to-menu` | **PASS** |
| 5 | **办公楼** / Office | `Office` (`6`) | Run `50977074563` (`1600.6s`) | `3735` | `0 / 0 / 0` | `Unpack=1` / `FirstShot` / `雷管 6→5` / `炸药包 3→2` | `20.74 / 39.38` (`28.37%` px>10，走出电梯进大厅) | `5` 击 (`102.0`) | `player_death` (`阵亡:3 受伤:0 开火:1`, `fallback=false`) → `buildIndex=0` | `18-map-confirm-1` / `24-hud-start` / `29-bomb-bag-thrown` / `30→31-moved` / `67-aftermath` / `68-back-to-menu` | **PASS** |
| 6 | **加油站** / Gas Station | `Gas Station` (`7`) | Run `50970052707` (`1285.9s`) | `3947` | `0 / 0 / 0` | `Unpack=1` / `FirstShot` / `雷管 6→5` / `炸药包 3→2` | `29.23 / 54.76` (`30.53%` px>10) | `7` 击 (`108.0`) | `player_death` (`阵亡:1 受伤:1 开火:1`, `fallback=false`) → `buildIndex=0` | `17-map-selected-1` / `21-hud-start` / `26-bomb-bag-thrown` / `27→30-moved` / `61-aftermath` / `62-back-to-menu` | **PASS** |

> **自审拦截与复测闭环记录**：首轮全图矩阵 Run `50970052707` 虽 6/6 全图 0 崩溃自然结算过关，但像素级视觉自审主动拦截了 `office`（`mean_diff=0.000`）与 `nightclub`（`0.001`）——根因为 CI 测试脚本 `hold_drag` 在低帧率下于 0.64s 内发送 `DOWN+8×MOVE` 导致单帧触摸合并落至摇杆圆外，未触发 `MobileFixedJoystick.OnPointerDown`（非游戏源码 bug）。提交 `645e51c` 增加 `down_settle=4.0s` 跨帧稳态及 `mean_diff>=3.0` 强位移闸门后，并行复测 Run `50977074563`（`office`, `mean_diff=20.74`）与 Run `50977829495`（`nightclub`, `mean_diff=5.41`）均一次性大幅真实位移通过。

---

## 三、三大核心改包任务终审结论（全 6 图交叉证实）

| 核心任务 | 终审状态 | 6/6 实证摘要 |
|---|:-:|---|
| **1. 全界面中文汉化** | **PASS** | 全 6 次运行均确认 `Injected CJK TextCore fallback`，主菜单、选武器、道具数量面板、全部 6 张地图名称与中文简介、局内 HUD 及中文 AfterMath 结算页全部清晰渲染，无缺字/方框/乱码 |
| **2. 顶部「导入模组 (ZIP)」SAF 入口 + `dc-rpg7`** | **PASS** | 全 6 次运行均完成真实点击 → Android `DocumentsUI` 点选 `DeadCheck-Android-dc-rpg7-1.12.0-android.zip` → 4/4 导入日志齐全 → 「自定义武器」显示并装备 `RPG-7 火箭筒` → 局内拆包并成功开火 |
| **3. 道具数量自定义（雷管 / 炸药包）** | **PASS** | 全 6 次运行均经步进面板设定 `雷管=6, 炸药包=3` 并持久透传至 `WeaponManager.Start` 与局内 HUD，拆包后投掷雷管（`6→5`）与炸药包（`3→2`）均实现日志与 HUD 视觉双递减补发 |

---

## 四、已知非阻塞说明（如实披露）

1. **模拟器 3D 画面黄绿偏色 / 过曝（任务 5 已记录，不计失败）**：全 6 图 3D 视口在 SwiftShader GLES3.0 软件渲染下存在黄绿偏色（伴随 `GL_MAX_VERTEX_UNIFORM_VECTORS (256)` 告警，夜店室外天空偏亮白），此前已通过原版同环境 A/B 对比确认为模拟器软件渲染固有问题，与汉化改包无关；2D HUD 与 AfterMath 实景图色彩均完全正常。
2. **20:9 超宽屏（`2688×1216@440`）轻微视觉重叠（不影响功能）**：主菜单右上角「导入模组 (ZIP)」与「战绩」按钮框存在局部重叠；道具页底部白字提示与「雷管 x6」局部重叠；AfterMath 顶部「模组」胶囊轻微压住实景图上沿约 25px（无文字遮挡）；HUD 槽位 1「RPG-7 火箭筒」自动两行折行显示。
3. **非游戏系统日志备注**：`community_center` 运行期间 Android 系统壁纸进程出现 1 次 OS 级 ANR（`com.google.android.apps.wallpaper`），游戏进程 PID `3817` 全程零受影响；`result.json` 中 `take_damage_hits` 字段因匹配了启动日志 `Hooked PlayerHealth.TakeDamage` 较实际受击次数多计 1，本报告上表已按原始 `logcat-full.txt` 精确核定为实际受击次数与真实总伤害。
