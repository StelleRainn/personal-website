# 主站蓝绿发布试验

首次安装默认关闭。普通推送只检查代码。可使用新版控制器手动发布。共享网关迁移与开放自动发布分别审批。

## 先演练

在独立工作区运行 `bash scripts/check-deploy.sh`、`python3 scripts/test-operator.py` 和 `pnpm test:release`。后两者分别模拟发布决策、在本机临时镜像仓库和独立 Docker 网络中实测切流。不会访问生产。

## 首次接入

1. 核对 ECS 正在运行的主站与受管覆盖文件一致，没有 pending。核对 Gitee 同步、现有网关配置、证书挂载与本地改动。留存原配置和两个镜像 digest，确认内存与磁盘余量。
2. 网关迁移获批后，在部署目录准备 `.website-release-switch/`，目录须允许 Nginx 遍历。首次启用时应为空。在其中创建内容为 `blue-green-v1` 的 `enabled` 文件。核对 Compose 渲染结果，预检新配置，单独重建一次网关以添加只读目录挂载。这次迁移可能短暂影响全部入口。检查 HTTPS、五个作品入口和实际资源，确认主站返回 `X-Website-Slot: blue`。失败时还原网关配置和挂载，仍由原主站提供服务。
3. 用新版本的 `pnpm release status` 核对线上版本。先人工批准一轮主站切流，验证回滚预览。蓝槽为 `personal-website`，绿槽为 `personal-website-green`。控制器只准备非活动槽，检查首页、深层路由和 JS/CSS 后切换。网关逐请求读取标记，常规发布无需重启网关。旧版带哈希的资源在保留上一版时可回源，复用备用槽期间不保证更早版本的资源可用。
4. 先安装运维侧的发布监控程序 `/opt/website-monitor/watch.py`，验证失败与恢复邮件。自动发布另获批准后，将已审核的基础设施基线完整 Git SHA 写入同目录的 `auto` 文件。基线须已进入 GitHub main，且其部署配置已验证。移走 `auto` 可阻止新任务，但不能取消已切流的发布。不要手工改变 `green`、`pair` 或覆盖文件。启用后仅用支持双槽的控制器。

## 日常使用

- 在已登录 GitHub、ACR 和 Workbench 的 Mac 上，从干净的 main 工作区运行 `pnpm ship:website` 预览。需要新的本地提交，自动范围仅限 `src/`、`public/` 和 `index.html`。含网关、工作流、依赖、文档或其他路径的改动应拆分并人工处理。不能把尚未审核的配置当成基线。
- 确认预览后执行 `pnpm ship:website --apply <完整提交 SHA>`。同一命令完成推送 main、等待 CI、核对镜像回执、切流和验收。推送前向 ECS 登记本次任务，监控未就绪时停止。命令执行期间需要保持本机在线，不向 GitHub 提供 ECS 权限。异常退出时通知 ECS，失联超时由 ECS 独立检测。CI 成功仅表示镜像检查通过，最终上线结果以命令退出状态及 `pnpm release status` 为准。
- 失败时先看 Actions 与实际运行版本。若 main 已推进而发布中断，按已验证的 digest 和提交用 `pnpm release deploy` 预览。若存在 pending，先用 `pnpm release recover`。手动回退使用 `pnpm release rollback`，均需另行确认才执行。不要通过重跑旧任务覆盖新版本。
