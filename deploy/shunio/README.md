# Shunio hqcw1127 客户部署

前端单独更新：见 [华勤财务 hqcw1130 前端更新操作手册](FRONTEND-UPDATE.md)。该更新仅重建前端，基础版本、Compose 项目名和客户 `.env` 的 `SHUNIO_VERSION` 仍为 hqcw1127。

维护者在显式源码提交的干净 `git archive` 前端上下文中构建新镜像后，可用 `build-frontend-update.py` 导出单镜像增量包。构建须固定 `--platform linux/amd64`，并设置 `org.opencontainers.image.revision=<完整源码提交>`、`org.opencontainers.image.version=hqcw1130-v1.0.0`、`io.shunio.frontend.runtime-build-args={}` 三个标签；默认前端运行构建参数不变。将实际短提交传入 `VITE_FRONTEND_COMMIT`，下载源和 Node 内存参数单独记录。不要从包含开发 `.env` 或未跟踪文件的工作区直接打包。打包工具自身须先提交；它从显式源码提交读取前端树和操作手册，允许工作区存在无关且不参与打包的修改。

```bash
python3 deploy/shunio/build-frontend-update.py \
  --baseline /absolute/path/releases/hqcw1127-v1.0.0 \
  --output /absolute/new/releases/hqcw1130-frontend-v1.0.0 \
  --source-revision "$SHUNIO_FRONTEND_SOURCE_COMMIT" \
  --image-ref shunio/frontend:hqcw1130-v1.0.0 \
  --image-id "$SHUNIO_FRONTEND_IMAGE_ID" \
  --dockerhub-mirror docker.m.daocloud.io \
  --npm-registry https://registry.npmmirror.com \
  --node-max-old-space-size 4096
```

以上源和内存选项只记录本次实际构建情况，按实际值填写。生成器不会 build、pull、retag 或操作容器，只验证并 save 指定新前端；拒绝覆盖输出、复用旧标签和非前端功能修改。增量包的 `PATCH_SHA256SUMS` 校验补丁自身，`SHA256SUMS` 则继承原包公共文件清单并更新本次五文件记录。其余九条镜像记录和原工具均保留，旧全量包不可被增量包替代。具体更新与回滚使用手册中的命令。

固定版本：`hqcw1127-v1.0.0`，目标架构：`linux/amd64`，Compose 项目：`shunio-hqcw1127`。
本目录是部署工具，不含真实客户凭据、模型 Key、开发数据库、业务文件或旧沙箱会话。
生产主机要求：受维护的 x86_64 Linux、Python 3.12+（构建）/Python 3.9+（客户运行）、Docker Engine、支持 `--env-file` 多次传入及 `--pull never` 的 Compose v2+、GNU tar、root/sudo 和足够磁盘空间。客户脚本只使用 Python 标准库。
CentOS 7 已停止维护；如果客户现有虚拟机仍为 CentOS 7，preflight 会记录提示及内核/Docker/存储驱动信息，不因系统名称直接阻断。必须对最终镜像验证 libseccomp、内核、存储驱动和实际启动/运行；若缺少必要能力，应修复运行环境后再验收。虚拟机软件可使用客户现有 VMware 或 Hyper-V，不要求更换，但必须另行配置 Windows 无人登录时启动虚拟机并验证重启恢复。

## 1. 范围与镜像清单

共 **10 个基础运行镜像 + N 个经审核技能派生镜像**：

| 类别 | 镜像 | 来源/用途 |
| --- | --- | --- |
| 自建 | `shunio/frontend:hqcw1127-v1.0.0` | `frontend/Dockerfile`，客户前端 |
| 自建 | `shunio/app:hqcw1127-v1.0.0` | `docker/Dockerfile.app`，客户后端 |
| 自建 | `shunio/docreader:hqcw1127-v1.0.0` | `docker/Dockerfile.docreader`，解析 |
| 自建 | `shunio/sandbox:hqcw1127-v1.0.0` | `docker/Dockerfile.sandbox --target sandbox`，会话运行时 |
| 第三方 | `paradedb/paradedb:v0.25.11-pg17` | 应用库及独立 Langfuse 数据库 |
| 第三方 | `redis:7.0-alpine` | 应用 DB 0、Langfuse DB 1 |
| 第三方 | `clickhouse/clickhouse-server:24.8` | Langfuse trace |
| 第三方 | `pgsty/minio:RELEASE.2026-08-04T00-00-00Z` | Langfuse 事件和媒体 |
| 第三方 | `langfuse/langfuse-worker:3` | Langfuse worker |
| 第三方 | `langfuse/langfuse:3` | Langfuse web |

构建时第三方版本会拉取明确架构并记录实际 RepoDigest/Image ID，打客户发布别名；客户 Compose 用发布别名而非浮动 `:3`。manifest 和校验和确定本次交付内容。不要使用同版本名发布不同内容；升级时更新脚本/模板中的版本，重新验收和发布。

Compose 是从根生产配置生成的独立客户子集，保留 app/docreader 的所有生产环境项，不启用 `full` profile，也不启用 Ollama、Neo4j、业务 MinIO、额外向量库、Cube 或 E2B。应用文件使用 local；Langfuse MinIO 是独立用途，不等同应用文件存储。
沙箱不是 Compose 常驻服务，由 app 按会话创建。本客户允许本地 Docker 沙箱，app 挂载 `/var/run/docker.sock`。现有 app entrypoint 根据 socket GID 为 appuser 配组后降权；不要 `chmod 666` socket。Docker socket 等同宿主高权限，只在这台客户专用单租户主机启用。

## 2. 本地构建交付包（不会自动执行）

先完成品牌/功能验收并由维护者提交代码，工作区必须干净。构建工具用 `git archive` 创建该提交的干净临时上下文，绝不复制开发机真实 `.env`、未跟踪业务目录、现有容器或卷。

```bash
# 在源码中运行，输出必须位于源码目录之外且尚不存在。
./deploy/shunio/shunio build --output /absolute/path/releases/shunio-hqcw1127-v1.0.0

# 如有审核过的技能镜像，显式提供清单；没有时不要传这个参数。
./deploy/shunio/shunio build \
  --output /absolute/path/releases/shunio-hqcw1127-v1.0.0 \
  --skill-images /absolute/path/reviewed-skill-images.txt
```

可在 build 后加 `--with-cli`，从本次 app 镜像提取 `/usr/local/bin/shunio` 到交付包 `bin/shunio-linux-amd64`，校验 ELF x86-64 并记录校验值；不会增加第11个镜像。CLI 在客户机器使用 API 地址和客户本人凭据，不携带开发机登录态。提取只创建一个临时、不启动的容器，完成或失败都按明确 ID 删除它，不操作其他容器。

构建依赖 buildx，会 build/load 四镜像、pull 六依赖、inspect 全部架构，最后 image save。Apple Silicon 也固定输出 linux/amd64；交叉构建可能较慢，不用按开发机架构自动选择。需要构建阶段的 npm/apt/Go/镜像仓库网络。模型推理走客户 API，不构建模型服务。

技能镜像清单每行一个显式版本标签（见 `extra-skill-images.txt`），不自动遍历本地全部镜像。构建前必须人工检查镜像来源、技能授权、无账户 Cookie/Token、业务文件、聊天记录和旧 session。工具检查架构并在 manifest 逐项记录；**导入技能镜像不等于迁移技能目录、沙箱配置或数据库记录**。新客户首次应新建沙箱配置并选该技能镜像，或在新客户系统重新安装技能；不要复制开发数据库来“恢复”技能。

发布目录包含 `images.tar`、`manifest.json`、`images.lock.env`、`SHA256SUMS`、客户 Compose、干净 `config/config.yaml` 模板、凭据模板和本工具。保存 manifest/镜像包，后续同版本恢复不要重新解析浮动上游标签。

## 3. 客户首次安装

建议将发布包放在 `/opt/shunio/releases/hqcw1127-v1.0.0`，保留原包，工作部署目录放 `/opt/shunio/current`。脚本参数均使用绝对路径；目录位置不决定卷名，固定项目名决定卷身份。

```bash
# 进入已解包的客户发布目录；不要从源码开发目录复制 .env。
./shunio verify
./shunio init-env --public-url http://192.168.1.50 --admin-email admin@example.com
sudo ./shunio preflight
sudo ./shunio install
sudo ./shunio start
sudo ./shunio status
```

`init-env` 从校验过的 `config/config.yaml` 模板首次复制 `config/runtime.yaml`（后续不会覆盖，Compose 实际挂载 runtime.yaml），只在 `.env` 不存在时生成强随机凭据（0600），已存在时保留，绝不自动轮换 SYSTEM_AES_KEY/JWT/Langfuse 加密密钥。所有后续命令不输出完整 `.env` 或渲染后的 Compose。管理员请在文件中读取首次 Langfuse 密码并登录修改，不发送到聊天或日志。

- 客户门户：`http://VM_IP`，首次创建应用管理员。完成后按客户要求关闭公开注册。
- Langfuse UI：`http://VM_IP:3000`；初次自动创建独立组织/项目和管理员。
- 应用发 trace 的内部地址固定 `LANGFUSE_HOST=http://langfuse-web:3000`。
- `LANGFUSE_NEXTAUTH_URL` 为浏览器访问的外部地址；不能填内部容器域名。
- Langfuse 媒体 S3 外部地址：`http://VM_IP:9100`，必须对使用 Langfuse 媒体功能的浏览器可达。
- MinIO 管理控制台仅绑定 Linux 本机 `127.0.0.1:9101`，排障时通过 SSH 转发。
- 使用 HTTPS/反代时，在 init-env 指定 `--langfuse-url` / `--media-url`，并先配置对应证书及端口代理；工具不会自动签发证书。
- 按网络要求开放 80（或入口 HTTPS）、3000、9100；Postgres、Redis、ClickHouse、docreader 和 app 8080 不发布到客户 LAN。
- 在应用设置创建 Docker 沙箱配置，镜像必须是 `shunio/sandbox:hqcw1127-v1.0.0` 或本次明确交付的技能镜像。不得误用 upstream latest。
- 配置 chat/embedding API，按需求配置 rerank/VLM；真实 API Key 在客户页面设置，不能进发布包。

`install` 只验证校验和、现场条件及加载镜像，不会自动启动。`start` 只使用已导入镜像（no-build / pull never），也不会运行任何全局 prune 或删卷操作。首次 Langfuse 健康不等于已经有 trace：应实际跑一条对话并在对应项目查到 trace。

## 4. 持久化与验收

固定卷：`shunio-hqcw1127_postgres-data`（两个数据库）、`redis-data`、`data-files`、`docreader-tmp`、`langfuse_clickhouse_data`、`langfuse_clickhouse_logs`、`langfuse_minio_data`（后六项也均带同项目名前缀）。Redis 显式挂 `/data`，LF/CH/MinIO 不能放匿名临时卷。

验收必须覆盖：品牌页面和助手身份；账户/权限；chat+embedding；真实 PDF/Office 解析和检索引用；Docker 沙箱执行、技能调用与新会话；Langfuse trace/媒体；容器重建后的数据持久化；Linux 重启和 Windows 无人登录重启后的整链路恢复。
Windows 自动启动虚拟机、虚拟机网络固定地址和 Docker `systemctl enable` 属客户基础环境，Compose restart 只能覆盖容器层。客户机不需安装 Go/Node/Python 开发工具，除部署脚本需要系统 Python3 外，运行依赖在镜像内。

## 5. 一致性备份

在客户 Linux **本机** root 下执行。先进入维护窗口、阻止外部入口/IM/API 写入、暂停自动化并等待解析/技能构建/队列和所有动态沙箱作业完成。不能只停浏览器就声称停止写入。备份工具会停 app/docreader/Langfuse 写入方，导出应用和 Langfuse 数据库及角色，然后停数据库/Redis/CH/MinIO，归档精确项目卷。

```bash
sudo ./shunio backup \
  --output /absolute/path/backups/shunio-20261128-001 \
  --confirm-quiesced
```

目标必须是新目录且不在发布目录内；目录0700，包含数据库 dump、精确卷 tar、配置、密钥、manifest、backup.json 和校验和。备份含敏感信息，转移到受控的虚拟机外位置并加密保存。备份结束或中途失败**均不自动恢复写入**，避免不完整备份后无意继续业务；确认备份成功后用 `sudo ./shunio start` 恢复。CH 及 Postgres 停机卷备份要求恢复时使用同一镜像版本；逻辑 dump 供独立数据库恢复/迁移。动态沙箱并非交付数据源；需要保留的技能派生镜像在维护窗口另按显式清单导出，不能将旧 session 容器提交为默认镜像。

## 6. 恢复与回退（有意不自动覆盖）

`shunio restore` 只返回说明，不执行任何覆盖。推荐先在独立测试虚拟机恢复，校验通过后安排正式切换；同主机恢复必须先评审独立 Compose 项目名、端口、网络和每一个目标卷。

1. 对备份执行校验（`./shunio verify --directory /absolute/path/backup`），保存当前环境另一个完整备份。
2. 使用备份 manifest 对应的原镜像包加载镜像。复制备份的 `.env`/配置，**保留原 SYSTEM_AES_KEY、JWT 与 LF ENCRYPTION_KEY/SALT**；不得重新 init-env。
3. 在隔离目标执行 `docker compose ... create --no-build --pull never` 创建容器和固定卷，不启动。确认该隔离环境的项目和卷确实为空，不是现有客户数据。
4. 逐个 `docker volume inspect <明确目标卷>`，核对项目标签和 Mountpoint。只向该明确空卷恢复对应 tar；示例为 `sudo tar --numeric-owner --acls --xattrs -xpf /absolute/backup/data-files.tar -C /verified/empty/volume/mountpoint`。不要用脚本自动拼接 rm，不清空不明目录，不同时对 Postgres 卷恢复和 pg_restore 两套路径重复写入。
5. 整机停机卷恢复时将同一备份的全部持久化卷一起恢复，使用备份对应镜像启动；若只走逻辑数据库恢复，应在新初始化的兼容 PG 中恢复 globals（评审已有同名角色冲突）、应用及 Langfuse 数据库，CH/MinIO/文件仍需同一备份集恢复。
6. 检查应用登录、历史文件、知识检索、凭据解密、任务、Langfuse 历史与 trace，新会话沙箱。恢复到替代IP时只调整外部 URL，内部服务地址不变。
7. 完成验证后在维护窗口切流。不要直接用旧应用镜像访问已升级 schema；有不可逆迁移时必须恢复迁移前完整备份。

## 7. 官方更新与客户升级

main 只同步 fork 的官方代码；客户分支 merge main，审查冲突。运行 `python3 deploy/shunio/generate-compose.py` 刷新客户 Compose 并审查差异，保持 app/docreader 环境项与上游一致；确认依赖升级说明/数据迁移和镜像兼容性。更新客户版本，提交且工作区干净后发布。

客户升级先完整一致性备份，保留旧 release/manifest。新发布目录复制**客户现场原 .env**和经过审查的 `config/runtime.yaml` 现场配置（不覆盖已校验的 config/config.yaml 模板，不从开发机带），对照模板添加新变量但不重生密钥。固定项目名确保原卷复用。`verify`、`install`、`start` 后验收；整个过程中不执行 `docker compose down -v`、`docker system prune` 或全局镜像/卷清理。

## 8. 动态 Docker 沙箱备份范围（核心卷备份不包含这一部分）

当前源码的 Docker 后端 `SupportsVolumes=false`，默认会话并不是 Compose named volume：`/workspace` 及 checkpoint Git 仓库在**动态容器可写层**。用户共享机器还会在 `/workspace/sessions`、`/var/lib/weknora/sessions` 保留多会话文件。仅备份本项目七个 Compose 卷不能称为整套数据全量备份；Docker 删除旧会话容器也可能删除这些文件。自定义基础镜像若声明 VOLUME 或手工挂载路径，必须另行检查实际 Mounts。

本工具只提供按所有权过滤的只读清单，不会自动打包发现的所有容器，避免从其他租户/部署抓取旧会话与凭据：

```bash
# 输出必须是尚不存在的文件。先从客户系统确认租户和沙箱配置ID，再填过滤条件。
sudo ./shunio sandbox-inventory \
  --tenant-id 123 --config-id=- \
  --output /absolute/path/backups/customer-sandbox-inventory.json
# 仅备份某会话时再加 --session-id <实际会话ID>；用户共享机器不带session_id，勿因此漏掉。
```

全局默认沙箱配置ID在当前源码为 `-`（用 `--config-id=-` 传入）；自定义配置使用其真实ID。

清单记录 container ID、实际 image ID/ref、state、tenant/config/session 或 user-machine digest、mounts 及工作区路径；不记录 Config.Env、Token 或完整 inspect。`com.weknora.sandbox.managed=true` 标签不包含 Compose 项目隔离，所以必须人工核对清单的租户、配置、共享机器 owner tenant，不能单凭该标签执行批量 stop/export。共享机器通过 machine_digest 与应用数据库的 session binding 对照归属。

一致性备份顺序必须为：

1. 阻止客户入口/IM/API 写入、暂停自动化，等待队列、解析、技能安装和动态沙箱脚本完成。
2. 停 app/前端/docreader/Langfuse 写入方，确保不会再创建沙箱、刷新 binding 或触发闲置回收；保存上述清单。不要此时点删除会话或让清理工具删除容器。
3. 逐条核对清单，**仅停止明确批准的 container ID**。对每个已停容器创建独立0700备份目录，复制 `/workspace` 及存在的 `/var/lib/weknora/workspace.git`、`/var/lib/weknora/sessions`。保留容器ID→tenant/config/session/machine_digest→imageID映射，原文件权限和 UID/GID。示意命令如下（用真实、已审核的完整ID及新目录替换赋值）：

   ```bash
   SANDBOX_ID='已审核的完整容器ID'
   SANDBOX_BACKUP='/absolute/path/backups/customer-sandbox-001'
   sudo install -d -m 0700 "$SANDBOX_BACKUP"
   sudo docker stop "$SANDBOX_ID"
   sudo docker cp -a "$SANDBOX_ID:/workspace" "$SANDBOX_BACKUP/workspace"
   # 下面两个目录仅在原容器内存在时复制；不存在应记录在清单，不能将失败忽略后宣称完整。
   sudo docker cp -a "$SANDBOX_ID:/var/lib/weknora/workspace.git" "$SANDBOX_BACKUP/workspace.git"
   sudo docker cp -a "$SANDBOX_ID:/var/lib/weknora/sessions" "$SANDBOX_BACKUP/sessions-git"
   ```

4. 浏览器配置/Cookie、root home、其他自定义技能状态默认不自动导出。如业务要求恢复这些内容，需单独明确批准路径、记录所有权并加密备份；不要 `docker commit` 整个旧 session 作为给新客户的默认技能镜像。
5. 对清单中的每一个 Mounts：若为 named/anonymous volume，记录准确卷名、Destination、Mountpoint，停使用它的已批准容器后单独归档这个精确卷；若为 bind mount，评审批准精确宿主目录再备份，不能笼统归档 `/`、`/var/lib/docker` 或其他业务目录。当前后端不主动创建这些挂载，但自定义镜像可能有匿名卷。
6. 在同一维护窗口执行核心 `backup --confirm-quiesced`，将 sandbox 清单、工作区/挂载归档及原始镜像引用映射作为同一备份集保存，增加SHA256校验并转移到虚拟机外。`backup.json` 会明确标注动态沙箱覆盖为 NOT_INCLUDED，只有人工附加部分也完成并校验后才可在运维记录中标为全量。
7. 需要保留已安装技能环境时，按系统配置中真实引用的技能镜像（含 `weknora-skill/...`）逐个保存，并记录配置ID/目录记录到镜像 ref/ID 的映射。核心备份不自动遍历镜像保存。首次新客户发布只用审核后的显式 `--skill-images` 清单；清单会复制进发布包 `extra-skill-images.txt`，manifest 保留原引用、实际ID和架构检查结果，不能随意改tag导致数据库指针失效。

动态沙箱恢复也应在隔离环境：恢复核心数据库后先阻断旧的 container binding 自动重连，按原 tenant/config 新建相同架构和对应镜像的沙箱，再将审核过的工作区/Git目录复制到这个**明确的新容器**；不要把旧 container ID 当可跨机器恢复的标识，不直接手工改库绑定。通过应用正常新建/重新绑定流程验证历史文件可用。需要保持进程内存、旧容器ID或完全原样恢复旧会话不是本工具的自动保证；应保留客户原虚拟机一致性副本作为额外恢复路径并实际演练。

验收记录应保留 `preflight` 的系统内核/Docker/存储驱动输出和 `status` 健康状态，以及实际 CLI/解析/沙箱/trace 用例结果。CentOS7如存在内核或libseccomp不兼容，会在镜像启动/功能测试中暴露；不能只以 `docker load` 成功作为验收。

## 9. 构建网络受限时的显式选项

默认仍从 Docker Hub 解析构建 FROM 并拉取六项运行依赖。若 Docker Hub 网络不可达，可显式选择已审核的公开镜像代理：

```bash
./deploy/shunio/shunio build \
  --output /absolute/path/releases/shunio-hqcw1127-v1.0.0 \
  --with-cli --dockerhub-mirror docker.m.daocloud.io \
  --use-local-dependencies
```

`--dockerhub-mirror` 只接受无凭据、无协议、无路径的 `HOST[:PORT]`，只在临时 git archive 上下文改写四个 Dockerfile 的 Docker Hub FROM 引用（官方单名加 `library/`，保留 tag 和 `@sha256`）。原源码/提交不变；ghcr、其他非Hub仓库、构建阶段引用如 `FROM runtime AS sandbox` 保持原样。代理不代替 npm/apt/Go 下载网络。manifest 的 `build_options` 记录代理来源。

`--use-local-dependencies` 仅使用本机已存在的六项精确运行依赖标签；构建前就检查全部 `linux/amd64` 和有效 RepoDigest。缺镜像、架构错误或缺摘要直接失败，不静默联网拉取或退回其他版本；仍生成客户发布别名并记录本次实际 ID、RepoDigest 和 `used_local_cache`。该选项不表示四个自建镜像的 FROM 无需下载。未启用此选项时，依赖拉取行为保持不变。

Debian 软件包源下载不稳定时，可额外加 `--apt-mirror mirrors.ustc.edu.cn`（或另一个经审核、提供 `/debian` 与 `/debian-security` 的镜像 HOST[:PORT]）。该参数只影响镜像构建：app/sandbox 收到 `APK_MIRROR_ARG=HOST`，docreader 收到 `APT_MIRROR=http://HOST`，frontend 不传此参数。manifest 的 `build_options.apt_mirror` 记录本次来源；默认不指定时保留 Dockerfile 原源。即使下载使用 HTTP，APT 仍验证 Debian 官方签名和软件包哈希；不关闭 GPG 校验，不使用 trusted=yes 或允许未认证软件包。镜像站只能提供原始已签名仓库，不应替换其信任密钥。

## 10. 国内软件源与前端镜像显式复用

可选的构建下载参数如下，未指定时保持 Dockerfile 默认；URL 必须 HTTPS、无账户/密码/换行/query，Go 仅支持单代理而非逗号或 `direct` 回退表达式。所有选项写入 manifest，不从本机环境偷取凭据。

| 参数 | 分派 |
| --- | --- |
| `--npm-registry https://registry.npmmirror.com` | frontend 的 `NPM_REGISTRY`；app/sandbox 的 `NPM_REGISTRY` |
| `--python-index-url https://mirrors.aliyun.com/pypi/simple` | app/docreader/sandbox 的 `PYTHON_INDEX_URL` |
| `--goproxy https://goproxy.cn` | app/sandbox CLI 的 `GOPROXY_ARG` |
| `--rust-mirror https://rsproxy.cn` | app 的 `RUST_MIRROR`，仅 origin，不含路径 |

这些参数不更改锁定包版本与哈希；Dockerfile 需使用对应构建参数。GitHub 源码/Release、ghcr 镜像、Playwright 浏览器、SheetJS 显式 tarball 等不是 npm/PyPI 普通索引下载，仍按各自验证过的路径处理，不能把所有URL无条件换成一个代理。UV 锁文件固定的分发URL也不能仅凭设置索引就假定已改源，实际下载和导入烟测需留证。

为了避免只修改部署工具/下载源后重编译前端，可同时显式提供：

- `--reuse-frontend-from-revision <可信原构建提交SHA>`
- `--reuse-frontend-image-id <可信原镜像完整sha256:ImageID>`

例如本次已完成前端来自 `179c4d21f`，需要维护者根据原构建记录和 `docker image inspect` 确认完整提交、Image ID、版本标签与架构后填入两参数。工具只复用固定客户标签当前指向的同一个精确 ID；标签被覆盖、缺来源标签、源提交不存在、架构错误都会失败，不自动跳过检查。

复用验证比较原提交与本次提交的完整 `frontend` Git 树，包含代码、资源、package-lock、Dockerfile、`.dockerignore`；任何前端运行内容变化都拒绝。除 revision 元数据、npm 下载源和 Node 构建内存这几个明确不影响运行行为的参数外，其他运行 buildarg 必须与镜像 provenance 完全一致；例如新增/改变 `VITE_BASE_PATH` 不能复用。源码里的默认 `VITE_BASE_PATH`、`VITE_IS_DOCKER` 也包含在 Dockerfile 树比较中。没有 runtime-build-args 标签的早期可信工具产物只接受无额外运行参数的默认配置，不能借此复用任意手工 buildarg 产物。

复用不会 build 前端、不会 retag 或伪造 revision；原 `VITE_FRONTEND_COMMIT` 保留真实原提交。manifest 顶层 `source_commit` 是运行源码提交（build 为当前构建提交，export 为明确指定的源码提交），每个自建镜像另外记录真实 `source_revision`、`source_tree_hash` 和 `reused`（前端为其独立目录树，其余为构建提交的源码根树）。前端可以真实记录旧提交179，后端和打包工具记录新的修复提交。仅修改部署工具或与前端无关的源配置不能据此伪称前端是新提交重新构建的。


## 11. 已构建镜像单独导出（不重新构建）

当四个客户镜像已经构建完成，或一次完整构建在后续镜像下载处失败时，可只补建缺少的镜像，再用 `export` 单独打包。该子命令不会执行 build、pull 或更改已有四个客户镜像标签；六个依赖必须明确选择本地模式，检查 amd64 和可信 RepoDigest 后打发布别名。

```bash
# 维护者先确认并填写完整运行源码SHA和四个实际Image ID。
# 它们必须来自可信构建记录和本机inspect，不能使用省略号或仅镜像tag。
./deploy/shunio/shunio export \
  --source-revision "$SOURCE_REVISION" \
  --output /absolute/new/release-directory \
  --custom-image-id "frontend=$FRONTEND_IMAGE_ID" \
  --custom-image-id "app=$APP_IMAGE_ID" \
  --custom-image-id "docreader=$DOCREADER_IMAGE_ID" \
  --custom-image-id "sandbox=$SANDBOX_IMAGE_ID" \
  --use-local-dependencies --with-cli \
  --reuse-frontend-from-revision "$FRONTEND_SOURCE_REVISION" \
  --reuse-frontend-image-id "$FRONTEND_IMAGE_ID"
```

`--source-revision` 必须是本地可验证的完整40位提交SHA；运行工具的当前HEAD也必须已提交且干净。四个 `--custom-image-id` 必须完整、无重复，固定客户镜像标签的 ID/架构/版本逐一验证；app/docreader/sandbox 的 revision 标签必须等于运行源码SHA，不能用新的打包工具提交冒充。前端若来自另一提交，必须同时提供复用两个参数，继续严格比较前端树和运行参数；同源前端也必须通过ID、来源、树验证，不存在“跳过验证导出”的开关。

镜像对应的运行源码及 `config/config.yaml` 从 `source_commit` 的 git archive 获取；部署用 `compose.yml`、凭据模板、`release.py`、shell入口及本说明全部来自当前干净包装HEAD，允许修正启动编排而不重建业务镜像。manifest 用 `packaging_tool_commit` 与相同值的 `deployment_config_commit` 明确记录工具和部署配置来源；build 流程这两个值均与构建源码提交相同，每个镜像保留真实 `source_revision/source_tree_hash/reused`。`build_options` 为 null，`export_note` 明确说明是在导出现有精确ID，不伪造之前用了哪个下载源。`--with-cli` 仍从已验证app镜像的 `/usr/local/bin/shunio` 提取，不添加第11镜像；可选技能清单同 build 一样显式传入，不迁移本地开发数据库、业务文件或旧会话。

国内镜像站的示例和曾返回200的索引不保证任何时刻、所有容器网络都可达。Aliyun PyPI目前提供与官方哈希一致的 uv 0.12.4 x86_64 wheel；实际构建仍需验证当次下载，并保留锁版本和哈希校验。镜像站暂时失败时可改参数重试，不应因此删除锁文件或取消校验。


## 12. 跨 Docker 镜像存储格式的导入校验

构建/导出端要求 Docker 客户端及 daemon 支持 `docker image save --platform linux/amd64`（API 1.48+）；不支持时明确失败，不无校验退回宿主默认平台。客户导入仍使用不带 `--platform` 的 `docker image load -i images.tar`，随后严格检查 OS=linux、architecture=amd64，避免旧客户端不支持该选项。

containerd image store 的 inspect `.Id` 可以表示 OCI index，而 classic Docker 在导入后通常用原始 config JSON 的内容摘要作为 Image ID；两者可能不同，参考 [Moby #48401](https://github.com/moby/moby/issues/48401)。不能把这个差异当成源码重建或忽略镜像身份校验。

工具先严格复查四个自建及所有依赖/技能镜像在导出机器上的实际 `.Id` 没有变化，按明确 amd64 平台 save。随后只读归档的 legacy `manifest.json`，按精确 RepoTag 唯一映射 Config 普通成员，校验 `blobs/sha256/<64hex>` 或 `<64hex>.json` 的实际 SHA256、linux/amd64，以及16MB大小上限；拒绝链接、路径穿越、重复歧义、缺失映射或错误摘要。每个镜像记录的 `portable_config_digest` 是验证过的原始配置字节摘要，包含 Env/Cmd/Labels/RootFS diff_ids、History 等内容；没有自行删改字段或重排Env。

manifest 在归档核验后写入，最终再计算交付包校验和。客户 inspect 强验平台后，只接受原导出 `.Id` 或该验证过的 config digest；旧 manifest 没有 portable 字段时继续严格要求原 `.Id`。不会因标签、RepoDigest、版本名称相同而放行。若未来另一个 containerd store 重写 index 后的 `.Id` 既不是原ID也不是已验证config digest，工具会保守拒绝，需另行分析，不在当前兼容承诺内。

`export --custom-image-id` 填写的是**当前导出Engine实际 inspect .Id**，即使它是index摘要也必须精确匹配；不要手动把归档config SHA当成当前Engine `.Id` 绕过验证。跨Engine兼容只用于客户导入后的核验，不削弱导出来源约束。
