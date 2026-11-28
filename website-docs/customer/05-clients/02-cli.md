# Shunio CLI

Shunio CLI 用于登录客户服务、管理知识库、上传文档、检索、问答及提供 MCP 工具。命令与既有接口保持兼容。

## 获取 CLI

客户后端镜像内包含 `/usr/local/bin/shunio`，并提供 `weknora` 兼容别名。可以直接在已启动的后端容器内运行，不需要在 Linux 宿主机安装 CLI。

进入客户发布目录，确认其中存在 `compose.yml`、`images.lock.env` 和已初始化的现场 `.env`。以下命令显式加载镜像锁定文件和现场环境文件，不能省略：

```bash
sudo docker compose --env-file images.lock.env --env-file .env \
  -p shunio-hqcw1127 -f compose.yml exec app shunio --help
sudo docker compose --env-file images.lock.env --env-file .env \
  -p shunio-hqcw1127 -f compose.yml exec app shunio version
```

## 安装到 Linux 宿主机（可选）

构建交付包时选择 `--with-cli`，发布包才会包含 `bin/shunio-linux-amd64`；其校验值记录在 `SHA256SUMS` 和 `manifest.json` 中。没有这个文件时，请使用上面的容器内命令，或向交付方获取带 CLI 的发布包。不要将 Linux amd64 文件直接用于 Windows 或 macOS。

在客户发布目录先执行 `./shunio verify`，再运行下面的安装命令。安装目标是 `/usr/local/bin/shunio` 和兼容别名 `/usr/local/bin/weknora`；只要 PATH 中已有任一命令，或目标路径已经存在，命令就会拒绝继续。请先人工检查现有安装，不自动覆盖或删除它。

```bash
(
  set -eu
  test -f bin/shunio-linux-amd64 || {
    printf '%s\n' '发布包未包含 CLI，请使用容器内命令或联系交付方。' >&2
    exit 1
  }
  if command -v shunio >/dev/null 2>&1 || command -v weknora >/dev/null 2>&1; then
    printf '%s\n' 'PATH 中已有 shunio 或 weknora，请先检查现有安装；未执行覆盖。' >&2
    exit 1
  fi
  sudo sh -eu -c '
    for target in /usr/local/bin/shunio /usr/local/bin/weknora; do
      if [ -e "$target" ] || [ -L "$target" ]; then
        printf "%s\n" "目标已存在：$target；请先检查，未执行覆盖。" >&2
        exit 1
      fi
    done
    install -d -m 0755 /usr/local/bin
    install -m 0755 "$1" /usr/local/bin/shunio
    ln -s shunio /usr/local/bin/weknora
  ' sh "$PWD/bin/shunio-linux-amd64"
  /usr/local/bin/shunio version
  /usr/local/bin/weknora --help
)
```

安装完成后，将 `/usr/local/bin` 加入当前用户的 PATH，即可使用下面的宿主机命令。CLI 的登录配置属于当前运行用户，不会自动复制到容器或其他系统用户。

## 连接客户服务

将下例地址替换为客户实际服务地址。登录凭据由客户管理员提供，不要写进共享脚本或文档。在容器中使用时，在上面的完整 Compose 命令末尾将 `shunio --help` 换成需要的 CLI 子命令。

```bash
shunio profile add customer --host=https://your-customer-host --use
shunio auth login
shunio kb list
shunio doctor --format json
```

## MCP

```bash
shunio mcp serve
```

MCP 提供与当前版本一致的工具和认证能力。原有 API、环境变量和配置目录继续兼容。
