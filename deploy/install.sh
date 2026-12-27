#!/usr/bin/env bash
# install.sh — the installer of the wireless simulation platform (ADR-0016).
#
#   bash install.sh check     [--settings FILE] [--output DIR]
#   bash install.sh install   [--settings FILE] [--output DIR] [--dry-run] [--yes]
#   bash install.sh upgrade   [--settings FILE] [--output DIR] [--yes]
#   bash install.sh rollback  [--settings FILE] [--output DIR] [--dry-run] [--yes]
#   bash install.sh backup    [--output DIR]
#   bash install.sh restore   [--output DIR] COPY
#   bash install.sh selfcheck [--output DIR]
#
# One command, four acts: it installs the platform and upgrades it while keeping the store, copies
# the store and restores it, and says whether the platform is healthy. One file, copied to a
# server beside precheck.sh and install.settings and run as it is: it needs bash and the coreutils
# of any Linux (base64 among them) and nothing else installed. It reads one settings file, runs the precheck and reads its report before anything is
# changed, writes the objects of Kubernetes and the file of Docker Compose from the same settings,
# and applies one of them: the cluster when the precheck found one that answers, Docker Compose
# otherwise. It never builds an image. The images reach the nodes in one of four ways, by the
# settings: pulled by the nodes from a registry; pushed to a registry by the installer from the
# archives of an offline package, then pulled by the nodes; imported by the installer from
# archives into this machine's runtime; or imported by it, through ssh, into the runtime of each
# node of the cluster. Or they are on each node already. Where the precheck found a GPU it installs the variant of the image
# with the GPU stack, where it found none the other. The NVIDIA device plugin and the NVIDIA
# container toolkit are installed only with the owner's answer; a driver and the GPU Operator are
# never installed, and a driver too old for the GPU stack stops the installation.
#
# Upgrades and rollbacks (ADR-0016). Before the gateway of a new version starts, the installer
# copies the store. A rollback starts the previous images on that copy: it keeps the store the
# newer version wrote as an archive first, so that no record is lost, writes the copy back into
# the store, and applies the previous images. The store carries the mark of the version that wrote
# it, and a gateway refuses to open a store a newer version wrote, which is why a rollback cannot
# start the previous images on the newer store. A copy is made, and written back, only while the
# gateway is stopped: the installer stops it, and refuses to go on when it cannot.
#
# What it writes is for the owner of the platform, in Chinese (Q48: the owner runs it and returns
# what it prints). At a failure it says which step failed, why, and what to do next.
#
# Options
#   --settings FILE   the settings of the installation: install.settings beside this script when
#                     not given. install.settings.example beside it explains every setting.
#   --output DIR      where the files of the installation are written: the precheck's report, the
#                     objects, the Compose file, copies of the store and the installation record.
#                     ./wsim-install by default. upgrade, rollback, backup, restore and selfcheck
#                     read the record from there.
#   --dry-run         (install, upgrade, rollback) write the files and change nothing.
#   --yes             answer yes beforehand to the questions the installation may ask.
#
# The password of the first administrator comes from the environment variable WSIM_ADMIN_PASSWORD,
# or is generated and printed once. On Kubernetes it is kept in a secret of the cluster, which the
# installer reads on every later run. Under Docker Compose nothing keeps it: a later run that has
# to sign in as the administrator, to register the bundles the image ships with, needs it in the
# environment variable, and says so when it is not given rather than signing in with another.
#
# Works with bash 3.2 and later. PRECHECK_SYSROOT names a root to read and write the system's
# files under instead of /; the tests set it.

set -u

# The tools answer in English, whatever the language of the owner's session.
export LC_ALL=C

# ---- What is fixed ------------------------------------------------------------------------------

#: The directory of this script, where the precheck and the default settings file are. Run by its
#: own name (`bash install.sh`), the script's path has no directory part: it is the one it was
#: run from.
case ${BASH_SOURCE[0]} in
    */*) HERE=${BASH_SOURCE[0]%/*} ;;
    *) HERE=. ;;
esac
PRECHECK=$HERE/precheck.sh
SETTINGS_DEFAULT=$HERE/install.settings
OUTPUT_DEFAULT=$PWD/wsim-install
PASSWORD_ENV=WSIM_ADMIN_PASSWORD

#: The driver the GPU stack of the image needs (Q43). The precheck holds a driver against it.
DRIVER_NEEDED=595.45.04
#: How long the installer waits for the gateway to start, in seconds.
ROLLOUT_TIMEOUT=600

#: The NVIDIA device plugin's manifest (Q42). The cluster is changed with it only when the owner
#: answers yes. A server that cannot reach the internet names a local file instead.
DEVICE_PLUGIN_DEFAULT=https://raw.githubusercontent.com/NVIDIA/k8s-device-plugin/v0.17.3/nvidia-device-plugin.yml
#: Where NVIDIA publishes the container toolkit, and the key its repository is signed with.
TOOLKIT_KEY_URL=https://nvidia.github.io/libnvidia-container/gpgkey
TOOLKIT_LIST_URL=https://nvidia.github.io/libnvidia-container/stable/deb/nvidia-container-toolkit.list
TOOLKIT_REPO_URL=https://nvidia.github.io/libnvidia-container/stable/rpm/nvidia-container-toolkit.repo

#: Where the gateway keeps its store, and where its certificate is mounted, inside its container.
STORE_DIR=/var/lib/wsim
TLS_DIR=/etc/wsim/tls
#: The work directory the engine service and the gateway both mount, at the same path in each
#: of their containers (ADR-0016), and the socket file the service listens on inside it. The
#: gateway mounts it outside the store: it is another volume, and the store holds none of the
#: engine's work, so that a copy of the store carries none of it. The path stays short: a socket
#: file's path may be at most 108 bytes on Linux.
ENGINE_WORK_DIR=/var/lib/wsim-engine
ENGINE_SOCKET=$ENGINE_WORK_DIR/engine.sock
#: How the gateway is told where the engine service is: two options given together, the socket
#: file and the work directory both mount (wsim/cli/gateway.py, --lena-socket and
#: --lena-work-dir). The engine's own arguments are written by render_engine and
#: render_compose: its image starts the engine service when given `serve --work-dir <directory>`
#: (engine_lena/src/wsim_lena_supervisor.py).
ENGINE_SOCKET_OPTION=--lena-socket
ENGINE_WORK_OPTION=--lena-work-dir
#: Where the image of the gateway carries the Scenario Preset bundles it ships with.
PRESET_DIR=/srv/examples/presets
#: How the installer asks for an answer to a question it puts to the owner.
THE_PROMPT="输入 y 安装，其他任何回答都不安装 [y/N] "

#: What marks every object as part of this installation, and the names of its objects.
PART_LABEL=app.kubernetes.io/part-of
PART=wsim
NAME_LABEL=app.kubernetes.io/name
GATEWAY=wsim-gateway
ENGINE=wsim-engine
#: The name of the engine's service in the file of Docker Compose, which is not the name of its
#: container: a command of Compose names services.
ENGINE_SERVICE=engine
ADMINISTRATOR_SECRET=wsim-administrator
TLS_SECRET=wsim-gateway-tls
STORE_CLAIM=wsim-store
WORK_CLAIM=wsim-engine-work
COPY_POD=wsim-store-copy

# ---- The text it writes ---------------------------------------------------------------------------

STEP=
REPORT=

say() { printf '%s\n' "$1"; }

phase() {
    printf '\n== %s ==\n' "$1"
    STEP=$1
}

fail() {
    # fail WHY NEXT-STEP: the installation stops here, saying what failed and what to do next.
    printf '\n%s\n' "安装没有完成。" "失败的一步：${STEP:-开始之前}" "原因：$1" "下一步：$2"
    if [ -n "$REPORT" ] && [ -f "$REPORT" ]; then
        printf '%s\n' "预检报告：$REPORT（请把它发回给工程师）"
    fi
    exit 1
}

settings_error() {
    # settings_error WHY NEXT-STEP: the settings cannot be used; nothing has run.
    printf 'install.sh：设置文件 %s 有误。\n原因：%s\n下一步：%s\n' "$SETTINGS" "$1" "$2" >&2
    exit 2
}

usage() {
    # Written with the shell's own words: nothing has to be installed to read the usage.
    while IFS= read -r line; do printf '%s\n' "$line"; done <<'USAGE'
用法：bash install.sh <子命令> [选项]

一条命令完成平台的安装、升级、备份与恢复、状态自检。把 install.sh、precheck.sh 和
install.settings 放在同一个目录里运行。它只依赖 bash 和 Linux 自带的 coreutils。

子命令
  check      运行预检，并在安装所需的东西缺失时停止。不改动任何东西。
  install    安装平台：读取设置文件，运行预检，写出 Kubernetes 的对象和 Docker Compose 的
             配置文件，应用其中一种，创建第一个管理员，注册镜像自带的预设包，运行自检，
             最后打印控制台的地址。
  upgrade    升级平台：先复制一份数据目录，再按同一条命令安装，保留数据、用户和管理员。
  rollback   回退平台：新版本有问题时，回到升级前的镜像。先把新版本写过的数据目录另存一份
             （不丢弃任何记录），再把升级前复制的那一份写回数据目录，然后按升级前的镜像安装。
  backup     复制一份数据目录。复制期间网关会暂停。
  restore    把一份副本写回数据目录（COPY 是副本的路径，例如 backups/wsim-store-….tar）。
             数据目录里现有的内容被副本取代；写回期间网关会暂停，写回后自动重新启动。
  selfcheck  检查平台是否正常运行：网关应答，数据目录可以打开，GPU 和 Sionna RT 可以使用，
             第二个引擎在运行。

选项
  --settings FILE   设置文件。不指定时，用本脚本旁边的 install.settings。
  --output DIR      写入安装文件的目录：预检报告、Kubernetes 对象、Compose 配置、数据目录的
                    副本和安装记录。默认是当前目录下的 wsim-install。
  --dry-run         （install、upgrade、rollback）只写出配置文件，不复制数据目录，不向集群
                    应用，也不启动或停止任何东西。
  --yes             对“是否安装 NVIDIA 设备插件 / 容器工具包”的询问预先回答“是”。
  -h, --help        显示这段说明。

管理员口令由环境变量 WSIM_ADMIN_PASSWORD 给出；不给出时，安装程序生成一个，并且只显示一次。
USAGE
}

usage_error() {
    printf 'install.sh：%s\n\n' "$1" >&2
    usage >&2
    exit 2
}

# ---- Running a command -----------------------------------------------------------------------------

OUTPUT=
STATUS=0

run() {
    # run COMMAND...: runs the command with nothing to read, and keeps what it wrote, on both its
    # outputs, in OUTPUT and how it ended in STATUS. Nothing is printed; the caller decides.
    OUTPUT=$("$@" </dev/null 2>&1)
    STATUS=$?
}

run_reading() {
    # run_reading TEXT COMMAND...: the same, with TEXT for the command to read. A password reaches
    # a command this way and never its command line, where another process could read it.
    local text=$1
    shift
    OUTPUT=$(printf '%s\n' "$text" | "$@" 2>&1)
    STATUS=$?
}

said() {
    # The last line of OUTPUT that says something, or the status when nothing does.
    local line found=""
    while IFS= read -r line; do
        [ -n "$line" ] && found=$line
    done <<< "$OUTPUT"
    printf '%s' "${found:-命令以退出码 $STATUS 结束，没有给出原因}"
}

checked() {
    # checked NEXT-STEP COMMAND...: runs the command; when it fails, the installation stops with
    # what the command said and the next step.
    local next=$1
    shift
    run "$@"
    [ "$STATUS" -eq 0 ] || fail "$(said)" "$next"
}

have() { command -v "$1" >/dev/null 2>&1; }

sysfile() { printf '%s' "${PRECHECK_SYSROOT:-}$1"; }

now() { date -u +%Y%m%dT%H%M%SZ 2>/dev/null || printf 'unknown'; }

reply_is_yes() {
    # reply_is_yes FD: whether the line read from FD is a yes. A line that cannot be read is
    # not a yes.
    local reply
    IFS= read -r reply <&"$1" || reply=
    case $reply in
        y|Y|yes|YES|是) return 0 ;;
    esac
    return 1
}

ask_yes() {
    # ask_yes QUESTION: whether the owner answered yes on a terminal, or gave --yes beforehand.
    #
    # The question is asked on the terminal (/dev/tty) when the run has one, and the answer is
    # read there, whether or not the output goes to a file: the README's command sends the output
    # to one, and the owner would otherwise see the installer wait with nothing on screen. What
    # was asked and what was answered are written to the output as well, for the file to say. A
    # run whose standard output is a terminal but which has no terminal of its own is asked there,
    # as every run was before. Without a terminal to answer on the answer is no: nothing is
    # installed on a machine that was not asked.
    if [ "$ASSUME_YES" -eq 1 ]; then
        say "$1"
        say "（已由 --yes 预先回答：是。）"
        return 0
    fi
    local answer
    if { exec 3<>/dev/tty; } 2>/dev/null; then
        say "$1"
        printf '%s\n%s' "$1" "$THE_PROMPT" >&3
        reply_is_yes 3
        answer=$?
        exec 3>&-
        case $answer in
            0) say "（已经在终端上征求同意，回答：是。）" ;;
            *) say "（已经在终端上征求同意，回答：否。）" ;;
        esac
        return "$answer"
    fi
    say "$1"
    if [ ! -t 0 ]; then
        say "没有可以提问的终端（安装程序不是在终端里运行的），按“否”处理。要预先同意，请在命令上加 --yes；也可以由管理员安装之后重新运行。"
        return 1
    fi
    printf '%s' "$THE_PROMPT"
    reply_is_yes 0
}

# ---- The settings ---------------------------------------------------------------------------------

SETTINGS=$SETTINGS_DEFAULT
OUTPUT_DIR=$OUTPUT_DEFAULT
DRY_RUN=0
ASSUME_YES=0
SUBCOMMAND=

S_NAMESPACE=wsim
S_TARGET=auto
S_VARIANT=auto
S_IMAGE_CPU=
S_IMAGE_GPU=
S_REGISTRY=
S_IMAGE_ARCHIVES=
S_STORAGE_CLASS=
S_STORE_SIZE=20Gi
S_CONSOLE=NodePort
S_NODE_PORT=30443
S_INGRESS_HOST=
S_INGRESS_CLASS=
S_PORT=8443
S_MAX_JOB_WORKERS=4
S_GPU_WORKER_SLOTS=1
S_LOG_LEVEL=info
S_ENGINE_IMAGE=
S_ENGINE_WORK_STORAGE_CLASS=
S_ENGINE_WORK_SIZE=5Gi
S_TLS_CERT=
S_TLS_KEY=
S_ADMIN_USERNAME=admin
S_DEVICE_PLUGIN_MANIFEST=$DEVICE_PLUGIN_DEFAULT
S_NODE_SSH_USER=

read_settings() {
    local line key value
    while IFS= read -r line || [ -n "$line" ]; do
        line=${line%$'\r'}
        case $line in
            ""|\#*) continue ;;
        esac
        key=${line%%=*}
        value=${line#*=}
        case $value in
            \"*\") value=${value#\"}; value=${value%\"} ;;
            \'*\') value=${value#\'}; value=${value%\'} ;;
        esac
        case $key in
            NAMESPACE|TARGET|VARIANT|IMAGE_CPU|IMAGE_GPU|REGISTRY|IMAGE_ARCHIVES)
                ;;
            STORAGE_CLASS|STORE_SIZE|CONSOLE)
                ;;
            NODE_PORT|INGRESS_HOST|INGRESS_CLASS|PORT|MAX_JOB_WORKERS|GPU_WORKER_SLOTS|LOG_LEVEL)
                ;;
            ENGINE_IMAGE|ENGINE_WORK_STORAGE_CLASS|ENGINE_WORK_SIZE|TLS_CERT|TLS_KEY)
                ;;
            ADMIN_USERNAME|DEVICE_PLUGIN_MANIFEST|NODE_SSH_USER)
                ;;
            *)
                settings_error "有不认识的设置项“$key”" \
                    "只使用 install.settings.example 里列出的设置项，删掉这一行"
                ;;
        esac
        [ "$key" != "$line" ] || settings_error "这一行没有“=”：$line" "每一行的形式是“设置项=值”"
        printf -v "S_$key" '%s' "$value"
    done < "$SETTINGS"
}

require() {
    # require KEY REGEX WHAT: the setting must match, or the installation does not start.
    local value
    eval "value=\$S_$1"
    [[ $value =~ $2 ]] || settings_error "$1 现在是“$value”，它应当是$3" \
        "按 install.settings.example 的说明修改设置文件里的 $1"
}

DNS_LABEL='^[a-z0-9]([-a-z0-9]*[a-z0-9])?$'
DNS_NAME='^[a-z0-9]([-a-z0-9.]*[a-z0-9])?$'
QUANTITY='^[1-9][0-9]*(Ki|Mi|Gi|Ti|Pi|Ei|k|M|G|T|P|E)?$'
NUMBER='^[1-9][0-9]*$'
IMAGE_PATTERN='^[A-Za-z0-9][A-Za-z0-9._/:-]*$'
IMAGE_WITH_DIGEST='^[A-Za-z0-9][A-Za-z0-9._/:-]*@sha256:[0-9a-f]{64}$'
HOSTNAME='^[A-Za-z0-9]([A-Za-z0-9.-]*[A-Za-z0-9])?$'

check_settings() {
    require NAMESPACE "$DNS_LABEL" "一个小写字母、数字或“-”组成的名字，例如 wsim"
    require TARGET '^(auto|kubernetes|compose)$' "auto、kubernetes 或 compose"
    require VARIANT '^(auto|gpu|cpu)$' "auto、gpu 或 cpu"
    require IMAGE_CPU "$IMAGE_PATTERN" "一个镜像的名字，例如 wsim-gateway:local"
    require IMAGE_GPU "$IMAGE_PATTERN" "一个镜像的名字，例如 wsim-gateway:gpu"
    require REGISTRY '^$|^[A-Za-z0-9][A-Za-z0-9._:-]*$' \
        "空，或者镜像仓库的地址（主机名和端口，不带 http:// 和路径）"
    require IMAGE_ARCHIVES '^$|^/[^[:space:]]+$' \
        "空，或者存放镜像文件的目录在这台服务器上的绝对路径"
    if [ -n "$S_IMAGE_ARCHIVES" ] && [ "$SUBCOMMAND" != rollback ]; then
        # The archives bring the images in by import; with REGISTRY as well, by push (Q41). A
        # rollback starts the images the record names and brings none in, so for it the directory
        # of the archives may be gone.
        [ -d "$S_IMAGE_ARCHIVES" ] || settings_error "找不到存放镜像文件的目录 $S_IMAGE_ARCHIVES" \
            "把 IMAGE_ARCHIVES 改成这台服务器上存放镜像文件的目录"
        local archive found=0
        for archive in "$S_IMAGE_ARCHIVES"/*.tar "$S_IMAGE_ARCHIVES"/*.tar.gz "$S_IMAGE_ARCHIVES"/*.tgz; do
            [ ! -f "$archive" ] || found=1
        done
        [ "$found" -eq 1 ] || settings_error "目录 $S_IMAGE_ARCHIVES 里没有镜像文件（.tar、.tar.gz 或 .tgz）" \
            "把镜像文件放进这个目录：用 docker save 或 ctr 导出的文件，可以直接是 .tar.gz 压缩的"
    fi
    require NODE_SSH_USER '^$|^[a-z_][a-z0-9_-]{0,63}$' \
        "空，或者安装程序通过 ssh 登录集群的各个节点时所用的用户名"
    require STORAGE_CLASS "^$|$DNS_NAME" "空，或者存储类别的名称"
    require STORE_SIZE "$QUANTITY" "一个容量，例如 20Gi"
    require CONSOLE '^(NodePort|LoadBalancer|Ingress)$' "NodePort、LoadBalancer 或 Ingress"
    require NODE_PORT '^[0-9]+$' "一个端口号，例如 30443"
    require INGRESS_CLASS "^$|$DNS_LABEL" "空，或者 Ingress 类别的名称"
    require PORT '^[0-9]+$' "一个端口号，例如 8443"
    require MAX_JOB_WORKERS "$NUMBER" "同时执行的作业数，一个正整数"
    require GPU_WORKER_SLOTS "$NUMBER" "GPU 推理槽位数，一个正整数"
    require LOG_LEVEL '^(critical|error|warning|info|debug)$' \
        "critical、error、warning、info 或 debug"
    require ENGINE_IMAGE "^$|$IMAGE_WITH_DIGEST" \
        "空，或者带有 sha256 摘要的引擎镜像，例如 wsim/ns3-lena:5.4@sha256:<64 位十六进制>"
    require ENGINE_WORK_STORAGE_CLASS "^$|$DNS_NAME" "空，或者存储类别的名称"
    require ENGINE_WORK_SIZE "$QUANTITY" "一个容量，例如 5Gi"
    require ADMIN_USERNAME '^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$' \
        "一个由字母、数字、“.”“_”“-”组成的用户名"
    require DEVICE_PLUGIN_MANIFEST '^[A-Za-z0-9][A-Za-z0-9._/:%-]*$' \
        "NVIDIA 设备插件清单的地址或者文件路径"

    local port
    for port in "$S_PORT" "$S_NODE_PORT"; do
        if ! [ "$port" -ge 1 ] 2>/dev/null || [ "$port" -gt 65535 ]; then
            settings_error "端口号 $port 超出了 1 到 65535" \
                "把 PORT 和 NODE_PORT 改成这个范围内的端口"
        fi
    done
    if [ "$S_CONSOLE" = Ingress ]; then
        require INGRESS_HOST "$HOSTNAME" "通过 Ingress 访问时的主机名，例如 wsim.example.org"
    fi
    if [ -n "$S_TLS_CERT" ] || [ -n "$S_TLS_KEY" ]; then
        require TLS_CERT '^/' "证书文件的绝对路径"
        require TLS_KEY '^/' "私钥文件的绝对路径"
        [ -r "$S_TLS_CERT" ] || settings_error "读不到证书文件 $S_TLS_CERT" \
            "确认 TLS_CERT 指向这台机器上存在的证书文件"
        [ -r "$S_TLS_KEY" ] || settings_error "读不到私钥文件 $S_TLS_KEY" \
            "确认 TLS_KEY 指向这台机器上存在的私钥文件"
    fi
}

load_settings() {
    phase "读取设置文件"
    if [ ! -f "$SETTINGS" ]; then
        settings_error "找不到设置文件 $SETTINGS" \
            "把 install.settings.example 复制为 install.settings，按这台服务器的情况修改，然后重新运行；也可以用 --settings 指向另一个设置文件"
    fi
    read_settings
    check_settings
    say "设置文件：$SETTINGS"
    say "安装文件写入：$OUTPUT_DIR"
}

# ---- The precheck's report ---------------------------------------------------------------------------

DRIVER_STATE=none
DRIVER_VERSION=
HOST_GPUS=0
GPU_NODES=0
CLUSTER_ANSWERS=0
CLUSTER_VERSION=
DOCKER_ANSWERS=0
COMPOSE_PRESENT=0
STORAGE_CLASSES=1
STORAGE_DEFAULT=1
REGISTRY_REACHABLE=0
NVIDIA_RUNTIME_CLASS=0
PLUGIN_PROBLEM=
TOOLKIT_PROBLEM=

report_line() {
    # report_line PREFIX: the first line of the report that starts with PREFIX, or nothing.
    local line
    while IFS= read -r line; do
        case $line in
            "$1"*) printf '%s\n' "$line"; return 0 ;;
        esac
    done < "$REPORT"
    return 1
}

report_has() { [ -n "$(report_line "$1")" ]; }

report_value() {
    # report_value PREFIX: what follows the prefix on the first line that starts with it.
    local line
    line=$(report_line "$1") || return 1
    printf '%s' "${line#"$1"}"
}

summary_entries() {
    # summary_entries LIST: the entries of one list of the summary (已有的, 需要注意的 or 缺少的),
    # one a line. A list ends at the next empty line.
    local inside=0 line
    while IFS= read -r line; do
        if [ "$inside" -eq 1 ]; then
            case $line in
                "") break ;;
                "- "*) printf '%s\n' "$line" ;;
            esac
        elif [ "$line" = "$1：" ]; then
            inside=1
        fi
    done < "$REPORT"
}

summary_entry() {
    # summary_entry LIST PREFIX: the entry of one list of the summary that starts with PREFIX,
    # or nothing.
    local entry
    while IFS= read -r entry; do
        case $entry in
            "$2"*) printf '%s\n' "$entry"; return 0 ;;
        esac
    done <<< "$(summary_entries "$1")"
    return 1
}

print_summary() {
    # The summary of the report, for the owner to read at once: what is here, what wants a look,
    # and what is missing with what to do about it.
    local line started=0
    while IFS= read -r line; do
        [ "$started" -eq 0 ] || printf '%s\n' "$line"
        [ "$line" != "## 总结" ] || started=1
    done < "$REPORT"
}

read_report() {
    # What the installation decides by, read from the report's own lines. The precheck's tests
    # hold those lines in place (tests/test_deploy/test_precheck.py).
    local line value class
    if report_has "- 驱动版本："; then
        DRIVER_VERSION=$(report_value "- 驱动版本：")
        if report_has "- 驱动要求：满足。"; then
            DRIVER_STATE=full
        elif report_has "- 驱动要求：驱动不低于"; then
            DRIVER_STATE=compatibility
        else
            DRIVER_STATE=too_old
        fi
    fi
    while IFS= read -r line; do
        case $line in
            "- GPU "[0-9]*) HOST_GPUS=$((HOST_GPUS + 1)) ;;
        esac
    done < "$REPORT"
    value=$(report_value "- 提供 nvidia.com/gpu 的节点：") || value=
    if [[ $value =~ ^([0-9]+) ]]; then
        GPU_NODES=${BASH_REMATCH[1]}
    fi
    if report_has "- 集群：可以访问，服务器版本"; then
        CLUSTER_ANSWERS=1
        # What follows the prefix on the report's line begins with the blank that separates the
        # two: it is not part of the version.
        CLUSTER_VERSION=$(report_value "- 集群：可以访问，服务器版本")
        CLUSTER_VERSION=${CLUSTER_VERSION# }
    fi
    report_has "- Docker 守护进程：服务器版本" && DOCKER_ANSWERS=1
    report_has "- Docker Compose 插件：Docker Compose version" && COMPOSE_PRESENT=1
    [ -z "$(summary_entry "缺少的" "- 存储类别：")" ] || STORAGE_CLASSES=0
    [ -z "$(summary_entry "需要注意的" "- 集群有 ")" ] || STORAGE_DEFAULT=0
    if report_has "- 镜像仓库 "; then
        line=$(report_line "- 镜像仓库 ")
        case $line in
            *"：可以访问（HTTP"*) REGISTRY_REACHABLE=1 ;;
        esac
    fi
    if report_has "- 运行时类别："; then
        # The classes, in brackets and separated by 、.
        line=$(report_value "- 运行时类别：")
        line=${line#*（}
        line=${line%）*}
        while [[ $line == *"、"* ]]; do line=${line/"、"/ }; done
        for class in $line; do
            [ "$class" != nvidia ] || NVIDIA_RUNTIME_CLASS=1
        done
    fi
    PLUGIN_PROBLEM=$(summary_entry "缺少的" "- NVIDIA 设备插件：")
    TOOLKIT_PROBLEM=$(summary_entry "缺少的" "- NVIDIA 容器工具包：")
}

run_the_precheck() {
    phase "运行预检"
    REPORT=$OUTPUT_DIR/precheck-report.txt
    if have mkdir; then
        mkdir -p "$OUTPUT_DIR" 2>/dev/null || fail "无法创建目录 $OUTPUT_DIR" \
            "确认这个目录（或者它的上级目录）可以写入，或者用 --output 指向另一个目录"
    else
        fail "找不到 mkdir，无法创建安装文件的目录" "安装 coreutils 之后重新运行"
    fi
    if [ ! -f "$PRECHECK" ]; then
        fail "找不到预检程序 $PRECHECK" \
            "把 deploy/precheck.sh 和 install.sh 放在同一个目录里，然后重新运行"
    fi
    local arguments=() status
    [ -z "$S_REGISTRY" ] || arguments=(--registry "$S_REGISTRY")
    "$BASH" "$PRECHECK" ${arguments[@]+"${arguments[@]}"} >"$REPORT" 2>&1
    status=$?
    if [ "$status" -ne 0 ] || [ ! -s "$REPORT" ]; then
        fail "预检程序没有写出报告（退出码 $status）" \
            "单独运行一次 bash precheck.sh，看它报什么；然后重新运行这条命令"
    fi
    say "预检报告：$REPORT（请把它发回给工程师）"
    read_report
    print_summary
}

check_the_driver() {
    # The GPU stack of the image needs a driver that is new enough: where the variant with it is
    # installed, a driver too old stops the installation, before anything is changed. The variant
    # without it uses no NVIDIA driver, so an old one does not stop that installation.
    [ "$VARIANT" = gpu ] || return 0
    if [ "$DRIVER_STATE" = too_old ]; then
        fail "NVIDIA 驱动 $DRIVER_VERSION 太旧：GPU 依赖需要 $DRIVER_NEEDED 或更新的驱动，兼容模式下至少 580。安装程序不代为安装驱动，驱动过旧时它会停止。" \
            "请把 NVIDIA 驱动升级到 $DRIVER_NEEDED 或更新，然后重新运行这条命令；这台服务器不用 GPU 时，在设置文件里写 VARIANT=cpu"
    fi
}

# ---- What is decided, and what the installation still needs ------------------------------------------

TARGET=none
VARIANT=cpu
IMAGE=
#: The engine's image as the objects name it, under the registry when the settings give one;
#: empty when the engine is not installed.
ENGINE_IMAGE=
IMAGES=imported
CONSOLE_ADDRESS=
PREVIOUS_IMAGE=
PROBLEMS=()
NEXT_STEPS=()
OFFER_KIND=()
OFFER_WHAT=()
OFFER_NEXT=()
OFFER_BLOCKING=()

problem() {
    # problem WHAT NEXT-STEP: something the installation needs and does not have.
    PROBLEMS[${#PROBLEMS[@]}]=$1
    NEXT_STEPS[${#NEXT_STEPS[@]}]=$2
}

offer() {
    # offer KIND WHAT NEXT-STEP BLOCKING: something the installer can install with the owner's
    # answer. BLOCKING is 1 when the installation cannot go on without it.
    OFFER_KIND[${#OFFER_KIND[@]}]=$1
    OFFER_WHAT[${#OFFER_WHAT[@]}]=$2
    OFFER_NEXT[${#OFFER_NEXT[@]}]=$3
    OFFER_BLOCKING[${#OFFER_BLOCKING[@]}]=$4
}

image_name() {
    # The image as the objects name it: under the registry the settings give, when they give one.
    if [ -n "$S_REGISTRY" ]; then
        printf '%s/%s' "$S_REGISTRY" "${1#/}"
    else
        printf '%s' "$1"
    fi
}

decide() {
    phase "决定安装方式"
    case $S_TARGET in
        kubernetes|compose) TARGET=$S_TARGET ;;
        *)
            if [ "$CLUSTER_ANSWERS" -eq 1 ]; then
                TARGET=kubernetes
            elif [ "$DOCKER_ANSWERS" -eq 1 ] && [ "$COMPOSE_PRESENT" -eq 1 ]; then
                TARGET=compose
            fi
            ;;
    esac
    case $S_VARIANT in
        gpu|cpu) VARIANT=$S_VARIANT ;;
        *)
            if [ "$HOST_GPUS" -gt 0 ] || [ "$GPU_NODES" -gt 0 ]; then
                VARIANT=gpu
            else
                VARIANT=cpu
            fi
            ;;
    esac
    if [ "$VARIANT" = gpu ]; then
        IMAGE=$(image_name "$S_IMAGE_GPU")
    else
        IMAGE=$(image_name "$S_IMAGE_CPU")
    fi
    # The engine's image comes from the same place as the gateway's: under the registry the
    # settings give, the nodes fetch both from it.
    ENGINE_IMAGE=
    [ -z "$S_ENGINE_IMAGE" ] || ENGINE_IMAGE=$(image_name "$S_ENGINE_IMAGE")
    # Where the images come from (Q41). A registry alone holds them already; with the archives
    # as well, the installer pushes them to it. The archives alone are imported: into each node
    # of the cluster through ssh when the settings name the user, else into this machine.
    IMAGES=imported
    if [ -n "$S_REGISTRY" ]; then
        IMAGES=registry
        [ -z "$S_IMAGE_ARCHIVES" ] || IMAGES=pushed
    elif [ -n "$S_IMAGE_ARCHIVES" ]; then
        IMAGES=archives
    fi
    CONSOLE_ADDRESS="https://<这台服务器的地址>:$S_PORT"
    if [ "$TARGET" = kubernetes ]; then
        case $S_CONSOLE in
            NodePort) CONSOLE_ADDRESS="https://<任意一个节点的地址>:$S_NODE_PORT" ;;
            LoadBalancer) CONSOLE_ADDRESS="https://<负载均衡器分配的地址>:$S_PORT" ;;
            Ingress) CONSOLE_ADDRESS="https://$S_INGRESS_HOST" ;;
        esac
    fi
    if [ "$TARGET" = kubernetes ]; then
        say "安装到：Kubernetes 集群，命名空间 $S_NAMESPACE"
    elif [ "$TARGET" = compose ]; then
        say "安装到：这台服务器上的 Docker Compose"
    else
        say "安装到：还无法确定（既没有可以访问的集群，也没有可用的 Docker 和 Compose 插件）"
    fi
    say "镜像的变体：$VARIANT（$IMAGE）"
    case $IMAGES in
        registry) say "镜像的来源：集群的节点从镜像仓库 $S_REGISTRY 获取" ;;
        pushed) say "镜像的来源：安装程序把 $S_IMAGE_ARCHIVES 里的镜像文件推送到镜像仓库 $S_REGISTRY，集群的节点从它获取" ;;
        archives)
            if import_is_remote; then
                say "镜像的来源：安装程序把 $S_IMAGE_ARCHIVES 里的镜像文件通过 ssh（用户 $S_NODE_SSH_USER）导入集群每一个节点的容器运行时"
            else
                say "镜像的来源：安装程序把 $S_IMAGE_ARCHIVES 里的镜像文件导入这台机器的容器运行时"
                [ "$TARGET" != kubernetes ] || say "集群的其他节点：在设置文件里写 NODE_SSH_USER=<用户名>，由安装程序通过 ssh 把镜像导入每一个节点；或者由你导入。"
            fi
            ;;
        *) say "镜像的来源：各个节点上已经导入的镜像，名字必须与上面的完全一致" ;;
    esac
    if [ -n "$S_NODE_SSH_USER" ] && [ "$IMAGES" = archives ] && [ "$TARGET" != kubernetes ]; then
        say "注意：NODE_SSH_USER 只在把镜像导入集群的各个节点时起作用。这次不安装到集群，镜像导入这台服务器。"
    fi
    say "控制台的访问方式：$S_CONSOLE"
    if [ "$S_TARGET" = auto ] && [ "$TARGET" = compose ] && report_has "- kubectl 客户端："; then
        say "注意：这台机器上有 kubectl，但集群没有应答，所以改用 Docker Compose。要用 Kubernetes 时，先让集群可以访问，再重新运行。"
    fi
    if [ "$SUBCOMMAND" != install ] && [ "$TARGET" = compose ] && [ -z "${WSIM_ADMIN_PASSWORD-}" ]; then
        # Nothing keeps the administrator's password from one run to the next under Docker Compose,
        # as the cluster's secret does on Kubernetes: without it the bundles the new image ships
        # with cannot be registered. Said here, while nothing has been changed and the owner can
        # still stop and give it. An upgrade and a rollback alike.
        say "注意：没有给出管理员口令（环境变量 $PASSWORD_ENV）。${SUBCOMMAND} 之后，镜像自带的预设包不会重新注册；要注册它们，请在重新运行这条命令前，把管理员 $S_ADMIN_USERNAME 的口令写进 $PASSWORD_ENV。"
    fi
}

print_problems() {
    # What is missing, with what to do about each.
    [ "${#PROBLEMS[@]}" -gt 0 ] || return 0
    local index
    say ""
    say "安装需要、而这里还没有的："
    for index in "${!PROBLEMS[@]}"; do
        say "- ${PROBLEMS[$index]}。下一步：${NEXT_STEPS[$index]}。"
    done
}

print_offers() {
    # What the installer can install with the owner's answer.
    [ "${#OFFER_WHAT[@]}" -gt 0 ] || return 0
    local index
    say ""
    say "安装程序可以代为安装、但要先得到你的同意的："
    for index in "${!OFFER_WHAT[@]}"; do
        say "- ${OFFER_WHAT[$index]}。安装之前会先征求你的同意。"
    done
}

verify() {
    # Whether everything the installation needs is here, found out before anything is changed.
    # What is missing is a problem; what the installer can install with the owner's answer is an
    # offer, blocking when the installation cannot go on without it.
    phase "核对安装所需的环境"
    local found_instead
    PROBLEMS=()
    NEXT_STEPS=()
    OFFER_KIND=()
    OFFER_WHAT=()
    OFFER_NEXT=()
    OFFER_BLOCKING=()

    case $TARGET in
        none)
            problem "既没有可以访问的 Kubernetes 集群，也没有可以使用的 Docker 和 Compose 插件" \
                "用 Kubernetes 时，请确认 kubeconfig 文件（~/.kube/config）指向集群、这台机器能访问集群的接口地址、当前用户有权在命名空间里创建对象；用 Docker Compose 时，请安装 Docker Engine 和 docker-compose-plugin，并确认 Docker 守护进程在运行。然后重新运行"
            ;;
        kubernetes)
            # The target is the cluster because the settings name it, or because it answered.
            if [ "$CLUSTER_ANSWERS" -eq 0 ]; then
                problem "没有可以访问的 Kubernetes 集群（设置文件里写的是 TARGET=kubernetes）" \
                    "请确认这台机器上的 kubeconfig 文件（~/.kube/config）指向集群，这台机器能访问集群的接口地址，当前用户有权列出节点和 Pod；没有 Kubernetes 的服务器，请在设置文件里写 TARGET=compose"
            fi
            if [ "$STORAGE_CLASSES" -eq 0 ]; then
                problem "集群没有存储类别，数据目录无法申请存储卷" \
                    "请集群管理员提供动态卷供应（存储类别）；或者这台服务器改用 Docker Compose 安装（设置文件里写 TARGET=compose）"
            fi
            if [ "$STORAGE_DEFAULT" -eq 0 ] && [ -z "$S_STORAGE_CLASS" ]; then
                problem "集群有存储类别，但没有默认的，设置文件里也没有写 STORAGE_CLASS" \
                    "在设置文件里写 STORAGE_CLASS=<存储类别的名称>；预检报告的“存储类别”一行列出了集群的存储类别"
            fi
            ;;
        compose)
            if [ "$DOCKER_ANSWERS" -eq 0 ]; then
                problem "Docker 守护进程没有应答" \
                    "请启动 Docker，并确认当前用户可以使用它：把用户加入 docker 组，或者由 root 运行安装程序"
            fi
            if [ "$COMPOSE_PRESENT" -eq 0 ]; then
                problem "没有安装 Docker Compose 插件" \
                    "请安装 docker-compose-plugin（Docker Compose v2），然后重新运行"
            fi
            ;;
    esac

    if { [ "$IMAGES" = registry ] || [ "$IMAGES" = pushed ]; } && [ "$REGISTRY_REACHABLE" -eq 0 ]; then
        problem "设置文件里写的镜像仓库 $S_REGISTRY 无法访问，或者预检无法确认它" \
            "确认仓库的地址、端口和证书；或者把 REGISTRY 留空，改为把镜像导入各个节点"
    fi
    if [ -n "$S_IMAGE_ARCHIVES" ]; then
        if import_is_remote; then
            have ssh || problem "设置文件里写了 NODE_SSH_USER，但这台机器上没有 ssh，安装程序无法把镜像导入集群的各个节点" \
                "安装 openssh-client 之后重新运行；或者把 NODE_SSH_USER 留空，在每个节点上手工导入"
        elif [ "$IMAGES" = pushed ]; then
            # The push is made by Docker: each archive is loaded into it and pushed from it.
            [ "$DOCKER_ANSWERS" -eq 1 ] || problem \
                "设置文件里写了 REGISTRY 和 IMAGE_ARCHIVES，要把镜像推送到仓库，但这台机器上的 Docker 守护进程没有应答" \
                "在这台机器上启动 Docker，并确认当前用户可以使用它；或者把 REGISTRY 留空，改为把镜像导入各个节点"
        elif ! import_tool; then
            problem "设置文件里写了 IMAGE_ARCHIVES，但这台机器上没有可以导入镜像的容器运行时（Docker 的守护进程没有应答，也没有 ctr）" \
                "在这台机器上启动 Docker，或者安装 containerd 的命令行工具 ctr；也可以改为在 REGISTRY 里写镜像仓库的地址，或者事先把镜像导入每个节点，再把 IMAGE_ARCHIVES 留空"
        fi
        verify_the_package
    fi

    if [ "$S_VARIANT" = gpu ] && [ "$HOST_GPUS" -eq 0 ] && [ "$GPU_NODES" -eq 0 ]; then
        problem "设置文件里写的是 VARIANT=gpu，但预检没有找到 GPU：这台机器上没有 NVIDIA 驱动，集群里也没有提供 nvidia.com/gpu 的节点" \
            "如果这台服务器应当有 GPU，请确认装了 NVIDIA 驱动、GPU 节点已加入集群并且设备插件在运行；否则请在设置文件里写 VARIANT=cpu"
    fi

    if [ "$VARIANT" = gpu ]; then
        if [ "$TARGET" = kubernetes ]; then
            if [ -n "$PLUGIN_PROBLEM" ]; then
                # What the precheck found instead of the plugin, without its own next step.
                found_instead=${PLUGIN_PROBLEM#- NVIDIA 设备插件：}
                found_instead=${found_instead%%。下一步*}
                offer plugin \
                    "集群里没有在运行的 NVIDIA 设备插件（$found_instead）" \
                    "也可以由集群管理员安装它；这个集群不用 GPU 时，在设置文件里写 VARIANT=cpu" \
                    1
            elif [ "$GPU_NODES" -eq 0 ]; then
                problem "集群里没有提供 nvidia.com/gpu 的节点，带 GPU 依赖的镜像无法运行" \
                    "如果这台机器是集群的一个节点，请让 NVIDIA 设备插件在它上面运行（预检报告里写了它的状态），然后重新运行；如果这个集群不用 GPU，请在设置文件里写 VARIANT=cpu"
            fi
        elif [ -n "$TOOLKIT_PROBLEM" ]; then
            offer toolkit \
                "这台机器的 Docker 没有 NVIDIA 容器工具包，带 GPU 依赖的镜像用不了 GPU" \
                "也可以由管理员安装它；这台服务器不用 GPU 时，在设置文件里写 VARIANT=cpu" \
                1
        fi
        if [ "$TARGET" = kubernetes ] && [ -n "$TOOLKIT_PROBLEM" ]; then
            offer toolkit \
                "这台机器有 GPU，但没有 NVIDIA 容器工具包；如果它是集群的一个节点，GPU 的 Pod 在它上面用不了 GPU" \
                "也可以由管理员安装它" \
                0
        fi
    fi

    print_problems
    print_offers
    if [ "$VARIANT" = gpu ]; then
        if [ "$DRIVER_STATE" = compatibility ]; then
            say ""
            say "注意：NVIDIA 驱动 $DRIVER_VERSION 低于 $DRIVER_NEEDED，GPU 依赖只能以兼容模式运行。"
        elif [ "$DRIVER_STATE" = too_old ]; then
            say ""
            say "注意：NVIDIA 驱动 $DRIVER_VERSION 太旧，带 GPU 依赖的镜像在这台服务器上用不了；这次安装的是不带 GPU 依赖的变体，不受影响。"
        fi
    fi
}

answer_the_offers() {
    # Each offer is put to the owner. What is answered yes is installed, and the owner is asked to
    # run the command again: what was installed takes a moment to take effect, and the precheck
    # reads it afresh on the next run.
    local index
    [ "${#OFFER_WHAT[@]}" -gt 0 ] || return 0
    for index in "${!OFFER_WHAT[@]}"; do
        phase "征求同意"
        if ask_yes "${OFFER_WHAT[$index]}。是否由安装程序现在安装？"; then
            case ${OFFER_KIND[$index]} in
                plugin) install_device_plugin ;;
                toolkit)
                    if ! install_toolkit; then
                        # An offer the installation does not need is passed over with a warning,
                        # as when it was declined; one it needs stops the installation.
                        if [ "${OFFER_BLOCKING[$index]}" -eq 1 ]; then
                            fail "没有安装：${OFFER_WHAT[$index]}（$OFFER_FAILURE）" "$OFFER_NEXT"
                        fi
                        say "警告：没有安装：${OFFER_WHAT[$index]}（$OFFER_FAILURE）。下一步：$OFFER_NEXT。"
                        continue
                    fi
                    ;;
            esac
            say ""
            if [ "${OFFER_KIND[$index]}" = plugin ]; then
                say "设备插件已经安装。它的 Pod 要在每个 GPU 节点上运行起来，这需要一点时间。"
            else
                say "容器工具包已经安装。"
            fi
            say "下一步：等一两分钟后重新运行这条命令，预检会重新确认它。"
            exit 1
        fi
        if [ "${OFFER_BLOCKING[$index]}" -eq 1 ]; then
            fail "没有安装：${OFFER_WHAT[$index]}" \
                "由管理员安装之后重新运行这条命令；在可以回答的终端里运行，或者加上 --yes，由安装程序安装。${OFFER_NEXT[$index]}"
        fi
        say "没有安装：${OFFER_WHAT[$index]}。${OFFER_NEXT[$index]}。"
    done
}

install_device_plugin() {
    phase "安装 NVIDIA 设备插件"
    case $S_DEVICE_PLUGIN_MANIFEST in
        http://*|https://*) ;;
        *)
            if [ ! -f "$S_DEVICE_PLUGIN_MANIFEST" ]; then
                fail "设备插件的清单既不是这台机器上的文件，也不是一个网址：$S_DEVICE_PLUGIN_MANIFEST" \
                    "把 DEVICE_PLUGIN_MANIFEST 改成清单文件的路径，或者它的网址"
            fi
            ;;
    esac
    checked "确认 kubectl 能访问集群之后重新运行这条命令；也可以由集群管理员应用这个清单：kubectl apply -f $S_DEVICE_PLUGIN_MANIFEST" \
        kubectl apply -f "$S_DEVICE_PLUGIN_MANIFEST"
    say "已经向集群应用了设备插件的清单：$S_DEVICE_PLUGIN_MANIFEST"
    say "集群的节点需要能获取它的镜像（nvcr.io），或者事先把这个镜像导入各个节点。"
}

#: Why the NVIDIA container toolkit could not be installed from here, and what to do instead,
#: set by toolkit_refused.
OFFER_FAILURE=
OFFER_NEXT=

toolkit_refused() {
    # toolkit_refused WHY NEXT-STEP: the toolkit cannot be installed from here. The installation
    # stops when it needs the toolkit, and goes on with a warning when it does not.
    OFFER_FAILURE=$1
    OFFER_NEXT=$2
    return 1
}

install_toolkit() {
    # Installs the toolkit the way NVIDIA documents it. What keeps it from being installed at all
    # (not root, a distribution the installer does not know) is told to the caller, who decides
    # whether the installation can go on; a failure while the machine is being changed stops it.
    phase "安装 NVIDIA 容器工具包"
    local next="确认这台机器能访问 nvidia.github.io 和它的软件源之后，以 root 重新运行；或者由管理员按 NVIDIA 的说明安装容器工具包"
    if ! have id; then
        toolkit_refused "找不到 id，无法确认安装程序是否以 root 运行；安装 NVIDIA 容器工具包需要 root" \
            "安装 coreutils 之后重新运行，或者由管理员按 NVIDIA 的说明安装容器工具包"
        return 1
    fi
    run id -u
    if [ "$STATUS" -ne 0 ] || [ "$(printf '%s' "$OUTPUT" | tr -d '[:space:]')" != 0 ]; then
        toolkit_refused "安装 NVIDIA 容器工具包需要以 root 运行安装程序（当前的用户号是“$OUTPUT”，root 是 0）" \
            "用 sudo 重新运行这条命令，并保留环境变量里的管理员口令：sudo -E bash install.sh …；或者由管理员按 NVIDIA 的说明安装它"
        return 1
    fi
    if [ ! -r "$(sysfile /etc/os-release)" ]; then
        toolkit_refused "读不到 /etc/os-release，无法确定这台机器的 Linux 发行版" \
            "由管理员按 NVIDIA 的说明为这台机器的发行版安装容器工具包"
        return 1
    fi
    local line id_name= id_like=
    while IFS= read -r line; do
        case $line in
            ID=*) id_name=${line#ID=} ;;
            ID_LIKE=*) id_like=${line#ID_LIKE=} ;;
        esac
    done < "$(sysfile /etc/os-release)"
    id_name=${id_name//\"/}
    id_like=${id_like//\"/}
    case " $id_like " in
        *debian*) id_name=debian ;;
    esac
    case $id_name in
        debian|ubuntu) install_toolkit_deb "$next" ;;
        rhel|fedora|centos|rocky|almalinux|amzn|sles|opensuse-leap) install_toolkit_rpm "$next" ;;
        *)
            toolkit_refused "安装程序不会在“$id_name”上自动安装 NVIDIA 容器工具包" \
                "由管理员按 NVIDIA 的说明（docs.nvidia.com/datacenter/cloud-native/container-toolkit）为这种发行版安装它，然后重新运行"
            return 1
            ;;
    esac
    if [ "$DOCKER_ANSWERS" -eq 1 ]; then
        checked "$next" nvidia-ctk runtime configure --runtime=docker
        checked "$next" systemctl restart docker
    else
        say "容器工具包已经安装。这台机器的 Docker 守护进程没有应答，安装程序没有改动容器运行时的配置。"
        say "如果这台机器是集群的节点，请让它的容器运行时使用 nvidia 运行时（nvidia-ctk runtime configure --runtime=<运行时的名字>），再重新启动它。"
    fi
}

install_toolkit_deb() {
    # The steps NVIDIA documents for Debian and Ubuntu, under the root the tests name: the key
    # of NVIDIA's repository, the repository itself, the package.
    local next=$1 keyring sources list key line
    keyring=$(sysfile /usr/share/keyrings/nvidia-container-toolkit-keyring.gpg)
    sources=$(sysfile /etc/apt/sources.list.d/nvidia-container-toolkit.list)
    key=$OUTPUT_DIR/nvidia-container-toolkit.gpgkey
    list=$OUTPUT_DIR/nvidia-container-toolkit.list
    checked "$next" mkdir -p "${keyring%/*}" "${sources%/*}"
    : >"$key"
    : >"$list"
    checked "$next" curl -fsSL -o "$key" "$TOOLKIT_KEY_URL"
    checked "$next" gpg --dearmor --yes -o "$keyring" "$key"
    checked "$next" curl -fsSL -o "$list" "$TOOLKIT_LIST_URL"
    {
        while IFS= read -r line || [ -n "$line" ]; do
            case $line in
                "deb "*) printf 'deb [signed-by=%s] %s\n' "$keyring" "${line#deb }" ;;
            esac
        done <"$list"
    } >"$sources"
    checked "$next" apt-get update
    checked "$next" apt-get install -y nvidia-container-toolkit
}

install_toolkit_rpm() {
    # The steps NVIDIA documents for Red Hat Enterprise Linux and its kin.
    local next=$1 repository
    repository=$(sysfile /etc/yum.repos.d/nvidia-container-toolkit.repo)
    checked "$next" mkdir -p "${repository%/*}"
    checked "$next" curl -fsSL -o "$repository" "$TOOLKIT_REPO_URL"
    if have dnf; then
        checked "$next" dnf install -y nvidia-container-toolkit
    else
        checked "$next" yum install -y nvidia-container-toolkit
    fi
}

# ---- The objects of Kubernetes ----------------------------------------------------------------------

labels() {
    # The labels of one object of the installation, indented for a metadata block.
    label_lines "    " "$1"
}

template_labels() {
    # The same labels on the pod template of a deployment, one level deeper: the deployment's
    # selector finds its pods by them, and refuses the deployment without them.
    label_lines "        " "$1"
}

label_lines() {
    # label_lines INDENT NAME
    printf '%s%s: %s\n' "$1" "$NAME_LABEL" "$2"
    printf '%s%s: %s\n' "$1" "$PART_LABEL" "$PART"
}

gateway_extra_arguments() {
    # What the gateway is started with when the owner has a certificate, and when the second
    # engine is installed; INDENT is the indentation of one item of the list. The engine service
    # is named by its socket and by the work directory, as two options given together: one
    # without the other is refused by the gateway.
    local indent=$1
    if [ -n "$S_TLS_CERT" ]; then
        printf '%s- --tls-certfile\n%s- %s/tls.crt\n' "$indent" "$indent" "$TLS_DIR"
        printf '%s- --tls-keyfile\n%s- %s/tls.key\n' "$indent" "$indent" "$TLS_DIR"
    fi
    if [ -n "$S_ENGINE_IMAGE" ]; then
        printf '%s- %s\n%s- %s\n' "$indent" "$ENGINE_SOCKET_OPTION" "$indent" "$ENGINE_SOCKET"
        printf '%s- %s\n%s- %s\n' "$indent" "$ENGINE_WORK_OPTION" "$indent" "$ENGINE_WORK_DIR"
    fi
}

gateway_command() {
    # The command the gateway runs, as the Compose file gives it: the same arguments the objects
    # of Kubernetes give it, with their values written out.
    printf '%s\n' \
        "      - gateway" \
        "      - serve" \
        "      - --host" \
        "      - 0.0.0.0" \
        "      - --port" \
        "      - \"$S_PORT\"" \
        "      - --max-job-workers" \
        "      - \"$S_MAX_JOB_WORKERS\"" \
        "      - --gpu-worker-slots" \
        "      - \"$S_GPU_WORKER_SLOTS\"" \
        "      - --log-level" \
        "      - \"$S_LOG_LEVEL\""
    gateway_extra_arguments "      "
}

gateway_settings() {
    # The settings the gateway is started with, as the data of its ConfigMap: the gateway takes
    # them as arguments, and the arguments read them from this map.
    printf '  WSIM_GATEWAY_HOST: "0.0.0.0"\n'
    printf '  WSIM_GATEWAY_PORT: "%s"\n' "$S_PORT"
    printf '  WSIM_MAX_JOB_WORKERS: "%s"\n' "$S_MAX_JOB_WORKERS"
    printf '  WSIM_GPU_WORKER_SLOTS: "%s"\n' "$S_GPU_WORKER_SLOTS"
    printf '  WSIM_LOG_LEVEL: "%s"\n' "$S_LOG_LEVEL"
}

config_map_digest() {
    # The digest of the ConfigMap's data, as one word. It is written into the pod template, so
    # that any change of the settings replaces the pod: the gateway reads them when it starts,
    # and would keep the old ones for as long as the pod runs.
    have cksum || fail "找不到 cksum，无法为网关的设置计算摘要" "安装 coreutils 之后重新运行这条命令"
    local sum
    sum=$(gateway_settings | cksum)
    printf '%s' "${sum%% *}"
}

render_kubernetes() {
    # Every object the installation applies but the secrets, which are written apart because they
    # hold what must not be passed around with the rest.
    local gpu_limits="" runtime_class="" comment
    if [ "$VARIANT" = gpu ]; then
        gpu_limits="
              nvidia.com/gpu: \"1\""
        [ "$NVIDIA_RUNTIME_CLASS" -eq 0 ] || runtime_class="
      # The cluster has a runtime class named nvidia, which gives a pod its GPU.
      runtimeClassName: nvidia"
    fi
    case $IMAGES in
        registry) comment="Pulled by the nodes from the registry the settings name." ;;
        pushed)
            comment="Pushed by the installer to the registry the settings name, from the archives of the offline package; pulled by the nodes from it."
            ;;
        archives)
            if import_is_remote; then
                comment="Imported by the installer, through ssh, into the runtime of each node of the cluster."
            else
                comment="Imported by the installer into this machine from the archives the settings name, and by hand into every other node."
            fi
            ;;
        *) comment="Already imported into each node under exactly this name." ;;
    esac

    cat <<EOF
---
# Generated by deploy/install.sh from install.settings: the wireless simulation platform on
# Kubernetes (ADR-0016). The secrets are in the files beside this one.
apiVersion: v1
kind: Namespace
metadata:
  name: $S_NAMESPACE
  labels:
$(labels "$GATEWAY")

---
# The settings the gateway is started with. The gateway takes them as arguments, and the
# arguments read them from this map.
apiVersion: v1
kind: ConfigMap
metadata:
  name: $GATEWAY
  namespace: $S_NAMESPACE
  labels:
$(labels "$GATEWAY")
data:
$(gateway_settings)

---
# The store: every run, every user and the certificate. It is one directory, opened by one
# process, on a volume that one pod alone mounts.
apiVersion: v1
kind: PersistentVolumeClaim
metadata:
  name: $STORE_CLAIM
  namespace: $S_NAMESPACE
  labels:
$(labels "$GATEWAY")
spec:
  accessModes:
    - ReadWriteOnce
  resources:
    requests:
      storage: $S_STORE_SIZE
EOF
    [ -z "$S_STORAGE_CLASS" ] || printf '  storageClassName: %s\n' "$S_STORAGE_CLASS"

    cat <<EOF

---
# The gateway, one replica and only one: the store is one directory that one process opens.
apiVersion: apps/v1
kind: Deployment
metadata:
  name: $GATEWAY
  namespace: $S_NAMESPACE
  labels:
$(labels "$GATEWAY")
spec:
  replicas: 1
  strategy:
    type: Recreate
  selector:
    matchLabels:
      $NAME_LABEL: $GATEWAY
  template:
    metadata:
      labels:
$(template_labels "$GATEWAY")
      annotations:
        # Changed whenever the ConfigMap above is, so that a change of the settings replaces the
        # pod: the gateway reads them when it starts, and would keep the old ones otherwise.
        checksum/config: "$(config_map_digest)"
    spec:
      # The gateway starts, generates its certificate and serves. A pod that is being replaced
      # is given the time to finish the jobs it was running.
      terminationGracePeriodSeconds: 300
      # The gateway talks to no Kubernetes API, so it is given no service account token.
      automountServiceAccountToken: false
      # The image is built for x86_64 servers only. A cluster whose nodes are of more than one
      # architecture must not place the pod on a node of another one, where it cannot start.
      nodeSelector:
        kubernetes.io/arch: amd64$runtime_class
      securityContext:
        # The gateway may not gain a privilege it was not started with.
        runAsNonRoot: true
        runAsUser: 10001
        runAsGroup: 10001
        fsGroup: 10001
        seccompProfile:
          type: RuntimeDefault
      containers:
        - name: gateway
          # $comment
          image: $IMAGE
          imagePullPolicy: IfNotPresent
          args:
            - gateway
            - serve
            - --host
            - "\$(WSIM_GATEWAY_HOST)"
            - --port
            - "\$(WSIM_GATEWAY_PORT)"
            - --max-job-workers
            - "\$(WSIM_MAX_JOB_WORKERS)"
            - --gpu-worker-slots
            - "\$(WSIM_GPU_WORKER_SLOTS)"
            - --log-level
            - "\$(WSIM_LOG_LEVEL)"
EOF
    gateway_extra_arguments "            "
    cat <<EOF
          ports:
            - name: https
              containerPort: $S_PORT
              protocol: TCP
          envFrom:
            - configMapRef:
                name: $GATEWAY
          volumeMounts:
            - name: store
              mountPath: $STORE_DIR
EOF
    if [ -n "$S_TLS_CERT" ]; then
        cat <<EOF
            - name: tls
              mountPath: $TLS_DIR
              readOnly: true
EOF
    fi
    if [ -n "$S_ENGINE_IMAGE" ]; then
        printf '            - name: engine-work\n              mountPath: %s\n' "$ENGINE_WORK_DIR"
    fi
    cat <<EOF
          resources:
            requests:
              memory: 512Mi
              cpu: "1"
            limits:
              memory: 2Gi$gpu_limits
          securityContext:
            allowPrivilegeEscalation: false
            readOnlyRootFilesystem: false
            capabilities:
              drop:
                - ALL
EOF
    render_probes
    cat <<EOF
      volumes:
        - name: store
          persistentVolumeClaim:
            claimName: $STORE_CLAIM
EOF
    if [ -n "$S_TLS_CERT" ]; then
        printf '        - name: tls\n          secret:\n            secretName: %s\n' "$TLS_SECRET"
    fi
    if [ -n "$S_ENGINE_IMAGE" ]; then
        printf '        - name: engine-work\n          persistentVolumeClaim:\n            claimName: %s\n' "$WORK_CLAIM"
    fi
    render_service
    [ -z "$S_ENGINE_IMAGE" ] || render_engine "$comment"
}

probe_command() {
    # One probe of the gateway's container: whether it answers on its port. Its health route
    # wants a signed-in user, so the probe asks only for the first line of an HTTPS answer.
    # probe_command NAME PERIOD TIMEOUT FAILURES REQUEST
    cat <<PROBE
          $1:
            exec:
              command:
                - python
                - -c
                - >-
                  import socket, ssl;
                  context = ssl.create_default_context();
                  context.check_hostname = False;
                  context.verify_mode = ssl.CERT_NONE;
                  connection = context.wrap_socket(socket.create_connection(("127.0.0.1", $S_PORT), timeout=5));
                  connection.sendall(b"$5");
                  raise SystemExit(0 if connection.recv(12).startswith(b"HTTP/") else 1)
            periodSeconds: $2
            timeoutSeconds: $3
            failureThreshold: $4
PROBE
}

render_probes() {
    # The probes of the gateway's container: one while it starts, one while it runs.
    cat <<'NOTE'
          # Whether the gateway has started is whether it answers on its port: its health route
          # wants a signed-in user, so each probe asks for the first line of an HTTPS answer.
          # The startup check takes a moment to open an encrypted connection; on a busy node that
          # can exceed the one second a probe is allowed by default.
NOTE
    probe_command startupProbe 10 5 30 'GET / HTTP/1.0\r\nHost: localhost\r\n\r\n'
    probe_command livenessProbe 30 10 3 'GET / HTTP/1.0\r\n\r\n'
}

render_service() {
    local service_type=$S_CONSOLE ports=""
    [ "$S_CONSOLE" != Ingress ] || service_type=ClusterIP
    if [ "$S_CONSOLE" = NodePort ]; then
        ports="
      # The port on every node of the cluster. The range a cluster allows is usually
      # 30000-32767; the settings name another number when yours differs.
      nodePort: $S_NODE_PORT"
    fi
    cat <<EOF

---
# How the console is reached from outside the cluster. The gateway speaks HTTPS itself, so the
# service passes the connection on and terminates nothing.
apiVersion: v1
kind: Service
metadata:
  name: $GATEWAY
  namespace: $S_NAMESPACE
  labels:
$(labels "$GATEWAY")
spec:
  type: $service_type
  selector:
    $NAME_LABEL: $GATEWAY
  ports:
    - name: https
      port: $S_PORT
      targetPort: $S_PORT$ports
EOF
    [ "$S_CONSOLE" != Ingress ] || render_ingress
}

render_ingress() {
    cat <<EOF

---
# An Ingress that passes the encrypted connection on to the gateway, which holds the certificate:
# its own, or the one the settings name. The annotation is the NGINX Ingress Controller's; a
# controller of another make has its own way of passing a connection through.
apiVersion: networking.k8s.io/v1
kind: Ingress
metadata:
  name: $GATEWAY
  namespace: $S_NAMESPACE
  labels:
$(labels "$GATEWAY")
  annotations:
    nginx.ingress.kubernetes.io/ssl-passthrough: "true"
spec:
EOF
    [ -z "$S_INGRESS_CLASS" ] || printf '  ingressClassName: %s\n' "$S_INGRESS_CLASS"
    cat <<EOF
  rules:
    - host: $S_INGRESS_HOST
      http:
        paths:
          - path: /
            pathType: Prefix
            backend:
              service:
                name: $GATEWAY
                port:
                  name: https
EOF
}

render_engine() {
    # render_engine COMMENT: COMMENT says where the image comes from, as for the gateway.
    local comment=$1
    cat <<EOF

---
# The work directory the engine and the gateway exchange files through. Both pods mount it, so
# it has to be a volume that several nodes can mount at once: the storage class named for it, or
# the cluster's default, must provide such volumes.
apiVersion: v1
kind: PersistentVolumeClaim
metadata:
  name: $WORK_CLAIM
  namespace: $S_NAMESPACE
  labels:
$(labels "$ENGINE")
spec:
  accessModes:
    - ReadWriteMany
  resources:
    requests:
      storage: $S_ENGINE_WORK_SIZE
EOF
    [ -z "$S_ENGINE_WORK_STORAGE_CLASS" ] || printf '  storageClassName: %s\n' "$S_ENGINE_WORK_STORAGE_CLASS"
    cat <<EOF

---
# The containerized ns-3 + 5G-LENA engine as a service of its own (ADR-0016): a deployment
# that is on no network and has no service-account token, shares the work directory with the
# gateway, and is reached by no port. The image's entry point is the engine service when it is
# given the word serve and the work directory by --work-dir; with any other arguments it becomes
# the runner, for one run. The service makes its socket file in that directory, which is where
# the gateway reaches it.
apiVersion: apps/v1
kind: Deployment
metadata:
  name: $ENGINE
  namespace: $S_NAMESPACE
  labels:
$(labels "$ENGINE")
spec:
  replicas: 1
  selector:
    matchLabels:
      $NAME_LABEL: $ENGINE
  template:
    metadata:
      labels:
$(template_labels "$ENGINE")
    spec:
      automountServiceAccountToken: false
      nodeSelector:
        kubernetes.io/arch: amd64
      securityContext:
        # The user the gateway runs as: each reads what the other writes in the work directory.
        runAsNonRoot: true
        runAsUser: 10001
        runAsGroup: 10001
        fsGroup: 10001
        seccompProfile:
          type: RuntimeDefault
      containers:
        - name: engine
          # $comment
          image: $ENGINE_IMAGE
          imagePullPolicy: IfNotPresent
          args:
            - serve
            - --work-dir
            - $ENGINE_WORK_DIR
          volumeMounts:
            - name: engine-work
              mountPath: $ENGINE_WORK_DIR
          resources:
            requests:
              memory: 1Gi
              cpu: "1"
            limits:
              memory: 8Gi
          securityContext:
            allowPrivilegeEscalation: false
            readOnlyRootFilesystem: true
            capabilities:
              drop:
                - ALL
      volumes:
        - name: engine-work
          persistentVolumeClaim:
            claimName: $WORK_CLAIM

---
# The engine is on no network: nothing reaches it and it reaches nothing, not even by name. It
# and the gateway exchange files through the work directory alone.
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata:
  name: $ENGINE
  namespace: $S_NAMESPACE
  labels:
$(labels "$ENGINE")
spec:
  podSelector:
    matchLabels:
      $NAME_LABEL: $ENGINE
  policyTypes:
    - Ingress
    - Egress
EOF
}

render_secrets() {
    # The secrets are written to files of their own that only their owner may read, and are
    # removed once they have been applied.
    local password=$1
    ADMINISTRATOR_FILE=$OUTPUT_DIR/administrator.secret.yaml
    umask 077
    cat >"$ADMINISTRATOR_FILE" <<EOF
---
# The first administrator. The cluster keeps this secret, and every later run of the installer
# reads the password from it. This file holds the password in clear: do not pass it around.
apiVersion: v1
kind: Secret
metadata:
  name: $ADMINISTRATOR_SECRET
  namespace: $S_NAMESPACE
  labels:
$(labels "$GATEWAY")
type: Opaque
data:
  username: $(printf '%s' "$S_ADMIN_USERNAME" | base64 | tr -d '\n')
  password: $(printf '%s' "$password" | base64 | tr -d '\n')
EOF
    if [ -n "$S_TLS_CERT" ]; then
        cat >"$TLS_FILE" <<EOF
---
# The certificate of the owner and its key, which the gateway serves.
apiVersion: v1
kind: Secret
metadata:
  name: $TLS_SECRET
  namespace: $S_NAMESPACE
  labels:
$(labels "$GATEWAY")
type: kubernetes.io/tls
data:
  tls.crt: $(base64 <"$S_TLS_CERT" | tr -d '\n')
  tls.key: $(base64 <"$S_TLS_KEY" | tr -d '\n')
EOF
    fi
    umask 022
}

# ---- The file of Docker Compose ----------------------------------------------------------------------

compose_probe() {
    # The health check of the gateway's service, as the image's own Python answers it.
    cat <<PROBE
    healthcheck:
      test:
        - CMD
        - python
        - -c
        - >-
          import socket, ssl;
          context = ssl.create_default_context();
          context.check_hostname = False;
          context.verify_mode = ssl.CERT_NONE;
          connection = context.wrap_socket(socket.create_connection(("127.0.0.1", $S_PORT), timeout=5));
          connection.sendall(b"GET / HTTP/1.0\r\nHost: localhost\r\n\r\n");
          raise SystemExit(0 if connection.recv(12).startswith(b"HTTP/") else 1)
      interval: 30s
      timeout: 10s
      retries: 3
      start_period: 30s
PROBE
}

render_compose() {
    # The same installation for a server without Kubernetes: the same image, started the same
    # way, from the same settings. Nothing in the file is built.
    local tls_volumes="" engine_mounts="" engine_service="" engine_dependency="" engine_volume=""
    local gpu=""
    if [ -n "$S_TLS_CERT" ]; then
        tls_volumes="
      - $S_TLS_CERT:$TLS_DIR/tls.crt:ro
      - $S_TLS_KEY:$TLS_DIR/tls.key:ro"
    fi
    if [ -n "$S_ENGINE_IMAGE" ]; then
        engine_mounts="
      - wsim-engine-work:$ENGINE_WORK_DIR"
        engine_dependency="
    # The gateway starts after the engine service. A new work volume takes the ownership of the
    # directory it is mounted over, and it is the engine's image that has the work directory as
    # the engine user's own: started first, the engine's container makes the volume writable for
    # that user, which is the gateway's as well.
    depends_on:
      engine:
        condition: service_started
        required: false
"
        engine_service="
  engine:
    # The containerized ns-3 + 5G-LENA engine as a service of its own (ADR-0016): on no network,
    # publishing no port, exchanging files with the gateway through the work directory that both
    # mount at the same path. The image's entry point is the engine service when it is given
    # \`serve --work-dir <directory>\`; the service's socket file, where the gateway reaches it,
    # is in that directory.
    image: $ENGINE_IMAGE
    container_name: $ENGINE
    restart: unless-stopped
    network_mode: none
    command:
      - serve
      - --work-dir
      - $ENGINE_WORK_DIR
    # The user the gateway runs as, so that each reads what the other writes in the work directory.
    user: \"10001:10001\"
    volumes:
      - wsim-engine-work:$ENGINE_WORK_DIR
    # The service writes only into the work directory: it may not change anything else of its
    # own container, may not gain a privilege it was not started with, and has no capability at
    # all.
    read_only: true
    cap_drop:
      - ALL
    security_opt:
      - no-new-privileges:true
    healthcheck:
      # Whether the engine service answers on its socket. It is asked what it is, which starts
      # no run.
      test:
        - CMD
        - python3
        - -I
        - -c
        - >-
          import socket;
          connection = socket.socket(socket.AF_UNIX);
          connection.settimeout(5);
          connection.connect(\"$ENGINE_SOCKET\");
          connection.sendall(b'{\"ping\": 1}\\n');
          raise SystemExit(0 if b'\"ok\":true' in connection.recv(4096) else 1)
      interval: 30s
      timeout: 10s
      retries: 3
      start_period: 10s
"
        engine_volume="
  wsim-engine-work:
    name: wsim-engine-work"
    fi
    if [ "$VARIANT" = gpu ]; then
        gpu="
    # The GPU the gateway is given: one NVIDIA GPU, which needs the NVIDIA container toolkit.
    deploy:
      resources:
        reservations:
          devices:
            - driver: nvidia
              count: 1
              capabilities:
                - gpu
"
    fi
    cat <<EOF
# Generated by deploy/install.sh from install.settings: the wireless simulation platform on one
# server with Docker Compose (ADR-0016), for a server without Kubernetes. It runs the same image
# the objects of Kubernetes run, started the same way; nothing in this file is built.
name: $PART

services:
  gateway:
    image: $IMAGE
    container_name: $GATEWAY
    restart: unless-stopped
    # The gateway speaks HTTPS only. The port a browser opens is the server's, and the same
    # number is used inside the container.
    ports:
      - "$S_PORT:$S_PORT"
    command:
EOF
    gateway_command
    cat <<EOF
    volumes:
      - wsim-store:$STORE_DIR$engine_mounts$tls_volumes
EOF
    compose_probe
    cat <<EOF
    # The gateway's process may not gain a privilege it was not started with.
    security_opt:
      - no-new-privileges:true
$gpu$engine_dependency$engine_service
volumes:
  # Every run, every user and the certificate: losing it loses the platform's records. The
  # volumes are named apart from the project, so that the copy of the store finds the store by
  # its name, and a deployment made by hand before keeps its data.
  wsim-store:
    name: wsim-store$engine_volume
EOF
}

# ---- The installation record -------------------------------------------------------------------------

record_value() {
    # record_value KEY: one value of the installation record, or nothing.
    local line
    while IFS= read -r line; do
        case $line in
            "$1="*) printf '%s' "${line#"$1="}"; return 0 ;;
        esac
    done < "$RECORD"
    return 1
}

write_record() {
    # What was installed and what the precheck found about the machine and the cluster, for the
    # runs that follow to read (ADR-0016). It is written to the standard output.
    local installed=$1 plugin=unknown toolkit=unknown
    if [ "$GPU_NODES" -gt 0 ] && [ -z "$PLUGIN_PROBLEM" ]; then plugin=running; fi
    if [ -n "$PLUGIN_PROBLEM" ]; then plugin=missing; fi
    if [ -n "$TOOLKIT_PROBLEM" ]; then toolkit=missing-on-this-machine; fi
    {
        printf '%s=%s\n' \
            INSTALLER install.sh \
            INSTALLED "$installed" \
            INSTALLED_AT "$(now)" \
            TARGET "$TARGET" \
            NAMESPACE "$S_NAMESPACE" \
            VARIANT "$VARIANT" \
            IMAGE "$IMAGE" \
            PREVIOUS_IMAGE "$PREVIOUS_IMAGE" \
            PREVIOUS_ENGINE_IMAGE "$PREVIOUS_ENGINE_IMAGE" \
            UPGRADE_COPY "$UPGRADE_COPY" \
            ROLLBACK_COPY "$ROLLBACK_COPY" \
            IMAGES "$IMAGES" \
            REGISTRY "$S_REGISTRY" \
            IMAGE_ARCHIVES "$S_IMAGE_ARCHIVES" \
            ENGINE_IMAGE "$ENGINE_IMAGE" \
            PORT "$S_PORT" \
            CONSOLE "$S_CONSOLE" \
            CONSOLE_ADDRESS "$CONSOLE_ADDRESS" \
            DRIVER_VERSION "$DRIVER_VERSION" \
            HOST_GPUS "$HOST_GPUS" \
            GPU_NODES "$GPU_NODES" \
            DEVICE_PLUGIN "$plugin" \
            NVIDIA_CONTAINER_TOOLKIT "$toolkit" \
            STORAGE_CLASS "$S_STORAGE_CLASS" \
            CLUSTER_VERSION "$CLUSTER_VERSION" \
            ADMINISTRATOR "$S_ADMIN_USERNAME"
        printf 'ENGINE_IMAGE_DIGEST=%s\n' "${S_ENGINE_IMAGE##*@}"
    }
}

# ---- Applying, and waiting for the gateway -------------------------------------------------------------

#: The files of the installation, under the output directory; set once the options are read.
KUBECTL_FILE=
COMPOSE_FILE=
RECORD=
ADMINISTRATOR_FILE=
TLS_FILE=
SECRETS_APPLIED=0
EXEC=()
EXEC_NOINPUT=()
PASSWORD=
PASSWORD_SOURCE=
#: Cleared when the installer finds that it has no password of the administrator, so that nothing
#: signs in as the administrator with one that is not its.
ADMINISTRATOR_PASSWORD_KNOWN=1
UPGRADE=0
PODS_OUTPUT=
#: The copy made before an upgrade, which a rollback writes back, and the copy a rollback made of
#: the store the newer version wrote. Both empty when there is none.
UPGRADE_COPY=
ROLLBACK_COPY=
#: The engine's image before an upgrade, which a rollback starts again; empty when there is none.
PREVIOUS_ENGINE_IMAGE=

set_paths() {
    KUBECTL_FILE=$OUTPUT_DIR/kubernetes.yaml
    COMPOSE_FILE=$OUTPUT_DIR/compose.yaml
    RECORD=$OUTPUT_DIR/install.record
    ADMINISTRATOR_FILE=$OUTPUT_DIR/administrator.secret.yaml
    TLS_FILE=$OUTPUT_DIR/certificate.secret.yaml
}

remove_secrets() {
    # The files that hold the password and the key are not left behind once they were applied.
    [ "$SECRETS_APPLIED" -eq 1 ] || return 0
    [ -z "$ADMINISTRATOR_FILE" ] || rm -f "$ADMINISTRATOR_FILE"
    [ -z "$TLS_FILE" ] || rm -f "$TLS_FILE"
}

trap remove_secrets EXIT

render_everything() {
    phase "写出配置文件"
    choose_password
    render_kubernetes >"$KUBECTL_FILE"
    render_secrets "$PASSWORD"
    render_compose >"$COMPOSE_FILE"
    say "Kubernetes 的对象：$KUBECTL_FILE"
    if [ "$DRY_RUN" -eq 1 ]; then
        say "管理员的密钥（里面有口令，只在本机可读）：$ADMINISTRATOR_FILE"
        [ -z "$S_TLS_CERT" ] || say "证书的密钥（里面有私钥）：$TLS_FILE"
    fi
    say "Docker Compose 的配置：$COMPOSE_FILE"
}

choose_password() {
    # The password of the first administrator: the one the cluster already keeps, else the one
    # the owner gave in the environment, else one made here and shown once, when it is used.
    PASSWORD=${WSIM_ADMIN_PASSWORD-}
    PASSWORD_SOURCE=environment
    if [ "$TARGET" = kubernetes ]; then
        run kubectl -n "$S_NAMESPACE" get secret "$ADMINISTRATOR_SECRET" -o 'jsonpath={.data.password}'
        if [ "$STATUS" -eq 0 ] && [ -n "$OUTPUT" ]; then
            PASSWORD=$(printf '%s' "$OUTPUT" | base64 --decode)
            PASSWORD_SOURCE=secret
            return 0
        fi
    fi
    if [ -z "$PASSWORD" ]; then
        PASSWORD=$(generate_password)
        PASSWORD_SOURCE=generated
    fi
    case $PASSWORD in
        *$'\n'*) settings_error "环境变量 $PASSWORD_ENV 里的口令不能有换行" "把口令写成一行" ;;
    esac
    # Characters, not bytes: a character of several bytes leaves one byte outside this range.
    local stripped
    stripped=$(printf '%s' "$PASSWORD" | tr -d '\200-\277')
    if [ ${#stripped} -lt 8 ]; then
        settings_error "环境变量 $PASSWORD_ENV 里的口令太短（不到 8 个字符）" "口令至少要有 8 个字符"
    fi
}

generate_password() {
    # 24 hexadecimal characters from the system's own source of randomness: 96 bits.
    local random
    random=$(od -An -N12 -tx1 /dev/urandom | tr -d ' \n') || random=
    if [ ${#random} -ne 24 ]; then
        fail "无法生成管理员口令（读不到 /dev/urandom，或者找不到 od 和 tr）" \
            "把口令写进环境变量 $PASSWORD_ENV 之后重新运行"
    fi
    printf '%s' "$random"
}

#: The command by which an archive is imported into this machine's container runtime, chosen by
#: import_tool; empty when there is none.
IMPORT=()

import_tool() {
    # The command that imports an image archive into the container runtime of this machine: ctr
    # where the target is a cluster and the tool is here (it imports into the namespace kubelet
    # reads), else the loader of Docker where its daemon answers, else ctr again. Nothing is built
    # and nothing is pulled.
    IMPORT=()
    if [ "$TARGET" = kubernetes ] && have ctr; then
        IMPORT=(ctr -n k8s.io images import)
    elif [ "$DOCKER_ANSWERS" -eq 1 ]; then
        IMPORT=(docker load -i)
    elif have ctr; then
        IMPORT=(ctr -n k8s.io images import)
    else
        return 1
    fi
}

import_images() {
    # The images of the archives are brought in before anything is applied, as the settings
    # say (Q41): pushed to the registry the cluster reaches, imported into the runtime of each
    # node of the cluster through ssh, or imported into this machine's runtime alone. Nothing is
    # built and nothing is pulled.
    [ -n "$S_IMAGE_ARCHIVES" ] || return 0
    if [ "$IMAGES" = pushed ]; then
        push_images
    elif import_is_remote; then
        import_images_into_the_nodes
    else
        import_images_here
    fi
}

import_is_remote() {
    # Whether the images are imported into the runtime of each node of the cluster through ssh:
    # so when the settings name the user and the installation is on the cluster.
    [ "$IMAGES" = archives ] && [ -n "$S_NODE_SSH_USER" ] && [ "$TARGET" = kubernetes ]
}

#: The archives the settings name, in the order the shell lists them.
ARCHIVES=()

list_archives() {
    local archive
    ARCHIVES=()
    for archive in "$S_IMAGE_ARCHIVES"/*.tar "$S_IMAGE_ARCHIVES"/*.tar.gz "$S_IMAGE_ARCHIVES"/*.tgz; do
        [ -f "$archive" ] || continue
        ARCHIVES+=("$archive")
    done
}

# ---- The record of the images in an offline package ------------------------------------------------------
#
# The package deploy/make-offline-package.sh makes holds a record of its images, images.txt in
# the directory of the archives: a line an image, with its name, its digest (the ID Docker gives
# it), its file and the sha256 of that file. The installer holds the files and the settings
# against it before it imports anything.

RECORD_NAME=()
RECORD_DIGEST=()
RECORD_FILE=()
RECORD_SUM=()
#: The entry of the record last looked for, and -1 when there is none.
FOUND=

image_without_digest() { printf '%s' "${1%%@*}"; }

read_the_record() {
    # What the package records of its images, when the directory of the archives has the record;
    # without one it is a directory of archives the owner made, and 1 is returned.
    local name digest file sum rest
    RECORD_NAME=()
    RECORD_DIGEST=()
    RECORD_FILE=()
    RECORD_SUM=()
    RECORD_PATH=$S_IMAGE_ARCHIVES/images.txt
    [ -f "$RECORD_PATH" ] || return 1
    while read -r name digest file sum rest; do
        case $name in
            ""|\#*) continue ;;
        esac
        if [ -n "$rest" ] || ! [[ $digest =~ ^sha256:[0-9a-f]{64}$ ]] || ! [[ $sum =~ ^[0-9a-f]{64}$ ]] || [[ $file = */* ]]; then
            fail "离线包的镜像清单 $RECORD_PATH 里有一行不是“镜像名 摘要 镜像文件 文件的 sha256”四个字段：$name ${digest:-} ${file:-} ${sum:-}" \
                "用 deploy/make-offline-package.sh 重新制作离线包；自己导出的镜像文件请放在没有 images.txt 的目录里"
        fi
        RECORD_NAME+=("$name")
        RECORD_DIGEST+=("$digest")
        RECORD_FILE+=("$file")
        RECORD_SUM+=("$sum")
    done < "$RECORD_PATH"
    [ "${#RECORD_NAME[@]}" -gt 0 ]
}

recorded_by_file() {
    # recorded_by_file FILE: whether the record has an entry whose file is FILE; FOUND is its
    # entry.
    local index
    FOUND=-1
    [ "${#RECORD_FILE[@]}" -gt 0 ] || return 1
    for index in "${!RECORD_FILE[@]}"; do
        [ "${RECORD_FILE[$index]}" != "$1" ] || FOUND=$index
    done
    [ "$FOUND" -ge 0 ]
}

recorded_by_name() {
    # recorded_by_name NAME: whether the record has an entry for the image NAME, their names
    # compared without a digest; FOUND is its entry.
    local index
    FOUND=-1
    [ "${#RECORD_NAME[@]}" -gt 0 ] || return 1
    for index in "${!RECORD_NAME[@]}"; do
        [ "$(image_without_digest "${RECORD_NAME[$index]}")" != "$(image_without_digest "$1")" ] || FOUND=$index
    done
    [ "$FOUND" -ge 0 ]
}

verify_the_package() {
    # What the package records against what the directory holds and what this installation uses:
    # an image file that is not recorded, one that is not as it was recorded, an image the
    # settings name that the package does not hold. Nothing is imported from a package that fails.
    local archive index name sum
    if ! read_the_record; then
        [ "$IMAGES" != pushed ] || problem \
            "设置文件里写了 REGISTRY 和 IMAGE_ARCHIVES，但 $S_IMAGE_ARCHIVES 里没有离线包的镜像清单（images.txt）：安装程序不知道每个镜像文件是哪个镜像，无法推送" \
            "用 deploy/make-offline-package.sh 制作离线包，把 IMAGE_ARCHIVES 指向解开后离线包里的 images 目录"
        return 0
    fi
    say "离线包的镜像清单：$RECORD_PATH（${#RECORD_NAME[@]} 个镜像）"
    list_archives
    for archive in "${ARCHIVES[@]}"; do
        recorded_by_file "${archive##*/}" || problem "镜像文件 $archive 不在离线包的镜像清单里" \
            "用 deploy/make-offline-package.sh 重新制作离线包；自己导出的镜像文件请放在没有 images.txt 的目录里"
    done
    for index in "${!RECORD_FILE[@]}"; do
        [ -f "$S_IMAGE_ARCHIVES/${RECORD_FILE[$index]}" ] || problem \
            "离线包的镜像清单记录的镜像文件 $S_IMAGE_ARCHIVES/${RECORD_FILE[$index]} 不在目录里" \
            "把离线包完整地拷到这台服务器上再解开，然后重新运行；或者重新制作离线包"
    done
    name=$S_IMAGE_CPU
    [ "$VARIANT" != gpu ] || name=$S_IMAGE_GPU
    for name in "$name" "$S_ENGINE_IMAGE"; do
        [ -n "$name" ] || continue
        recorded_by_name "$name" || problem "离线包里没有这次安装要用的镜像 $(image_without_digest "$name")" \
            "把缺少的镜像放进离线包（用 deploy/make-offline-package.sh 制作时用 --image 写明它）；或者把 IMAGE_ARCHIVES 指向存放它的目录"
    done
    have sha256sum || fail "找不到 sha256sum，无法核对离线包里的镜像文件" "安装 coreutils 之后重新运行这条命令"
    for index in "${!RECORD_FILE[@]}"; do
        archive=$S_IMAGE_ARCHIVES/${RECORD_FILE[$index]}
        [ -f "$archive" ] || continue
        sum=$(sha256sum "$archive") || problem "无法读取镜像文件 $archive" \
            "确认它可以读取之后重新运行；或者把离线包重新拷到这台服务器上再解开"
        sum=${sum%% *}
        [ "$sum" = "${RECORD_SUM[$index]}" ] || problem \
            "镜像文件 $archive 与离线包记录的不一致：文件的 sha256 是 $sum，记录的是 ${RECORD_SUM[$index]}" \
            "离线包在拷贝或者解压时损坏了。把它重新拷到这台服务器上再解开，然后重新运行"
    done
}

import_images_here() {
    # The archives the settings name, imported into the container runtime of this machine. The
    # installer reaches this machine alone: the owner is told what to run on every other node of
    # the cluster, or to name the user by which it reaches them.
    local archive next
    phase "导入镜像"
    next="确认镜像文件可以读取（.tar、.tar.gz 或 .tgz），这台机器上的容器运行时可以导入它之后，重新运行这条命令"
    import_tool
    list_archives
    for archive in "${ARCHIVES[@]}"; do
        checked "$next" "${IMPORT[@]}" "$archive"
        say "$OUTPUT"
        say "已经导入：$archive"
        if recorded_by_file "${archive##*/}" && [ "${IMPORT[0]}" = docker ]; then
            # Docker names what it loaded by its ID: it is held against what the package records.
            run docker image inspect --format '{{.Id}}' "${RECORD_NAME[$FOUND]}"
            if [ "$STATUS" -ne 0 ] || [ "$OUTPUT" != "${RECORD_DIGEST[$FOUND]}" ]; then
                fail "导入的镜像 ${RECORD_NAME[$FOUND]} 与离线包记录的摘要不一致：导入后 Docker 给出的是“$OUTPUT”，记录的是 ${RECORD_DIGEST[$FOUND]}" \
                    "镜像文件 $archive 不是离线包记录的那一个。把离线包重新拷到这台服务器上再解开，然后重新运行"
            fi
            say "镜像 ${RECORD_NAME[$FOUND]} 的摘要与离线包记录的一致：${RECORD_DIGEST[$FOUND]}"
        fi
    done
    if [ "$TARGET" = kubernetes ]; then
        say "镜像已经导入这台机器的容器运行时。集群的每一个节点都要有这些镜像：请在其他每一个节点上，对每个镜像文件运行同样的导入命令：${IMPORT[*]} <镜像文件>"
        say "或者在设置文件里写 NODE_SSH_USER=<用户名>，重新运行这条命令，由安装程序通过 ssh 把镜像导入每一个节点。"
    else
        say "镜像已经导入这台服务器的 Docker。"
    fi
}

#: How the installer asks the cluster for its nodes when it imports the images into each of
#: them: the name, the address, the architecture, whether Ready, and the runtime, one line a node.
NODES_PATH='{range .items[*]}{.metadata.name}{"|"}{.status.addresses[?(@.type=="InternalIP")].address}{"|"}{.status.nodeInfo.architecture}{"|"}{.status.conditions[?(@.type=="Ready")].status}{"|"}{.status.nodeInfo.containerRuntimeVersion}{"\n"}{end}'
#: The nodes the images are imported into, as "name|address|runtime".
NODES=()

node_import_command() {
    # node_import_command RUNTIME: the command that imports an image archive from its standard
    # input into the runtime of a node, as the cluster names that runtime.
    case $1 in
        docker:*) printf 'docker load' ;;
        *) printf 'ctr -n k8s.io images import -' ;;
    esac
}

import_images_into_the_nodes() {
    # The archives the settings name, imported into the runtime of each node of the cluster:
    # each file is given over ssh to the command that imports it on the node. ssh is never asked
    # for a password (the image file is what the node reads), so a node that cannot be reached
    # without one is named. The nodes the platform's pods can run on are the ones imported into.
    local name address architecture ready runtime line command archive count=0 skipped=""
    phase "导入镜像"
    run kubectl get nodes -o "jsonpath=$NODES_PATH" --request-timeout=10s
    [ "$STATUS" -eq 0 ] || fail "无法列出集群的节点，镜像不能导入它们（$(said)）" \
        "确认 kubectl 能访问集群之后重新运行这条命令；或者把 NODE_SSH_USER 留空，在每个节点上手工导入"
    NODES=()
    while IFS='|' read -r name address architecture ready runtime; do
        [ -n "$name" ] || continue
        if [ "$ready" != True ] || [ "$architecture" != amd64 ]; then
            skipped="${skipped:+$skipped、}$name"
            continue
        fi
        [ -n "$address" ] || address=$name
        NODES+=("$name|$address|$runtime")
    done <<< "$OUTPUT"
    [ "${#NODES[@]}" -gt 0 ] || fail "集群里没有可以导入镜像的节点：平台所在的节点必须是 amd64 架构，并且已经就绪（跳过的节点：${skipped:-无}）" \
        "确认集群的节点已经就绪（kubectl get nodes）之后重新运行这条命令"
    [ -z "$skipped" ] || say "跳过这些节点，不导入镜像（不是 amd64 架构，或者没有就绪）：$skipped"
    list_archives
    for line in "${NODES[@]}"; do
        IFS='|' read -r name address runtime <<< "$line"
        say "节点 $name（$address，$runtime）：导入 ${#ARCHIVES[@]} 个镜像文件"
        for archive in "${ARCHIVES[@]}"; do
            command=$(node_import_command "$runtime")
            OUTPUT=$(ssh -o BatchMode=yes -T "$S_NODE_SSH_USER@$address" "$command" <"$archive" 2>&1)
            STATUS=$?
            [ "$STATUS" -eq 0 ] || fail "无法把镜像文件 ${archive##*/} 导入节点 $name（$address）：ssh 以退出码 $STATUS 结束，$(said)" \
                "确认可以从这台机器用 ssh 以 $S_NODE_SSH_USER 登录这个节点（先手工运行一次 ssh $S_NODE_SSH_USER@$address，让节点的主机密钥被记录），并且节点上有 ctr（containerd 的节点）或者 docker（Docker 的节点）。也可以把 NODE_SSH_USER 留空，在每个节点上手工导入"
            if [ -n "$OUTPUT" ]; then
                say "  ${archive##*/}：$(said)"
            else
                say "  ${archive##*/}：已经导入"
            fi
        done
        count=$((count + 1))
    done
    say "镜像已经导入 $count 个节点的容器运行时。"
}

push_images() {
    # The archives of the package, pushed to the registry the cluster reaches: each is loaded
    # into this machine's Docker, which gives it the name under the registry and pushes it. The
    # nodes then fetch the images from the registry themselves: none of them is imported into.
    local index archive name target next
    phase "推送镜像"
    next="确认这台机器可以把镜像推送到 $S_REGISTRY 之后重新运行这条命令：仓库要求登录时，先用 docker login 登录；用 HTTP（不带证书）的仓库，要先写进 Docker 的 insecure-registries 配置"
    # The push is Docker's, whatever else is here: ctr, which imports into a node's runtime, does
    # not stand in for it, and does not keep Docker from making it.
    [ "$DOCKER_ANSWERS" -eq 1 ] || fail \
        "推送镜像需要这台机器上的 Docker，而它的守护进程没有应答" \
        "在这台机器上启动 Docker，并确认当前用户可以使用它；或者把 REGISTRY 留空，改为把镜像导入各个节点"
    for index in "${!RECORD_FILE[@]}"; do
        archive=$S_IMAGE_ARCHIVES/${RECORD_FILE[$index]}
        name=${RECORD_NAME[$index]}
        checked "$next" docker load -i "$archive"
        say "$OUTPUT"
        run docker image inspect --format '{{.Id}}' "$name"
        if [ "$STATUS" -ne 0 ] || [ "$OUTPUT" != "${RECORD_DIGEST[$index]}" ]; then
            fail "装进这台机器 Docker 的镜像 $name 与离线包记录的摘要不一致：Docker 给出的是“$OUTPUT”，记录的是 ${RECORD_DIGEST[$index]}" \
                "镜像文件 $archive 不是离线包记录的那一个。把离线包重新拷到这台服务器上再解开，然后重新运行"
        fi
        target=$S_REGISTRY/$(image_without_digest "$name")
        checked "$next" docker tag "$name" "$target"
        checked "$next" docker push "$target"
        say "$OUTPUT"
        say "已经推送：$target"
    done
    say "离线包里的 ${#RECORD_FILE[@]} 个镜像已经推送到镜像仓库 $S_REGISTRY，集群的节点从它获取镜像。"
}

apply_and_start() {
    phase "应用配置并启动"
    if [ "$TARGET" = kubernetes ]; then
        # From here on the cluster is changed, so the files that hold the password and the key
        # are removed when this run ends, whichever way it ends.
        SECRETS_APPLIED=1
        checked "确认 kubectl 能访问集群、当前用户有权在命名空间 $S_NAMESPACE 里创建对象之后重新运行；上面一行写了被拒绝的原因" \
            kubectl apply -f "$KUBECTL_FILE"
        checked "确认当前用户有权在命名空间 $S_NAMESPACE 里创建密钥之后重新运行" \
            kubectl apply -f "$ADMINISTRATOR_FILE"
        if [ -n "$S_TLS_CERT" ]; then
            checked "确认证书文件和私钥文件可以读取之后重新运行" kubectl apply -f "$TLS_FILE"
        fi
        say "$OUTPUT"
        remove_secrets
        say "已经向集群应用了配置。保存口令和私钥的文件已经删除。"
    else
        if [ "$IMAGES" = registry ]; then
            checked "确认这台服务器能访问镜像仓库 $S_REGISTRY 之后重新运行" \
                docker compose -f "$COMPOSE_FILE" pull
        fi
        # From here on this machine is changed, so the file that holds the password is removed
        # when this run ends, whichever way it ends. Compose never reads it.
        SECRETS_APPLIED=1
        checked "看 Docker 的输出：缺少镜像时，把镜像导入这台服务器（名字与设置文件里的完全一致），或者在设置文件里写 REGISTRY；用不了 GPU 时，确认装了 NVIDIA 容器工具包，或者写 VARIANT=cpu。然后重新运行" \
            docker compose -f "$COMPOSE_FILE" up -d --wait
        say "$OUTPUT"
    fi
}

next_step_for_the_pod() {
    # What to do, from what the pods of the gateway look like when it did not start.
    case $PODS_OUTPUT in
        *ImagePullBackOff*|*ErrImagePull*)
            printf '%s' "网关的镜像 $IMAGE 不在节点上，或者拉取失败。把镜像导入每一个节点（名字与上面的完全一致），或者在设置文件里写 REGISTRY，指向集群能访问的镜像仓库；也可以运行 kubectl -n $S_NAMESPACE describe pod <Pod 的名字> 看原因。然后重新运行"
            ;;
        *CrashLoopBackOff*)
            printf '%s' "网关启动之后又退出了。运行 kubectl -n $S_NAMESPACE logs deployment/$GATEWAY 看原因。日志说数据目录由更新的版本写过（STORE_WRITTEN_BY_NEWER_VERSION）时，这个镜像不打开新版本写过的数据目录：把镜像升级到那个版本或者更新的版本；或者运行 bash install.sh rollback 回退（它会先复制数据目录）；或者用 bash install.sh restore 写回由这个版本或者更早的版本写过的副本"
            ;;
        *Pending*)
            if [ "$VARIANT" = gpu ]; then
                printf '%s' "带 GPU 依赖的镜像在等一个提供 GPU 的节点。确认 NVIDIA 设备插件在每个 GPU 节点上运行（见预检报告），或者不用 GPU 时在设置文件里写 VARIANT=cpu。然后重新运行"
            else
                printf '%s' "网关的 Pod 没有被安排到节点上。运行 kubectl -n $S_NAMESPACE describe pod <Pod 的名字> 看原因（常见的是数据卷没有绑定）。排除之后重新运行"
            fi
            ;;
        *)
            printf '%s' "运行 kubectl -n $S_NAMESPACE describe pod <Pod 的名字> 和 kubectl -n $S_NAMESPACE logs deployment/$GATEWAY 看原因；常见的原因是数据卷没有绑定，或者以普通用户运行时文件没有权限。排除之后重新运行"
            ;;
    esac
}

newer_store_refusal() {
    # newer_store_refusal: what to do when the gateway's log says it refused the store because a
    # newer version wrote it, and nothing otherwise. After a copy is written back, this is the one
    # reason a gateway does not start that its log names outright, so it is said in place of the
    # list of everything it might have been.
    local written="一个更新的版本"
    if [ "$TARGET" = kubernetes ]; then
        run kubectl -n "$S_NAMESPACE" logs "deployment/$GATEWAY" --tail=50
    else
        run docker compose -f "$COMPOSE_FILE" logs --tail=50 gateway
    fi
    [[ $OUTPUT == *STORE_WRITTEN_BY_NEWER_VERSION* ]] || return 1
    if [[ $OUTPUT =~ written\ by\ wsim\ ([^,\ ]+) ]]; then
        written="wsim ${BASH_REMATCH[1]}"
    fi
    printf '%s' "网关没有打开数据目录：数据目录是由更新的版本（$written）写过的，现在安装的版本不打开它，以免损坏那个版本写下的记录。用 bash install.sh restore 写回一份由现在安装的版本或者更早的版本写过的副本；或者把平台升级到 $written 或者更新的版本：在设置文件里写下新版本的镜像名，再运行 bash install.sh upgrade"
}

confirm_running() {
    # Whether the gateway started: the cluster says so of its deployment, Compose of its service.
    phase "等待网关启动"
    if [ "$TARGET" != kubernetes ]; then
        return 0
    fi
    run kubectl -n "$S_NAMESPACE" rollout status "deployment/$GATEWAY" --timeout="${ROLLOUT_TIMEOUT}s"
    if [ "$STATUS" -ne 0 ]; then
        local seen next refusal
        seen=$(said)
        run kubectl -n "$S_NAMESPACE" get pods -l "$NAME_LABEL=$GATEWAY"
        PODS_OUTPUT=$OUTPUT
        [ -z "$PODS_OUTPUT" ] || say "$PODS_OUTPUT"
        next=$(next_step_for_the_pod)
        if refusal=$(newer_store_refusal); then next=$refusal; fi
        fail "网关在 $ROLLOUT_TIMEOUT 秒内没有启动起来（$seen）" "$next"
    fi
    say "$OUTPUT"
    # The engine that is installed, by the settings of this run or by the record of the
    # installation (a selfcheck reads it there).
    if [ -n "$ENGINE_IMAGE" ]; then
        checked "引擎的 Pod 没有启动时，运行 kubectl -n $S_NAMESPACE describe pod <Pod 的名字> 看原因；引擎的工作目录需要一个能提供 ReadWriteMany 卷的存储类别（设置文件里的 ENGINE_WORK_STORAGE_CLASS）。排除之后重新运行" \
            kubectl -n "$S_NAMESPACE" rollout status "deployment/$ENGINE" --timeout=300s
    fi
}

# ---- The first administrator, the bundles, and the GPU ------------------------------------------------

# The two programs the installer runs in the gateway's container, read here without cat: the
# command may not be on a machine's PATH.
IFS= read -r -d '' REGISTER_PRESETS <<'PROGRAM' || true
# registers the Scenario Preset bundles the image ships with
# on the gateway that runs beside this program.
import pathlib
import ssl
import sys

import httpx

from wsim.compiler import load_preset_file

base, authority, username, directory = sys.argv[1:5]
password = sys.stdin.readline().rstrip("\n")
# The gateway is reached at 127.0.0.1, which is in no certificate of the owner's: the
# certificate is trusted for what it is, not for the name it was given. What is mounted is the
# trust anchor itself. It is the certificate of the owner's, which an authority signed whose own
# certificate is not mounted; or a file that holds the authority's certificate too; or the one
# the gateway made for itself. So the context is made here with the one flag that lets a
# certificate stand as its own anchor, and takes no default of a Python version for granted:
# the flag is set whether or not the version sets it, and the strict checks some versions turn
# on, which ask the authority's certificate for more than the owner mounted, stay off.
context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
context.check_hostname = False
context.load_verify_locations(cafile=authority)
context.verify_flags |= ssl.VERIFY_X509_PARTIAL_CHAIN
bundles = sorted(
    path for path in pathlib.Path(directory).iterdir() if path.suffix in {".yaml", ".yml", ".json"}
)
changed = {"X-CSRF-Token": "install.sh"}
with httpx.Client(base_url=base, verify=context, timeout=120) as gateway:
    signed_in = gateway.post(
        "/api/v1/auth/sign-in", json={"username": username, "password": password}
    )
    signed_in.raise_for_status()
    try:
        for bundle in bundles:
            answered = gateway.post(
                "/api/v1/presets",
                json={"preset": load_preset_file(bundle).model_dump(mode="json")},
                headers=changed,
            )
            answered.raise_for_status()
            print(f"registered {bundle.name}")
    finally:
        gateway.post("/api/v1/auth/sign-out", headers=changed)
PROGRAM

IFS= read -r -d '' CONFIRM_GPU <<'PROGRAM' || true
# confirms the GPU and Sionna RT can be used in the gateway
# wherever the variant with the GPU stack is installed (ADR-0016).
import sys

import sionna.rt
import torch

available = torch.cuda.is_available()
name = torch.cuda.get_device_name(0) if available else "none"
print(f"torch {torch.__version__}, cuda {torch.version.cuda}, gpu {name}, sionna.rt imported")
sys.exit(0 if available else 1)
PROGRAM

IFS= read -r -d '' CONFIRM_STORE <<'PROGRAM' || true
# confirms the gateway answers and the store opens, in the gateway's container.
import pathlib
import socket
import ssl
import sqlite3
import sys

from wsim.store.version import version_that_wrote

port, directory = int(sys.argv[1]), pathlib.Path(sys.argv[2])
# The gateway is asked where its own probe asks it. Its health route wants a signed-in user, so
# what is looked for is an answer, whatever its status: a gateway that refuses a request is a
# gateway that answers.
context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
context.check_hostname = False
context.verify_mode = ssl.CERT_NONE
try:
    connection = context.wrap_socket(socket.create_connection(("127.0.0.1", port), timeout=10))
    connection.sendall(b"GET /api/v1/health HTTP/1.0\r\nHost: localhost\r\n\r\n")
    status_line = connection.recv(1024).split(b"\r\n")[0].decode("ascii", "replace")
    connection.close()
except OSError as error:
    print(f"gateway: no answer ({error})")
    sys.exit(1)
if not status_line.startswith("HTTP/"):
    print(f"gateway: answered {status_line!r}, which is not HTTP")
    sys.exit(1)
status = status_line.split(" ")[1] if len(status_line.split(" ")) > 1 else "?"
# The store's database is opened read-only, beside the gateway that has it open: nothing here
# writes to it. The mark beside it says which version wrote the store.
try:
    database = sqlite3.connect(f"file:{directory / 'authority.sqlite3'}?mode=ro", uri=True)
    jobs = database.execute("SELECT COUNT(*) FROM jobs").fetchone()[0]
    users = database.execute("SELECT COUNT(*) FROM users").fetchone()[0]
    database.close()
except sqlite3.Error as error:
    print(f"gateway: HTTP {status}; store: does not open ({error})")
    sys.exit(1)
written_by = version_that_wrote(directory) or "a version earlier than the mark"
print(f"gateway: HTTP {status}; store: opens, {jobs} jobs, {users} users, written by wsim {written_by}")
PROGRAM

set_exec() {
    # How a program is run in the gateway's container: EXEC reads what the installer gives it,
    # EXEC_NOINPUT reads nothing.
    if [ "$TARGET" = kubernetes ]; then
        EXEC=(kubectl -n "$S_NAMESPACE" exec -i "deployment/$GATEWAY" --)
        EXEC_NOINPUT=(kubectl -n "$S_NAMESPACE" exec "deployment/$GATEWAY" --)
    else
        EXEC=(docker compose -f "$COMPOSE_FILE" exec -T gateway)
        EXEC_NOINPUT=("${EXEC[@]}")
    fi
}

create_administrator() {
    phase "创建第一个管理员"
    local token="" line
    run_reading "$PASSWORD"$'\n'"$PASSWORD" "${EXEC[@]}" \
        wsim gateway create-administrator "$S_ADMIN_USERNAME"
    if [ "$STATUS" -ne 0 ]; then
        case $OUTPUT in
            *"already holds a user"*)
                if [ "$PASSWORD_SOURCE" != generated ]; then
                    say "管理员 $S_ADMIN_USERNAME 已经存在，口令没有改变。"
                    return 0
                fi
                # The store holds a user already, and the password made in this run is not its: the
                # owner gave none, and nothing kept the one of the first installation. Under Docker
                # Compose nothing keeps it, as the cluster's secret does on Kubernetes; there, this
                # is a store that keeps its users while the secret is gone. The installer cannot
                # sign in as the administrator then, and does not try: a sign-in refused five
                # times locks the account.
                local why="管理员 $S_ADMIN_USERNAME 已经存在，但安装程序没有它的口令：这次运行没有在环境变量 $PASSWORD_ENV 里给出，而安装程序生成的口令不是它的"
                local next="把管理员 $S_ADMIN_USERNAME 的口令（安装时显示过的那一个，或者在控制台里修改后的那一个）写进环境变量 $PASSWORD_ENV，然后重新运行这条命令"
                if [ "$TARGET" = kubernetes ]; then
                    why="$why。在 Kubernetes 上安装程序从集群的密钥 $ADMINISTRATOR_SECRET 读取口令，而这次没有找到它"
                else
                    why="$why。用 Docker Compose 时安装程序不保存口令，安装时显示过的那一个只保存在你手里"
                fi
                if [ "$UPGRADE" -eq 1 ]; then
                    # An upgrade is not stopped by this: what was registered stays registered. The
                    # bundles of the new image are not, and the owner is told how to register them.
                    say "$why。"
                    say "警告：镜像自带的预设包没有注册，安装程序不能以管理员 $S_ADMIN_USERNAME 的身份登录。下一步：$next。"
                    ADMINISTRATOR_PASSWORD_KNOWN=0
                    return 0
                fi
                fail "$why" "$next"
                ;;
        esac
        fail "网关没有创建管理员 $S_ADMIN_USERNAME（$(said)）" \
            "看网关的日志（kubectl -n $S_NAMESPACE logs deployment/$GATEWAY，或者 docker compose -f $COMPOSE_FILE logs gateway）；口令太短或者用户名不被接受时，改设置文件或者环境变量 $PASSWORD_ENV 之后重新运行"
    fi
    while IFS= read -r line; do
        case $line in
            "access token: "*) token=${line#"access token: "} ;;
        esac
    done <<< "$OUTPUT"
    if [ "$PASSWORD_SOURCE" = generated ]; then
        say ""
        say "管理员 $S_ADMIN_USERNAME 的口令由安装程序生成，只显示这一次，请立即保存："
        say "管理员口令（只显示这一次，请立即保存）：$PASSWORD"
    else
        say "管理员 $S_ADMIN_USERNAME 已创建，口令是你给出的那一个（$PASSWORD_SOURCE），这里不再显示。"
    fi
    if [ -n "$token" ]; then
        say "访问令牌（只显示这一次，请立即保存）：$token"
    fi
    say "口令和访问令牌请保存在安全的地方，不要发回给工程师；发回预检报告就够了。"
}

register_presets() {
    # The Scenario Preset bundles the image ships with, registered on the gateway: the installer
    # signs in as the administrator it just created, or the one whose password it was given or the
    # cluster keeps. Without a password of the administrator it signs in as nobody.
    [ "$ADMINISTRATOR_PASSWORD_KNOWN" -eq 1 ] || return 0
    phase "注册镜像自带的预设包"
    local authority=$STORE_DIR/tls/cert.pem next
    [ -z "$S_TLS_CERT" ] || authority=$TLS_DIR/tls.crt
    next="看网关的日志；管理员口令在控制台里改过之后，密钥里保存的还是安装时的口令，这时请在控制台的预设包页面手动注册 /srv/examples/presets 里的预设包"
    run_reading "$PASSWORD" "${EXEC[@]}" python -c "$REGISTER_PRESETS" \
        "https://127.0.0.1:$S_PORT" "$authority" "$S_ADMIN_USERNAME" "$PRESET_DIR"
    if [ "$STATUS" -ne 0 ]; then
        if [ "$UPGRADE" -eq 1 ]; then
            say "警告：预设包没有注册（$(said)）。下一步：$next。"
            return 0
        fi
        fail "镜像自带的预设包没有注册（$(said)）" "$next"
    fi
    say "$OUTPUT"
}

confirm_gpu() {
    # Where the variant with the GPU stack is installed, the installation confirms that the GPU
    # and Sionna RT can be used (ADR-0016).
    [ "$VARIANT" = gpu ] || return 0
    phase "确认 GPU 和 Sionna RT 可以使用"
    run "${EXEC_NOINPUT[@]}" python -c "$CONFIRM_GPU"
    if [ "$STATUS" -ne 0 ]; then
        # The program prints its line only once Sionna RT is imported: whether it did says which
        # of the two is missing.
        case $OUTPUT in
            *"sionna.rt imported"*)
                fail "带 GPU 依赖的镜像已经安装，但网关的容器里用不了 GPU（$(said)）" \
                    "确认 GPU 节点上装有 NVIDIA 容器工具包，并且 NVIDIA 设备插件在运行（见预检报告）；看网关的日志；不用 GPU 时，在设置文件里写 VARIANT=cpu 之后重新安装"
                ;;
            *)
                fail "带 GPU 依赖的镜像已经安装，但网关的容器里导入不了 Sionna RT（$(said)）" \
                    "看网关的日志；重新运行 bash install.sh selfcheck 再确认一次；不用 GPU 时，在设置文件里写 VARIANT=cpu 之后重新安装"
                ;;
        esac
    fi
    say "$OUTPUT"
}

# ---- Copying the store, and writing a copy back ---------------------------------------------------------
#
# A copy of the store is made, and written back, only while no gateway has the store open: the
# installer stops the gateway first, and refuses to go on with the store when it cannot be sure
# the gateway is gone. Under Kubernetes the gateway's deployment is scaled to 0 and its pod is
# waited for until it is deleted; a pod that mounts the claim and idles is then worked through by
# kubectl exec. Under Docker Compose the gateway's containers are stopped, and a container that
# mounts the store's volume and runs the gateway's image does the work.

#: The user the gateway runs as in its image: the files written back under Docker Compose are
#: given to it, as the container that writes them runs as root to mount the volume.
GATEWAY_USER=10001

#: What the pod that writes a copy back into the store runs: what the store holds is removed,
#: then the copy is read from the command's input into its place.
WRITE_BACK="find $STORE_DIR -mindepth 1 -delete && tar -xf - -C $STORE_DIR"

gateway_stopped_next() {
    # gateway_stopped_next IMAGE: what to do when the gateway was stopped for the store to be
    # worked on and the command failed before the store was changed: the version that is still
    # installed is started again with IMAGE, then the command is run again.
    if [ "$TARGET" = kubernetes ]; then
        printf '%s' "网关已经停止（副本数为 0），数据目录没有改动。要先用现在的版本恢复服务，运行 kubectl -n $S_NAMESPACE scale deployment/$GATEWAY --replicas=1。确认数据卷已经绑定（kubectl -n $S_NAMESPACE get pvc），并且镜像 $1 在节点上；然后重新运行这条命令"
    else
        printf '%s' "网关的容器已经停止，数据目录没有改动。要先用现在的版本恢复服务，运行 docker compose -f $COMPOSE_FILE start $(compose_services)。确认镜像 $1 在这台服务器上；然后重新运行这条命令"
    fi
}

compose_services() {
    # The Compose services that are stopped while the store is worked on: the gateway's, and the
    # engine's where it is installed, which is started again with the gateway.
    printf '%s' gateway
    [ -z "$ENGINE_IMAGE" ] || printf ' %s' "$ENGINE_SERVICE"
}

stop_the_gateway() {
    # stop_the_gateway NEXT-STEP: the gateway is stopped, so that no gateway has the store open
    # while it is copied or written back. The store is not touched until the gateway is known to
    # be gone: where it cannot be stopped the command stops here, with NEXT-STEP.
    local next=$1 services
    if [ "$TARGET" = kubernetes ]; then
        checked "$next" kubectl -n "$S_NAMESPACE" scale "deployment/$GATEWAY" --replicas=0
        # Scaling to 0 is not stopping: the pod that ran may still be ending, still writing.
        checked "$next" kubectl -n "$S_NAMESPACE" wait --for=delete pod -l "$NAME_LABEL=$GATEWAY" --timeout=300s
    else
        read -r -a services <<< "$(compose_services)"
        checked "$next" docker compose -f "$COMPOSE_FILE" stop "${services[@]}"
    fi
}

gateway_started_next() {
    # What to do when the gateway was to run again and did not: start it by hand, and look at
    # why it does not run.
    if [ "$TARGET" = kubernetes ]; then
        printf '%s' "运行 kubectl -n $S_NAMESPACE scale deployment/$GATEWAY --replicas=1 让网关重新运行；没有起来时，运行 kubectl -n $S_NAMESPACE describe pod <Pod 的名字> 和 kubectl -n $S_NAMESPACE logs deployment/$GATEWAY 看原因（数据目录由更新的版本写过时，网关会拒绝打开它，见日志），然后重新运行 bash install.sh selfcheck"
    else
        printf '%s' "运行 docker compose -f $COMPOSE_FILE start $(compose_services) 让网关重新运行；没有起来时，运行 docker compose -f $COMPOSE_FILE logs gateway 看原因（数据目录由更新的版本写过时，网关会拒绝打开它，见日志），然后重新运行 bash install.sh selfcheck"
    fi
}

start_the_gateway() {
    # start_the_gateway NEXT-STEP: the gateway runs again after the store was worked on.
    local next=$1 services
    if [ "$TARGET" = kubernetes ]; then
        checked "$next" kubectl -n "$S_NAMESPACE" scale "deployment/$GATEWAY" --replicas=1
    else
        read -r -a services <<< "$(compose_services)"
        checked "$next" docker compose -f "$COMPOSE_FILE" start "${services[@]}"
    fi
}

copy_pod() {
    # copy_pod IMAGE NEXT-STEP: a pod that mounts the store's claim and idles, for the store to be
    # read out of, or written into, through kubectl exec. One left by a run that failed is
    # removed first. Neither creating the pod nor running a command in it waits for its
    # container: the pod is waited for until it runs.
    local next=$2
    run kubectl -n "$S_NAMESPACE" delete pod "$COPY_POD" --ignore-not-found --wait=true
    checked "$next" kubectl -n "$S_NAMESPACE" run "$COPY_POD" --image "$1" --restart=Never \
        --overrides "$(copy_pod_overrides "$1")"
    checked "$next" kubectl -n "$S_NAMESPACE" wait --for=condition=Ready "pod/$COPY_POD" --timeout=300s
}

remove_copy_pod() {
    run kubectl -n "$S_NAMESPACE" delete pod "$COPY_POD" --wait=false
}

copy_pod_overrides() {
    # copy_pod_overrides IMAGE: the pod that reads the store out, or writes it back. It mounts the
    # claim and runs the given image, which has tar and coreutils; it is given no token and no
    # privilege. Its own command only keeps it running: the store is read out of it, or written
    # into it, by kubectl exec, whose output or input reaches the installer. A pod that ran the
    # tar as its command would write the store to its own log and end at once, before anything
    # could read it.
    cat <<OVERRIDES
{"spec":{"restartPolicy":"Never","automountServiceAccountToken":false,"securityContext":{"runAsUser":10001,"runAsGroup":10001,"fsGroup":10001},"containers":[{"name":"$COPY_POD","image":"$1","imagePullPolicy":"IfNotPresent","command":["sleep","infinity"],"volumeMounts":[{"name":"store","mountPath":"$STORE_DIR"}],"securityContext":{"allowPrivilegeEscalation":false,"capabilities":{"drop":["ALL"]}}}],"volumes":[{"name":"store","persistentVolumeClaim":{"claimName":"$STORE_CLAIM"}}]}}
OVERRIDES
}

prepare_the_backups_directory() {
    # Where the copies of the store go. A copy is the store entire: the gateway's private key and
    # every user's record of a password. The directory of the copies is the owner's alone, also one
    # that a run before left readable by every user, and each copy is written readable by the
    # owner alone, whatever the permissions this run started with.
    checked "无法创建存放副本的目录。确认 $OUTPUT_DIR 可以写入之后重新运行" mkdir -p "$OUTPUT_DIR/backups"
    checked "无法把存放副本的目录 $OUTPUT_DIR/backups 改成只有当前用户可以读取。确认这个目录属于当前用户之后重新运行；必要时删除它，安装程序会重新创建它" \
        chmod 700 "$OUTPUT_DIR/backups"
}

copy_store() {
    # copy_store START-AGAIN [SUFFIX]: a copy of the store as a tar archive under the output
    # directory, made while no gateway writes to the store; the archive is COPY_ARCHIVE
    # afterwards. START-AGAIN is 1 when the gateway is to run again afterwards (a backup), and 0
    # when what follows starts the gateway (an upgrade, a rollback). SUFFIX tells copies apart by
    # what they were made for. The copy is the store's own filesystem: the tar stays on it, so
    # that nothing mounted within the store would be carried along.
    local start_again=$1 suffix=${2:-}
    phase "复制数据目录"
    # The image the copy is made with: the one the installation before ran, where there is one
    # (an upgrade), else the one of this installation. The gateway ran it on this node, so it is
    # there; the new image of an upgrade may not have reached the node yet.
    local copy_image=$IMAGE
    [ -z "$PREVIOUS_IMAGE" ] || copy_image=$PREVIOUS_IMAGE
    local archive=$OUTPUT_DIR/backups/wsim-store-$(now)$suffix.tar next mask
    prepare_the_backups_directory
    next=$(gateway_stopped_next "$copy_image")
    mask=$(umask)
    umask 077
    stop_the_gateway "$next"
    if [ "$TARGET" = kubernetes ]; then
        copy_pod "$copy_image" "$next"
        kubectl -n "$S_NAMESPACE" exec "$COPY_POD" -- tar --one-file-system cf - -C "$STORE_DIR" . >"$archive" 2>"$archive.errors"
        if [ "$?" -ne 0 ]; then
            remove_copy_pod
            fail "读出数据目录失败（$(said_from_file "$archive.errors")）" "$next"
        fi
        rm -f "$archive.errors"
        checked "$next" kubectl -n "$S_NAMESPACE" delete pod "$COPY_POD" --wait=false
        if [ "$start_again" -eq 1 ]; then
            start_the_gateway "$(gateway_started_next)"
        fi
    else
        # A container that mounts the store's volume and runs the gateway's image reads it out
        # into the archive.
        docker run --rm --user root --network none --volume "wsim-store:$STORE_DIR:ro" \
            --entrypoint tar "$copy_image" --one-file-system cf - -C "$STORE_DIR" . >"$archive" 2>"$archive.errors"
        if [ "$?" -ne 0 ]; then
            fail "读出数据目录失败（$(said_from_file "$archive.errors")）" "$next"
        fi
        rm -f "$archive.errors"
        if [ "$start_again" -eq 1 ]; then
            start_the_gateway "$(gateway_started_next)"
        fi
    fi
    umask "$mask"
    COPY_ARCHIVE=$archive
    say "数据目录的副本：$archive"
}

restore_store() {
    # restore_store ARCHIVE START-AGAIN [KEPT]: the store is replaced by what ARCHIVE holds, with
    # the gateway stopped; START-AGAIN is as for copy_store. The copy is read through to its end
    # first, by tar in the image of the gateway: one that was cut off, or damaged, is not written
    # back, and the store is left as it was. What the store held is then removed and the archive
    # is read into its place, so a write-back that fails midway leaves the store incomplete: the
    # failure says so, and names the copies that hold everything, ARCHIVE and KEPT, the archive a
    # rollback made of the store it replaces.
    local archive=$1 start_again=$2 kept=${3:-} next image=$IMAGE after elsewhere
    phase "恢复数据目录"
    [ -r "$archive" ] || fail "找不到副本 $archive，或者它不可读" \
        "给出 bash install.sh backup 或者升级、回退之前写下的副本的路径（它们在 $OUTPUT_DIR/backups 里）；副本不在了时，联系工程师"
    next=$(gateway_stopped_next "$image")
    after="副本 $archive 没有改动，重新运行这条命令就可以重新写回"
    [ -z "$kept" ] || after="$after；新版本写过的数据目录保存在 $kept，没有丢失"
    elsewhere="换一份副本时，用 bash install.sh restore 写回它；副本都读不到时，联系工程师"
    [ -z "$kept" ] || elsewhere="$elsewhere。新版本写过的数据目录保存在 $kept，没有丢失"
    if [ "$TARGET" = kubernetes ]; then
        # The pod that writes the store back mounts the claim and runs as the gateway's user; the
        # archive reaches it through the exec's input.
        stop_the_gateway "$next"
        copy_pod "$image" "$next"
        # The copy is read through in the pod, which mounts the claim, before anything is removed
        # from the store.
        kubectl -n "$S_NAMESPACE" exec -i "$COPY_POD" -- tar -tf - >"$archive.errors" 2>&1 <"$archive"
        if [ "$?" -ne 0 ]; then
            remove_copy_pod
            fail "副本 $archive 不能读到底（$(said_from_file "$archive.errors")），它可能损坏了。数据目录没有改动，网关已经停止" \
                "$next。$elsewhere"
        fi
        kubectl -n "$S_NAMESPACE" exec -i "$COPY_POD" -- sh -c "$WRITE_BACK" <"$archive" >"$archive.errors" 2>&1
        if [ "$?" -ne 0 ]; then
            remove_copy_pod
            fail "把副本 $archive 写回数据目录没有完成（$(said_from_file "$archive.errors")）。数据目录现在是不完整的，网关已经停止" \
                "$after。要先用原来的版本恢复服务，也可以重新运行这条命令"
        fi
        rm -f "$archive.errors"
        checked "$next" kubectl -n "$S_NAMESPACE" delete pod "$COPY_POD" --wait=false
        if [ "$start_again" -eq 1 ]; then
            start_the_gateway "$(gateway_started_next)"
        fi
    else
        # A container of the gateway's image, mounting nothing, reads the copy through while the
        # gateway still runs: a copy that cannot be read is found with the platform in service.
        docker run --rm -i --network none --entrypoint tar "$image" -tf - >"$archive.errors" 2>&1 <"$archive"
        if [ "$?" -ne 0 ]; then
            fail "副本 $archive 不能读到底（$(said_from_file "$archive.errors")），它可能损坏了。数据目录没有改动，网关仍在运行" \
                "$elsewhere"
        fi
        # The container that writes the store back mounts the store's volume and runs the
        # gateway's image as root, to mount it; the files are then given to the gateway's user.
        stop_the_gateway "$next"
        docker run --rm -i --user root --network none --volume "wsim-store:$STORE_DIR" \
            --entrypoint sh "$image" -c "$WRITE_BACK && chown -R $GATEWAY_USER:$GATEWAY_USER $STORE_DIR" \
            <"$archive" >"$archive.errors" 2>&1
        if [ "$?" -ne 0 ]; then
            fail "把副本 $archive 写回数据目录没有完成（$(said_from_file "$archive.errors")）。数据目录现在可能是不完整的，网关的容器已经停止" \
                "$after。要先用原来的版本恢复服务，运行 docker compose -f $COMPOSE_FILE start $(compose_services)；或者重新运行这条命令"
        fi
        rm -f "$archive.errors"
        if [ "$start_again" -eq 1 ]; then
            start_the_gateway "$(gateway_started_next)"
        fi
    fi
    say "已经把副本 $archive 写回数据目录。"
}

said_from_file() {
    # The last line of a file that says something, or nothing.
    local line found=""
    while IFS= read -r line; do
        [ -n "$line" ] && found=$line
    done < "$1"
    printf '%s' "$found"
}

# ---- The record of an installation, for the runs that follow it -----------------------------------------

require_record() {
    if [ ! -f "$RECORD" ] || [ "$(record_value INSTALLED)" != yes ]; then
        fail "在 $RECORD 里没有找到一次已经完成的安装的安装记录" \
            "平台还没有安装时，先运行 bash install.sh install；安装记录在别的目录里时，用 --output 指向那个目录"
    fi
}

target_named() {
    # How the owner reads the name of a target.
    case $1 in
        kubernetes) printf '%s' "Kubernetes 集群" ;;
        compose) printf '%s' "Docker Compose" ;;
        *) printf '%s' "$1" ;;
    esac
}

require_the_installed_target() {
    # An upgrade and a rollback work on the store where the installation put it, which the target
    # decided now has to be: a copy made, or written back, under another target would be of
    # another store. Nothing has been changed when this is found.
    local recorded
    recorded=$(record_value TARGET)
    if [ "$recorded" != "$TARGET" ]; then
        fail "安装记录写的是平台安装在$(target_named "$recorded")上，而按这次的预检，安装程序要安装到$(target_named "$TARGET")" \
            "升级和回退要在平台安装的那种环境里进行。安装在集群上时，确认集群可以访问（kubectl cluster-info）之后重新运行；或者在设置文件里写 TARGET=$recorded，然后重新运行这条命令"
    fi
}

load_record() {
    # What the installation decided, for backup and selfcheck: how and where the platform runs.
    require_record
    TARGET=$(record_value TARGET)
    S_NAMESPACE=$(record_value NAMESPACE)
    IMAGE=$(record_value IMAGE)
    VARIANT=$(record_value VARIANT)
    ENGINE_IMAGE=$(record_value ENGINE_IMAGE)
    S_PORT=$(record_value PORT)
}

# ---- The sub-commands ----------------------------------------------------------------------------------

command_check() {
    load_settings
    run_the_precheck
    decide
    check_the_driver
    verify
    local index blocking=0
    if [ "${#OFFER_BLOCKING[@]}" -gt 0 ]; then
        for index in "${!OFFER_BLOCKING[@]}"; do
            [ "${OFFER_BLOCKING[$index]}" -eq 0 ] || blocking=1
        done
    fi
    if [ "${#PROBLEMS[@]}" -gt 0 ] || [ "$blocking" -eq 1 ]; then
        say ""
        say "安装还不能开始：处理上面每一项之后，重新运行 bash install.sh check。"
        exit 1
    fi
    if [ "${#OFFER_WHAT[@]}" -gt 0 ]; then
        # An offer the installation does not need is no reason to stop: the installer asks about
        # it when it installs, and goes on when the answer is no.
        say ""
        say "安装可以开始。安装程序会先征求你的同意，再安装上面列出的一项；不同意也可以继续安装。"
    fi
    say ""
    say "安装需要的环境都齐全。下一步：bash install.sh install --settings $SETTINGS"
}

print_done() {
    say ""
    if [ "$SUBCOMMAND" = rollback ]; then
        say "平台已经回退到镜像 $IMAGE。"
        say "新版本写过的数据目录保存为：$ROLLBACK_COPY（没有丢弃任何记录）"
    else
        say "平台已经安装好。"
    fi
    say "控制台地址：$CONSOLE_ADDRESS"
    say "安装记录：$RECORD"
    say "Kubernetes 的对象：$KUBECTL_FILE"
    say "Docker Compose 的配置：$COMPOSE_FILE"
    say "预检报告：$REPORT（请把它发回给工程师）"
}

command_install() {
    # install, upgrade and rollback are one command: the upgrade copies the store first and the
    # rollback starts the previous images on that copy, so the store and its users are kept.
    load_settings
    run_the_precheck
    decide
    check_the_driver
    if [ "$SUBCOMMAND" = rollback ]; then
        # The images a rollback starts are those the record names, which are on the nodes
        # because they ran there; the archives and the registry of the settings are not asked for,
        # and nothing is pulled.
        S_IMAGE_ARCHIVES=
        S_REGISTRY=
        IMAGES=imported
        # A rollback keeps the store and its users as an upgrade does: an administrator that
        # exists is left as it is, and bundles that cannot be registered are warned of.
        UPGRADE=1
        prepare_rollback
    elif [ "$SUBCOMMAND" = upgrade ]; then
        UPGRADE=1
        prepare_upgrade
    fi
    verify
    if [ "$DRY_RUN" -eq 1 ]; then
        if [ "${#PROBLEMS[@]}" -gt 0 ]; then
            say ""
            say "正式安装时，安装程序会在这一步停止，直到上面的问题都解决。"
        fi
    else
        if [ "${#PROBLEMS[@]}" -gt 0 ]; then
            fail "安装需要的东西还不齐全（见上面的清单）" "按每一项的下一步处理之后，重新运行这条命令"
        fi
        if [ "$SUBCOMMAND" != rollback ]; then
            import_images
            answer_the_offers
        fi
    fi
    if [ "$SUBCOMMAND" = upgrade ]; then
        # A dry run changes nothing, so it does not copy the store either: the copy stops the
        # gateway, and a dry run starts nothing again.
        if [ "$DRY_RUN" -eq 0 ]; then
            copy_store 0
            UPGRADE_COPY=$COPY_ARCHIVE
        fi
    elif [ "$SUBCOMMAND" = rollback ] && [ "$DRY_RUN" -eq 0 ]; then
        # The store the newer version wrote is kept before it is replaced, so that no record is
        # lost; then the copy of the upgrade is written back, and what follows starts the previous
        # gateway on it. Both are made with the image that is running, the newer one, which is on
        # the node; IMAGE still names it here.
        copy_store 0 -before-rollback
        ROLLBACK_COPY=$COPY_ARCHIVE
        restore_store "$UPGRADE_COPY" 0 "$ROLLBACK_COPY"
        UPGRADE_COPY=
    fi
    if [ "$SUBCOMMAND" = rollback ]; then
        IMAGE=$ROLLBACK_IMAGE
        ENGINE_IMAGE=$ROLLBACK_ENGINE_IMAGE
        S_ENGINE_IMAGE=$ROLLBACK_ENGINE_IMAGE
    fi
    set_exec
    render_everything
    if [ "$DRY_RUN" -eq 1 ]; then
        # What a dry run writes is kept apart from the record of an installation that stands, so
        # that upgrade, backup and selfcheck still find it.
        if [ -f "$RECORD" ] && [ "$(record_value INSTALLED)" = yes ]; then
            write_record no >"$OUTPUT_DIR/install.dry-run.record"
        else
            write_record no >"$RECORD"
        fi
        say ""
        say "这是 --dry-run：配置文件已经写出，没有向集群应用任何东西，也没有启动任何东西。"
        case $SUBCOMMAND in
            upgrade) say "数据目录也没有复制，网关仍在运行。" ;;
            rollback) say "数据目录没有另存，也没有写回，网关仍在运行。" ;;
        esac
        say "安装之后的控制台地址：$CONSOLE_ADDRESS"
        say "正式安装：bash install.sh $SUBCOMMAND --settings $SETTINGS --output $OUTPUT_DIR"
        exit 0
    fi
    apply_and_start
    confirm_running
    create_administrator
    register_presets
    confirm_gpu
    write_record yes >"$RECORD"
    print_done
}

prepare_upgrade() {
    # What an upgrade needs from the record of the installation, read before anything is changed:
    # the images that run now. The copy of the store is made with the gateway's, which is on the
    # nodes because it ran there, and both are what a rollback starts again. The store is copied
    # later, after the images of the new version are brought in and before its gateway starts.
    phase "读取升级所需的安装记录"
    require_record
    require_the_installed_target
    PREVIOUS_IMAGE=$(record_value IMAGE)
    PREVIOUS_ENGINE_IMAGE=$(record_value ENGINE_IMAGE)
    ROLLBACK_COPY=$(record_value ROLLBACK_COPY)
    UPGRADE_COPY=
    say "升级前的镜像：$PREVIOUS_IMAGE"
    [ -z "$PREVIOUS_ENGINE_IMAGE" ] || say "第二个引擎升级前的镜像：$PREVIOUS_ENGINE_IMAGE"
}

prepare_rollback() {
    # What a rollback needs from the record of the installation, read before anything is changed:
    # the images that ran before the upgrade, and the copy the upgrade made. They become the
    # images of this installation.
    phase "读取回退所需的安装记录"
    require_record
    require_the_installed_target
    ROLLBACK_IMAGE=$(record_value PREVIOUS_IMAGE)
    ROLLBACK_ENGINE_IMAGE=$(record_value PREVIOUS_ENGINE_IMAGE)
    UPGRADE_COPY=$(record_value UPGRADE_COPY)
    if [ -z "$ROLLBACK_IMAGE" ]; then
        fail "安装记录里没有可以回退到的版本：这次安装之后还没有升级过" \
            "新版本的问题要在升级之后才能用回退解决；数据目录有问题时，用 bash install.sh restore 写回一份副本"
    fi
    if [ -z "$UPGRADE_COPY" ]; then
        fail "安装记录里没有升级前复制的数据目录，回退需要在它上面启动旧版本" \
        "用 bash install.sh restore 写回一份由升级前的版本写过的副本（例如 $OUTPUT_DIR/backups 里的副本），写回后用 bash install.sh upgrade --dry-run 查看安装记录；或者联系工程师"
    fi
    if [ ! -f "$UPGRADE_COPY" ]; then
        fail "升级前复制的数据目录 $UPGRADE_COPY 不在了，没有它就不能回退（旧版本不打开新版本写过的数据目录）" \
        "找到这份副本，放回原来的路径；找不到时，用 bash install.sh restore 写回另一份由升级前的版本写过的副本"
    fi
    say "回退到镜像：$ROLLBACK_IMAGE"
    [ -z "$ROLLBACK_ENGINE_IMAGE" ] || say "第二个引擎的镜像：$ROLLBACK_ENGINE_IMAGE"
    say "写回升级前的数据目录：$UPGRADE_COPY"
}

command_backup() {
    load_record
    copy_store 1
    say "把这份副本写回数据目录：bash install.sh restore $COPY_ARCHIVE"
}

command_restore() {
    # restore COPY: the store is replaced by what the copy holds, with the gateway stopped, and
    # the gateway is started again and waited for: one that refuses the store, because a newer
    # version wrote it, is said so here rather than left for the owner to find.
    if [ ${#PASSTHROUGH[@]} -ne 1 ]; then
        usage_error "restore 后面要写一份副本的路径，例如 bash install.sh restore wsim-install/backups/wsim-store-….tar"
    fi
    load_record
    restore_store "${PASSTHROUGH[0]}" 1
    if [ "$TARGET" = kubernetes ]; then
        confirm_running
    else
        confirm_compose_healthy
    fi
    say "数据目录已经由副本 ${PASSTHROUGH[0]} 取代。运行 bash install.sh selfcheck 确认平台运行正常。"
}

#: How often the installer asks Compose about the gateway's container while the container is
#: starting, and how long it waits between the asks.
COMPOSE_ASKS=36
COMPOSE_WAIT=5

confirm_compose_healthy() {
    # Whether the gateway's container runs and is healthy, as Compose says of its service. A
    # container that was just started is starting its health check for a while: Compose is asked
    # again while it says so, up to a number of times. A container that is unhealthy, or has
    # exited, is not healthy, and is said so at once.
    local asks=0 seen next refusal
    while :; do
        run docker compose -f "$COMPOSE_FILE" ps gateway
        seen=$(said)
        # Compose's word for a container whose health check failed holds "healthy" within it.
        if [ "$STATUS" -eq 0 ] && [[ $OUTPUT == *healthy* ]] && [[ $OUTPUT != *unhealthy* ]]; then
            return 0
        fi
        # "Restarting" holds "starting" within it: a container that keeps exiting is not waited for.
        if [ "$STATUS" -ne 0 ] || [[ $OUTPUT != *starting* ]] || [[ $OUTPUT == *estarting* ]]; then
            break
        fi
        asks=$((asks + 1))
        [ "$asks" -lt "$COMPOSE_ASKS" ] || break
        sleep "$COMPOSE_WAIT"
    done
    next=$(gateway_started_next)
    if refusal=$(newer_store_refusal); then next=$refusal; fi
    fail "网关的容器没有在正常运行（$seen）" "$next"
}

command_selfcheck() {
    # Whether the platform is healthy (Q47): the gateway runs, answers, and its store opens; the
    # GPU is seen and Sionna RT imports where the variant has them; the second engine runs where
    # it is installed. A check that fails says which one, and what to do next.
    load_record
    set_exec
    phase "状态自检"
    if [ "$TARGET" != kubernetes ]; then
        confirm_compose_healthy
    fi
    confirm_running
    if [ -n "$ENGINE_IMAGE" ]; then
        if [ "$TARGET" != kubernetes ]; then
            # The engine is a service without a port: that it runs is what Compose says of it.
            run docker compose -f "$COMPOSE_FILE" ps --status running "$ENGINE_SERVICE"
            if [ "$STATUS" -ne 0 ] || [[ $OUTPUT != *"$ENGINE"* ]]; then
                fail "第二个引擎的容器没有在运行（$(said)）" \
                    "运行 docker compose -f $COMPOSE_FILE logs $ENGINE_SERVICE 看原因；确认镜像 $ENGINE_IMAGE 在这台服务器上；排除之后运行 docker compose -f $COMPOSE_FILE up -d $ENGINE_SERVICE，再重新运行 bash install.sh selfcheck"
            fi
        fi
        say "第二个引擎在运行（$ENGINE_IMAGE）。"
    fi
    confirm_the_store
    confirm_gpu
    say "平台运行正常。"
}

confirm_the_store() {
    # The gateway answers where its probe asks it, and the store opens: a program in the gateway's
    # container does both, and says which version wrote the store.
    phase "确认网关应答和数据目录可以打开"
    run "${EXEC_NOINPUT[@]}" python -c "$CONFIRM_STORE" "$S_PORT" "$STORE_DIR"
    if [ "$STATUS" -ne 0 ]; then
        case $OUTPUT in
            *"store: does not open"*)
                fail "网关在应答，但数据目录打不开（$(said)）" \
                    "看网关的日志（kubectl -n $S_NAMESPACE logs deployment/$GATEWAY，或者 docker compose -f $COMPOSE_FILE logs gateway）；确认数据卷已经绑定、以普通用户运行时文件有权限；数据目录损坏时，用 bash install.sh restore 写回一份副本"
                ;;
            *)
                fail "网关没有应答（$(said)）" \
                    "看网关的日志（kubectl -n $S_NAMESPACE logs deployment/$GATEWAY，或者 docker compose -f $COMPOSE_FILE logs gateway）；网关还在启动时，等一会儿再运行 bash install.sh selfcheck"
                ;;
        esac
    fi
    say "$OUTPUT"
}

parse_options() {
    local passthrough=()
    while [ $# -gt 0 ]; do
        case $1 in
            --settings)
                [ $# -ge 2 ] || usage_error "--settings 后面要写设置文件的路径"
                SETTINGS=$2
                shift 2
                ;;
            --settings=*)
                SETTINGS=${1#--settings=}
                shift
                ;;
            --output)
                [ $# -ge 2 ] || usage_error "--output 后面要写目录的路径"
                OUTPUT_DIR=$2
                shift 2
                ;;
            --output=*)
                OUTPUT_DIR=${1#--output=}
                shift
                ;;
            --dry-run)
                DRY_RUN=1
                shift
                ;;
            --yes)
                ASSUME_YES=1
                shift
                ;;
            -h|--help)
                usage
                exit 0
                ;;
            *)
                if [ "$SUBCOMMAND" = restore ]; then
                    passthrough+=("$1")
                    shift
                else
                    usage_error "不认识的选项：$1"
                fi
                ;;
        esac
    done
    PASSTHROUGH=("${passthrough[@]+"${passthrough[@]}"}")
}

main() {
    if [ $# -eq 0 ]; then
        usage_error "要先写子命令：check、install、upgrade、rollback、backup、restore 或 selfcheck"
    fi
    SUBCOMMAND=$1
    shift
    case $SUBCOMMAND in
        check|install|upgrade|rollback|backup|restore|selfcheck) ;;
        -h|--help)
            usage
            exit 0
            ;;
        *) usage_error "不认识的子命令：$SUBCOMMAND" ;;
    esac
    parse_options "$@"
    set_paths
    case $SUBCOMMAND in
        check) command_check ;;
        install|upgrade|rollback) command_install ;;
        backup) command_backup ;;
        restore) command_restore ;;
        selfcheck) command_selfcheck ;;
    esac
}

PASSTHROUGH=()
main "$@"
