# K Studio 官网设计预览

[桌面全页](desktop.png) · [手机首屏](mobile.png) · [交互核验](edge.json) · [建筑质量与稳定性验收](../../test-results/windows/2026-12-18-wenchang-native-resume/README.md)

直接在浏览器中打开 [website/index.html](../../../website/index.html) 即可检查首页。保留同目录 assets 的相对位置。首页不需要登录、账户服务、在线字体、模型或网络。此交付仅供设计审查，未部署，未开放下载或收费。

## 浏览顺序

首页沿用 K 标志、暖白纸色、深绿正文和金色标注。访客可以切换整体、分层与入口细节。从首屏可以直接进入同机位实测，也可以先读建模流程。页尾集中回答兼容范围、数据去向和公开下载状态，保留使用指南、案例和回到顶部入口。

参考了 [Speckle 官网](https://speckle.systems/)与[开源仓库](https://github.com/specklesystems/speckle-server)的建筑协作产品展示，以及 [FreeCAD 官网](https://www.freecad.org/)与[官网仓库](https://github.com/FreeCAD/FreeCAD-Homepage)的产品和学习入口。版式、文案和插图单独制作。

## 素材来源

- 庭院美术馆为本次用 Blender 独立构建并渲染的概念模型。三个视图用于解释空间关系，不计入建模评分。
- 文昌灯塔两张原生视图沿用[外梯 r13 与 r14 对照](../../test-results/windows/2026-12-15-wenchang-stair-edges/review/)。开发人员确定了局改范围与尺寸。屋顶平台、防护和外罩还需要复核。
- 工坊两张原生视图沿用[门顶上亮 r20 与 r21 对照](../../test-results/windows/2026-12-17-harness-rc/review/)。门扇比例和完整建筑的独立使用仍待验证。
- 本页不包含业主私有参考图、模型文件、凭据或会话。

## 检查范围

在同一台 Windows 电脑的 Edge 中检查源码、单文件断网预览和加载本地文件的拦截式站点预览。站点预览采用现有 Caddy 内容安全策略，无外部服务。记录中的每行依次为窗口宽、高及视图按钮底边位置，单位为 CSS 像素。18 种视窗均未发生水平溢出。桌面和窄屏另测视图切换、两案拖动和键盘对照、指南、问答、移动导航及锚点。断网单文件只请求本地文档自身。移动检查采用调整浏览器视窗的方式，未用真机验证。

原有账户与服务路由使用 [services.html](../../../website/services.html)，保留原有配置和开放条件。[回归用例](../../../tests/cloud/test_product_landing.py)检查首页、资源、锚点和原服务页面。本地云端测试套件 219 项通过，59 项跳过，未配置独立 PostgreSQL 测试实例。核验不覆盖线上可用性、支付或真实下载。
