# DeadCheck 汉化版静态验收报告（并行线 B）

- 对象：`~/workspace/deadcheck-mod/dist/DeadCheck-1.04.2-ZH-Mod-v1.0.apk`
- 大小：336,360,628 bytes（与交付声明一致）
- SHA256：`6e07cf3e190aa0f6a4242b8cb8495d3c8deb5099943334594890b75c749e12c4`（与声明一致）
- 方法：只读静态核查（unzip/strings/签名块解析/源码审查）。本机无 apksigner/aapt2（SDK 目录下未找到），签名用 APK Signing Block 解析 + META-INF 清单核对。
- **模拟器实机验证未完成**：TCG 无 KVM 环境开机/框架反复超时，78% 停滞多轮后监工已下令放弃模拟器路线。本报告所有结论均为静态证据，不构成实机通过证明。

## 1. 包名 / 应用名 / 签名

已证实：
- 包名 `com.deadcheck.redux.modmenu.zh`：AndroidManifest.xml（UTF-16 字符串池）含该包名及派生权限 `com.deadcheck.redux.modmenu.zh.DYNAMIC_RECEIVER_NOT_EXPORTED_PERMISSION`、`...androidx-startup`、`...deadcheck.updates`，与原包名不同，可共存安装（静态层面）。
- 应用名「DeadCheck 汉化版」：resources.arsc 中 UTF-8 命中 1 次（`DeadCheck 汉化版` 全串），Manifest label 指向资源。
- 签名方案 v1+v2+v3：META-INF 含 `MANIFEST.MF`（168,028 B）、`DEADCHEC.SF`（168,155 B）、`DEADCHEC.RSA`（1,411 B）；APK Signing Block（size=4088）含 pair `0x7109871a`=v2、`0xf05368c0`=v3、`0x42726577`=verity-padding。
- 新增组件已注册进 Manifest：`com.deadcheck.mod.DcContentPickerActivity`、`com.deadcheck.mod.DcMainActivity`（UTF-16 字符串命中）。

未证实：签名证书链有效性/与 keystore 一致性（无 apksigner 未做密码学校验）；真机安装共存行为。

## 2. 汉化

已证实：
- 汉化词典 `src/native/i18n_table.h`（679 行）：**670 条**英→中映射，670 条译文均含中文（Python 正则计数）。例：`{"Play", "开始游戏"}`、`{"Settings", "设置"}`。
- 中文字体在包内：`assets/dc_cjk.otf`，3,402,988 bytes（unzip -l 命中）。
- 原生注入库在包内：`lib/arm64-v8a/libdcmod.so`，684,888 bytes。
- 源码含 TMP/UI 文本 hook 与场景扫描翻译（dcmod_main.cpp:712-738 场景 sweep、hook_ModOnGUI 调 ensure_cjk_fonts，L144-148）。

未证实：词典对游戏全部 UI 文本的实际覆盖率（无实机截图）；字体在 TMP 中的实际渲染效果；动态拼接文本的翻译命中率。

## 3. 模组导入（SAF）

已证实：
- dex 中存在类：`Lcom/deadcheck/mod/DcContentPickerActivity;`、`Lcom/deadcheck/mod/DcModBridge;`、`Lcom/deadcheck/mod/DcMainActivity;`（classes.dex/classes2.dex strings 命中，classes2.dex 13,236 B 为新增 dex）。
- SAF 调用证据：dex 字符串 `SAF ACTION_OPEN_DOCUMENT launching...`；源码 DcContentPickerActivity.java:83 `new Intent(Intent.ACTION_OPEN_DOCUMENT)`，L86 注释保证 .zip 不被 MIME 灰显。
- zip 处理：源码 L22-24 引入 ZipInputStream/ZipOutputStream，L137/160 临时 zip 文件，L167-196 逐条目清洗重打包。
- 即时刷新逻辑：dcmod_main.cpp:1007-1043 `Mod.RefreshContent` 刷新后统计模组数并弹「模组已刷新（共 N 个）」。

未证实：文件选择器真机弹出、选 dc-rpg7 zip 后模组实际生效（无实机验证）；导入按钮在游戏 UI 中的实际位置/可见性（overlay 绘制代码存在，dcmod_main.cpp:1123-1144 导入按钮矩形，未实机确认）。

## 4. 道具自定义数量

已证实（源码 dcmod_main.cpp）：
- 状态：L213-214 `// Task 3: Custom utility quantities (0 = Pipe Bomb / 雷管, 1 = Bomb Bag / 炸药包)`，`int g_utilQty[2] = {1, 1};`
- 上限 **99**、下限 0：步进面板 L1189-1213（-5/-1/+1/+5/清零，`std::min(99, ...)` / `std::max(0, ...)`）；点选槽位 L1278 同样 `std::min(99, g_utilQty[idx] + 1)`。
- 面板 UI：L1144-1163 选道具界面叠加「道具数量自定义（雷管 / 炸药包）」步进面板。
- 生效链：L1311-1312 按数量>0 写 GameManager 选中 prefab；L1333-1334 局内剩余数 `g_matchRem[2/3]`；L1390-1405 局内经 `SpawnItemInSlot`（L1776 方法解析）补发道具；L832-852 槽位/HUD 名称同步为「雷管 xN / 炸药包 xN」。

未证实：局内实际携带数量与 HUD 显示（无实机验证）；数量>2 时游戏原有槽位逻辑的兼容性。

## 结论

| 项 | 静态结论 |
|---|---|
| 包名/应用名/签名 v1+v2+v3 | 已证实（证书密码学校验未做） |
| 汉化词典 670 条 + CJK 字体入包 | 已证实（覆盖率/渲染未证实） |
| SAF 导入类入 dex + zip 清洗 + RefreshContent | 已证实（真机选文件生效未证实） |
| 道具数量 0–99 步进 + 生效链代码 | 已证实（局内实际效果未证实） |
| 模拟器实机验证 | **未完成**（TCG 超时放弃，如实标注） |

静态验收通过交付门槛；最终效果以 Martin 真机（Huawei CLS-AL00）安装实测为准。
