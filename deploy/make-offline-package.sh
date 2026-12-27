#!/usr/bin/env bash
# make-offline-package.sh — the offline package of the wireless simulation platform (ADR-0016).
#
#   bash make-offline-package.sh --image NAME [--image NAME ...] [--output FILE]
#
# Run on a machine that holds the images, it makes one archive with what a server without the
# internet needs to install the platform by the one command (Q14): the installer and the
# precheck from beside this script, the example of the settings, and the images, each taken by
# its name on this machine's Docker and recorded with its digest. It builds, pulls and starts
# nothing: an image that is not on the machine is named, and no package is made.
#
# What the archive holds, and nothing more:
#   install.sh, precheck.sh, install.settings.example   as they are beside this script
#   images/images.txt                                  one line an image: its name, its digest (the
#                                                      ID Docker gives it), its file, and the
#                                                      sha256 of that file
#   images/<name>.tar.gz                               the image as docker save wrote it, compressed
#
# The archive is not compressed again: the images in it already are.
#
# On the server the archive is extracted, install.settings.example is copied to install.settings,
# and IMAGE_ARCHIVES names the images directory of the package: the installer then imports the
# images into the runtime of each node, or pushes them to a registry the cluster reaches, as the
# settings say. deploy/README.md, "离线包", says how.
#
# What it writes is for the owner of the platform, in Chinese. At a failure it says what failed
# and what to do next.
#
# Works with bash 3.2 and later.

set -u

# The tools answer in English, whatever the language of the owner's session.
export LC_ALL=C
# On macOS tar puts the extended attributes of a file into members of their own; this keeps them
# out, so that the archive holds the files alone. GNU tar does not know the variable and does
# not need it.
export COPYFILE_DISABLE=1

#: The directory of this script, where the installer, the precheck and the example are.
case ${BASH_SOURCE[0]} in
    */*) HERE=${BASH_SOURCE[0]%/*} ;;
    *) HERE=. ;;
esac
#: The files of the platform that go into the package, beside this script.
PROGRAMS=(install.sh precheck.sh install.settings.example)
PACKAGE_NAME=wsim-offline-package.tar

DIGEST_PATTERN='^sha256:[0-9a-f]{64}$'
IMAGE_PATTERN='^[A-Za-z0-9][A-Za-z0-9._/:-]*(@sha256:[0-9a-f]{64})?$'

say() { printf '%s\n' "$1"; }

fail() {
    # fail WHY NEXT-STEP: no package is made, and what this run wrote is removed.
    printf '\n%s\n' "离线包没有做成。" "原因：$1" "下一步：$2" >&2
    exit 1
}

usage() {
    while IFS= read -r line; do printf '%s\n' "$line"; done <<'USAGE'
用法：bash make-offline-package.sh --image 镜像名 [--image 镜像名 ...] [--output 文件]

在一台已经有镜像的机器上运行，把安装程序、预检程序、设置文件的示例和这些镜像打成一个
离线包，供不能访问外网的服务器安装平台。它不构建镜像，也不下载镜像：镜像必须已经在这台
机器的 Docker 里。

选项
  --image NAME      放进离线包的镜像，名字与这台机器上的一致，例如 wsim-gateway:gpu。
                    可以重复写，一个镜像写一次。要放的是设置文件里写的那几个镜像。
  --output FILE     离线包的文件名。默认是当前目录下的 wsim-offline-package.tar。
  -h, --help        显示这段说明。

镜像用 docker save 保存，并压缩成 images/<镜像名>.tar.gz；images/images.txt 记录每个镜像的
名字、它的摘要、它的文件和这个文件的 sha256。安装程序导入或推送镜像之前，会按这份记录核对。
USAGE
}

usage_error() {
    printf 'make-offline-package.sh：%s\n\n' "$1" >&2
    usage >&2
    exit 2
}

have() { command -v "$1" >/dev/null 2>&1; }

# ---- Running a command ------------------------------------------------------------------------------

OUTPUT=
STATUS=0

run() {
    # run COMMAND...: runs the command and keeps what it wrote, on both its outputs, in OUTPUT
    # and how it ended in STATUS. Nothing is printed; the caller decides.
    OUTPUT=$("$@" </dev/null 2>&1)
    STATUS=$?
}

#: The staging directory of this run, and the file the archive is written to before it is given
#: its name: both removed when the run ends without a package.
STAGE=
PARTIAL=

remove_what_is_left() {
    [ -z "$PARTIAL" ] || rm -f "$PARTIAL"
    [ -z "$STAGE" ] || rm -rf "$STAGE"
}

trap remove_what_is_left EXIT

# ---- The image files -------------------------------------------------------------------------------
#
# Each image's file is named after the image, so that the owner can tell them apart: the
# separators a file name cannot hold are replaced, and the digest is left out of it, as it is
# in images/images.txt.

file_name_of() {
    # file_name_of IMAGE
    local name=${1%@*}
    name=${name//\//-}
    printf '%s.tar.gz' "${name//:/-}"
}

# ---- The options -----------------------------------------------------------------------------------

IMAGES=()
PACKAGE=./$PACKAGE_NAME

while [ $# -gt 0 ]; do
    case $1 in
        --image|--output)
            what='文件的路径'
            [ "$1" != --image ] || what='镜像的名字'
            [ $# -ge 2 ] || usage_error "$1 后面要写$what"
            if [ "$1" = --image ]; then IMAGES+=("$2"); else PACKAGE=$2; fi
            shift 2
            ;;
        --image=*) IMAGES+=("${1#--image=}"); shift ;;
        --output=*) PACKAGE=${1#--output=}; shift ;;
        -h|--help) usage; exit 0 ;;
        *) usage_error "不认识的选项：$1" ;;
    esac
done

# ---- Making the package ----------------------------------------------------------------------------

[ ${#IMAGES[@]} -gt 0 ] || usage_error "要用 --image 写明至少一个放进离线包的镜像"
[ "$PACKAGE" = "${PACKAGE%/}" ] || usage_error "--output 要写文件的路径，不是目录：$PACKAGE"
[ ! -e "$PACKAGE" ] || fail "已经有一个文件或者目录叫 $PACKAGE" "用 --output 换一个文件名，或者先把那个文件移走"

# The names are held against what a package can hold before Docker is asked anything, and each
# image has a file of its own.
FILE=()
for image in "${IMAGES[@]}"; do
    [[ $image =~ $IMAGE_PATTERN ]] || fail "镜像名“$image”不能放进离线包" \
        "按 docker images 列出的名字写镜像，例如 wsim-gateway:gpu"
    file=$(file_name_of "$image")
    for other in ${FILE[@]+"${FILE[@]}"}; do
        [ "$other" != "$file" ] || fail "镜像 $image 与另一个镜像的文件名相同（$file）" \
            "给这两个镜像起不同的名字，或者分别制作离线包"
    done
    FILE+=("$file")
done

for tool in docker tar gzip sha256sum cp mkdir mktemp rm mv wc tr; do
    have "$tool" || fail "找不到 $tool，无法制作离线包" \
        "安装 coreutils、tar 和 gzip 之后重新运行；镜像由这台机器的 Docker 保存"
done

run docker info --format '{{.ServerVersion}}'
[ "$STATUS" -eq 0 ] && [ -n "$OUTPUT" ] || fail "这台机器上的 Docker 没有应答（$OUTPUT）" \
    "启动 Docker，确认当前用户可以使用它（把用户加入 docker 组，或者由 root 运行），然后重新运行"
say "这台机器上的 Docker：服务器版本 $OUTPUT"

STAGE=$(mktemp -d "${TMPDIR:-/tmp}/wsim-offline-package.XXXXXX") || fail "无法创建临时目录" \
    "确认临时目录（$TMPDIR）可以写入之后重新运行"
PARTIAL=$PACKAGE.$$.part
mkdir "$STAGE/images" || fail "无法写入临时目录 $STAGE" "确认临时目录可以写入之后重新运行"

NAME=()
DIGEST=()
SUM=()

for index in "${!IMAGES[@]}"; do
    image=${IMAGES[$index]}
    file=${FILE[$index]}
    if ! digest=$(docker image inspect --format '{{.Id}}' "$image" 2>&1); then
        fail "找不到镜像 $image：它不在这台机器的 Docker 里（$digest）" \
            "先在这台机器上构建或者装好这个镜像，名字与 --image 写的完全一致（用 docker images 查看），然后重新运行"
    fi
    [[ $digest =~ $DIGEST_PATTERN ]] || fail "Docker 没有给出镜像 $image 的摘要（它回答的是：$digest）" \
        "确认 Docker 在正常运行（docker version）之后重新运行；仍然如此时，请把这段输出发回给工程师"
    say "保存镜像 $image（$digest）……"
    docker save "$image" | gzip -n >"$STAGE/images/$file"
    statuses=("${PIPESTATUS[@]}")
    [ "${statuses[0]}" -eq 0 ] && [ "${statuses[1]}" -eq 0 ] || fail \
        "保存镜像 $image 失败（docker save 以退出码 ${statuses[0]} 结束，gzip 以退出码 ${statuses[1]} 结束）" \
        "确认 Docker 仍在运行、临时目录所在的磁盘有足够的空余空间之后重新运行"
    sum=$(sha256sum "$STAGE/images/$file")
    sum=${sum%% *}
    NAME+=("$image")
    DIGEST+=("$digest")
    SUM+=("$sum")
    say "已经保存：images/$file（文件的 sha256 $sum）"
done

{
    printf '# 离线包的镜像清单，一行一个镜像：镜像名 镜像在 Docker 里的摘要 镜像文件 文件的 sha256。由 make-offline-package.sh 写成，安装程序按它核对。\n'
    for index in "${!NAME[@]}"; do
        printf '%s %s %s %s\n' "${NAME[$index]}" "${DIGEST[$index]}" "${FILE[$index]}" "${SUM[$index]}"
    done
} >"$STAGE/images/images.txt"

for program in "${PROGRAMS[@]}"; do
    [ -f "$HERE/$program" ] || fail "找不到 $program：它应当与 make-offline-package.sh 在同一个目录里" \
        "把 deploy/ 目录里的文件放在一起，然后重新运行"
    cp -p "$HERE/$program" "$STAGE/$program" || fail "无法复制 $program" "确认它可以读取之后重新运行"
done

PATHS=()
for file in "${FILE[@]}"; do PATHS+=("images/$file"); done
tar --format=ustar -cf "$PARTIAL" -C "$STAGE" "${PROGRAMS[@]}" images/images.txt "${PATHS[@]}" || fail \
    "无法写出离线包 $PACKAGE" "确认它所在的目录可以写入、磁盘有足够的空余空间之后重新运行"
mv "$PARTIAL" "$PACKAGE" || fail "无法把离线包放到 $PACKAGE" "确认它所在的目录可以写入之后重新运行"
PARTIAL=

say ""
say "离线包已经做好：$PACKAGE（$(wc -c <"$PACKAGE" | tr -d ' ') 字节）"
say "里面有安装程序、预检程序和设置文件的示例，以及 ${#NAME[@]} 个镜像文件："
for index in "${!NAME[@]}"; do
    say "- ${NAME[$index]}（摘要 ${DIGEST[$index]}）：images/${FILE[$index]}"
done
say ""
say "怎样使用：把离线包拷到服务器上，用 tar -xf 解开；把 install.settings.example 复制为 install.settings，在设置文件里写 IMAGE_ARCHIVES=<解开的目录>/images；然后运行 bash install.sh check 和 bash install.sh install。镜像怎样进入集群的各个节点，见 README.md 的“离线包”。"
