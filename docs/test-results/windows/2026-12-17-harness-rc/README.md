# 工坊 r21 · 侧门、保护范围与下载验收

**结果为 PARTIAL。可在本机有人指导时试用，暂缓公开分发和收费。** 2026 年 12 月 17 日开始，18 日完成复核。[源码 eb742ca](https://github.com/eksn425-del/ai-architecture-studio/commit/eb742ca119f6bbb5c15b2ad97af9f1578734f147) 对应本机试用快照 `28a07710`，复核了 200 份运行文件。原安装未替换。此快照依赖本机已有环境，未生成新版对外安装包。

## 这次实测回答了什么

| 环节 | 证据 | 结论 |
|---|---|---|
| 已批准的方案能否约束建模结果 | [构件与读回](model/geometry-readback.json) · [本地回包方案页](review/loopback-plan.png) | 方案可登记最多 6 个关键部位，保留来源和准确路径。门扇与上亮、窗格、踏步可逐项检查。真实 r21 核对了两组门和一段楼梯，其中两项由宿主补读。整栋视觉仍须单独评审。 |
| 补上亮会不会改坏其他部分 | [事务和读回](model/write-verifications.json) · [同机位对比](review/review.md) | 在独立副本中指定两条许可路径，一笔事务提交。17 个直接组中 15 个未变。排除许可路径及其祖先，其余 675 条具名路径身份、世界变换和几何材质指纹保持。 |
| 下载件能否在 SketchUp 2024 使用 | [网页现场](review/client-download.png) · [Edge 过程](model/client-trace.json) · [原生重开](model/native-reopen.json) | 页面选择已验证的窗口，更新预览并实际下载。工作文件、保存检查点、下载件的等字节副本在 24.0.484 中分别打开。保存后的根、整文档几何材质、层级与显示状态一致。 |
| 自选连接能否重启恢复 | [SDK、Edge、WebView 与回归](model/verification.json) | 真实本地页面用隔离配置验证 B.AI Chat、B.AI Responses、Astra Responses。重启后保留所选连接和 High，传递图片，显示讨论并保存方案，批准前无写入工具。供应商响应均为本机脚本。 |
| 陌生人能否凭一张新图完成交付 | [评分](review/scores.json) · [缺项与失败](errors.json) | 没有这条证据。未做真实模型新图盲测、首次安装、独立用户追改或本案写入中断测试。 |

![SketchUp 工坊 r21 原生整体视图](source-perspective.png)

[正面](views/front.png) · [背面](views/rear.png) · [左侧](views/left.png) · [右侧](views/right.png) · [屋顶](views/roof.png) · [斜视](views/oblique.png) · [相机参数与修订指纹](model/camera-comparison.json)

## 如何解释结果

- [上轮 r20](../2026-12-17-workshop-door-reference/README.md) 检出了侧门漏项。原 r20 和历史失败保留。这次由测试员指定上亮高度与门头墙目标组，真实写入经过 K Harness 参数工具与受控连接器。网页交付使用已准备好项目和检查点的会话。测试没有证明模型能从图片自主选出这两个目标。
- 下载件共 411365 字节，SHA-256 为 `032cc611e3c46d1273b960382c0160b21d5666f8547fc6bb10ec40a8ce974df5`，与检查点完全相同。工作文件的字节哈希不同。原生核对始于保存后，缺少保存前的完整深层指纹。网页截图记录的是重开前的状态，原生验证另行执行。
- 本机沿用 DeepSeek Harness 0.2.1-rc.5。协议验证用了三组隔离配置，每组 5 次本地请求，真实外部推理 0 次，新增推理费用 0。连接名和 High 是请求设置，实际提供服务的模型与思考强度未验证。旧项目结算和未知用量原样保留。480 项不同的选定回归通过，不能换算成实用成功率。本次局改无外部几何库调用，见[方法记录](model/oss-method-adoption.json)。
- 仅提交脱敏证据。参考图、项目、模型文件、原始诊断和密钥均保留在本机。[运行边界](run.json) · [指标](metrics.json) · [文件清单](artifacts.json) · [评分与试用门槛](../../../LOCAL_QUALITY_LOOP.md)
