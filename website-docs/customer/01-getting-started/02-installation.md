# Shunio 数牛安装与升级

Shunio 数牛通过客户交付包部署在 Linux 虚拟机的 Docker Engine 中。发布包包含前端、后端、文档解析、标准沙箱和经过验证的数据库及观测服务镜像。

## 环境检查

确认 Linux、内核、Docker Engine、Compose、磁盘、内存和网络满足本次发布要求。所有交付镜像使用 linux/amd64。模型通过客户配置的 API 调用。

## 首次安装

解压交付包，阅读其中的部署说明并执行环境检查。发布根目录包含 `images.tar`、`compose.yml`、`images.lock.env`、`customer.env.example`、`config/config.yaml` 和部署工具 `shunio`，不在客户机器构建源码。

在该发布目录运行，替换实际访问地址和客户管理员邮箱：

```bash
./shunio verify
./shunio init-env --public-url http://192.168.1.50 --admin-email admin@example.com
sudo ./shunio preflight
sudo ./shunio install
sudo ./shunio start
sudo ./shunio status
```

`install` 验证交付文件并导入 `images.tar`，`start` 使用已导入镜像启动服务。`init-env` 首次创建现场 `.env` 和 `config/runtime.yaml`，后续保留它们；真实配置不要写回发布模板。

直接调用 Compose 时，必须同时加载 `images.lock.env` 和现场 `.env`，并固定项目名和编排文件。完成工具的镜像导入及检查后，对应的配置检查、启动和状态命令为：

```bash
sudo docker compose --env-file images.lock.env --env-file .env \
  -p shunio-hqcw1127 -f compose.yml config --quiet
sudo docker compose --env-file images.lock.env --env-file .env \
  -p shunio-hqcw1127 -f compose.yml up -d --no-build --pull never
sudo docker compose --env-file images.lock.env --env-file .env \
  -p shunio-hqcw1127 -f compose.yml ps --all
```

工具 `./shunio` 和上述命令是同一部署的两种调用方式，已运行 `start` 后无需再重复启动。不要省略镜像锁定文件，不要更换项目名，否则可能选择不同镜像或创建另一组数据卷。

数据库密码、系统加密密钥、模型 API Key、Langfuse 项目凭据由现场配置。不得在文档或故障截图中公开密钥。

需要 Linux 宿主机 CLI 时，使用交付时通过 `--with-cli` 提供的 `bin/shunio-linux-amd64`，按 [CLI 安装说明](../05-clients/02-cli.md) 检查已有命令后安装并建立兼容别名。没有该文件时仍可通过后端容器运行 CLI，不自动覆盖宿主机已有安装。

## 服务与沙箱

基础服务包含 frontend、app、docreader、postgres、redis、langfuse-web、langfuse-worker、langfuse-clickhouse 和 langfuse-minio。Langfuse 数据库初始化任务只运行一次。

标准沙箱镜像由后端按会话动态创建容器。在沙箱设置中选用发布清单指定的镜像。已安装技能的源码、依赖和快照镜像需要按交付清单准备，不能仅导入基础镜像。

## 升级与恢复

升级前停止写入与任务，备份数据库、上传文件、配置、原有密钥和需要保留的沙箱工作区。导入新版本镜像后沿用原项目名称及数据卷。

涉及数据库迁移时遵循发布说明。恢复旧镜像不一定能够回退数据库，必要时需恢复同一备份时点的数据和文件。不要删除生产数据卷。

## 功能验收

验证登录权限、文档解析、检索与引用问答、模型 API、沙箱脚本与终端、技能安装、Langfuse 上报，以及重启自动恢复和备份恢复。
