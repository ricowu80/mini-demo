et -e

# ======================
# 配置
# ======================
SERVICE_URL="http://localhost:5000"
DEMO_DIR="./demo"
REGISTER_IMG="$DEMO_DIR/1.jpg"
IDENTIFY_IMG="$DEMO_DIR/2.jpg"
USER_ID="test001"

# 创建 demo 目录
mkdir -p "$DEMO_DIR"

# ======================
# 检查图片是否存在
# ======================
if [ ! -f "$REGISTER_IMG" ] || [ ! -f "$IDENTIFY_IMG" ]; then
    echo "❌ 请确保 $REGISTER_IMG 和 $IDENTIFY_IMG 存在"
    exit 1
fi

# ======================
# 转换图片为 Base64
# ======================
echo "🔄 将图片转换为 Base64..."
base64 -w 0 "$REGISTER_IMG" > "$DEMO_DIR/1.b64"
base64 -w 0 "$IDENTIFY_IMG" > "$DEMO_DIR/2.b64"

# ======================
# 构造 JSON 请求体
# ======================
echo "📝 构造请求体..."

cat > "$DEMO_DIR/register.json" <<EOF
{"userId":"$USER_ID", "imgData":"$(cat "$DEMO_DIR/1.b64")"}
EOF

cat > "$DEMO_DIR/identify.json" <<EOF
{"imgData":"$(cat "$DEMO_DIR/2.b64")"}
EOF

cat > "$DEMO_DIR/identify_registered.json" <<EOF
{"imgData":"$(cat "$DEMO_DIR/1.b64")"}
EOF

# ======================
# 辅助函数：带毫秒级耗时统计的 curl + jq
# ======================
curl_with_time() {
    local url=$1
    local method=$2
    local data_file=$3
    local tmp_resp=$(mktemp)

    # 执行请求，保存响应体，并获取总耗时（秒）
    time_sec=$(curl -s -X "$method" "$url" \
        -H "Content-Type: application/json" \
        -d @"$data_file" \
        -w "%{time_total}" \
        -o "$tmp_resp")

    # 输出响应（用 jq 格式化）
    cat "$tmp_resp" | jq .

    # 转换为毫秒（四舍五入）
    time_ms=$(awk "BEGIN {printf \"%.0f\", $time_sec * 1000}")

    echo "⏱️  耗时: ${time_ms} ms"

    # 清理
    rm -f "$tmp_resp"
}

# ======================
# 执行测试
# ======================
echo "🚀 开始测试..."

echo "➡️  注册用户 $USER_ID"
curl_with_time "$SERVICE_URL/register" "POST" "$DEMO_DIR/register.json"

echo -e "\n➡️  用 2.jpg 进行 1:N 识别（应返回空或低分）"
curl_with_time "$SERVICE_URL/identify" "POST" "$DEMO_DIR/identify.json"

echo -e "\n➡️  用 1.jpg 进行 1:N 识别（应返回 $USER_ID）"
curl_with_time "$SERVICE_URL/identify" "POST" "$DEMO_DIR/identify_registered.json"

echo -e "\n✅ 测试完成！"
