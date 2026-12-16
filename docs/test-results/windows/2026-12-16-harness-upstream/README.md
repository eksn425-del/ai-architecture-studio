# K Harness 上游兼容与窗墙转角复核

**整体 PARTIAL。建议采用建筑检查和双版本适配，保留原版为默认，0.3 只做本机对照。** 本次解决一个可重复的构件错误。在指定参数的独立样板上，真实客户端下载和 SketchUp 2024 重开通过。整栋建筑独立使用、看图还原提升、模型优劣与商业发布均未验证。

代码 [cdcf291](https://github.com/eksn425-del/ai-architecture-studio/commit/cdcf291dd19d52b20ba96df219bce0f53a6a6d99)。本机单独运行的源码快照为 `a7349e77fb5a`，两个入口使用不同的空配置。未替换已安装程序、桌面快捷方式、既有项目或连接。没有请求外部推理，新增推理费用为零，历史未知用量不变。

## 先复现场景，再改几何

复用[原生样板 r3](../2026-11-14-oss-window-bay/README.md)的独立副本。[上次实验](../2026-12-16-linked-window-edit/README.md)修改正面三窗，这次只在新副本的 WingWall 施工一次，原件与先前试验全部保留。当前 r4 与上次改宽试验分开记录。工程人员指定构件参数，K Studio 受控写入器执行，模型没有参与决策。资料中的 source 机位是该几何样板的固定观察点。

| 实测项 | 修改前 r3 | 客户端下载件 r4 |
|---|---|---|
| 两墙实体交叠 | 250 × 250 × 3300 mm | 0 mm³，贴合 825000 mm² |
| 五个洞口 | 各宽 2200 mm | 五个框与玻璃的世界坐标范围及颜色保持 |
| 正面三窗 | 共享定义 618 | 定义 618，正墙及平台的深层校验保持 |
| 侧面两窗 | 共享定义 754 | 新组件共享定义 889，原来的侧窗 ID 有变化 |
| 侧面中段 | 两个整跨 | 两个 2950 mm 窗墙，中间增加 250 mm 同色墙段，边线模式多一道竖缝 |

| 原始副本 | 客户端下载件重开 |
|---|---|
| ![原生斜视，拐角重复实墙](review/J3-oblique.png) | ![原生斜视，端头接实，侧面有拼缝](views/oblique.png) |
| ![原生俯视，修正前](review/J3-roof.png) | ![原生俯视，修正后](views/roof.png) |

[前后测量及实际面片范围](model/geometry-readback.json) · [唯一写入和修改范围](model/write-verifications.json) · [页面连接与下载记录](model/client-trace.json) · [重开一致性](model/native-reopen.json) · [问题清单](errors.json)

SketchUp 24.0.484 全程仅使用一个专用实例。先读取原件副本，再在另一份试验件内施工。工作文件和保存副本的文档 GUID 不同，检查点和下载件的 GUID 相同。分别按实际路径、文档、根和版本验证，原生构件树、文档几何材质和显示结果一致。下载件 19435 字节，SHA256 为 `42beff03dd4b4bca5d298f355a84bffb5a9fe7d06ce297396ed9921ea6d855fb`。回到原始副本复核后测试进程已退出。原生文件和机器配置只保存在本机。

## 采用了哪些开源方法

| 实际审查 | 采纳与边界 |
|---|---|
| [Plomada 墙交接实现](https://github.com/Mats2208/sketchup-mcp-plomada/blob/main/extension/plomada/geometry/walls.rb) | 借鉴通长墙与支墙近侧交接，独立实现正交窗墙起端收短、窗洞保护和同型阵列补齐。上游另有角接做法，本项目没有复制其整套布尔运算。 |
| [IfcOpenShell 几何树](https://docs.ifcopenshell.org/ifcopenshell-python/geometry_tree.html) | 区分相交、接触和净距。对实测标准窗墙按洞口分解为四块互不重叠实墙，检查开口被遮挡和错误接触面。没有引入 IFC 运行时。 |
| [ADAI 建模技能](https://github.com/laowang-wy/adai-sketchup-skill-mcp/blob/main/skill/professional-sketchup-modeling/SKILL.md) | 先实测样板和共享关系，再复制和复验。这次没有启动第二个写入器或将 ADAI 标为几何调用。 |
| [Codex 客户端](https://github.com/openai/codex/blob/main/codex-rs/core/src/client.rs) | 参考所有权变化时重置请求状态的做法，连接编辑切换目标时清理输入密钥、声明和协议确认。验证 BAI 与 Astra 配置独立保存和重启切换，没有引入 Codex 登录。 |

真正执行的开源几何方法见[提交后账本](model/oss-method-ledger.json)和[采用记录](model/oss-method-adoption.json)。仅有原集成的 `local_mcp.window_bay` 一次定义构造。上表其余方法属于设计借鉴。

## Harness 与模型的决策

[DeepSeek Harness 0.3.0-rc.2](https://github.com/deepseek-ai/deepseek-harness/releases/tag/dsh-v0.3.0-rc.2) 是预发布。原适配器依赖旧工具清单接口，新版改用[工具注册表](https://github.com/deepseek-ai/deepseek-harness/blob/dsh-v0.3.0-rc.2/packages/core/tools/src/index.ts)。修复后两版都从真实注册表取工具，受保护模式只接受宿主工具。完整建模模式额外按审查过的编排工具名单核验，新版附带的任务调度、文档转换和运行时检查未开放。工具策略不提供操作系统隔离。

| 检查项 | 原引擎 0.2.1-rc.5 | 新引擎 0.3.0-rc.2 |
|---|---|---|
| 官方 Node 入口和 SDK，模拟模型服务 | 45/45 | 45/45 |
| 合成图像、Responses、High、工具及恢复 | 通过 | 通过 |
| 下载件只读接边测量 | 1 次，0 mm³ | 1 次，0 mm³ |
| 实测工具投影 | 本次有 web_search | 注册表中有，模型请求中缺失 |
| 真实模型自主建模 | 未测 | 未测 |

新版本 Windows 单文件入口在本机首次请求时无法加载 koffi.node，保留 FAIL。上表新版运行使用独立锁定的 npm 入口。两个 SDK 的只读桥接试验都由本地服务给出调用指令，原生结果实际回到下一条请求。没有测试联网搜索。连接配置不再写死运行时版本。另有 169 项应用回归和 7 项 Node 检查通过，均不计入建筑评分。

[OpenAI 官方模型文档](https://developers.openai.com/api/docs/models/gpt-6.3-astra)提供 Astra 的图像输入和工具能力依据。连接面板可新建直连选项，需独立密钥和确认，保存时不推理。仅对精确官方地址、模型和 Responses 协议给出 Astra 能力默认值。未知中转按未验证处理。测试只在本机验证合成图与 High 的请求格式，真实端点仍为 NOT_RUN。没有确认 BAI 提供此模型，也未验证其费用和建模质量。

[复现入口与锁文件](../../../../packaging/harness-lab/README.md) · [真实工具与本地协议记录](review/engines.json) · [回归清单](review/offline-regression.json) · [自评边界](review/review.md)

## 下一次决策

继续用已通过的候选做监督演示。先固定模型对比新旧 Harness，再固定 Harness 比较图像模型，每次只改一个变量。用未参与开发的整栋建筑，预先登记参考图、观察机位和关键构件，计入首模偏差、人工接管、错误恢复和下载重开。真实调用须有对应预算和授权。旧工坊 46/60、文昌灯塔 23/60 维持原判，继续按[质量门槛](../../../LOCAL_QUALITY_LOOP.md)执行。
