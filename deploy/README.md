# 部署

把无线仿真平台部署到一台服务器上有两种方式：用 Docker Compose，或者用 Kubernetes。两种方式使用同一个镜像，这个镜像包含网关和网页控制台。镜像有两个变体：不带 GPU 依赖，或者带 GPU 依赖，见[镜像](#镜像)。仿真默认由平台自带的 Python 仿真引擎运行，它是网关的一部分。作业也可以指定使用第二个引擎（ns-3 + 5G-LENA），它是另一个镜像，作为独立的服务运行在网关旁边，是否安装由部署时决定，见[第二个引擎作为服务运行](#第二个引擎作为服务运行)。

- [安装前预检](#安装前预检)
- [镜像](#镜像)
- [第二个引擎作为服务运行](#第二个引擎作为服务运行)
- [用 Docker Compose 部署](#用-docker-compose-部署)
- [用 Kubernetes 部署](#用-kubernetes-部署)
- [创建第一个管理员](#创建第一个管理员)
- [第一次使用示例场景](#第一次使用示例场景)
- [信任证书](#信任证书)
- [数据保存在哪里](#数据保存在哪里)
- [常见问题](#常见问题)

## 安装前预检

在安装之前，先在每台机器上运行预检程序 `deploy/precheck.sh`，并把它生成的报告发回给工程师。预检只读取信息，不改动任何东西：它不安装软件，不向集群应用任何配置，不创建也不删除任何对象，不启动容器。它运行的每一条命令都只读取信息，并且最多等待一段时间（一般 5 秒，向集群提问时 15 秒）；机器上缺少某个程序时，报告会写明缺少它，然后继续检查其余的项目。

预检报告这些内容：

- **主机**：操作系统、内核、架构、处理器、内存，以及根分区和 `/var` 的剩余空间。
- **NVIDIA**：驱动版本，每块 GPU 的型号、显存和计算能力，以及驱动是否满足要求（595.45.04 或更新；兼容模式下至少 580）。
- **容器运行时**：Docker、containerd 或 nerdctl，Docker Compose 插件，NVIDIA 容器工具包。
- **Kubernetes**：kubectl 客户端的版本，集群能否访问及其版本，各节点的架构，提供 `nvidia.com/gpu` 的节点及其污点，NVIDIA 设备插件的 Pod 是否在运行，存储类别和运行时类别。
- **网络**：能否访问 ghcr.io、pypi.org、files.pythonhosted.org、registry-1.docker.io 和 gitlab.com，以及用 `--registry` 指定的镜像仓库。

报告的最后是总结，分三部分：已有的、需要注意的、缺少的。缺少的每一项都写明下一步该怎么做。

### 运行预检

预检程序只有一个文件，只需要 bash，不需要安装任何东西。把 `deploy/precheck.sh` 复制到机器上（例如复制到主目录），然后运行：

```sh
bash precheck.sh > precheck-report.txt
```

如果集群能访问一个镜像仓库，并且打算把镜像推送到它，用 `--registry` 写明它的地址，预检会同时检查这台机器能否访问它：

```sh
bash precheck.sh --registry https://registry.example.com:5000 > precheck-report.txt
```

只要报告写出来了，命令的退出状态码就是 0，与检查到的结果无关。因此不能用退出状态码判断环境是否齐全，要看报告最后的总结。

### 在哪些机器上运行

- **服务器**（x86_64，带 NVIDIA GPU，运行 Kubernetes）：运行一次。请用平时管理集群的那个用户运行，预检才能读到节点、Pod 和存储类别。如果这个用户不能使用 Docker（不在 `docker` 组里），报告会写明 Docker 守护进程没有应答。这时可以再换一个能使用 Docker 的用户运行一次，把两份报告都发回。
- **DGX Spark**：运行一次。它只作为编写想定的机器，不安装 GPU 依赖和容器。预检在这里确认它的架构、内存、磁盘和网络。
- **构建镜像或制作离线包的机器**：如果它不是上面两台之一，也运行一次。

### 发回什么

把 `precheck-report.txt` 整个文件发回给工程师。它是 UTF-8 编码的纯文本。如果运行了几次（例如用了不同的用户或参数），每次的报告都发回。

报告里有主机名、集群里的节点名称、命名空间和 Pod 的名称。报告里没有口令和访问令牌：预检不读取 kubeconfig 文件的内容，只通过 kubectl 向集群查询。

### 怎样读报告

- **“可以访问”“可以用”“正在运行”**：这一项已经具备。
- **“没有安装”**：这台机器上没有这个程序。
- **“没有正常应答（……）”**：括号里是这个程序自己给出的原因。
- **“超过 N 秒没有返回”**：这项检查在限定的时间内没有得到回答，预检没有继续等它。如果这一项是集群，请确认这台机器能连上集群的接口地址。
- **HTTP 状态码**（例如 401、404、405）：服务器应答了，说明这台机器能连上这个地址。镜像仓库对未登录的访问通常回答 401。

### 预检不能确认的内容

- 各个 GPU 节点上是否装有 NVIDIA 容器工具包。只有运行一个使用 GPU 的 Pod 才能确认，而预检不运行任何东西。安装程序会在安装时确认这一点。
- 这台服务器是不是集群里的一个节点。报告会分别写出这台机器有几块 GPU、集群里有几个节点提供 `nvidia.com/gpu`，两者是否是同一批，需要你根据实际情况判断。

## 镜像

镜像 `wsim-gateway` 把平台的两部分放在一起：

- **网关**：提供网页控制台和命令行使用的接口，只使用加密连接。平台自带的 Python 仿真引擎在网关内部运行，不需要单独配置。
- **网页控制台**：已经构建好的页面，由网关一并提供。

### 两个变体

同一份 Dockerfile（`deploy/Dockerfile`）构建两个变体。构建参数 `WSIM_VARIANT` 选择其中一个，镜像上的标签 `io.wsim.variant` 记录每个镜像属于哪一个。

| 变体 | `WSIM_VARIANT` | 镜像名 | 内容 |
| --- | --- | --- | --- |
| 不带 GPU 依赖 | `cpu`（默认，不写这个参数时就是它） | `wsim-gateway:local` | 平台运行所需的 Python 依赖，按锁文件固定的版本安装。不含开发工具（pytest、mypy、ruff），也不含 Sionna RT。请求里不写计算方法的覆盖场由内置的射线投射器计算；仿真运行里的信道追踪由场景绑定的追踪插件计算，绑定 Sionna RT 适配器的场景在这类主机上由内置的射线投射器代算。 |
| 带 GPU 依赖 | `gpu` | `wsim-gateway:gpu` | 不带 GPU 依赖的变体的全部内容，再加上 Sionna RT、Mitsuba、Dr.Jit、PyTorch 及其 CUDA 库，以及 Dr.Jit 需要的两个 Debian 系统库：它在处理器上计算时加载的 LLVM 库（`libllvm15`），和它的线程库所链接的 `libatomic1`。请求里不写计算方法的覆盖场由 Sionna RT 计算；仿真运行里的信道追踪仍由场景绑定的追踪插件计算，其中 Sionna RT 适配器默认使用 Sionna RT。 |

两个变体都不需要在镜像里编译任何东西，只需要安装依赖。带 GPU 依赖的变体比另一个多下载约 3.3 GB，构建时间也更长。

镜像面向 x86_64（amd64）架构的服务器。在仓库的根目录构建：

```sh
# 不带 GPU 依赖的变体
docker build -f deploy/Dockerfile \
  --build-arg TARGETARCH=amd64 --build-arg BUILDARCH=amd64 \
  -t wsim-gateway:local .

# 带 GPU 依赖的变体
docker build -f deploy/Dockerfile \
  --build-arg WSIM_VARIANT=gpu \
  --build-arg TARGETARCH=amd64 --build-arg BUILDARCH=amd64 \
  -t wsim-gateway:gpu .
```

其中 `TARGETARCH` 和 `BUILDARCH` 两个参数只用来在镜像上记录目标架构，省略它们也能构建成功。`WSIM_VARIANT` 只接受 `cpu` 和 `gpu`，写成别的值时构建会停止，并写明原因。

构建过程需要访问以下地址：

- GitHub 的镜像仓库（`ghcr.io`，下载依赖管理工具）
- Python 的软件包索引（下载 Python 依赖）
- Debian 的软件包服务器（只有带 GPU 依赖的变体需要，用来下载 Dr.Jit 需要的两个系统库）

构建完成后，可以把镜像推送到自己的镜像仓库，或者用 `docker save` 和 `docker load` 在服务器之间传递：

```sh
docker save wsim-gateway:local | gzip > wsim-gateway.tar.gz
# 在服务器上：
gunzip -c wsim-gateway.tar.gz | docker load
```

### 第二个引擎的镜像

ns-3 + 5G-LENA 引擎是另一个镜像，与网关的镜像分开，构建时要在镜像里编译 ns-3，需要较长的时间：

```sh
docker build -f deploy/Dockerfile.ns3-lena \
  --build-arg TARGETARCH=amd64 \
  -t wsim/ns3-lena:5.4 .
```

这个镜像只包含引擎的运行器、它链接的库，以及下面说的引擎服务，不含编译工具。

### 第二个引擎作为服务运行

第二个引擎不随网关的镜像一起运行。它作为独立的服务（Compose 中名为 `engine` 的服务，Kubernetes 中单独的一个部署）运行在网关旁边，两者之间只共享一个工作目录：

- 网关把每次运行的输入文件写进工作目录，并通过工作目录里的一个套接字文件（`engine.sock`）告诉引擎服务这次运行的目录和随机种子。
- 引擎服务为每次运行启动一个自己的引擎进程，各个运行的目录、状态和随机数流互相隔离。它可以同时接待多次运行，数量由网关的同时作业数上限决定。
- 引擎服务不连接任何网络，也不开放端口。网关不需要控制服务器上的容器。

**用 Docker Compose 时**，引擎服务由名为 `engine` 的 profile 选择。不选它，这个服务不会启动，网关照常工作，只有指定第二个引擎的作业会被拒绝（`ENGINE_UNAVAILABLE`）。要启用它，在 `.env` 中把 `engine` 加进 `COMPOSE_PROFILES`，例如 `COMPOSE_PROFILES=cpu,engine`；或者在单条命令上加 `--profile engine`。

两点需要知道：

- 网关和引擎服务必须以同一个用户身份运行，并且把工作目录挂载在相同的路径上。`deploy/compose.yaml` 已经这样设置：两者都使用用户 `10001:10001`，都把数据卷 `wsim-engine-work` 挂载到 `/var/lib/wsim-engine`。在 Kubernetes 上，安装程序生成的配置沿用同样的路径和用户。
- 套接字文件的路径有长度上限（Linux 上 108 字节，macOS 上 104 字节）。工作目录的路径要短，`/var/lib/wsim-engine` 可以；不要把它放在很深的目录下面。

**用 Kubernetes 时**，引擎服务的配置由安装程序生成，`deploy/kubernetes/gateway.yaml` 目前还不包含它。它需要包含：一个单独的部署，镜像为第二个引擎的镜像，启动参数为 `serve --work-dir /var/lib/wsim-engine`；一个与网关共享的卷，两边都挂载到 `/var/lib/wsim-engine`；网关的启动参数里加上 `--lena-socket /var/lib/wsim-engine/engine.sock --lena-work-dir /var/lib/wsim-engine`；不挂载服务账号令牌；用一条网络策略拒绝全部进出流量；以非 root 用户运行，文件系统只读，去掉全部能力。详细的清单见 ADR-0016。

## 用 Docker Compose 部署

需要 Docker 和 Docker Compose。Compose 需要 2.20 或更新的版本：网关对引擎服务的依赖写成了可选，更早的版本不认识这种写法。

1. 把 `.env.example` 复制为 `.env`，按服务器的情况修改：

   ```sh
   cp deploy/.env.example deploy/.env
   ```

   可以调整的设置：

   | 设置 | 默认值 | 含义 |
   | --- | --- | --- |
   | `COMPOSE_PROFILES` | `cpu` | 运行哪些服务：`cpu` 是不带 GPU 依赖的变体，`gpu` 是带 GPU 依赖的变体，两者选其一；`engine` 是第二个引擎的服务，需要时加上，用逗号分隔，例如 `cpu,engine`。服务器有 NVIDIA GPU 并装好了 NVIDIA 容器工具包时，把 `cpu` 改为 `gpu` |
   | `WSIM_IMAGE` | 不设置 | 要运行的镜像。不设置时，运行所选变体的镜像（`wsim-gateway:local` 或 `wsim-gateway:gpu`）。只有在使用另一个名字的镜像时才需要设置，例如推送到自己的镜像仓库的镜像；它必须是所选变体的镜像 |
   | `WSIM_PORT` | `8443` | 网页控制台使用的端口 |
   | `WSIM_CONTAINER_NAME` | `wsim-gateway` | 容器在服务器上的名称 |
   | `WSIM_MAX_JOB_WORKERS` | `4` | 同时执行的作业数，每个作业占用一个 CPU 核 |
   | `WSIM_GPU_WORKER_SLOTS` | `1` | 作业之间共享的 GPU 推理槽位数 |
   | `WSIM_LOG_LEVEL` | `info` | 日志的详细程度 |
   | `WSIM_STORE_VOLUME` | `wsim-store` | 保存数据的数据卷名称 |
   | `WSIM_ENGINE_IMAGE` | 不设置 | 第二个引擎的镜像。不设置时为 `wsim/ns3-lena:5.4`，即上面构建的镜像。可以写成带摘要的完整引用，例如 `registry.example.com/wsim/ns3-lena:5.4@sha256:...` |
   | `WSIM_ENGINE_CONTAINER_NAME` | `wsim-engine` | 第二个引擎的容器在服务器上的名称 |
   | `WSIM_ENGINE_WORK_VOLUME` | `wsim-engine-work` | 网关与第二个引擎交换运行文件的数据卷名称。其中没有需要长期保存的数据 |

   `COMPOSE_PROFILES` 决定 `deploy/compose.yaml` 启动网关的两个变体中的哪一个，两者只差在镜像和 GPU 上：`gateway` 运行不带 GPU 依赖的镜像，不占用任何设备；`gateway-gpu` 运行带 GPU 依赖的镜像，并向服务器申请一块 NVIDIA GPU。没有 `.env` 文件时，Compose 不知道该启动哪一个，会提示 `no service selected`。

   选择带 GPU 依赖的变体时，本文后面各条命令里的 `gateway` 都要换成 `gateway-gpu`，例如 `docker compose -f deploy/compose.yaml exec gateway-gpu ...`。也可以不给 `.env` 里的 `COMPOSE_PROFILES` 改值，而在单条命令上加 `--profile gpu`（或 `--profile cpu`），它只对这一条命令生效。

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

更新到新版本时，先构建新的镜像，再执行 `docker compose -f deploy/compose.yaml up -d`。数据卷里的数据会保留，不需要删掉重建：每次编译场景之前，平台把新版本的插件清单登记到数据目录里，旧版本登记过的清单原样保留。

只有一类场景需要改一下再提交：把内置射线投射器（`plugins_examples.geometry_propagation`）或 Sionna RT 适配器（`plugins_examples.sionna_rt_channel`）的版本写成 `1.0.0` 的场景。这两个插件的清单在新版本里有变化，所以各自升到了 `1.1.0`，平台不再提供 `1.0.0`。提交这样的场景会被拒绝，提示里写着 `RESOURCE_NOT_FOUND`、插件的名称和版本，以及平台现在提供的版本（`this host serves 1.1.0 of it`）。把版本改成 `1.1.0`，或者改成范围 `^1.0.0`（编译时取平台提供的最新版本），就能重新提交。更新之前保存的运行记录不受影响。

## 第一次使用示例场景

控制台里有三个示例场景。其中“点对点链路”可以直接提交。另外两个（“单中继骨干网”和“红蓝对抗”）用到了预设包，而一个新部署里还没有任何预设包，所以直接提交会被拒绝，页面会提示场景引用了未知的预设包。

遇到这种情况，按下面的步骤操作：

1. 点击“使用这个示例”，进入场景编辑页面。
2. 在页面里找到“预设包”面板，对每个显示“尚未注册”的预设包，点击旁边的“注册此预设包”。只需注册场景用到的那些，面板里列出的其他预设包可以不管。
3. 点击“重新校验”，然后提交作业。

每个预设包在每个部署上只需要注册一次，注册的结果保存在数据卷里，重启之后仍然有效。

## 用 Kubernetes 部署

配置文件在 `deploy/kubernetes/gateway.yaml`，它创建了五个资源：命名空间 `wsim`、保存启动参数的配置、保存数据的存储卷声明、网关的部署，以及对外提供访问的服务。

**这份配置还没有在真实的集群里运行过。** 它已通过 Kubernetes 官方资源规范的校验，镜像和启动参数与 Compose 部署使用的相同，只差指定第二个引擎服务的两个参数（见[第二个引擎作为服务运行](#第二个引擎作为服务运行)），而 Compose 部署已经完整地运行并验证过。但没有在集群里实际运行过，就意味着集群特有的部分还没有得到检验，例如存储卷的绑定、以普通用户身份运行时的文件权限，以及节点端口的开放。第一次使用时，请先在一个用于测试的命名空间里部署，确认网关正常启动之后，再用于正式环境。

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

## 数据来源：每个数由谁计算

追踪射线的方法有两种：Sionna RT 和平台内置的射线投射器。同一份场景由哪一种计算，可能得出不同的数字。为了让结果可以判断，平台记录每个数的来源（见 ADR-0016）。

**覆盖场。** 请求里不写计算方法时，由所在主机决定：装有 Sionna RT 的主机（带 GPU 依赖的变体）上由 Sionna RT 计算，其余主机上由内置的射线投射器计算。请求里明确写了方法时，按请求的来，这样可以把 Sionna RT 的结果和内置射线投射器的结果放在一起比较。主机缺少 Sionna RT 而请求要求用它时，内置的射线投射器代为计算，返回的覆盖场在 `source` 里如实写明是内置射线投射器算的，不会冒充 Sionna RT 的结果。

**信道追踪。** 仿真运行里的信道追踪由场景自己决定，在哪台主机上都一样：场景绑定哪一个追踪插件，就由那一个计算，主机不改写场景的绑定。原因是，同一个绑定如果在两台主机上含义不同，同一份场景的结果就会取决于它在哪台主机上运行。

- 绑定 Sionna RT 适配器（`plugins_examples.sionna_rt_channel`）的场景，在装有 Sionna RT 的主机上由 Sionna RT 计算，因为适配器默认使用 Sionna RT（参数 `use_sionna_rt` 默认为 `true`）；带 GPU 依赖的变体里就是这样。在没有 Sionna RT 的主机上，适配器由内置的射线投射器代算，原因写进运行清单的 `tracer_fallback_reasons`。
- 绑定内置射线投射器（`plugins_examples.geometry_propagation`）的场景，在任何主机上都由内置的射线投射器计算。即使主机装有 Sionna RT，也不会改由 Sionna RT 计算。要让信道追踪用上 Sionna RT，场景需要绑定 Sionna RT 适配器。

**要求使用 Sionna RT。** 场景可以在场景规格（`ScenarioSpec`）里把 `requires_sionna_rt` 设为 `true`，声明它必须由 Sionna RT 计算。不写时为 `false`，之前写好的场景照旧运行。设为 `true` 之后：

- 主机上没有 Sionna RT 时，编译器拒绝这个场景，错误码是 `CAPABILITY_MISMATCH`（HTTP 422），原因写明缺少 Sionna RT。拒绝发生在计算任何信道追踪之前，所以场景不会有任何部分由内置的射线投射器代算。通过网关提交这样的场景时，网关在编译之前就拒绝作业：接口返回这个错误，作业记为已取消，不产生运行。
- 主机上有 Sionna RT 时，场景照常编译和运行。绑定 Sionna RT 适配器的信道追踪由 Sionna RT 计算，运行清单的 `tracers` 里是 `sionna_rt`，`tracer_fallback_reasons` 为空。主机同样不改写场景的绑定。这项要求保证的是主机上装有 Sionna RT；装了却算不了某个场景时（例如对某条链路找不到路径），适配器仍由内置的射线投射器代算，原因照常写进 `tracer_fallback_reasons`。

**每一次运行。** 运行清单（`RunManifest`）记录下面几项，都带默认值，旧记录照常可读。其中 `tracers` 和 `tracer_fallback_reasons` 是新增的字段；`gpu_model` 和 `cuda_version` 原来就有，现在由运行填入：

| 字段 | 内容 |
| --- | --- |
| `gpu_model`、`cuda_version` | 运行这次仿真时主机上的 GPU 型号和 CUDA 版本，由 PyTorch 报告；主机没有 GPU 时为空，运行照常进行。这两项只说明这次运行是在哪台机器上做的，不说明它计算了什么 |
| `tracers` | 这次运行用到的信道追踪由谁计算：`sionna_rt`（Sionna RT）、`builtin_ray_caster`（内置射线投射器）、`measured`（实测数据）、`estimate`（由模型估算：没有信道追踪时由传播模型估算，或者信道追踪里有些采样没有实测值、由模型补上）。用到几种就列出几种；一份信道追踪里既有实测采样又有模型补上的采样时，`measured` 和 `estimate` 都列出 |
| `tracer_fallback_reasons` | 场景要求用 Sionna RT、而实际由内置射线投射器代算时的原因，例如 `sionna_rt_not_installed` 表示主机上没有安装 Sionna RT。场景自己把 Sionna RT 关掉（`use_sionna_rt` 为 `false`）不算代算，这里不会写 |

这些内容保存在数据目录的 `authority.sqlite3` 中，每次运行的 `runs` 表里既有完整的运行清单，也有 `gpu_model`、`cuda_version`、`tracers` 几列。升级平台后第一次打开数据目录时，会自动补上新增的列。

一个已经成功的运行，如果带着同一个运行编号再次提交，而其余内容与已保存的记录不同，存储会拒绝覆盖它（`succeeded_run_immutable`），因为运行编号对应一个结果。比较时不看 `gpu_model` 和 `cuda_version`：同一个运行在另一台 GPU 或另一版 CUDA 的主机上再次提交，算出的仍是同一个结果，记录里保留的是第一次运行所在的机器。

**查看方法。** 网关提供下面两个接口：`GET /api/v1/runs/{run_id}` 返回完整的运行清单；`GET /api/v1/twin/tracers` 返回当前主机有哪些计算者、覆盖场默认由谁计算，以及 GPU 型号和 CUDA 版本。网页控制台据此在每个数旁边标注来源，这部分由外观线完成，目前还没有接上。

目前，覆盖场是这样计算的：网页控制台的覆盖场面板默认选中内置射线投射器，发出的请求也就写明用它；在面板里改选 Sionna RT 之后，请求才写明用 Sionna RT，此时主机装有 Sionna RT 就由它计算。因此，在装有 Sionna RT 的主机上，只有改选之后的覆盖场由 Sionna RT 计算，留在默认选项上的覆盖场仍由内置射线投射器计算；上面说的“请求里不写计算方法时由主机决定”，对这样的覆盖场不起作用。

控制台需要这样改：只有在使用者选择了计算方法时，请求里才写计算方法（`method`）；使用者没有选择时不写，交给主机决定。这样，没有选择时的覆盖场在装有 Sionna RT 的主机上由 Sionna RT 计算，在其他主机上由内置的射线投射器计算。这项改动在 `web/` 里，属于外观线。

## 数据保存在哪里

平台的所有数据都保存在一个目录里，在容器中是 `/var/lib/wsim`：

- `authority.sqlite3`：用户、作业、试验和运行的记录
- `objects/`：每次运行产生的结果文件
- `tls/`：网关的证书和私钥

用 Docker Compose 时，这个目录保存在名为 `wsim-store` 的数据卷里。用 Kubernetes 时，它保存在 `wsim-store` 存储卷声明所绑定的持久卷上。

**请对这个目录做好备份。** 它包含了平台的所有记录，包括用户、口令的散列值和审计记录。审计记录只能追加，不能修改或删除，所以它是平台操作历史的唯一记录。

## 常见问题

**提交到第二个引擎的作业被拒绝（`ENGINE_UNAVAILABLE`）**

网关没有连上第二个引擎的服务。用 Docker Compose 时，确认启动时选择了 `engine` 这个 profile（见[第二个引擎作为服务运行](#第二个引擎作为服务运行)），并用 `docker compose -f deploy/compose.yaml ps` 确认 `engine` 容器的状态为 `healthy`。不需要第二个引擎时，这个拒绝是正常的：作业不会被改放到 Python 引擎上运行。

**来源显示为内置射线投射器，但服务器装有 Sionna RT**

如果是覆盖场，有三种可能：请求里明确写了用内置射线投射器（网页控制台的覆盖场面板默认选中它，不改选时发出的请求就是这样写的）；Sionna RT 虽然装了，但在这台机器上无法启动（显卡驱动或 CUDA 的版本不满足要求）；或者 Sionna RT 对场景里的某条链路找不到路径。无论哪一种，返回的覆盖场都会在 `source` 里写明实际的计算者，不会把内置射线投射器的结果标成 Sionna RT 的。

如果是某次运行的信道追踪，说明场景绑定的是内置射线投射器的插件，或者绑定的是 Sionna RT 适配器而它代算了，具体原因见这次运行的运行清单里的 `tracer_fallback_reasons`。场景绑定内置射线投射器时，即使服务器装有 Sionna RT，也由内置的射线投射器计算：主机不改写场景的绑定。要让信道追踪用上 Sionna RT，场景需要绑定 Sionna RT 适配器。

想确认主机上是否有 Sionna RT，可以查看 `GET /api/v1/twin/tracers` 的返回。

**要求使用 Sionna RT 的场景被拒绝（`CAPABILITY_MISMATCH`）**

场景把 `requires_sionna_rt` 设为了 `true`，而网关所在的主机上没有安装 Sionna RT。带 GPU 依赖的变体装有它，不带 GPU 依赖的变体没有。换到装有 Sionna RT 的主机上运行，或者去掉场景里的这项要求；去掉之后，绑定 Sionna RT 适配器的信道追踪在没有 Sionna RT 的主机上会由内置的射线投射器代算，运行清单会如实记录。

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
