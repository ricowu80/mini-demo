import cv2
import numpy as np
import base64
import psycopg2
import os
from flask import Flask, request, jsonify

# 设置 InsightFace 模型根目录
os.environ['INSIGHTFACE_ROOT'] = '/root/face-servcie/models'

from insightface.app import FaceAnalysis

# 数据库配置（从环境变量读取）
DB_HOST = os.getenv("DB_HOST", "127.0.0.1")
DB_PORT = int(os.getenv("DB_PORT", "5433"))
DB_NAME = os.getenv("DB_NAME", "face_db")
DB_USER = os.getenv("DB_USER", "face_user")
DB_PASS = os.getenv("DB_PASS", "face_secure_password_123")

# 初始化 InsightFace（CPU 模式）
face_app = FaceAnalysis(
    providers=['CPUExecutionProvider'],
    root='/root/face-servcie/models'
)
face_app.prepare(ctx_id=0, det_size=(640, 640))

app = Flask(__name__)

def get_db_connection():
    return psycopg2.connect(
        host=DB_HOST,
        port=DB_PORT,
        database=DB_NAME,
        user=DB_USER,
        password=DB_PASS
    )

def extract_feature_and_face_base64(img_b64: str):
    """
    从 Base64 图像中提取最大人脸的特征向量和裁剪图 Base64
    返回: (feature_vector: np.ndarray, face_b64: str) 或 (None, None)
    """
    try:
        if img_b64.startswith('data:image') or img_b64.startswith('image/'):
            img_b64 = img_b64.split(',')[1]
        img_bytes = base64.b64decode(img_b64)
        nparr = np.frombuffer(img_bytes, np.uint8)
        img = cv2.imdecode(nparr, cv2.IMREAD_COLOR)
        if img is None:
            return None, None

        faces = face_app.get(img)
        if not faces:
            return None, None

        # 选择面积最大的人脸
        face = max(faces, key=lambda x: (x.bbox[2] - x.bbox[0]) * (x.bbox[3] - x.bbox[1]))
        feat = face.normed_embedding.astype('float32')

        # 裁剪人脸区域
        bbox = face.bbox.astype(int)
        face_crop = img[bbox[1]:bbox[3], bbox[0]:bbox[2]]
        if face_crop.size == 0:
            return None, None

        # 编码为 JPEG Base64
        _, buffer = cv2.imencode('.jpg', face_crop, [int(cv2.IMWRITE_JPEG_QUALITY), 80])
        face_b64_str = base64.b64encode(buffer).decode('utf-8')
        face_b64 = f"data:image/jpeg;base64,{face_b64_str}"

        return feat, face_b64
    except Exception as e:
        print(f"Feature extraction error: {e}")
        return None, None

def extract_feature_only(img_b64: str):
    """仅提取特征，不返回图像（用于 verify/identify 的输入图）"""
    try:
        if img_b64.startswith('data:image') or img_b64.startswith('image/'):
            img_b64 = img_b64.split(',')[1]
        img_bytes = base64.b64decode(img_b64)
        nparr = np.frombuffer(img_bytes, np.uint8)
        img = cv2.imdecode(nparr, cv2.IMREAD_COLOR)
        if img is None:
            return None
        faces = face_app.get(img)
        if not faces:
            return None
        face = max(faces, key=lambda x: (x.bbox[2] - x.bbox[0]) * (x.bbox[3] - x.bbox[1]))
        return face.normed_embedding.astype('float32')
    except Exception:
        return None

# ======================
# 注册接口
# ======================
@app.route('/register', methods=['POST'])
def register():
    user_id = request.json.get('userId')
    img_data = request.json.get('imgData')
    if not user_id or not img_data:
        return jsonify({"code": 400, "msg": "Missing userId or imgData"}), 400

    feat, face_b64 = extract_feature_and_face_base64(img_data)
    if feat is None or face_b64 is None:
        return jsonify({"code": 400, "msg": "No face detected"}), 400

    try:
        conn = get_db_connection()
        cur = conn.cursor()
        cur.execute("""
            INSERT INTO face_features (
                user_id, feature_vector, embedding, registered_face_base64
            ) VALUES (%s, %s, %s, %s)
            ON CONFLICT (user_id) DO UPDATE
            SET feature_vector = EXCLUDED.feature_vector,
                embedding = EXCLUDED.embedding,
                registered_face_base64 = EXCLUDED.registered_face_base64,
                created_at = NOW()
        """, (user_id, feat.tobytes(), feat.tolist(), face_b64))
        conn.commit()
        cur.close()
        conn.close()
        return jsonify({"code": 200, "msg": "Success"})
    except Exception as e:
        return jsonify({"code": 500, "msg": str(e)}), 500

# ======================
# 1:1 验证接口
# ======================
@app.route('/verify', methods=['POST'])
def verify():
    user_id = request.json.get('userId')
    img_data = request.json.get('imgData')
    if not user_id or not img_data:
        return jsonify({"code": 400, "msg": "Missing userId or imgData"}), 400

    current_feat = extract_feature_only(img_data)
    if current_feat is None:
        return jsonify({"code": 400, "msg": "No face in current image"}), 400

    try:
        conn = get_db_connection()
        cur = conn.cursor()
        cur.execute("""
            SELECT user_id, feature_vector, registered_face_base64, created_at
            FROM face_features
            WHERE user_id = %s
        """, (user_id,))
        row = cur.fetchone()
        cur.close()
        conn.close()

        if not row:
            return jsonify({"code": 404, "msg": "User not registered"}), 404

        db_user_id, feat_bytes, face_b64, created_at = row
        registered_feat = np.frombuffer(feat_bytes, dtype=np.float32)
        similarity = float(np.dot(registered_feat, current_feat))
        match = similarity > 0.6

        return jsonify({
            "code": 200,
            "match": match,
            "similarity": round(similarity, 4),
            "registeredFace": face_b64,
            "userInfo": {
                "userId": db_user_id,
                "registeredAt": created_at.isoformat() if created_at else None
            }
        })
    except Exception as e:
        return jsonify({"code": 500, "msg": f"DB error: {str(e)}"}), 500

# ======================
# 1:N 识别接口（新增）
# ======================
@app.route('/identify', methods=['POST'])
def identify():
    img_data = request.json.get('imgData')
    if not img_data:
        return jsonify({"code": 400, "msg": "Missing imgData"}), 400

    current_feat = extract_feature_only(img_data)
    if current_feat is None:
        return jsonify({"code": 400, "msg": "No face detected in input image"}), 400

    try:
        conn = get_db_connection()
        cur = conn.cursor()
        # 使用 pgvector 的 <=> 运算符（余弦距离），1 - distance = similarity
        cur.execute("""
            SELECT user_id,
                   1 - (embedding <=> %s::vector) AS similarity
            FROM face_features
            WHERE embedding IS NOT NULL
            ORDER BY embedding <=> %s::vector
            LIMIT 1
        """, (current_feat.tolist(), current_feat.tolist()))
        row = cur.fetchone()
        cur.close()
        conn.close()

        if not row or row[1] < 0.6:
            return jsonify({
                "code": 404,
                "msg": "No matching face found"
            }), 404

        user_id, similarity = row
        return jsonify({
            "code": 200,
            "userId": user_id,
            "similarity": round(float(similarity), 4)
        })

    except Exception as e:
        return jsonify({"code": 500, "msg": f"DB error: {str(e)}"}), 500

# ======================
# 删除接口（保持不变）
# ======================
@app.route('/delete', methods=['POST'])
def delete_face():
    user_id = request.json.get('userId')
    if not user_id:
        return jsonify({"code": 400, "msg": "Missing userId"}), 400
    try:
        conn = get_db_connection()
        cur = conn.cursor()
        cur.execute("DELETE FROM face_features WHERE user_id = %s", (user_id,))
        deleted = cur.rowcount
        conn.commit()
        cur.close()
        conn.close()
        if deleted:
            return jsonify({"code": 200, "msg": "Deleted"})
        else:
            return jsonify({"code": 404, "msg": "User not found"}), 404
    except Exception as e:
        return jsonify({"code": 500, "msg": str(e)}), 500

# ======================
# 启动
# ======================
if __name__ == '__main__':
    app.run(host='0.0.0.0', port=5000, threaded=True)
