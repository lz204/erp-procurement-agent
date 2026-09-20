# ============================================================
# Agent 代码执行沙箱镜像（SANDBOX_IMAGE）
#
# 为什么需要自定义沙箱镜像，而不是直接用 python:3.11-slim：
#   1. sandbox_setup.create_secure_sandbox() 以 read_only=True +
#      tmpfs(/workspace,/tmp) 启动容器，运行期 pip install 无法写入
#      site-packages，因此 matplotlib/pandas/numpy 必须在镜像内预装，
#      否则 chart_generator 生成图表会失败。
#   2. 图表含中文标签，需要预装 CJK 字体避免渲染成方框。
#   3. 预装依赖可省去每次创建沙箱时的联网安装耗时。
#
# 注意：沙箱容器由 backend 通过挂载的 docker.sock 在宿主机 Docker
#       守护进程上创建（兄弟容器），因此本镜像构建后必须留在本地。
# ============================================================
FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

# wget/curl: 多语言运行时安装脚本需要（go/node/java/rust）
# fonts-wqy-microhei: 图表中文字体
RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        wget \
        curl \
        ca-certificates \
        fonts-wqy-microhei \
    && rm -rf /var/lib/apt/lists/*

ARG PIP_INDEX_URL=https://mirrors.aliyun.com/pypi/simple/
RUN pip install --no-cache-dir -i ${PIP_INDEX_URL} \
        matplotlib \
        pandas \
        numpy

# 沙箱标准工作目录
RUN mkdir -p /workspace /skills /data /analysis /output

# 降权：运行时以非 root（UID/GID 1000）执行代码，只读根文件系统，
# /workspace、/skills、/tmp 通过受限 tmpfs 挂载为可写。
RUN groupadd --gid 1000 sandbox \
    && useradd --uid 1000 --gid 1000 --create-home --shell /usr/sbin/nologin sandbox

USER 1000:1000

WORKDIR /workspace

CMD ["sleep", "infinity"]
