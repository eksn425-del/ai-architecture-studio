# 工坊 r20 · 直跑外梯漏建一侧栏杆

**2026-12-14 · 局部修复与受控交付通过，整体 PARTIAL。** 对照[工坊 r19](../2026-12-13-workshop-entrances/README.md) 的实际浏览器下载件，在独立副本操作。Windows、SketchUp 24.0.484、K Studio 代码 `49c0d24`。历史合成参考只在本机比对。开发者指定范围与尺寸，K Studio 受控建模工具完成一次真实原生提交。本轮没有外部推理、重新训练权重或陌生人初用测试。

## 同一相机的前后画面

| r19 复测 | r20 恢复副本重开 |
|---|---|
| ![单侧斜扶手](review/r19-stair.png) | ![补上行左侧斜扶手](review/r20-stair.png) |
| ![原起步](review/r19-toe.png) | ![补齐起步](review/r20-toe.png) |
| ![原上行视角](review/r19-rise.png) | ![双侧上行视角](review/r20-rise.png) |
| ![旧街景](review/r19-street.png) | ![新街景](review/r20-street.png) |

另两组为[侧门改前](review/r19-side_entry.png)与[改后](review/r20-side_entry.png)、[近似参考角度改前](review/r19-source.png)与[改后](source-perspective.png)。[六对相机参数与图片哈希](model/camera-comparison.json)一致性已核对。相机只对齐模型前后版本，未对单张参考标定焦距和深度。

## 实测问题与修复

参考图可以看见左右两条斜扶手。旧模型只有上行右侧连续一条，平台上的横杆在部分视角容易被看成第二条。原有平台测线即使完全接合也不能发现这项漏建。

| 检查 | r19 | r20 | 下载后重开 |
|---|---:|---:|---:|
| 上行左侧有立杆的踏步 | 0/17 | 17/17 | 17/17 |
| 上行右侧有立杆的踏步 | 17/17 | 17/17 | 17/17 |
| 覆盖全段的斜扶手侧数 | 1 | 2 | 2 |
| 平台 1200、1400 mm 两条测线 | 均接合 | 均接合 | 均接合 |

新检查根据矩形踏面标高推断根组坐标下的上行轴。此处沿 +Y，从 -4595 到 250 mm，踏步进深 285 mm，实测级高约 194.44 mm。没有根据屏幕上的斜率翻转楼梯。检查器逐边检查斜扶手跨度、坡度、每级至少一根立杆的脚部与顶部包围范围，不能证明接头精度、净空或规范。

初检把楼梯斜板底部与地面交接的短平面计入踏步，返回 RECHECK。修复后对原件副本同版复测，正确报告左侧缺失，复核状态为 FAIL。仅批准新增独立的 `LeftFlightGuard`，包含一条斜扶手和 34 根独立立杆。沿斜面裁出杆顶，用闭合棱柱生成。重开后检查同一梯段并纳入新旧两个栏杆组，当前局部读数为 ALIGNED，宿主状态为 MEASURED_SUBSET。原有 16 个直接组的 ID、变换、几何与材质指纹均保持。自动保护采用 `deep_exact_paths_graph_v1`，未额外设置手工保护清单。

[原生回读](model/geometry-readback.json) · [写入范围与检查点](model/write-verifications.json) · [异常](errors.json) · [视觉评审边界](review/review.md)

## 真实交付与判定

用实际保存的工作件和恢复件登记隔离会话。通过本机 K Studio 的 Edge 页面选定专用实例、更新预览、点击下载。下载件共 410325 字节，与检查点 SHA256 均为 `0543d3f47a50c89f2e9868f2f6010c8de94aba064752d4e317cf7bfef2db6d70`。工作件、检查点和浏览器下载件的等字节副本各自在同一专用 SketchUp 实例重开，整份文档、根组及显示指纹与保存后基线一致。原下载文件、备份与原安装保留。专用进程已经退出。未取得写入后保存前的单独指纹。

[下载页面截图](review/client-download.png) · [点击记录](model/client-trace.json) · [原生重开](model/native-reopen.json) · [构建与离线回归](model/offline.json)

使用 [同一 17 项标准](../../../LOCAL_QUALITY_LOOP.md) 和本机完整凭据复算。[r19、r20 均为建模 46/60、总分 66/100、20 分未测](review/scores.json)。侧门开口和收口比例仍偏差明显，梯脚相对立面的投影仍不确定，入口与外梯合评维持 4/8。新增检查没有另设加分。写入中断、防重放、独立安装和自主追改留空。无法据此判断新图的自主生成成功率。

另见 17 处踏板与下层板水平面间均有 0.5 mm 间隔，两个版本相同。原梯身不在修改范围内。后续保留此样本作回归，换不同建筑检查同一工具能否识别真实缺陷。

[正面](views/front.png) · [背面](views/rear.png) · [左](views/left.png) · [右](views/right.png) · [屋面](views/roof.png) · [斜视](views/oblique.png)
