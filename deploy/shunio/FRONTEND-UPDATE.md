# 华勤财务智慧审计平台：前端增量更新操作手册

本次从 `hqcw1127-v1.0.0` 更新前端为 `hqcw1130-v1.0.0`，仅交付一个新的 `linux/amd64` 镜像：`shunio/frontend:hqcw1130-v1.0.0`。客户 Linux 虚拟机内原有其余九个镜像必须已安装。增量包不能独立用于首次安装或整机恢复。

## 1. 更新范围和文件

| 项目 | 操作 |
| --- | --- |
| 前端 | 使用新镜像重建 `frontend` 容器 |
| 旧前端镜像 | 保留，用于回滚 |
| 后端、文档解析、沙箱及六个中间件镜像 | 保持原版本 |
| Compose 项目名 | 保持 `shunio-hqcw1127` |
| `.env` 的 `SHUNIO_VERSION` | 保持 `hqcw1127-v1.0.0`，不能改成新前端版本 |
| `.env`、`config/runtime.yaml`、数据卷 | 保留客户现场内容 |
| 知识库、Agent、Skills、模型 API 配置 | 不迁移、不重置 |

更新期间前端入口会短暂中断，现有聊天流、上传和沙箱终端连接可能断开。选择无人操作的时间，等待正在执行的任务完成。后端和沙箱服务不因本次更新而重建。

增量包应含以下文件：

```text
hqcw1130-frontend-v1.0.0/
  images.tar              # 只含新前端镜像，不要手工解开
  compose.yml             # 原完整配置，仅 frontend.image 改变
  manifest.json           # 新前端 + 原九个镜像的累计清单
  images.lock.env         # 与基线完全相同
  SHA256SUMS              # 更新后的现有部署目录公共文件校验清单
  PATCH_SHA256SUMS        # 本增量包自身校验清单
  patch-manifest.json     # 基线、源码、镜像与构建信息
  README.md               # 本操作手册
```

`SHA256SUMS` 和 `PATCH_SHA256SUMS` 用途不同，不要互换。累计清单不包含客户真实 `.env` 和 `config/runtime.yaml`。增量包不覆盖原部署目录的 `README.md`、`release.py`、`shunio` 或 CLI。

## 2. 上传和路径准备

通过 SFTP/WinSCP 将整个增量目录上传到 **Linux 虚拟机**，例如 `/opt/shunio/updates/hqcw1130-frontend-v1.0.0`。

以下 `/opt/shunio/current` 必须改为客户**当前正在使用的部署目录**。其中已经存在 `shunio`、`release.py`、`compose.yml`、`manifest.json`、`images.lock.env`、`SHA256SUMS`、`images.tar`、`.env` 和 `config/runtime.yaml`。不要另建空目录代替，不要从开发机复制 `.env`。

以 root 登录后进入 Bash，在同一个终端按顺序执行。任一检查失败即停止，不继续执行切换。

```bash
bash
set -euo pipefail

SHUNIO_DEPLOY_DIR='/opt/shunio/current'
SHUNIO_PATCH_DIR='/opt/shunio/updates/hqcw1130-frontend-v1.0.0'
# 修改为现有网页实际对外端口（.env 中 FRONTEND_PORT，默认 80）
SHUNIO_FRONTEND_PORT=80
SHUNIO_NEW_IMAGE='shunio/frontend:hqcw1130-v1.0.0'

cd "$SHUNIO_DEPLOY_DIR"
test -f .env
test -f config/runtime.yaml
test -f shunio

shunio_dc() {
  env -i PATH="$PATH" HOME="$HOME" LANG="${LANG:-C}" \
    DOCKER_CONFIG="${DOCKER_CONFIG:-$HOME/.docker}" \
    docker compose \
      --project-name shunio-hqcw1127 \
      --project-directory "$SHUNIO_DEPLOY_DIR" \
      --env-file "$SHUNIO_DEPLOY_DIR/images.lock.env" \
      --env-file "$SHUNIO_DEPLOY_DIR/.env" \
      -f "$SHUNIO_DEPLOY_DIR/compose.yml" "$@"
}
```

## 3. 更新前校验

```bash
docker version
docker compose version
df -h "$SHUNIO_DEPLOY_DIR" "$SHUNIO_PATCH_DIR"

./shunio verify
./shunio preflight
./shunio inspect
./shunio status

(
  cd "$SHUNIO_PATCH_DIR"
  sha256sum -c PATCH_SHA256SUMS
)

diff -u "$SHUNIO_DEPLOY_DIR/compose.yml" "$SHUNIO_PATCH_DIR/compose.yml" \
  || test "$?" -eq 1
cmp -s "$SHUNIO_DEPLOY_DIR/images.lock.env" "$SHUNIO_PATCH_DIR/images.lock.env"
```

确认原服务健康，当前前端是 `shunio/frontend:hqcw1127-v1.0.0`。`compose.yml` 预期只有前端 image 一行变化，其余配置应相同；依赖锁定文件必须完全相同。**原部署校验失败、原镜像清单不符、现场 Compose 有额外定制、或其他配置出现差异时，停止覆盖，由维护人员先合并现场配置。**

磁盘必须能容纳原全量 `images.tar` 的备份（约 3.5 GiB）、新前端归档及 Docker 导入后的镜像空间。

## 4. 创建回滚备份

仍在原部署目录、同一个终端执行：

```bash
SHUNIO_BACKUP_DIR="/opt/shunio/backups/frontend-before-hqcw1130-$(date +%Y%m%d-%H%M%S)"
install -d -m 0700 "$SHUNIO_BACKUP_DIR"

SHUNIO_PUBLIC_FILES=(compose.yml manifest.json images.lock.env SHA256SUMS images.tar)
command cp -a "${SHUNIO_PUBLIC_FILES[@]}" "$SHUNIO_BACKUP_DIR/"

SHUNIO_OLD_CID="$(shunio_dc ps -q frontend)"
test -n "$SHUNIO_OLD_CID"
docker inspect --format '{{.Config.Image}}' "$SHUNIO_OLD_CID" \
  > "$SHUNIO_BACKUP_DIR/old-frontend-image.txt"
docker inspect --format '{{.Image}}' "$SHUNIO_OLD_CID" \
  > "$SHUNIO_BACKUP_DIR/old-frontend-image-id.txt"

sha256sum .env config/runtime.yaml > "$SHUNIO_BACKUP_DIR/settings-before.sha256"
printf '回滚备份目录：%s\n' "$SHUNIO_BACKUP_DIR"
```

记下备份目录。这是前端更新所需的部署文件回滚备份，不是业务数据全量备份。不要用 `./shunio backup` 代替这一步，该命令会停止整套服务。

## 5. 导入并切换

复制五个公共文件，保留现场凭据和运行配置：

```bash
for SHUNIO_FILE in "${SHUNIO_PUBLIC_FILES[@]}"; do
  command cp -a "$SHUNIO_PATCH_DIR/$SHUNIO_FILE" "$SHUNIO_DEPLOY_DIR/$SHUNIO_FILE"
done

cd "$SHUNIO_DEPLOY_DIR"
./shunio verify
./shunio install

docker image inspect "$SHUNIO_NEW_IMAGE" \
  --format '{{.Os}}/{{.Architecture}} {{.Id}}'
sha256sum -c "$SHUNIO_BACKUP_DIR/settings-before.sha256"
```

平台应为 `linux/amd64`。`install` 校验、加载镜像并检查整栈镜像身份，不启动或替换容器。此阶段失败时不要执行后面的切换，先按第 7 节恢复旧部署文件。

确认所有检查通过后，只重建前端：

```bash
shunio_dc up -d --no-deps --no-build --pull never --force-recreate frontend
```

这一条命令才是真正的版本切换。不要执行整套 `down`，不要更改项目名，不要使用临时 Compose override 后遗忘同步主配置。本次已直接更新主 `compose.yml`，后续原有 `./shunio start` 会继续使用新前端。

## 6. 验收

```bash
./shunio status
SHUNIO_NEW_CID="$(shunio_dc ps -q frontend)"
test -n "$SHUNIO_NEW_CID"
docker inspect --format '{{.Config.Image}}' "$SHUNIO_NEW_CID"
docker exec "$SHUNIO_NEW_CID" nginx -t
shunio_dc logs --tail 100 frontend

curl -fsS "http://127.0.0.1:${SHUNIO_FRONTEND_PORT}/api/v1/auth/config" \
  | python3 -m json.tool
```

前端镜像应为 `shunio/frontend:hqcw1130-v1.0.0`，认证配置接口必须返回 JSON。不要以入口 `/health` 的 HTTP 200 作为后端健康依据，SPA 回退可能返回 HTML。

使用原有客户访问网址，强制刷新或打开无痕窗口验证：

| 检查项 | 预期 |
| --- | --- |
| 浏览器标签 | 蓝色 H 图标、华勤财务智慧审计平台 |
| 登录页 | 新版背景、布局、蓝色按钮和提示颜色 |
| 注册相关界面 | 蓝色按钮、返回登录、提示和三项功能勾选图标 |
| 登录后左上角 | H 图标、华勤财务 / 智慧审计平台 |
| 账户、知识库、Agent、Skills | 原有账户可登录，原有配置和数据仍在 |
| 模型问答 | 正常流式回答和引用 |
| 沙箱 | 原有配置可正常使用 |

注册入口仍遵循原有注册策略，不要为验收样式而开启公开注册。未实际执行的模型或沙箱用例，不能记录为已验收。

## 7. 回滚（仅在需要时执行）

新开终端时也可执行以下完整流程。**将备份路径改为第 4 节实际输出的目录。** 回滚恢复旧的五个公共文件，不覆盖 `.env`、运行配置或业务数据。

```bash
bash
set -euo pipefail
SHUNIO_DEPLOY_DIR='/opt/shunio/current'
SHUNIO_BACKUP_DIR='/opt/shunio/backups/填写实际备份目录名'

cd "$SHUNIO_DEPLOY_DIR"
test -f "$SHUNIO_BACKUP_DIR/old-frontend-image.txt"
test -f "$SHUNIO_BACKUP_DIR/images.tar"

for SHUNIO_FILE in compose.yml manifest.json images.lock.env SHA256SUMS images.tar; do
  command cp -a "$SHUNIO_BACKUP_DIR/$SHUNIO_FILE" "$SHUNIO_DEPLOY_DIR/$SHUNIO_FILE"
done

SHUNIO_OLD_IMAGE="$(cat "$SHUNIO_BACKUP_DIR/old-frontend-image.txt")"
if ! docker image inspect "$SHUNIO_OLD_IMAGE" >/dev/null 2>&1; then
  docker image load -i "$SHUNIO_BACKUP_DIR/images.tar"
fi

./shunio verify
./shunio inspect
sha256sum -c "$SHUNIO_BACKUP_DIR/settings-before.sha256"

env -i PATH="$PATH" HOME="$HOME" LANG="${LANG:-C}" \
  DOCKER_CONFIG="${DOCKER_CONFIG:-$HOME/.docker}" \
  docker compose \
    --project-name shunio-hqcw1127 \
    --project-directory "$SHUNIO_DEPLOY_DIR" \
    --env-file "$SHUNIO_DEPLOY_DIR/images.lock.env" \
    --env-file "$SHUNIO_DEPLOY_DIR/.env" \
    -f "$SHUNIO_DEPLOY_DIR/compose.yml" \
    up -d --no-deps --no-build --pull never --force-recreate frontend

./shunio status
```

回滚后重新验证页面和接口。旧容器已经被替换，不能通过 `docker start` 原容器来回滚；应使用保留的旧镜像重新创建前端。

## 8. 留存和后续维护

保留旧前端镜像到验收及稳定观察结束，至少保留一个已知可用版本。旧容器由 Compose 自动替换，无需手工清理。本次不执行镜像全局清理、强制删除镜像或数据卷删除。

原始全量包、本次增量包和本次回滚备份目录应独立保留。当前部署目录中的 `images.tar` 更新后仅含新前端；以后 `./shunio install` 仍要求其他九个基线镜像已经安装。整机恢复需先使用原始全量包，再应用增量包，并按业务数据备份恢复数据，不能只拿本次前端归档重装整套系统。

Docker 官方命令参考：[镜像导入](https://docs.docker.com/reference/cli/docker/image/load/)、[指定服务重建](https://docs.docker.com/reference/cli/docker/compose/up/)。
