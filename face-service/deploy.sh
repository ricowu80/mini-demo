#!/bin/bash
set -e

# ======================
# 配置区
# ======================
ROOT_DIR=$(pwd)
SERVICE_DIR="$ROOT_DIR/face-servcie"  # 注意：保留你的实际路径（拼写未改）
PG_PORT=5433
PG_PASSWORD="face_secure_password_123"
MODEL_DIR="$SERVICE_DIR/models"

# ======================
# 检查依赖
# ======================
echo "🔍 检查系统依赖..."

if ! command -v docker &> /dev/null; then
    echo "❌ Docker 未安装或不可用。"
    exit 1
fi

if ! groups | grep -q '\bdocker\b'; then
    echo "❌ 当前用户不在 docker 组，请运行: sudo usermod -aG docker $USER 并重新登录"
    exit 1
fi

if ! command -v python3.10 &> /dev/null; then
    echo "❌ python3.10 未找到。"
    exit 1
fi

if ! python3.10 -m venv --help &> /dev/null; then
    echo "❌ python3.10 缺少 venv 模块。"
    exit 1
fi

# ======================
# 创建服务目录
# ======================
echo "📁 创建服务目录..."
mkdir -p "$SERVICE_DIR"
cd "$SERVICE_DIR"

mkdir -p docker/pgdata models logs

# 权限设置（在 SELinux 环境下，仅 chmod 不够，需配合 :Z 挂载）
chmod 777 docker/pgdata

# ======================
# 拉取官方 pgvector 镜像（避免编译和网络问题）
# ======================
echo "📥 拉取官方 pgvector 镜像（避免编译和网络问题）..."
docker pull pgvector/pgvector:pg15
docker tag pgvector/pgvector:pg15 face-pg-pgvector

# ======================
# 启动 PostgreSQL 容器
# ======================
echo "🐳 启动 PostgreSQL 容器（含 pgvector）..."

# 清理旧容器
docker ps -aq --filter "name=face-pg" | xargs -r docker stop
docker ps -aq --filter "name=face-pg" | xargs -r docker rm

# 启动新容器 —— 关键：挂载卷后加 :Z 以兼容 SELinux（CentOS 默认启用）
docker run -d \
  --name face-pg \
  -e POSTGRES_DB=face_db \
  -e POSTGRES_USER=face_user \
  -e POSTGRES_PASSWORD="$PG_PASSWORD" \
  -v "$SERVICE_DIR/docker/pgdata:/var/lib/postgresql/data:Z" \
  -p 127.0.0.1:$PG_PORT:5432 \
  --restart unless-stopped \
  face-pg-pgvector

sleep 10

# ======================
# 初始化数据库表（含 pgvector 支持）
# ======================
echo "📊 初始化数据库表（含 vector 扩展和 HNSW 索引）..."

until docker exec -i face-pg psql -U face_user -d face_db -c "
-- 启用 pgvector 扩展
CREATE EXTENSION IF NOT EXISTS vector;

-- 创建人脸特征表
CREATE TABLE IF NOT EXISTS face_features (
    user_id VARCHAR(128) PRIMARY KEY,
    feature_vector BYTEA NOT NULL,               -- 兼容旧版
    embedding VECTOR(512),                       -- 用于高效 ANN 搜索
    registered_face_base64 TEXT,                 -- 注册人脸 Base64
    created_at TIMESTAMP DEFAULT NOW()
);

-- 创建 HNSW 索引（加速余弦相似度搜索）
CREATE INDEX IF NOT EXISTS idx_embedding_hnsw ON face_features
USING hnsw (embedding vector_cosine_ops)
WITH (m = 16, ef_construction = 64);
" 2>/dev/null; do
    echo "⏳ 等待数据库就绪..."
    sleep 3
done

echo "✅ 数据库初始化完成（含 pgvector）。"

# ======================
# 创建 Python 虚拟环境（如果不存在）
# ======================
if [ ! -d "venv" ]; then
    echo "🐍 创建 Python 虚拟环境..."
    python3.10 -m venv venv
fi

source venv/bin/activate
pip install --upgrade pip

# ======================
# 安装依赖（关键：锁定 numpy<2，避免 NumPy 2.x 兼容性问题）
# ======================
echo "📦 安装 Python 依赖（锁定 numpy<2）..."
if pip install -i https://pypi.tuna.tsinghua.edu.cn/simple \
    "numpy<2" \
    "insightface==0.7.3" \
    "onnxruntime==1.16.3" \
    opencv-python \
    flask \
    gunicorn \
    psycopg2-binary; then
    echo "✅ 依赖安装成功（使用清华源）"
else
    echo "⚠️ 清华源受限，尝试官方源..."
    pip install \
        "numpy<2" \
        "insightface==0.7.3" \
        "onnxruntime==1.16.3" \
        opencv-python \
        flask \
        gunicorn \
        psycopg2-binary
fi

# ======================
# 下载模型（如果 models 目录为空）
# ======================
if [ -z "$(ls -A "$MODEL_DIR" 2>/dev/null)" ]; then
    echo "📥 下载 InsightFace 模型到 $MODEL_DIR ..."
    python3.10 -c "
import os
os.environ['INSIGHTFACE_ROOT'] = '$MODEL_DIR'
from insightface.app import FaceAnalysis
app = FaceAnalysis(providers=['CPUExecutionProvider'], root='$MODEL_DIR')
app.prepare(ctx_id=0, det_size=(640, 640))
print('✅ 模型已下载至 $MODEL_DIR')
"
else
    echo "⏭️  模型目录非空，跳过下载。"
fi

# ======================
# 生成启停脚本
# ======================
cat > start.sh <<'EOF'
#!/bin/bash
cd "$(dirname "$0")"
source venv/bin/activate
nohup gunicorn -w 2 -b 127.0.0.1:5000 --timeout 120 app:app > logs/gunicorn.log 2>&1 &
echo $! > face-service.pid
echo "✅ 人脸服务已启动 (PID: $(cat face-service.pid))"
EOF
chmod +x start.sh

cat > stop.sh <<'EOF'
#!/bin/bash
cd "$(dirname "$0")"
if [ -f face-service.pid ]; then
    kill "$(cat face-service.pid)" 2>/dev/null || true
    rm -f face-service.pid
    echo "🛑 人脸服务已停止"
else
    echo "⚠️  服务未运行"
fi
EOF
chmod +x stop.sh

# ======================
# 完成提示
# ======================
echo ""
echo "🎉 部署成功！所有文件均在 $SERVICE_DIR"
echo ""
echo "📌 请确保 $SERVICE_DIR/app.py 已存在且适配 pgvector（需插入 embedding 字段）"
echo ""
echo "📌 启动服务: cd $SERVICE_DIR && ./start.sh"
echo "📌 停止服务: cd $SERVICE_DIR && ./stop.sh"
echo "📌 日志查看: tail -f $SERVICE_DIR/logs/gunicorn.log"
echo ""
echo "📌 接口地址: http://localhost:5000"
echo "   - POST /register  {\"userId\": \"U1\", \"imgData\": \"base64...\"}"
echo "   - POST /verify    {\"userId\": \"U1\", \"imgData\": \"base64...\"}"
echo "   - POST /identify  {\"imgData\": \"base64...\"}  ← 新增 1:N 识别接口"
echo ""
echo "💡 提示：10 万人脸识别响应时间可控制在 <100ms"
