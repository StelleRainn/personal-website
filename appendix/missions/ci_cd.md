# 主站 CI/CD 试点

2026-12-23 · 试验分支已支持按 digest 发布、回滚和中断恢复。生产尚未切换。

## 为什么保留 Gitee

最初上线时，ECS 直连 GitHub 拉代码不够稳定，Gitee 能同步 GitHub，ECS 也能从 Gitee 拉取。这个通道继续保留，用于同步 Compose、网关、证书和维护脚本，以及必要时人工排障。

主站的 Vue 文件由 Docker 构建阶段编译，最终镜像内已有 Nginx、站点配置和静态文件。只更新页面时，只要 ECS 已有匹配的部署配置，就可以直接拉取经过验证的镜像。日常发布因此无需 ECS 连接 GitHub，也不用等 Gitee 同步。切换前要先验证镜像仓库的实际推拉和回滚。

## 按文件决定发布范围

| 改动 | 自动检查 | 发布边界 |
| --- | --- | --- |
| 仅 README、维护文档、讨论稿 | 识别为文档 | 跳过镜像构建 |
| 页面、素材、站内公告、应用依赖及站点 Nginx | 只读检查、构建目标平台镜像、检查站点和真实资源 | 只更新 `personal-website` |
| Compose、共享网关、证书、巡检、备份 | 校验配置和脚本，网关使用临时证书在隔离容器内预检 | 单独确认部署，保留原配置 |
| 同时改主站和共享配置 | 两类检查都执行 | 核对 Gitee 与目标提交一致，人工决定应用顺序 |

日常检查只按文件判断。改了 `src/staticData/notification.js` 的文档提交也要构建。新增维护脚本时先核对 ECS 同名文件，避免覆盖现场版本。

## 主站试点操作

仅从已审查的工作区运行。GitHub Actions 负责构建并推送测试镜像，操作员用已登录的 Workbench 批准目标版本。ECS 不需要访问 GitHub。

1. **生成候选镜像。** 在干净的 `codex/website-ci` 分支，用 `ci(acr-test):` 开头的本地提交执行 `pnpm stage:website`。它会推送该分支。需要 GitHub 仓库密钥管理权限和本机 ACR 的 Docker 登录。脚本只交给 Actions 一份主站仓库的短期授权，任务入队后移除临时密钥。其他提交仍正常 `git push`。
2. **预览。** 复制成功运行摘要中的 `pnpm release deploy <digest> <完整提交 SHA>`。默认只读，核对 ECS、当前稳定版本和目标镜像。候选未缓存时只读取仓库元数据。
3. **批准。** 确认要切换主站后再执行预览输出的命令，其中 `--apply` 后是预期的当前稳定 digest。会短暂重建主站容器，保留网关和其他作品。期间不要并行执行手工 Compose 操作。
4. **故障处理。** 验收失败会自动恢复上一版并返回失败。用 `pnpm release rollback` 预览手动回退。异常中断后先检查现场，再用 `pnpm release recover` 预览恢复。两者同样需要显式批准。已失败的 digest 不会重复部署。

首次准备发布工具时在 Mac 上运行以下命令，已有环境可跳过。

```sh
python3 -m venv "$HOME/.local/share/stellerainn-release/venv"
"$HOME/.local/share/stellerainn-release/venv/bin/python" -m pip install -r scripts/requirements-publish.txt
```

部署脚本通过 Workbench 直接执行。正式切换后，ECS 的 `docker-compose.override.yml` 会固定主站镜像并记录上一版、失败及中断状态。已有自定义覆盖文件会阻断操作。不要删除该文件或用旧的 `frontend-latest` 流程覆盖。可用 `pnpm test:release` 在本机隔离演练，演练不访问 ECS。

## 分步验收

1. **独立分支试跑。** GitHub 托管的 Linux 环境使用锁文件和固定工具版本，验证主站镜像、深层路由及资源。不给测试任务生产凭据，不推送镜像。
2. **交付可追溯的镜像。** 仅让受信任的主分支任务推送通过检查的同一份 `linux/amd64` 镜像，记录提交、版本标签与仓库 digest。先试验仓库可达性、权限与历史镜像保留；从 ECS 分别按两个 digest 拉取，确认无需 GitHub。镜像 ID 不能代替仓库 digest。
3. **手动批准上线。** ECS 主动读取批准版本，加锁、校验来源、保存上一稳定版本，仅替换主站容器。验证线上版本、首页、作品页和实际 JS/CSS。失败时恢复上一稳定版本，停止重复部署失败版本并告警。网关及其他作品不随主站回滚。
4. **开放日常自动发布。** 先演练坏镜像、并发提交、仓库不可用及回滚。确认不会覆盖更新版本或影响其他作品后，再让普通主站改动自动上线。网关、数据库迁移和证书操作继续独立审批。

## 如何复查第一阶段

[Website CI](../../.github/workflows/ci.yml) 监听 `main`、`codex/**` 的推送和目标为 `main` 的拉取请求。新分支、缺失比较基准或手动执行时做全套检查，后续按文件差异选择检查。普通 CI 只读仓库，不推送镜像。工作流没有 ECS 访问权限。

在装有 Docker Compose、Node 22.24.0、pnpm 10.34.10、Chrome、jq 及 OpenSSL 的开发机上，可从项目根目录复查。

```sh
pnpm install --frozen-lockfile
pnpm lint:check
bash scripts/check-deploy.sh
bash scripts/check-image.sh
```

网关预检用一次性自签证书验证首次签发和正式 HTTPS 两份配置。主站检查使用临时容器和本机随机端口，验证首页备案链接、深层路由、真实脚本和样式、缺失资源的 404，并点击五个作品的「在线体验」。跳转在本机拦截，只验证目标路径，不访问线上子站。容器在脚本退出时清理，镜像保留在构建机器上。

## 2026-12-23 试验记录

- [首次 GitHub Actions 运行](https://github.com/StelleRainn/personal-website/actions/runs/51365053348)完成两份网关配置预检、依赖安装、只读 lint、主站 amd64 镜像构建及浏览器测试。ESLint 有 7 个既有警告，0 个错误。
- 用本机临时镜像仓库和独立网络演练。部署目录只有原 Compose 文件和一份覆盖配置，覆盖镜像引用、容器名、网络及测试端口。使用 `--no-build --no-deps --pull always` 按 digest 切换主站，容器无源码挂载。把脚本请求故意改为返回 HTTP 200 的 HTML 后，浏览器检查失败。按原 digest 恢复后检查通过。
- 本机演练共用一个 Docker 引擎，未接入生产。线上自动回滚仍待验证。

### 阿里云镜像推拉

[Actions 运行 51369047915](https://github.com/StelleRainn/personal-website/actions/runs/51369047915) 将已验证的 `linux/amd64` 镜像推送到主站 ACR 仓库。ECS 通过 Workbench 按 digest 拉取，提交标签匹配 `67a657f9432b`，未启动容器。

- 测试标签 `ci-test-67a657f9432b-51369047915-1`
- 三端一致的 digest `sha256:13c0c65968c1fb7f09a50fbaa5239cc3138f40a3b666cc2c3682c53374ac6c6e`
- 首次试验的临时密钥已移除。后续使用按提交命名的短期密钥，仅仓库所有者在试验分支显式触发时推送，普通提交和 PR 不触发。

## 上线前仍需验证

- 现用阿里云 ACR 个人版定位为开发测试，无 SLA，也不提供 OpenAPI。先用标准镜像推拉验证链路，正式切换前确认仓库用途、连通性、权限和保留策略。[阿里云说明](https://help.aliyun.com/zh/acr/user-guide/create-a-container-registry-personal-edition-instance/)
- 网关变更单独检查 HTTPS 跳转、各作品入口、`/acir/dashboard` 和页面当前引用的脚本，防止返回 HTML 却显示 HTTP 200。主站镜像自身的检查无法代替公网验收。
- 为现有巡检、证书和备份任务接入异常通知。备份恢复演练在隔离环境执行，避免占用生产数据库所在服务器的资源。
