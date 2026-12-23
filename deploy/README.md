# 部署

把无线仿真平台部署到一台服务器上有两种方式：用 Docker Compose，或者用 Kubernetes。两种方式使用同一个镜像，这个镜像包含网关和网页控制台。所有仿真都由平台自带的 Python 仿真引擎运行，它是网关的一部分。

- [镜像](#镜像)
- [用 Docker Compose 部署](#用-docker-compose-部署)
- [用 Kubernetes 部署](#用-kubernetes-部署)
- [创建第一个管理员](#创建第一个管理员)
- [第一次使用示例场景](#第一次使用示例场景)
- [信任证书](#信任证书)
- [数据保存在哪里](#数据保存在哪里)
- [常见问题](#常见问题)

## 镜像

镜像 `wsim-gateway` 把平台的两部分放在一起：

- **网关**：提供网页控制台和命令行使用的接口，只使用加密连接。平台自带的 Python 仿真引擎在网关内部运行，不需要单独配置。
- **网页控制台**：已经构建好的页面，由网关一并提供。

镜像里不需要编译任何东西，只需要安装 Python 依赖。构建需要几分钟，其中大部分时间用于下载依赖。

镜像面向 x86_64（amd64）架构的服务器。在仓库的根目录构建：

```sh
docker build -f deploy/Dockerfile \
  --build-arg TARGETARCH=amd64 --build-arg BUILDARCH=amd64 \
  -t wsim-gateway:local .
```

其中 `TARGETARCH` 和 `BUILDARCH` 两个参数只用来在镜像上记录目标架构，省略它们也能构建成功。

构建过程需要访问以下地址：

- GitHub 的镜像仓库（`ghcr.io`，下载依赖管理工具）
- Python 的软件包索引（下载 Python 依赖）

构建完成后，可以把镜像推送到自己的镜像仓库，或者用 `docker save` 和 `docker load` 在服务器之间传递：

```sh
docker save wsim-gateway:local | gzip > wsim-gateway.tar.gz
# 在服务器上：
gunzip -c wsim-gateway.tar.gz | docker load
```

## 用 Docker Compose 部署

需要 Docker 和 Docker Compose（v2）。

1. 把 `.env.example` 复制为 `.env`，按服务器的情况修改：

   ```sh
   cp deploy/.env.example deploy/.env
   ```

   可以调整的设置：

   | 设置 | 默认值 | 含义 |
   | --- | --- | --- |
   | `WSIM_PORT` | `8443` | 网页控制台使用的端口 |
   | `WSIM_CONTAINER_NAME` | `wsim-gateway` | 容器在服务器上的名称 |
   | `WSIM_MAX_JOB_WORKERS` | `4` | 同时执行的作业数，每个作业占用一个 CPU 核 |
   | `WSIM_GPU_WORKER_SLOTS` | `1` | 作业之间共享的 GPU 推理槽位数 |
   | `WSIM_LOG_LEVEL` | `info` | 日志的详细程度 |
   | `WSIM_STORE_VOLUME` | `wsim-store` | 保存数据的数据卷名称 |

2. 启动：

   ```sh
   docker compose -f deploy/compose.yaml up -d --build
   ```

   如果镜像已经构建好，可以去掉 `--build`。

3. 确认网关已经启动：

   ```sh
   docker compose -f deploy/compose.yaml ps
   ```

   状态显示为 `healthy` 表示网关已经可以访问。

4. 创建第一个管理员，见[创建第一个管理员](#创建第一个管理员)。

5. 用浏览器打开 `https://<服务器地址>:8443`。

停止和删除：

```sh
docker compose -f deploy/compose.yaml down          # 停止，保留数据
docker compose -f deploy/compose.yaml down -v       # 停止，并删除全部数据
```

更新到新版本时，先构建新的镜像，再执行 `docker compose -f deploy/compose.yaml up -d`。数据卷里的数据会保留。

## 第一次使用示例场景

控制台里有三个示例场景。其中“点对点链路”可以直接提交。另外两个（“单中继骨干网”和“红蓝对抗”）用到了预设包，而一个新部署里还没有任何预设包，所以直接提交会被拒绝，页面会提示场景引用了未知的预设包。

遇到这种情况，按下面的步骤操作：

1. 点击“使用这个示例”，进入场景编辑页面。
2. 在页面里找到“预设包”面板，对每个显示“尚未注册”的预设包，点击旁边的“注册此预设包”。只需注册场景用到的那些，面板里列出的其他预设包可以不管。
3. 点击“重新校验”，然后提交作业。

每个预设包在每个部署上只需要注册一次，注册的结果保存在数据卷里，重启之后仍然有效。

## 用 Kubernetes 部署

配置文件在 `deploy/kubernetes/gateway.yaml`，它创建了五个资源：命名空间 `wsim`、保存启动参数的配置、保存数据的存储卷声明、网关的部署，以及对外提供访问的服务。

**这份配置还没有在真实的集群里运行过。** 它已通过 Kubernetes 官方资源规范的校验，镜像和启动参数与 Compose 部署使用的完全相同，而 Compose 部署已经完整地运行并验证过。但没有在集群里实际运行过，就意味着集群特有的部分还没有得到检验，例如存储卷的绑定、以普通用户身份运行时的文件权限，以及节点端口的开放。第一次使用时，请先在一个用于测试的命名空间里部署，确认网关正常启动之后，再用于正式环境。

1. 让集群能够获取镜像：把镜像推送到集群可以访问的镜像仓库，然后修改配置文件里 `image` 一行的地址。

   镜像只能在 x86_64 架构的节点上运行。配置文件里已经设置了只把网关调度到这类节点上，所以即使集群里还有其他架构的节点，也不需要额外处理。

2. 按集群的情况修改存储卷声明。配置文件里预留了 20Gi 的存储空间，并注释掉了存储类别（`storageClassName`）这一行。如果集群需要指定存储类别，请取消这一行的注释并填写名称。

3. 启动：

   ```sh
   kubectl apply -f deploy/kubernetes/
   ```

4. 确认网关已经启动：

   ```sh
   kubectl -n wsim rollout status deploy/wsim-gateway
   ```

5. 创建第一个管理员，见[创建第一个管理员](#创建第一个管理员)。

6. 用浏览器打开 `https://<任意节点的地址>:30443`。

配置文件里的服务类型是 `NodePort`，所以可以通过集群中任意一个节点的 30443 端口访问。如果集群有统一的入口网关，或者需要使用负载均衡器，可以把服务的 `type` 改为 `LoadBalancer`，或者另外添加一个 `Ingress` 资源。

**网关只能运行一个副本。** 保存数据的是一个目录，只能由一个进程打开。如果运行多个副本，它们会同时操作同一份数据。配置文件里已经把副本数设为 1。

## 创建第一个管理员

在创建管理员之前，没有人能够登录网页控制台。每个部署只需要创建一次。

用 Docker Compose：

```sh
docker compose -f deploy/compose.yaml exec gateway wsim gateway create-administrator <用户名>
```

用 Kubernetes：

```sh
kubectl -n wsim exec -it deploy/wsim-gateway -- wsim gateway create-administrator <用户名>
```

这条命令里的 `-it` 不能省略，它让这条命令能够接收你输入的口令。

这条命令会要求输入两次口令，然后打印出一个访问令牌。访问令牌用于从命令行访问网关，之后也可以在网页控制台的“访问令牌”页面创建新的令牌。

之后的管理员和普通用户，都可以在网页控制台的“用户”页面创建。

第一次使用示例场景时，有一个步骤需要先做，见[第一次使用示例场景](#第一次使用示例场景)。

## 信任证书

网关只使用加密连接，证书由网关在第一次启动时为自己生成。因为这张证书不是由公认的证书机构签发的，所以每个浏览器第一次访问时都会提示连接不安全，需要手动选择继续访问。

如果希望浏览器不再提示，有两种办法：

- **使用自己的证书**：启动网关时，通过 `--tls-certfile` 和 `--tls-keyfile` 参数指定证书文件和私钥文件。在 Compose 和 Kubernetes 的配置里，需要把证书文件挂载到容器中，并把这两个参数加到启动命令里。
- **通过反向代理访问**：由 Nginx、Traefik 或集群的入口网关持有公认的证书，再把请求转发给网关。

从命令行访问网关时，需要让命令行信任这张证书。把环境变量 `WSIM_GATEWAY_CA_FILE` 设置为证书文件的路径。证书保存在数据目录下的 `tls/cert.pem`。用 Docker Compose 时，可以这样把它复制出来：

```sh
docker compose -f deploy/compose.yaml cp gateway:/var/lib/wsim/tls/cert.pem ./wsim-ca.pem
```

自己编写程序访问网关时，有一点需要注意：网关为了防范跨站请求伪造，要求所有会修改状态的请求都带一个名为 `X-CSRF-Token` 的请求头。通过网页控制台操作时，页面会自动带上它；使用 `wsim` 命令行并提供了访问令牌时，不需要这个请求头。只有在自己编写程序、并且依靠登录会话来表明身份时，才需要手动加上它。

## 数据保存在哪里

平台的所有数据都保存在一个目录里，在容器中是 `/var/lib/wsim`：

- `authority.sqlite3`：用户、作业、试验和运行的记录
- `objects/`：每次运行产生的结果文件
- `tls/`：网关的证书和私钥

用 Docker Compose 时，这个目录保存在名为 `wsim-store` 的数据卷里。用 Kubernetes 时，它保存在 `wsim-store` 存储卷声明所绑定的持久卷上。

**请对这个目录做好备份。** 它包含了平台的所有记录，包括用户、口令的散列值和审计记录。审计记录只能追加，不能修改或删除，所以它是平台操作历史的唯一记录。

## 常见问题

**浏览器提示连接不安全**

这是正常的，见[信任证书](#信任证书)。

**忘记了管理员的口令**

管理员可以重置其他用户的口令，但不能重置自己的。如果唯一的管理员忘记了口令，目前只能通过直接操作数据库来解决。建议至少创建两个管理员账号。

**构建镜像时，下载软件包失败**

构建过程需要从 Python 的软件包索引下载依赖。如果网络不稳定，可以重新执行构建命令，已经完成的步骤会被缓存下来。

**网关启动后，浏览器打开是空白页**

确认镜像里的网页控制台文件是完整的。可以用下面的命令检查：

```sh
docker run --rm --entrypoint ls wsim-gateway:local /srv/console
```

正常情况下会显示 `index.html` 和 `assets` 目录。
