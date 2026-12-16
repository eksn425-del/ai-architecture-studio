# DeepSeek Harness Windows 对照环境

只用于独立验证。正式打包脚本仍使用上一级的锁文件。应用、密钥目录、项目和会话不在两版之间共享。

* [官方发行版](https://github.com/deepseek-ai/deepseek-harness/releases/tag/dsh-v0.3.0-rc.2)为预发布。Python 发行包是 [deepseek-harness-sdk](https://pypi.org/project/deepseek-harness-sdk/0.3.0rc2/)。本机测试中该版 Windows 单文件运行时首次请求缺失 koffi.node，保留失败记录。实际运行使用官方 npm 入口和现有 Windows x64 Node 24.22.3。
* 在项目数据盘的空目录下分别新建 npm 和 sdk 两个子目录，命令进程沿用项目 scripts/video-workspace.ps1 的缓存设置。在 npm 中放入本目录两份 JSON 文件，执行 `npm ci --ignore-scripts --no-audit --no-fund`。复制本机已验证的桌面包 harness 下 node.exe、许可证和 dsh.cmd 到该 npm 目录。dsh.cmd 的内容见 scripts/build_desktop.ps1。不要在已安装目录执行 npm ci。
* 用已满足项目依赖且具有 Pydantic 2.12 至 3 之前版本的 Python 环境，执行 `python -m pip install --no-deps --require-hashes --target <sdk> -r packaging/harness-lab/requirements-win-x64.txt`。冻结包、其他同名 Python 库和用户全局站点均不作为 SDK 搜索目录。
* 仅为测试进程设置 KSTUDIO_TEST_DSH_SDK_SITE 为 sdk 绝对目录，KSTUDIO_TEST_DSH_BIN 为 npm 下 dsh.cmd 绝对路径。禁用遥测并使用独立临时目录。旧版进程使用原 SDK 根目录和原 harness 下 dsh.cmd。每次换版本都重启测试进程。
* 在仓库根执行下列离线回环。不得带真实密钥。环境未提供导致的跳过需单列。测试用的图像、模型返回、断流和用量都由本机夹具提供。

```powershell
python -B -m pytest -q -rs -p no:cacheprovider --basetemp <fresh-directory> tests/test_official_dsh_local.py tests/test_official_dsh_budget_auxiliary.py tests/test_r2_execution_boundary.py tests/test_dsh_native_stop.py tests/test_dsh_refusal_diagnostics.py tests/test_dsh_network_recovery.py
node --test tests/test_dsh_registry.mjs tests/test_dsh_host_task_record.mjs tests/test_dsh_refusal_diagnostics.mjs
```

只有当前任务的模型请求才能证明实际上送的工具。新版 [工具注册表](https://github.com/deepseek-ai/deepseek-harness/blob/dsh-v0.3.0-rc.2/packages/core/tools/README.md)与按代理投影后的清单可能不同。不要删掉白名单、放开原生文件工具，或因配置中已有模型 ID 而标为已实测。
