# Shunio CLI

Shunio CLI 用于登录客户服务、管理知识库、上传文档、检索、问答及提供 MCP 工具。命令与既有接口保持兼容。

## 获取 CLI

客户后端镜像内包含 /usr/local/bin/shunio，可从该镜像提取 Linux amd64 可执行文件，也可在后端容器内运行。发布清单记录其对应版本。weknora 是兼容别名。

```bash
docker compose -p shunio-hqcw1127 -f compose.yml exec app shunio --help
docker compose -p shunio-hqcw1127 -f compose.yml exec app shunio version
```

如使用交付工具，Compose 还需加载发布镜像锁定文件及现场环境文件，按交付包 README 中的命令执行。

## 连接客户服务

将下例地址替换为客户实际服务地址。登录凭据由客户管理员提供，不要写进共享脚本或文档。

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
