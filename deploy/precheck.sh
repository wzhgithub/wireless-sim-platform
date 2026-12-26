#!/usr/bin/env bash
# precheck.sh — the precheck before the wireless simulation platform is installed (ADR-0016).
#
#   bash precheck.sh [--registry URL] > precheck-report.txt
#
# One file, copied to a server and run as it is: it needs bash and nothing else installed. It
# finds what the installation needs to know about this machine, its NVIDIA driver, its container
# runtime, its cluster and its network, before anything is changed. It changes nothing: it
# installs nothing, applies nothing to the cluster, creates and deletes nothing, and runs no
# container. Every command it runs only reads and is stopped when it has not answered in time; a
# command that is missing is reported and the precheck goes on.
#
# The report is one text in UTF-8 on the standard output. It is written in Chinese for the owner
# of the platform, who runs the precheck and sends the report back (Q48). The exit status is 0
# whenever the report was written, whatever the report found.
#
#   --registry URL    a registry the cluster can reach, to which the installer can push images.
#                     Without it no registry is probed.
#
# Works with bash 3.2 and later, on Linux, on the DGX Spark and on macOS. PRECHECK_SYSROOT
# names a root to read the system's files under instead of /; the tests set it.

# How long a command may take before the precheck stops waiting for it, in seconds.
LIMIT_FAST=5
LIMIT_SLOW=15
# The drivers the GPU stack of the image needs (Q43): 595.45.04, or 580 in compatibility mode.
DRIVER_NEEDED=595.45.04
DRIVER_COMPATIBILITY=580
# What the store claims on a cluster, as deploy/kubernetes/gateway.yaml asks for it.
STORE_GIB=20

# The tools answer in English, whatever the language of the owner's session.
export LC_ALL=C

# ---- Writing the report -----------------------------------------------------------------------

heading() { printf '\n## %s\n\n' "$1"; }
item() { printf '%s\n' "- $1：$2"; }
note() { printf '%s\n' "- $1"; }
under() { printf '%s\n' "  - $1"; }

indented() {
    # The text it is given, every line two spaces in.
    local line
    while IFS= read -r line; do printf '  %s\n' "$line"; done
}

message() {
    # The last line of a command's output that says something: where an error usually ends.
    local line found=""
    while IFS= read -r line; do
        [ -n "$line" ] && [ "$line" != 000 ] && found=$line
    done <<< "$1"
    printf '%s' "$found"
}

trimmed() {
    # A field with the spaces around it removed.
    local text=$1
    text=${text#"${text%%[! ]*}"}
    text=${text%"${text##*[! ]}"}
    printf '%s' "$text"
}

gib_from_kib() {
    # A size in KiB, in GiB with one decimal.
    local tenths=$(( $1 * 10 / 1048576 ))
    printf '%d.%d' $(( tenths / 10 )) $(( tenths % 10 ))
}

gib_from_bytes() {
    local tenths=$(( $1 * 10 / 1073741824 ))
    printf '%d.%d' $(( tenths / 10 )) $(( tenths % 10 ))
}

# ---- Running a command that only reads ----------------------------------------------------------

RUNNING_PID=

stop_running_command() {
    # Stops the command that is running, and whatever it started: its process group.
    if [ -n "$RUNNING_PID" ]; then
        kill -KILL -- "-$RUNNING_PID" 2>/dev/null
        RUNNING_PID=
    fi
}

trap stop_running_command EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

run_limited() {
    # run_limited SECONDS COMMAND...: runs the command with its output and its errors together on
    # the standard output, and returns its status, or 124 when it had not finished in time. The
    # command is given a process group of its own, so that whatever it started is stopped with it,
    # and it reads nothing from the terminal.
    local limit=$1
    shift
    local status ticks=0
    local ticks_limit=$(( limit * 10 ))
    trap 'stop_running_command; exit 130' INT
    trap 'stop_running_command; exit 143' TERM
    set -m
    "$@" </dev/null 2>&1 &
    RUNNING_PID=$!
    set +m
    while kill -0 "$RUNNING_PID" 2>/dev/null; do
        if [ "$ticks" -ge "$ticks_limit" ]; then
            stop_running_command
            wait "$RUNNING_PID" 2>/dev/null
            return 124
        fi
        sleep 0.1
        ticks=$((ticks + 1))
    done
    wait "$RUNNING_PID" 2>/dev/null
    status=$?
    RUNNING_PID=
    return "$status"
}

probe() {
    # probe LIMIT COMMAND...: runs the command and keeps what it printed in PROBE_OUTPUT and how
    # it ended in PROBE_STATUS.
    PROBE_OUTPUT=$(run_limited "$@")
    PROBE_STATUS=$?
}

did_not_answer() {
    # What to write where a command that exists did not answer as it should, from PROBE_STATUS
    # and PROBE_OUTPUT. The caller's line names the command; a command that is missing is
    # reported by the caller before anything is run.
    if [ "$PROBE_STATUS" -eq 124 ]; then
        printf '超过 %s 秒没有返回' "$1"
    elif [ -n "$(message "$PROBE_OUTPUT")" ]; then
        printf '没有正常应答（%s）' "$(message "$PROBE_OUTPUT")"
    else
        printf '没有正常应答（退出码 %s）' "$PROBE_STATUS"
    fi
}

have() { command -v "$1" >/dev/null 2>&1; }

sysfile() { printf '%s' "${PRECHECK_SYSROOT:-}$1"; }

version_at_least() {
    # version_at_least HAVE NEED: succeeds when the dotted version HAVE is not older than NEED.
    local have=${1%%[!0-9.]*} need=$2 index
    local -a h n
    IFS=. read -r h[0] h[1] h[2] <<< "$have"
    IFS=. read -r n[0] n[1] n[2] <<< "$need"
    for index in 0 1 2; do
        h[index]=${h[index]:-0}
        n[index]=${n[index]:-0}
        if [ "${h[index]}" -gt "${n[index]}" ]; then return 0; fi
        if [ "${h[index]}" -lt "${n[index]}" ]; then return 1; fi
    done
    return 0
}

# ---- What the precheck found, for the summary ----------------------------------------------------

PRESENT=""
ATTENTION=""
ABSENT=()
FOUND=()
NEXT_STEP=()
UNAME_S=""
UNAME_R=""
UNAME_M=""
SW_VERS=""
HOST_GPUS=0
HOST_GPU_NAMES=""
DRIVER_STATE=none
DRIVER_VERSION=""
DOCKER_STATE=none
DAEMON_FAILURE=""
COMPOSE_STATE=none
TOOLKIT_STATE=none
KUBECTL_STATE=none
CLIENT_VERSION=""
CLUSTER_STATE=unknown
SERVER_VERSION=""
NODE_COUNT=0
GPU_NODES=0
GPU_NODE_NAMES=""
PLUGIN_STATE=unknown
PLUGIN_UNCOVERED=""
PLUGIN_BROKEN=0
STORAGE_COUNT=0
STORAGE_DEFAULT=""
RUNTIME_NVIDIA=0
REACHABLE=""
UNREACHABLE=""
REGISTRY_URL=""
REGISTRY_STATE=not_given
REGISTRY_FAILURE=""

present() { PRESENT="${PRESENT}- $1
"; }
attention() { ATTENTION="${ATTENTION}- $1
"; }
missing() {
    # missing WHAT FOUND NEXT-STEP: something the installation needs that is not here, what the
    # precheck found instead of it, and what to do about it.
    ABSENT[${#ABSENT[@]}]=$1
    FOUND[${#FOUND[@]}]=$2
    NEXT_STEP[${#NEXT_STEP[@]}]=$3
}

print_list() {
    if [ -n "$1" ]; then printf '%s' "$1"; else printf '%s\n' '- （无）'; fi
}

# ---- The host ----------------------------------------------------------------------------------

section_host() {
    heading "主机"
    local line name model count total available arch os=""

    if [ -r "$(sysfile /etc/os-release)" ]; then
        while IFS= read -r line; do
            case $line in
                PRETTY_NAME=*)
                    name=${line#PRETTY_NAME=}
                    os=${name#\"}
                    os=${os%\"}
                    ;;
            esac
        done < "$(sysfile /etc/os-release)"
    fi
    case $UNAME_S in
        "") [ -n "$os" ] || os="无法确定（没有 uname）" ;;
        Linux) [ -n "$os" ] || os="Linux（没有 /etc/os-release）" ;;
        Darwin) os="macOS${SW_VERS:+ $SW_VERS}（Darwin）" ;;
        *) os="$UNAME_S${os:+，$os}" ;;
    esac
    item "操作系统" "$os"
    item "内核" "${UNAME_R:-无法确定（没有 uname）}"

    case $UNAME_M in
        x86_64|amd64) arch=x86_64 ;;
        aarch64|arm64) arch=arm64 ;;
        ?*) arch=$UNAME_M ;;
    esac
    case $arch in
        "")
            item "架构" "无法确定（没有 uname）"
            ;;
        x86_64)
            item "架构" "x86_64"
            present "x86_64 架构，平台的镜像可以在这种架构上运行"
            ;;
        *)
            item "架构" "$arch（平台的镜像只为 x86_64 构建）"
            attention "这台机器是 $arch 架构，平台的镜像不能在它上面运行。下一步：这种机器只作为编写端安装（Python 环境、命令行和测试），不运行平台的镜像。"
            ;;
    esac
    if [ -n "$UNAME_S" ] && [ "$UNAME_S" != Linux ]; then
        attention "这台机器运行的是 $UNAME_S，不是安装平台的服务器。下一步：在 Linux 服务器上再运行一次预检。"
    fi

    host_processors
    host_memory
    disk_free "/"
    disk_free "/var"
}

host_processors() {
    # How many logical processors the machine has, and what they are.
    local count model="" line
    if ! have getconf; then
        item "处理器" "无法确定（没有 getconf）"
        return
    fi
    probe "$LIMIT_FAST" getconf _NPROCESSORS_ONLN
    if [ "$PROBE_STATUS" -ne 0 ]; then
        item "处理器" "getconf $(did_not_answer "$LIMIT_FAST")"
        return
    fi
    count=${PROBE_OUTPUT%%$'\n'*}
    if [ -r "$(sysfile /proc/cpuinfo)" ]; then
        while IFS= read -r line; do
            case $line in
                "model name"*)
                    model=${line#*: }
                    break
                    ;;
            esac
        done < "$(sysfile /proc/cpuinfo)"
    elif [ "$UNAME_S" = Darwin ] && have sysctl; then
        probe "$LIMIT_FAST" sysctl -n machdep.cpu.brand_string
        [ "$PROBE_STATUS" -ne 0 ] || model=$PROBE_OUTPUT
    fi
    item "处理器" "${count} 个逻辑处理器${model:+，$model}"
}

host_memory() {
    # The memory of the machine: its total, and on Linux how much of it is available.
    local line total=0 available=0
    if [ -r "$(sysfile /proc/meminfo)" ]; then
        while IFS= read -r line; do
            case $line in
                MemTotal:*) read -r total _ <<< "${line#*:}" ;;
                MemAvailable:*) read -r available _ <<< "${line#*:}" ;;
            esac
        done < "$(sysfile /proc/meminfo)"
        item "内存" "总计 $(gib_from_kib "$total") GiB，可用 $(gib_from_kib "$available") GiB"
    elif [ "$UNAME_S" = Darwin ] && have sysctl; then
        probe "$LIMIT_FAST" sysctl -n hw.memsize
        if [ "$PROBE_STATUS" -eq 0 ]; then
            item "内存" "总计 $(gib_from_bytes "$PROBE_OUTPUT") GiB"
        else
            item "内存" "sysctl $(did_not_answer "$LIMIT_FAST")"
        fi
    else
        item "内存" "无法确定（没有 /proc/meminfo）"
    fi
}

disk_free() {
    # The space free on a mount point, from df in its portable format. The line is named after
    # the mount point that was asked for; df may name the volume it lies on differently.
    local asked=$1 line
    if ! have df; then
        item "磁盘 $asked" "无法确定（没有 df）"
        return
    fi
    probe "$LIMIT_FAST" df -Pk "$asked"
    if [ "$PROBE_STATUS" -ne 0 ]; then
        item "磁盘 $asked" "df $(did_not_answer "$LIMIT_FAST")"
        return
    fi
    line=${PROBE_OUTPUT##*$'\n'}
    # The line's six words: filesystem, blocks, used, free, use, mounted on.
    set -- $line
    if [ $# -ne 6 ]; then
        item "磁盘 $asked" "$line"
        return
    fi
    item "磁盘 $asked" "剩余 $(gib_from_kib "$4") GiB，共 $(gib_from_kib "$2") GiB${6:+$([ "$6" != "$asked" ] && printf '（在 %s 上）' "$6")}"
    if [ $(( $4 / 1048576 )) -lt "$STORE_GIB" ]; then
        attention "磁盘 $asked 剩余 $(gib_from_kib "$4") GiB，不足 ${STORE_GIB} GiB。下一步：清理或者扩容；数据目录默认申请 ${STORE_GIB}Gi，镜像另外需要几个 GiB。"
    fi
}

# ---- NVIDIA ------------------------------------------------------------------------------------

section_nvidia() {
    heading "NVIDIA"
    local line index name memory cap has_cap=0

    if ! have nvidia-smi; then
        note "nvidia-smi：没有安装。这台机器上没有 NVIDIA 驱动。"
        return
    fi
    probe "$LIMIT_FAST" nvidia-smi --query-gpu=driver_version --format=csv,noheader
    if [ "$PROBE_STATUS" -ne 0 ]; then
        note "nvidia-smi：$(did_not_answer "$LIMIT_FAST")。这台机器上没有可用的 NVIDIA 驱动。"
        return
    fi
    note "nvidia-smi：可以用"
    DRIVER_VERSION=${PROBE_OUTPUT%%$'\n'*}
    item "驱动版本" "$DRIVER_VERSION"

    # What each GPU is: the fields come from one query, a line a GPU, with a comma between them.
    local query="--format=csv,noheader"
    probe "$LIMIT_FAST" nvidia-smi --query-gpu=index,name,memory.total,compute_cap $query
    if [ "$PROBE_STATUS" -eq 0 ]; then
        has_cap=1
    else
        # A driver too old to tell the compute capability of its GPUs still tells the rest.
        probe "$LIMIT_FAST" nvidia-smi --query-gpu=index,name,memory.total $query
    fi
    if [ "$PROBE_STATUS" -ne 0 ]; then
        note "GPU：nvidia-smi $(did_not_answer "$LIMIT_FAST")"
        return
    fi
    while IFS= read -r line; do
        [ -n "$line" ] || continue
        cap=无法读取
        if [ "$has_cap" -eq 1 ]; then
            IFS=',' read -r index name memory cap <<< "$line"
        else
            IFS=',' read -r index name memory <<< "$line"
        fi
        index=$(trimmed "$index")
        name=$(trimmed "$name")
        memory=$(trimmed "$memory")
        cap=$(trimmed "$cap")
        note "GPU $index：$name，显存 $memory，计算能力 $cap"
        HOST_GPUS=$((HOST_GPUS + 1))
        HOST_GPU_NAMES="${HOST_GPU_NAMES:+$HOST_GPU_NAMES、}$name"
    done <<< "$PROBE_OUTPUT"
    if [ "$HOST_GPUS" -eq 0 ]; then
        note "GPU：没有检测到"
    fi

    if version_at_least "$DRIVER_VERSION" "$DRIVER_NEEDED"; then
        DRIVER_STATE=full
        note "驱动要求：满足。GPU 依赖需要 $DRIVER_NEEDED 或更新的驱动。"
    elif version_at_least "$DRIVER_VERSION" "$DRIVER_COMPATIBILITY"; then
        DRIVER_STATE=compatibility
        note "驱动要求：驱动不低于 $DRIVER_COMPATIBILITY，但低于 $DRIVER_NEEDED，只能以兼容模式运行 GPU 依赖。"
    else
        DRIVER_STATE=too_old
        note "驱动要求：不满足。GPU 依赖需要 $DRIVER_NEEDED 或更新的驱动，兼容模式下至少 $DRIVER_COMPATIBILITY；当前的驱动低于 $DRIVER_COMPATIBILITY，安装程序会停止。"
    fi
}

# ---- The container runtime -----------------------------------------------------------------------

section_containers() {
    heading "容器运行时"
    local runtimes

    if have docker; then
        probe "$LIMIT_FAST" docker --version
        if [ "$PROBE_STATUS" -eq 0 ]; then
            DOCKER_STATE=client
            note "docker：$(message "$PROBE_OUTPUT")"
        else
            note "docker：$(did_not_answer "$LIMIT_FAST")"
        fi
    else
        note "docker：没有安装"
    fi

    if [ "$DOCKER_STATE" = client ]; then
        # The daemon's version and the runtimes it offers, in one line: the nvidia runtime is
        # what the NVIDIA container toolkit adds.
        probe "$LIMIT_FAST" docker info --format '{{.ServerVersion}}|{{range $name, $runtime := .Runtimes}}{{$name}} {{end}}'
        if [ "$PROBE_STATUS" -eq 0 ]; then
            DOCKER_STATE=daemon
            runtimes=${PROBE_OUTPUT#*|}
            note "Docker 守护进程：服务器版本 ${PROBE_OUTPUT%%|*}；运行时：${runtimes% }"
            case " $runtimes" in
                *" nvidia "*) TOOLKIT_STATE=present ;;
            esac
        else
            DAEMON_FAILURE=$(did_not_answer "$LIMIT_FAST")
            note "Docker 守护进程：$DAEMON_FAILURE"
        fi

        probe "$LIMIT_FAST" docker compose version
        if [ "$PROBE_STATUS" -eq 0 ]; then
            COMPOSE_STATE=present
            note "Docker Compose 插件：$(message "$PROBE_OUTPUT")"
        else
            note "Docker Compose 插件：没有安装"
        fi
    fi

    if have nvidia-ctk; then
        probe "$LIMIT_FAST" nvidia-ctk --version
        if [ "$PROBE_STATUS" -eq 0 ]; then
            TOOLKIT_STATE=present
            note "NVIDIA 容器工具包（nvidia-ctk）：$(message "$PROBE_OUTPUT")"
        else
            note "NVIDIA 容器工具包（nvidia-ctk）：$(did_not_answer "$LIMIT_FAST")"
        fi
    elif [ "$TOOLKIT_STATE" = present ]; then
        note "NVIDIA 容器工具包：Docker 的运行时里有 nvidia"
    else
        note "NVIDIA 容器工具包（nvidia-ctk）：没有安装"
    fi

    if have containerd; then
        probe "$LIMIT_FAST" containerd --version
        if [ "$PROBE_STATUS" -eq 0 ]; then note "containerd：$(message "$PROBE_OUTPUT")"; else note "containerd：$(did_not_answer "$LIMIT_FAST")"; fi
    else
        note "containerd：没有安装"
    fi
    if have nerdctl; then
        probe "$LIMIT_FAST" nerdctl --version
        if [ "$PROBE_STATUS" -eq 0 ]; then note "nerdctl：$(message "$PROBE_OUTPUT")"; else note "nerdctl：$(did_not_answer "$LIMIT_FAST")"; fi
    else
        note "nerdctl：没有安装"
    fi
}

# ---- Kubernetes ------------------------------------------------------------------------------------

# One line a node: name, architecture, runtime, CPUs, memory, Ready, the nvidia.com/gpu it
# offers, and its taints.
NODES_PATH='{range .items[*]}{.metadata.name}{"|"}{.status.nodeInfo.architecture}{"|"}{.status.nodeInfo.containerRuntimeVersion}{"|"}{.status.capacity.cpu}{"|"}{.status.capacity.memory}{"|"}{.status.conditions[?(@.type=="Ready")].status}{"|"}{.status.allocatable.nvidia\.com/gpu}{"|"}{range .spec.taints[*]}{.key}{"="}{.value}{":"}{.effect}{" "}{end}{"\n"}{end}'
# One line a pod: namespace, name, phase, node.
PODS_PATH='{range .items[*]}{.metadata.namespace}{"|"}{.metadata.name}{"|"}{.status.phase}{"|"}{.spec.nodeName}{"\n"}{end}'
GIT_VERSION_PATTERN='"gitVersion":[[:space:]]*"([^"]+)"'

section_kubernetes() {
    heading "Kubernetes"

    if ! have kubectl; then
        note "kubectl：没有安装"
        note "集群：无法检查（没有 kubectl）"
        return
    fi
    KUBECTL_STATE=present

    probe "$LIMIT_FAST" kubectl version --client -o json
    if [ "$PROBE_STATUS" -eq 0 ] && [[ $PROBE_OUTPUT =~ $GIT_VERSION_PATTERN ]]; then
        CLIENT_VERSION=${BASH_REMATCH[1]}
        note "kubectl 客户端：$CLIENT_VERSION"
    else
        note "kubectl 客户端：无法确定（kubectl version 没有给出版本）"
    fi

    probe "$LIMIT_FAST" kubectl config current-context
    if [ "$PROBE_STATUS" -eq 0 ]; then
        note "当前上下文：$(message "$PROBE_OUTPUT")"
    else
        note "当前上下文：无法确定（$(message "$PROBE_OUTPUT")）"
    fi

    # Whether a cluster answers, and which version of Kubernetes it runs.
    probe "$LIMIT_SLOW" kubectl get --raw /version --request-timeout=10s
    if [ "$PROBE_STATUS" -eq 0 ] && [[ $PROBE_OUTPUT =~ $GIT_VERSION_PATTERN ]]; then
        CLUSTER_STATE=answering
        SERVER_VERSION=${BASH_REMATCH[1]}
        note "集群：可以访问，服务器版本 $SERVER_VERSION"
    else
        CLUSTER_STATE=silent
        if [ "$PROBE_STATUS" -eq 0 ]; then
            note "集群：没有响应（服务器的回答里没有版本号）"
        elif [ "$PROBE_STATUS" -eq 124 ]; then
            note "集群：没有响应（kubectl 超过 $LIMIT_SLOW 秒没有返回）"
        else
            note "集群：没有响应（$(message "$PROBE_OUTPUT")）"
        fi
        note "节点、GPU 节点、设备插件、存储类别和运行时类别：集群没有响应，无法检查"
        return
    fi

    cluster_nodes
    cluster_pods
    cluster_classes storageclass "存储类别"
    cluster_classes runtimeclass "运行时类别"
}

cluster_nodes() {
    local lines="" line name arch runtime cpu memory ready gpu taints text
    probe "$LIMIT_SLOW" kubectl get nodes --request-timeout=10s -o "jsonpath=$NODES_PATH"
    if [ "$PROBE_STATUS" -ne 0 ]; then
        note "节点：kubectl $(did_not_answer "$LIMIT_SLOW")"
        return
    fi
    while IFS= read -r line; do
        [ -n "$line" ] || continue
        IFS='|' read -r name arch runtime cpu memory ready gpu taints <<< "$line"
        NODE_COUNT=$((NODE_COUNT + 1))
        case $ready in
            True) ready=Ready ;;
            *) ready="NotReady（$ready）" ;;
        esac
        text="$name：$arch，$ready，$runtime，CPU $cpu，内存 $memory"
        if [ -n "$gpu" ] && [ "$gpu" != 0 ]; then
            GPU_NODES=$((GPU_NODES + 1))
            GPU_NODE_NAMES="${GPU_NODE_NAMES:+$GPU_NODE_NAMES }$name"
            text="$text，nvidia.com/gpu = $gpu"
        fi
        # The last taint ends with the space that separates it from the next.
        taints=${taints%"${taints##*[! ]}"}
        [ -z "$taints" ] || text="$text，污点 $taints"
        lines="${lines}  - $text
"
    done <<< "$PROBE_OUTPUT"
    if [ "$NODE_COUNT" -eq 0 ]; then
        note "节点：集群里没有节点"
    else
        note "节点：共 $NODE_COUNT 个"
        printf '%s' "$lines"
    fi
    if [ "$GPU_NODES" -eq 0 ]; then
        note "提供 nvidia.com/gpu 的节点：没有"
    else
        note "提供 nvidia.com/gpu 的节点：$GPU_NODES 个"
    fi
}

cluster_pods() {
    # The NVIDIA device plugin, without which no pod can ask for a GPU, and the GPU Operator,
    # which the installer does not install but must know about (Q42, ADR-0016).
    local line namespace name phase node operator="" plugins="" total=0 covered="" node_name
    probe "$LIMIT_SLOW" kubectl get pods -A --request-timeout=10s -o "jsonpath=$PODS_PATH"
    if [ "$PROBE_STATUS" -ne 0 ]; then
        note "NVIDIA 设备插件的 Pod：kubectl $(did_not_answer "$LIMIT_SLOW")"
        return
    fi
    while IFS= read -r line; do
        [ -n "$line" ] || continue
        IFS='|' read -r namespace name phase node <<< "$line"
        case $name in
            *nvidia*device-plugin*)
                total=$((total + 1))
                if [ "$phase" = Running ]; then
                    covered="$covered|$node|"
                else
                    PLUGIN_BROKEN=$((PLUGIN_BROKEN + 1))
                fi
                plugins="${plugins}  - $namespace / $name：$phase，在节点 $node 上
"
                ;;
            gpu-operator*) operator="$namespace / $name（$phase）" ;;
        esac
    done <<< "$PROBE_OUTPUT"
    if [ "$total" -eq 0 ]; then
        note "NVIDIA 设备插件的 Pod：没有找到"
        PLUGIN_STATE=absent
    elif [ "$PLUGIN_BROKEN" -eq 0 ]; then
        note "NVIDIA 设备插件的 Pod：正在运行"
        PLUGIN_STATE=running
    else
        note "NVIDIA 设备插件的 Pod：找到了 $total 个，其中 $PLUGIN_BROKEN 个没有在运行"
        PLUGIN_STATE=broken
    fi
    printf '%s' "$plugins"
    for node_name in $GPU_NODE_NAMES; do
        [ -n "$covered" ] && [[ $covered == *"|$node_name|"* ]] && continue
        PLUGIN_UNCOVERED="${PLUGIN_UNCOVERED:+$PLUGIN_UNCOVERED、}$node_name"
    done
    if [ "$PLUGIN_STATE" != absent ] && [ -n "$PLUGIN_UNCOVERED" ]; then
        under "没有设备插件的 Pod 在这些 GPU 节点上运行：$PLUGIN_UNCOVERED"
    fi

    if [ -n "$operator" ]; then
        note "NVIDIA GPU Operator：已经安装（$operator）"
    else
        note "NVIDIA GPU Operator：没有安装"
    fi
    if [ "$GPU_NODES" -gt 0 ]; then
        note "各节点上的 NVIDIA 容器工具包：这份预检无法确认，只有运行一个使用 GPU 的 Pod 才能确认，而预检不运行任何东西。"
    fi
}

cluster_classes() {
    # cluster_classes RESOURCE LABEL: the storage classes, or the runtime classes.
    local count=0 names="" line name rest
    probe "$LIMIT_SLOW" kubectl get "$1" --request-timeout=10s
    if [ "$PROBE_STATUS" -ne 0 ]; then
        note "$2：kubectl $(did_not_answer "$LIMIT_SLOW")"
        return
    fi
    if [ -z "$PROBE_OUTPUT" ] || [[ $PROBE_OUTPUT == *"No resources found"* ]]; then
        note "$2：集群里没有"
        return
    fi
    while IFS= read -r line; do
        read -r name rest <<< "$line"
        case $name in
            NAME) continue ;;
        esac
        count=$((count + 1))
        case $rest in
            "(default)"*)
                if [ "$1" = storageclass ]; then
                    STORAGE_DEFAULT=$name
                    name="$name（默认）"
                fi
                ;;
        esac
        if [ "$1" = runtimeclass ] && [ "$name" = nvidia ]; then
            RUNTIME_NVIDIA=1
        fi
        names="${names:+$names、}$name"
    done <<< "$PROBE_OUTPUT"
    note "$2：$count 个（$names）"
    printf '%s\n' "$PROBE_OUTPUT" | indented
    if [ "$1" = storageclass ]; then STORAGE_COUNT=$count; fi
}

# ---- The network -------------------------------------------------------------------------------------

registry_url() {
    # The address a registry is probed at: with a scheme, and at the root of its API.
    local url=$1
    case $url in
        http://*|https://*) ;;
        *) url="https://$url" ;;
    esac
    url=${url%/}
    if [[ $url =~ ^[a-z]+://[^/]+$ ]]; then
        url="$url/v2/"
    fi
    printf '%s' "$url"
}

probe_address() {
    # probe_address URL: whether an HTTPS address answers, asked with a HEAD request. What was
    # found is left in PROBE_ANSWERED (1 or 0) and, when it did not answer, in PROBE_REASON.
    local reason
    probe $(( LIMIT_FAST + 3 )) curl -sS -I -o /dev/null -m "$LIMIT_FAST" -w '%{http_code}' "$1"
    if [ "$PROBE_STATUS" -eq 0 ] && [ -n "$PROBE_OUTPUT" ]; then
        PROBE_ANSWERED=1
        PROBE_HTTP_CODE=$PROBE_OUTPUT
        return
    fi
    PROBE_ANSWERED=0
    case $PROBE_STATUS in
        6) reason="无法解析域名" ;;
        7) reason="无法连接" ;;
        28) reason="超时" ;;
        35) reason="加密连接失败" ;;
        60) reason="证书无法验证" ;;
        124) reason="超过 $(( LIMIT_FAST + 3 )) 秒没有返回" ;;
        *) reason="curl 退出码 $PROBE_STATUS" ;;
    esac
    PROBE_REASON=$reason
}

section_network() {
    heading "网络"
    local address

    if [ -z "$REGISTRY_URL" ]; then
        note "镜像仓库：没有指定（--registry），没有检查"
    fi
    if ! have curl; then
        note "curl：没有安装，无法检查网络"
        return
    fi
    note "每个地址都试一次连接。服务器应答了任何状态码（包括 401、404、405），都说明这台机器能连上它。"
    # What building the image downloads: the dependency tool, the Python packages and the base
    # image; and where the platform's own repository is.
    for address in ghcr.io pypi.org files.pythonhosted.org registry-1.docker.io gitlab.com; do
        case $address in
            ghcr.io|registry-1.docker.io) probe_address "https://$address/v2/" ;;
            pypi.org) probe_address "https://$address/simple/" ;;
            *) probe_address "https://$address/" ;;
        esac
        if [ "$PROBE_ANSWERED" -eq 1 ]; then
            note "$address：可以访问（HTTP $PROBE_HTTP_CODE）"
            REACHABLE="${REACHABLE:+$REACHABLE、}$address"
        else
            note "$address：无法访问（$PROBE_REASON）"
            UNREACHABLE="${UNREACHABLE:+$UNREACHABLE、}$address"
        fi
    done
    if [ -n "$REGISTRY_URL" ]; then
        probe_address "$REGISTRY_URL"
        if [ "$PROBE_ANSWERED" -eq 1 ]; then
            REGISTRY_STATE=reachable
            note "镜像仓库 $REGISTRY_URL：可以访问（HTTP $PROBE_HTTP_CODE）"
        else
            REGISTRY_STATE=unreachable
            REGISTRY_FAILURE=$PROBE_REASON
            note "镜像仓库 $REGISTRY_URL：无法访问（$PROBE_REASON）"
        fi
    fi
}

# ---- The summary --------------------------------------------------------------------------------------

section_summary() {
    # What is here, what wants a look, and what is missing with what to do about it. What the
    # owner sends back is read from here first.
    heading "总结"
    local index

    # The GPU: on this machine, or in the cluster.
    if [ "$HOST_GPUS" -eq 0 ] && [ "$GPU_NODES" -eq 0 ]; then
        case $CLUSTER_STATE in
            answering)
                missing "GPU" "这台机器上没有 NVIDIA 驱动，集群里也没有提供 nvidia.com/gpu 的节点" "没有 GPU 时，安装程序会安装不带 GPU 依赖的镜像变体。如果应当有 GPU，请确认服务器上装了 NVIDIA 驱动、GPU 节点已加入集群，并且设备插件在运行"
                ;;
            silent)
                missing "GPU" "这台机器上没有 NVIDIA 驱动；集群没有响应，无法知道集群里有没有可用的 GPU" "先让集群可以访问（见下面关于集群的一条），再重新运行预检"
                ;;
            *)
                missing "GPU" "这台机器上没有 NVIDIA 驱动；没有 kubectl，无法知道集群里有没有可用的 GPU" "没有 GPU 时，安装程序会安装不带 GPU 依赖的镜像变体；如果这台机器应当有 GPU，请确认装了 NVIDIA 驱动，然后重新运行预检"
                ;;
        esac
    fi
    case $DRIVER_STATE in
        full)
            if [ "$HOST_GPUS" -gt 0 ]; then
                present "NVIDIA 驱动 $DRIVER_VERSION，$HOST_GPUS 块 GPU（$HOST_GPU_NAMES）"
            else
                present "NVIDIA 驱动 $DRIVER_VERSION"
            fi
            ;;
        compatibility)
            [ "$HOST_GPUS" -eq 0 ] || present "$HOST_GPUS 块 GPU（$HOST_GPU_NAMES）"
            attention "NVIDIA 驱动 $DRIVER_VERSION 低于 $DRIVER_NEEDED，GPU 依赖只能以兼容模式运行。下一步：把驱动升级到 $DRIVER_NEEDED 或更新，或者接受兼容模式。"
            ;;
        too_old)
            [ "$HOST_GPUS" -eq 0 ] || present "$HOST_GPUS 块 GPU（$HOST_GPU_NAMES）"
            missing "满足要求的 NVIDIA 驱动" "当前的驱动是 $DRIVER_VERSION，需要 $DRIVER_NEEDED 或更新（兼容模式下至少 $DRIVER_COMPATIBILITY）" "请把 NVIDIA 驱动升级到 $DRIVER_NEEDED 或更新。安装程序不代为安装驱动，驱动过旧时它会停止"
            ;;
    esac
    if [ "$CLUSTER_STATE" = answering ] && [ "$GPU_NODES" -eq 0 ] && [ "$HOST_GPUS" -gt 0 ]; then
        attention "这台机器有 $HOST_GPUS 块 GPU，但集群里没有提供 nvidia.com/gpu 的节点。下一步：如果这台机器是集群的一个节点，请让设备插件在它上面运行；否则平台用不上它的 GPU。"
    fi

    # The container runtime.
    case $DOCKER_STATE in
        none)
            if have containerd || have nerdctl; then
                present "containerd 或 nerdctl"
            else
                missing "容器运行时" "没有安装 Docker、containerd 或 nerdctl" "如果这台机器要用 Docker Compose 部署，或者要在它上面构建或导入镜像，请安装 Docker Engine 和 Compose 插件"
            fi
            ;;
        client)
            missing "Docker" "客户端已安装，但守护进程$DAEMON_FAILURE" "请启动 Docker，并确认当前用户可以使用它：把用户加入 docker 组，或者由 root 运行预检"
            ;;
        daemon) present "Docker，守护进程在运行" ;;
    esac
    if [ "$DOCKER_STATE" = daemon ]; then
        if [ "$COMPOSE_STATE" = present ]; then
            present "Docker Compose 插件"
        else
            missing "Docker Compose 插件" "没有安装" "只有用 Docker Compose 部署时才需要它：安装 docker-compose-plugin"
        fi
    fi
    if [ "$TOOLKIT_STATE" = present ]; then
        present "NVIDIA 容器工具包"
    elif [ "$HOST_GPUS" -gt 0 ] && [ "$DOCKER_STATE" = daemon ]; then
        missing "NVIDIA 容器工具包" "没有安装" "安装程序会在得到你的确认之后安装它，也可以由管理员安装"
    fi

    # Kubernetes.
    if [ "$KUBECTL_STATE" = none ]; then
        missing "kubectl" "没有安装" "请安装 kubectl（版本与集群相差不超过一个小版本），然后重新运行预检"
    elif [ -n "$CLIENT_VERSION" ]; then
        present "kubectl 客户端 $CLIENT_VERSION"
    fi
    if [ "$CLUSTER_STATE" = silent ]; then
        missing "Kubernetes 集群" "没有响应" "请确认这台机器上的 kubeconfig 文件（~/.kube/config）指向集群，这台机器能访问集群的接口地址，当前用户有权列出节点和 Pod；然后重新运行预检"
    elif [ "$CLUSTER_STATE" = answering ]; then
        present "集群可以访问（服务器版本 $SERVER_VERSION，$NODE_COUNT 个节点）"
        [ "$GPU_NODES" -eq 0 ] || present "集群里 $GPU_NODES 个节点提供 nvidia.com/gpu"
        case $PLUGIN_STATE in
            running)
                if [ -n "$PLUGIN_UNCOVERED" ]; then
                    missing "NVIDIA 设备插件" "在节点 $PLUGIN_UNCOVERED 上没有运行" "请让设备插件的 Pod 在每个 GPU 节点上运行，然后重新运行预检"
                else
                    present "NVIDIA 设备插件正在运行"
                fi
                ;;
            absent)
                missing "NVIDIA 设备插件" "没有找到它的 Pod" "安装程序会在得到你的确认之后安装它，也可以由集群管理员安装"
                ;;
            broken)
                missing "NVIDIA 设备插件" "有 $PLUGIN_BROKEN 个 Pod 没有在运行" "请用 kubectl logs 查看其中一个 Pod 的日志，找出原因"
                ;;
        esac
        if [ "$STORAGE_COUNT" -eq 0 ]; then
            missing "存储类别" "集群没有存储类别" "请集群管理员提供动态卷供应（存储类别），安装时在设置文件里写它的名称"
        elif [ -n "$STORAGE_DEFAULT" ]; then
            present "存储类别 $STORAGE_COUNT 个（默认：$STORAGE_DEFAULT）"
        else
            attention "集群有 $STORAGE_COUNT 个存储类别，但没有一个是默认的。下一步：在安装的设置文件里写明存储类别的名称。"
        fi
        if [ "$GPU_NODES" -gt 0 ] && [ "$RUNTIME_NVIDIA" -eq 0 ]; then
            attention "集群没有名为 nvidia 的运行时类别。下一步：请集群管理员确认 GPU 节点的容器运行时默认使用 nvidia 运行时，否则带 GPU 的 Pod 用不上 GPU。"
        fi
    fi

    # The network.
    if ! have curl; then
        missing "curl" "没有安装，预检无法检查网络" "请安装 curl，然后重新运行预检"
    else
        [ -z "$REACHABLE" ] || present "这台机器可以访问 $REACHABLE"
        if [ -n "$UNREACHABLE" ]; then
            missing "外网" "无法访问 $UNREACHABLE" "联网安装需要这台机器能访问这些地址；不能访问时，请用离线包安装"
        fi
        case $REGISTRY_STATE in
            reachable) present "镜像仓库 $REGISTRY_URL 可以访问" ;;
            unreachable)
                missing "镜像仓库 $REGISTRY_URL" "无法访问（$REGISTRY_FAILURE）" "请确认仓库的地址、端口和证书；也可以不指定仓库，改为把镜像导入各个节点"
                ;;
        esac
    fi

    printf '%s\n' "已有的："
    print_list "$PRESENT"
    printf '\n%s\n' "需要注意的："
    print_list "$ATTENTION"
    printf '\n%s\n' "缺少的："
    if [ "${#ABSENT[@]}" -eq 0 ]; then
        printf '%s\n' '- （无）'
    else
        for index in "${!ABSENT[@]}"; do
            printf '%s\n' "- ${ABSENT[$index]}：${FOUND[$index]}。下一步：${NEXT_STEP[$index]}。"
        done
    fi
}

# ---- main ---------------------------------------------------------------------------------------------

usage() {
    printf '%s\n' \
        "用法：bash precheck.sh [--registry 镜像仓库的地址] > precheck-report.txt" \
        "" \
        "预检只读取信息，不做任何改动，把报告写到标准输出。" \
        "  --registry 镜像仓库的地址    集群能访问、安装程序能把镜像推送上去的仓库；不指定时不检查仓库。" \
        "  -h, --help                   显示这段说明。"
}

fail() {
    printf 'precheck.sh：%s\n\n' "$1" >&2
    usage >&2
    exit 2
}

main() {
    local registry=""
    while [ $# -gt 0 ]; do
        case $1 in
            --registry)
                [ $# -ge 2 ] || fail "--registry 后面要写仓库的地址"
                registry=$2
                shift 2
                ;;
            --registry=*)
                registry=${1#--registry=}
                shift
                ;;
            -h|--help)
                usage
                exit 0
                ;;
            *)
                fail "不认识的选项：$1"
                ;;
        esac
    done
    if [ -n "$registry" ]; then
        REGISTRY_URL=$(registry_url "$registry")
    fi

    if have uname; then
        probe "$LIMIT_FAST" uname -srm
        [ "$PROBE_STATUS" -ne 0 ] || read -r UNAME_S UNAME_R UNAME_M <<< "$PROBE_OUTPUT"
    fi
    if [ "$UNAME_S" = Darwin ] && have sw_vers; then
        probe "$LIMIT_FAST" sw_vers -productVersion
        [ "$PROBE_STATUS" -ne 0 ] || SW_VERS=$PROBE_OUTPUT
    fi

    printf '%s\n' "无线仿真平台安装预检报告" "" \
        "这份报告由 deploy/precheck.sh 生成。预检只读取信息，没有改动这台机器和集群的任何设置。" \
        "请把这份报告整个发回给工程师。"
    if have date; then
        probe "$LIMIT_FAST" date -u +%Y-%m-%dT%H:%M:%SZ
        if [ "$PROBE_STATUS" -eq 0 ]; then printf '%s\n' "生成时间：$PROBE_OUTPUT（UTC）"; fi
    fi
    if have hostname; then
        probe "$LIMIT_FAST" hostname
        if [ "$PROBE_STATUS" -eq 0 ]; then printf '%s\n' "主机名：$PROBE_OUTPUT"; fi
    fi

    section_host
    section_nvidia
    section_containers
    section_kubernetes
    section_network
    section_summary
}

main "$@"
